# -*- coding: utf-8 -*-
"""WP3.1 · 云端历史声明：合并 + 校验 + 沙箱落库（不碰生产，2026-12-05）

输入：`scratch/libmem-wp/decl-cloud/batch-*.jsonl`（子代理/云端抽出的声明）
输出：`scratch/libmem-wp/decl-cloud/cloud-declarations.db`（沙箱 SQLite，绝不写生产 header.db）

校验（零 LLM）：
  1. evidence_quote 必须逐字出现在该条冷库原文里（防编造）；
  2. schema：闭集属性 / 值域 / 对象受控词表 / 言语行为；
  3. 接地守卫（值+状态标记同句）；
  4. 去重后建边，打印统计与样例。

P2 言语行为兜底（2026-12-05，默认开）：
  narrate/hypothesize/procedure 里，若「值所在句」出现变更动词 → 升级 mutate；
  出现「结论/决定/采用/定为/设为/现在是/当前是/已经是/默认是」且同句无变更动词 → 升级 declare。
  表格行（含 |）与历史转述句（那天/回顾/汇总…）不升级。
  每次升级写 `speech_act_orig` / `upgrade_basis` 到沙箱表，并落 `speech-upgrades.json`；
  `--rollback-upgrades` 可按审计文件回滚（沙箱 header 用 `--no-speech-fallback` 重跑重建）。

用法：
    python bin/libmem-decl-cloud-merge.py            # 合并 + 校验 + 言语行为兜底 + 写沙箱
    python bin/libmem-decl-cloud-merge.py --no-speech-fallback   # 关兜底（对照/回滚）
    python bin/libmem-decl-cloud-merge.py --stats     # 只看沙箱现状
    python bin/libmem-decl-cloud-merge.py --rollback-upgrades    # 按审计文件回滚升级
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
CLOUD_DIR = os.path.abspath(os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp", "decl-cloud"))
SANDBOX_DB = os.path.join(CLOUD_DIR, "cloud-declarations.db")


def _cold_texts(date: str) -> dict:
    """date → {record_id: (用户+助手文本, memory_id, content_path, char_start, char_end)}"""
    from services.B3_header_engine.cold_locate import memory_id_for
    path = os.path.join(PLUGIN_ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    out = {}
    if not os.path.isfile(path):
        return out
    text = open(path, encoding="utf-8", errors="replace").read()
    pos = 0
    for line in text.splitlines(keepends=True):
        raw = line.strip()
        if raw:
            try:
                rec = json.loads(raw)
            except Exception:                                # noqa: BLE001
                rec = None
            if isinstance(rec, dict):
                rid = str(rec.get("id") or "")
                if rid:
                    body = (rec.get("user") or "") + "\n" + (rec.get("assistant") or "")
                    out[rid] = (body, memory_id_for(date, rid), path, pos,
                                pos + len(line.rstrip("\r\n")))
        pos += len(line)
    return out


# ---------------------------------------------------------------------------
# P2 · 言语行为机械兜底（2026-12-05）
# ---------------------------------------------------------------------------
#: 变更动词（任务书 B 的闭集）。命中顺序无关，只看句子（不是整轮）里有没有。
MUTATE_VERBS = ("改成", "改为", "换回", "换成", "推翻", "不再用", "停用", "启用",
                "调整为", "更新为", "替换为", "改回", "调到", "调为", "降为", "升为",
                "变成", "统一为")
#: 断定词：同句没有变更动词时，才用来升级 declare
DECLARE_HINTS = ("结论", "决定", "采用", "定为", "设为", "现在是", "当前是", "已经是", "默认是")
#: 表格行 / 历史转述句：一律不升级（回顾旧事不是「现在是什么」）
UPGRADE_GUARD_MARKS = ("|", "那天", "当天", "回顾", "汇总", "总结", "复盘", "此前", "历史上", "之前")
#: 只有这三类会被兜底重标
UPGRADABLE_FROM = ("narrate", "hypothesize", "procedure")

_CLOUD_DDL = ("CREATE TABLE IF NOT EXISTS cloud_declarations ("
              "id TEXT PRIMARY KEY, date TEXT, memory_id TEXT, record_id TEXT, "
              "object TEXT, attribute TEXT, value TEXT, speech_act TEXT, "
              "confidence TEXT, evidence_quote TEXT, accepted INTEGER, reason TEXT, "
              "speech_act_orig TEXT, upgrade_basis TEXT, upgrade_evidence TEXT, "
              "object_raw TEXT, owner_raw TEXT, kind TEXT, scope TEXT)")
_UPGRADE_DDL = ("CREATE TABLE IF NOT EXISTS speech_upgrades ("
                "id TEXT PRIMARY KEY, run_at TEXT, date TEXT, record_id TEXT, "
                "object TEXT, attribute TEXT, value TEXT, upgraded_from TEXT, "
                "upgraded_to TEXT, basis TEXT, evidence TEXT, accepted INTEGER, reason TEXT)")


def _decl_row_id(d: dict) -> str:
    """沙箱行 id：date|record_id|object|attribute|value 的 md5（与云表、回滚同口径）。"""
    import hashlib
    return hashlib.md5(("|".join([str(d.get("date")), str(d.get("record_id")), str(d.get("object")),
                                 str(d.get("attribute")), str(d.get("value"))])).encode()).hexdigest()[:16]


def _value_cores(value: str) -> list[str]:
    """取值的核心 token（与 grounded._value_cores 同口径：长值也认连字符前半段）。"""
    value = str(value or "").strip().strip("`'\"“”。，, ")
    cores = [value]
    for sep in ("-", "_", "/", " "):
        if sep in value:
            head = value.split(sep)[0].strip()
            if len(head) >= 3:
                cores.append(head)
    return [c for c in dict.fromkeys(cores) if c]


_NUM_CORE = re.compile(r"^(?:[<>]=?)?\d+(?:\.\d+)?$")


def _value_in_sentence(sent: str, core: str) -> bool:
    """值是否出现在句子里。纯数字要**数字边界**：值=30 不能命中 300 / 4226 / 1.30。"""
    if _NUM_CORE.match(core):
        pat = r"(?<![\d.,])" + re.escape(core) + r"(?![\d.,])"
        return re.search(pat, sent) is not None
    return core in sent


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[。；;\n！？!?]", str(text or "").replace("\r", "")) if s.strip()]


def speech_act_fallback(decl: dict, body: str = "", evidence_quote: str = "") -> dict:
    """言语行为机械兜底：narrate/hypothesize/procedure → declare/mutate（纯规则、零 LLM）。

    判定只在**同句**内做：句中必须同时出现「值」和一个变更动词/断定词。
    以下情况整条不升级（并留 skip 原因供审计）：
      · 值的同句是表格行（含 |）或历史转述句（那天/回顾/汇总…）——回顾旧事不是当前状态；
      · 值只出现在「300 里的 30」这种非独立数字里（纯数字按数字边界匹配）。
    返回 {} = 不升级；否则 {"speech_act","upgraded_from","upgrade_basis","upgrade_evidence"}
    或 {"speech_act":"","upgrade_skip":...}（有证据句但被表格/历史守卫挡下）。
    同一输入永远同一输出 → 可在沙箱复现、可按审计文件回滚。
    """
    orig = str(decl.get("speech_act") or "").strip()
    if orig not in UPGRADABLE_FROM:
        return {}
    cores = _value_cores(decl.get("value"))
    if not cores:
        return {}
    candidates = _sentences(evidence_quote) + _sentences(body)
    eligible, blocked = [], []
    for sent in candidates:
        if not any(_value_in_sentence(sent, c) for c in cores):
            continue
        if any(g in sent for g in UPGRADE_GUARD_MARKS):
            blocked.append(sent[:80])       # 表格行/历史汇总：整条不升级（即使引文片段本身干净）
            continue
        eligible.append(sent)
    if blocked:
        return {"speech_act": "", "upgraded_from": orig,
                "upgrade_skip": "表格行/历史转述句不升级：" + blocked[0]}
    # 先找变更动词（mutate 优先），再找断定词（declare）；保证「同句没有变更动词」才判 declare
    for sent in eligible:
        hit = next((v for v in MUTATE_VERBS if v in sent), "")
        if hit:
            return {"speech_act": "mutate", "upgraded_from": orig,
                    "upgrade_basis": f"同句变更动词「{hit}」",
                    "upgrade_evidence": sent[:160]}
    for sent in eligible:
        hit = next((h for h in DECLARE_HINTS if h in sent), "")
        if hit:
            return {"speech_act": "declare", "upgraded_from": orig,
                    "upgrade_basis": f"同句断定词「{hit}」",
                    "upgrade_evidence": sent[:160]}
    return {}


def _ensure_sandbox_table(conn) -> None:
    conn.execute(_CLOUD_DDL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cloud_declarations)")}
    for name in ("speech_act_orig", "upgrade_basis", "upgrade_evidence",
                 "object_raw", "owner_raw", "kind", "scope"):
        if name not in cols:
            conn.execute(f"ALTER TABLE cloud_declarations ADD COLUMN {name} TEXT")
    conn.execute(_UPGRADE_DDL)


def restore_sandbox(decls: list[dict], db_path: str | None = None) -> dict:
    from services.B8_catalog import state_declarations as D  # noqa: F401  (保持与原行为一致)
    conn = sqlite3.connect(db_path or SANDBOX_DB)
    _ensure_sandbox_table(conn)
    conn.execute("DELETE FROM cloud_declarations")
    acc = rej = 0
    for d in decls:
        conn.execute(
            "INSERT OR REPLACE INTO cloud_declarations "
            "(id, date, memory_id, record_id, object, attribute, value, speech_act, "
            " confidence, evidence_quote, accepted, reason, speech_act_orig, upgrade_basis, "
            " upgrade_evidence, object_raw, owner_raw, kind, scope) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (_decl_row_id(d), d.get("date") or "", d.get("memory_id") or "",
             d.get("record_id") or "", d.get("object") or "", d.get("attribute") or "",
             d.get("value") or "", d.get("speech_act") or "", d.get("confidence") or "",
             (d.get("evidence_quote") or "")[:200], 1 if d.get("accepted") else 0,
             d.get("reason") or "", d.get("speech_act_orig") or None,
             d.get("upgrade_basis") or None, d.get("upgrade_evidence") or None,
             d.get("object_raw") or None, d.get("owner_raw") or None, d.get("kind") or None,
             d.get("scope") or "unknown"))
        acc += 1 if d.get("accepted") else 0
        rej += 0 if d.get("accepted") else 1
    conn.commit()
    conn.close()
    return {"accepted": acc, "rejected": rej}


def write_upgrade_audit(upgrades: list[dict], skipped: list[dict], db_path: str,
                        json_path: str) -> dict:
    """升级审计：一条 SQL 表 + 一份 JSON（可回滚）。upgrades 每条含 id/from/to/basis。"""
    from datetime import datetime, timezone
    run_at = datetime.now(timezone.utc).isoformat()
    conn = sqlite3.connect(db_path)
    _ensure_sandbox_table(conn)
    conn.execute("DELETE FROM speech_upgrades")
    for u in upgrades:
        conn.execute(
            "INSERT OR REPLACE INTO speech_upgrades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (u["id"], run_at, u.get("date") or "", u.get("record_id") or "",
             u.get("object") or "", u.get("attribute") or "", u.get("value") or "",
             u.get("upgraded_from") or "", u.get("upgraded_to") or "", u.get("basis") or "",
             u.get("evidence") or "", 1 if u.get("accepted") else 0, u.get("reason") or ""))
    conn.commit()
    conn.close()
    payload = {"generated_at": run_at, "db": os.path.abspath(db_path),
               "count": len(upgrades), "upgrades": upgrades,
               "skipped_table_or_history": skipped}
    os.makedirs(os.path.dirname(json_path), exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    return {"upgrades": len(upgrades), "skipped": len(skipped), "json": json_path}


def rollback_upgrades(db_path: str, json_path: str) -> dict:
    """按审计文件把 cloud_declarations 的 speech_act 还原为 upgraded_from。

    只回滚沙箱表；`sandbox-header.db` 里的声明/边要重建——用
    `--no-speech-fallback` 重跑一次 merge 即可（审计文件保留为历史）。
    """
    if not os.path.isfile(json_path):
        return {"ok": False, "error": f"审计文件不存在：{json_path}"}
    with open(json_path, encoding="utf-8") as f:
        payload = json.load(f)
    conn = sqlite3.connect(db_path)
    _ensure_sandbox_table(conn)
    restored = 0
    for u in payload.get("upgrades", []):
        cur = conn.execute(
            "UPDATE cloud_declarations SET speech_act=speech_act_orig, "
            "speech_act_orig=NULL, upgrade_basis=NULL, upgrade_evidence=NULL, "
            "accepted=0, reason='回滚：言语行为已还原为原标注' "
            "WHERE id=? AND speech_act_orig IS NOT NULL AND speech_act_orig<>''",
            (u.get("id"),))
        restored += cur.rowcount
    conn.execute("DELETE FROM speech_upgrades")
    conn.commit()
    conn.close()
    return {"ok": True, "restored": restored, "json": json_path,
            "note": "沙箱 header 请用 --no-speech-fallback 重跑重建"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dir", default=CLOUD_DIR, help="批次目录（默认 decl-cloud）")
    ap.add_argument("--pattern", default="batch-*.jsonl")
    ap.add_argument("--require-subject", action="store_true",
                    help="G3 窄口径：泛称对象必须带 owner_raw，否则 provisional")
    ap.add_argument("--require-quote-substring", action="store_true",
                    help="G1：object_raw 必须是 evidence_quote 的连续子串")
    ap.add_argument("--scope-gate", action="store_true",
                    help="A 范围闸门：只在同 scope 且 scope=prod 时建边（默认关，保持旧行为）")
    ap.add_argument("--scope-rules", choices=("v1", "v2"), default="v1",
                    help="scope 规则集（默认 v1=旧行为；v2=2026-12-06 规则升级，精度优先）")
    ap.add_argument("--scope-position", choices=("sentence", "window"), default="sentence",
                    help="v2 正文定位口径：sentence=只认值所在句（默认，精度优先）；"
                         "window=整轮离值最近（±120 字，召回高、误判多）")
    ap.add_argument("--scope-history-days", type=int, default=30,
                    help="v2 时间线索阈值：声明距今 > N 天且引文有「当时/上次」才判 history")
    ap.add_argument("--scope-today", default="",
                    help="v2 时间线索的参照日（默认今天；沙箱复现建议传运行日）")
    ap.add_argument("--scope-demote-older-prod", action="store_true",
                    help="v2 可选规则：同对象同属性有更晚 prod → 旧 prod 降 history（默认关）")
    ap.add_argument("--speech-fallback", dest="speech_fallback", action="store_true", default=True,
                    help="言语行为机械兜底（默认开）")
    ap.add_argument("--no-speech-fallback", dest="speech_fallback", action="store_false",
                    help="关兜底（跑基线/回滚后重建）")
    ap.add_argument("--sandbox-db", default=SANDBOX_DB,
                    help="沙箱 SQLite（默认 decl-cloud/cloud-declarations.db；可指到 P2 专用库）")
    ap.add_argument("--header-db", default=os.path.join(CLOUD_DIR, "sandbox-header.db"))
    ap.add_argument("--upgrade-json", default=os.path.join(CLOUD_DIR, "speech-upgrades.json"))
    ap.add_argument("--rollback-upgrades", action="store_true", help="按审计 JSON 回滚已升级的言语行为")
    args = ap.parse_args()
    from services.B8_catalog import state_declarations as D
    from services.B3_header_engine.sqlite_store import get_conn  # noqa: F401

    if args.rollback_upgrades:
        print(json.dumps(rollback_upgrades(args.sandbox_db, args.upgrade_json),
                         ensure_ascii=False, indent=1))
        return 0

    if args.stats:
        if not os.path.isfile(args.sandbox_db):
            print("沙箱库不存在")
            return 0
        conn = sqlite3.connect(args.sandbox_db)
        for row in conn.execute("SELECT accepted, COUNT(*) FROM cloud_declarations GROUP BY accepted"):
            print("accepted=", row[0], "count=", row[1])
        has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='speech_upgrades'").fetchone()
        if has:
            for row in conn.execute("SELECT COUNT(*) FROM speech_upgrades"):
                print("言语行为升级条数 =", row[0])
        for row in conn.execute("SELECT object, attribute, value, speech_act, date, speech_act_orig FROM "
                                "cloud_declarations WHERE accepted=1 ORDER BY date LIMIT 20"):
            print("  ", row)
        conn.close()
        return 0

    files = sorted(glob.glob(os.path.join(args.dir, args.pattern)))
    if not files:
        print(f"没有 {args.pattern}（目录 {args.dir}），先让云端抽")
        return 1
    raw = []
    for f in files:
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if line:
                try:
                    raw.append(json.loads(line))
                except Exception:                            # noqa: BLE001
                    pass
    print(f"读入 {len(files)} 个文件，{len(raw)} 条原始声明"
          f"（言语行为兜底={'开' if args.speech_fallback else '关'}）")
    cache, checked = {}, []
    upgrades, skipped = [], []
    ok = bad = 0
    for d in raw:
        date, rid = str(d.get("date") or ""), str(d.get("record_id") or "")
        if not date or not rid:
            checked.append((d, False, "缺 date/record_id"))
            continue
        cache.setdefault(date, _cold_texts(date))
        info = cache[date].get(rid)
        if not info:
            checked.append((d, False, "record_id 不在冷库"))
            continue
        body, mid, path, start, end = info
        decl = {"memory_id": mid, "object": d.get("object"), "attribute": d.get("attribute"),
                "value": d.get("value"), "speech_act": d.get("speech_act"),
                "object_raw": d.get("object_raw") or "", "owner_raw": d.get("owner_raw") or "",
                "kind": d.get("kind") or "",
                "effective_time": body and "" or "", "content_path": path,
                "char_start": start, "char_end": end}
        # 原文随行时间
        try:
            rec = json.loads(open(path, encoding="utf-8").read()[start:end])
            decl["effective_time"] = str(rec.get("time") or date)
        except Exception:                                    # noqa: BLE001
            decl["effective_time"] = date
        # ★ P2 言语行为兜底：先按机械规则重标，再做 schema/接地校验
        fb = {}
        quote = str(d.get("evidence_quote") or "").strip()
        # ★ A 范围规则（2026-12-06）：quotes 优先、整轮次之；判不出来 → unknown
        #   v2 规则升级（2026-12-06，默认关）：--scope-rules v2 打开；时间线索用原文时间+参照日
        scope = D.infer_scope(quote, body, value=str(d.get("value") or ""),
                              rules=args.scope_rules,
                              effective_time=decl["effective_time"],
                              today=args.scope_today,
                              history_days=args.scope_history_days,
                              position=args.scope_position)
        decl["scope"] = scope
        if args.speech_fallback:
            fb = speech_act_fallback(decl, body, quote)
            if fb.get("speech_act"):
                decl["speech_act"] = fb["speech_act"]
            elif fb.get("upgrade_skip"):
                skipped.append({"date": date, "record_id": rid, "object": d.get("object"),
                                "value": d.get("value"), "speech_act": d.get("speech_act"),
                                "skip": fb["upgrade_skip"]})
        vok, vwhy = D.validate(decl, allow_provisional=True)
        if vok:
            gok = D.grounded(decl, [body])
        else:
            gok = False
        qok = bool(quote) and quote in body
        g1why = ""
        if qok and args.require_quote_substring:
            oraw = str(d.get("object_raw") or "").strip()
            if not oraw:
                qok, g1why = False, "G1：缺 object_raw"
            elif oraw not in quote:
                qok, g1why = False, "G1：object_raw 不在 evidence_quote 内"
        accepted = bool(vok and gok and qok)
        reason = "ok" if accepted else (g1why or (vwhy if not vok else ("原文不接地" if not gok else "evidence_quote 不在原文")))
        row = dict(d, memory_id=mid, scope=scope, **{"accepted": accepted, "reason": reason,
                                                     "effective_time": decl["effective_time"]})
        if fb.get("speech_act"):
            row.update({"speech_act": decl["speech_act"], "speech_act_orig": fb["upgraded_from"],
                        "upgrade_basis": fb["upgrade_basis"],
                        "upgrade_evidence": fb.get("upgrade_evidence", "")})
            upgrades.append({"id": _decl_row_id(d), "date": date, "record_id": rid,
                             "object": d.get("object"), "attribute": d.get("attribute"),
                             "value": d.get("value"), "upgraded_from": fb["upgraded_from"],
                             "upgraded_to": fb["speech_act"], "basis": fb["upgrade_basis"],
                             "evidence": fb.get("upgrade_evidence", ""),
                             "accepted": accepted, "reason": reason})
        checked.append((row, accepted, reason))
        ok += accepted
        bad += 0 if accepted else 1
    print(f"校验：通过 {ok} 条，拒绝 {bad} 条")
    scope_dist = {}
    for c, a, _ in checked:
        if a:
            scope_dist[c.get("scope") or "unknown"] = scope_dist.get(c.get("scope") or "unknown", 0) + 1
    scope_all = {}
    for c, _a, _r in checked:
        scope_all[c.get("scope") or "unknown"] = scope_all.get(c.get("scope") or "unknown", 0) + 1
    print("范围推断（全部 %d 条）：" % len(checked),
          json.dumps(scope_all, ensure_ascii=False, sort_keys=True),
          f"；规则={args.scope_rules} 位置={args.scope_position}")
    print("范围推断（通过集）：", json.dumps(scope_dist, ensure_ascii=False, sort_keys=True),
          f"；范围闸门={'开' if args.scope_gate else '关'}")
    if args.speech_fallback:
        n_mut = sum(1 for u in upgrades if u["upgraded_to"] == "mutate")
        n_dec = sum(1 for u in upgrades if u["upgraded_to"] == "declare")
        n_acc = sum(1 for u in upgrades if u["accepted"])
        print(f"言语行为兜底：升级 {len(upgrades)} 条（mutate {n_mut} / declare {n_dec}），"
              f"升级后过校验 {n_acc} 条；表格行/历史转述句挡下 {len(skipped)} 条")
        for u in upgrades:
            mark = "✓" if u["accepted"] else "✗"
            print(f"  {mark} {u['object']}.{u['attribute']}={u['value']} {u['upgraded_from']}→"
                  f"{u['upgraded_to']}（{u['basis']}）")
    # 拒绝原因分布
    reasons = {}
    for _, a, r in checked:
        if not a:
            reasons[r.split("：")[0]] = reasons.get(r.split("：")[0], 0) + 1
    for r, n in sorted(reasons.items(), key=lambda x: -x[1])[:8]:
        print(f"  拒绝原因 {r}: {n}")
    print("  拒绝样例（前 12）:")
    shown = 0
    for c, a, r in checked:
        if not a and shown < 12:
            print(f"    ✗ {c.get('object')}.{c.get('attribute')} = {c.get('value')} [{c.get('speech_act')}] → {r}")
            shown += 1
    accepted_decls = [c for c, a, _ in checked if a]
    if args.scope_demote_older_prod:
        dm = D.demote_older_prod(accepted_decls)
        print("旧 prod 降级:", json.dumps({"demoted": dm["demoted"]}, ensure_ascii=False))
        for r in dm["rows"]:
            print("   ", json.dumps(r, ensure_ascii=False))
    sandbox = restore_sandbox([c for c, _, _ in checked], db_path=args.sandbox_db)
    print("沙箱写入:", sandbox, "->", args.sandbox_db)
    if args.speech_fallback:
        audit = write_upgrade_audit(upgrades, skipped, args.sandbox_db, args.upgrade_json)
        print("升级审计:", json.dumps(audit, ensure_ascii=False))
    if accepted_decls:
        import shutil
        db = args.header_db
        if not os.path.isfile(db):
            shutil.copy2(os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db"), db)
        sconn = sqlite3.connect(db)
        try:
            # 云端沙箱只放「云端抽出的声明」：先清掉从生产复制来的声明/边
            sconn.executescript("DROP TABLE IF EXISTS declaration_edges;"
                                "DROP TABLE IF EXISTS state_declarations;")
            sconn.commit()
            res = D.insert_declarations(accepted_decls, dry_run=False, conn=sconn,
                                        allow_provisional=True,
                                        require_subject=args.require_subject)
            edges = D.build_edges(dry_run=False, conn=sconn, scope_gate=args.scope_gate)
            print("沙箱声明:", json.dumps(res, ensure_ascii=False)[:200])
            print("沙箱范围:", json.dumps(res.get("by_scope") or {}, ensure_ascii=False))
            print("沙箱边:", json.dumps({k: v for k, v in edges.items() if k != "sample"}, ensure_ascii=False))
            print("沙箱边样例:")
            for row in sconn.execute("SELECT old_value, new_value, object_key, attribute FROM declaration_edges"):
                print("  ", row)
        finally:
            sconn.close()
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
