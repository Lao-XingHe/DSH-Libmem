r"""W1 抓取率 · 抽样 / 网页标注 / 复算（2026-12-04，三项交付书 WP1.2.1）

**它解决什么问题**
==================
三项交付书 WP1 的前置闸门：先测 W1（抓取率），≥90% 才允许动写入侧；<90% 说明
问题在"该抓的没抓"，那是抓取链路的事，要另立项。

W1 的定义（交付书 §1.3 验收 #1）：
    从真实会话抽 50 条人工标注「该抓的抓到了没」。
    W1 = 标为「该抓」的样本里，实际抓到的比例。

**网页标注（推荐）**
====================
    python bin/w1-sample.py --html
生成 `scratch/W1/W1-标注.html`，逐题流程：
  ① 先看判据 → 开始 → 一题一条（用户原文 + 助手全文 + 系统摘要）
  ② 第一问选「这条对话里有什么」：9 个具体类别（寒暄 / 确认答应 / 一次性操作 /
     提问求解释 / 事实数据 / 结论评估 / 决定约定 / 偏好规矩 / 计划待办）
  ③ 只有「事实 / 结论 / 决定 / 偏好 / 计划」这五类才需要第二问「摘要对得上吗」
     （对得上 / 缺关键 / 对不上）；系统没抓（无摘要）的记录只判第一问，选了上面五类即算「没抓到」
  ④ 选完自动跳下一题，←/→ 回头改，1~9 键选类别、A~S~D 键选摘要质量
  ⑤ 「保存到文件夹」→ 浏览器建 `W1-标注-<时间>/`，写 answers.json + 已填 CSV + 说明
文本**全文展示、全文导出**（不截断）；CSV 里额外带 `用户原文(全文)` / `助手原文(全文)`。

写目录需要 `showDirectoryPicker`：用 `http://127.0.0.1` 起静态服务打开即可；
直接双击 file:// 打开会退回"下载两个文件"模式。

**CSV 备用**：`python bin/w1-sample.py` 出表；填完用
    python bin/w1-sample.py --score <CSV / answers.json / 那个文件夹>

**标注口径（网页里也印了）**
============================
类别 → 该不该抓：寒暄、确认答应、一次性操作 = 不该抓；事实/数据、结论/评估、决定/约定、
偏好/规矩、计划/待办 = 该抓；提问/求解释 = 说不准（不计入分母）。
摘要 → 抓到了没：对得上 = 抓到；缺关键信息 = 部分；对不上/没抓 = 没抓到。
W1 = (抓到 + 0.5×部分) / 该抓条数；样本 <20 一律报 Wilson 区间（避坑指南 五#6）。

**页面自测**：`--html` 生成后可用无头浏览器验：
    W1-标注.html                 → 应看到「开始标注」按钮
    W1-标注.html?screen=quiz     → 应看到第 1 题、6 个类别、摘要、助手全文
    W1-标注.html?selftest=1      → <body data-selftest="PASS ...">（50 条状态/映射/导出全链路）
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import os
import random
import sys
from datetime import datetime

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(PLUGIN_ROOT, "v2", "data")
DEFAULT_OUT = os.path.join(PLUGIN_ROOT, "..", "scratch", "W1")

HEADERS = [
    "序号", "日期", "时间", "用户原文(前160字)", "助手原文(前160字)",
    "系统是否抓", "抓到摘要(前120字)",
    "人工-该不该抓", "人工-抓到没", "人工-备注",
]
# 网页导出的 CSV 在基础列后追加：原始类别 + 摘要质量 + 全文（不丢信息）
EXTRA_HEADERS = ["人工-内容类别", "人工-摘要质量", "用户原文(全文)", "助手原文(全文)"]


def _load_cold(days: int) -> list[dict]:
    """读冷库最近 N 天（按文件名日期）的全部记录，附上 ref 前缀。"""
    files = sorted(glob.glob(os.path.join(DATA, "cold_vault", "*.jsonl")))
    if not files:
        raise SystemExit(f"❌ 冷库为空：{os.path.join(DATA, 'cold_vault')}")
    dated = [(os.path.basename(p)[:-6], p) for p in files]
    dated = [(d, p) for d, p in dated if _is_date(d)]
    dated.sort()
    if days > 0:
        dated = dated[-days:]
    rows = []
    for date_str, path in dated:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                obj["_date"] = date_str
                obj["_ref"] = f"{date_str}#{obj.get('id', '')}"
                rows.append(obj)
    return rows


def _is_date(s: str) -> bool:
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _load_warm() -> dict:
    """ref -> 温层条目（保持文件顺序，后写覆盖先写，与索引口径一致）。"""
    out = {}
    for path in sorted(glob.glob(os.path.join(DATA, "warm", "*.jsonl"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ref = obj.get("ref") or ""
                if ref:
                    out[ref] = obj
    return out


def _clip(text, n: int) -> str:
    text = (text or "").replace("\r", " ").replace("\n", " ").strip()
    return text if len(text) <= n else text[:n] + "…"


def _sample(days: int, n: int, seed: int):
    """固定种子抽样：返回 (全部冷库记录, 温层 dict, 抽中的记录列表)。"""
    cold = _load_cold(days)
    warm = _load_warm()
    if not cold:
        raise SystemExit("❌ 抽样窗口内没有冷库记录")
    # 不设筛选条件：分母是「真实会话」，先抽样再看该不该抓 —— 先筛会把 W1 抬高。
    picked = random.Random(seed).sample(cold, min(n, len(cold)))
    picked.sort(key=lambda r: (r["_date"], r.get("time") or ""))
    return cold, warm, picked


def build_table(days: int, n: int, seed: int, out_dir: str) -> str:
    cold, warm, picked = _sample(days, n, seed)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"W1-标注表-{len(picked)}条.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADERS)
        for i, r in enumerate(picked, 1):
            hit = warm.get(r["_ref"])
            t = str(r.get("time") or "")
            w.writerow([
                i, r["_date"], t[11:16] if len(t) > 15 else "",
                _clip(r.get("user"), 160), _clip(r.get("assistant"), 160),
                "是" if hit else "否",
                _clip((hit or {}).get("summary"), 120),
                "待填", "待填", "",
            ])

    covered = sum(1 for r in picked if r["_ref"] in warm)
    by_date = {}
    for r in picked:
        by_date[r["_date"]] = by_date.get(r["_date"], 0) + 1
    print(f"✅ 标注表已生成：{path}")
    print(f"   窗口 {days} 天，冷库 {len(cold)} 条中随机抽 {len(picked)} 条（seed={seed}）")
    print(f"   抽样里已抓到 {covered}/{len(picked)} = {covered / len(picked):.1%}"
          f"（**这不是 W1**，只是粗略覆盖，W1 要看「该抓」那部分）")
    print(f"   日期分布：{dict(sorted(by_date.items()))}")
    print()
    print("   下一步：用 Excel 打开，只填「人工-该不该抓 / 人工-抓到没 / 人工-备注」三列；")
    print(f"   标完跑： python bin/w1-sample.py --score \"{path}\"")
    return path


# ---------------------------------------------------------------------------
# 网页标注页（2026-12-04，逐题流程 + 具体类别）
# ---------------------------------------------------------------------------

_HTML_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>W1 抓取率标注 · __COUNT__ 条</title>
<style>
:root{
  --bg:#0f1115; --card:#171a21; --card2:#1e222b; --line:#2a2f3a; --txt:#e6e8ec;
  --dim:#9aa3b2; --ok:#3fb950; --bad:#f85149; --warn:#d29922; --blue:#58a6ff;
}
@media (prefers-color-scheme: light){
  :root{ --bg:#f6f7f9; --card:#fff; --card2:#f0f2f5; --line:#d8dde5; --txt:#1c2128;
         --dim:#5b6473; --ok:#1a7f37; --bad:#cf222e; --warn:#9a6700; --blue:#0969da; }
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);
  font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
header.top{position:sticky;top:0;z-index:20;background:var(--bg);border-bottom:1px solid var(--line);
  padding:10px 22px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.brand{font-weight:700;font-size:15px;white-space:nowrap}
.brand .sub{font-weight:400;color:var(--dim);font-size:12px;margin-left:8px}
.prog{flex:1;display:flex;align-items:center;gap:10px;min-width:200px}
.bar{flex:1;height:7px;border-radius:4px;background:var(--card2);overflow:hidden}
.bar>i{display:block;height:100%;width:0;background:var(--ok);transition:width .2s}
.pcount{color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}
.roundbar{padding:9px 22px;background:rgba(88,166,255,.12);border-bottom:1px solid var(--line);
  font-size:13px;line-height:1.55}
.roundbar b{color:var(--blue)}
.roundbar a{color:var(--blue);text-decoration:none}
.roundbar a:hover{text-decoration:underline}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--card2);color:var(--txt);
  border-radius:9px;padding:6px 14px}
button:hover{border-color:#4b5566}
button:disabled{opacity:.4;cursor:default}
button.primary{background:var(--ok);border-color:var(--ok);color:#fff;font-weight:600}
button.primary:hover{filter:brightness(1.08)}
button.ghost{background:transparent}
button.big{font-size:16px;padding:11px 30px;border-radius:11px}
kbd{background:rgba(127,127,127,.16);border:1px solid var(--line);border-radius:4px;
  padding:0 5px;font-size:10.5px;margin-left:5px;color:var(--dim);font-family:inherit}
main{max-width:1240px;margin:22px auto 60px;padding:0 22px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px 24px}
.panel h1{font-size:19px;margin:0 0 6px}
.muted{color:var(--dim);font-size:13px}
.rules{display:grid;grid-template-columns:1.25fr 1fr;gap:18px;margin:16px 0 18px}
@media (max-width:820px){ .rules{grid-template-columns:1fr} }
.rules h3{font-size:14px;margin:0 0 8px}
.rules p{margin:5px 0;font-size:13.5px;color:var(--dim)}
.rules b.g{color:var(--ok)} .rules b.y{color:var(--warn)} .rules b.r{color:var(--bad)}
#intro button.big{margin-top:8px}
.resume{margin-top:12px}
.quizhead{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:10px}
.idx{font-weight:700;font-size:15px;font-variant-numeric:tabular-nums}
.badge{padding:1px 9px;border-radius:999px;border:1px solid var(--line);font-size:11.5px}
.badge.hit{color:var(--ok);border-color:rgba(63,185,80,.45)}
.badge.miss{color:var(--dim)}
.qwrap{display:grid;grid-template-columns:minmax(0,1fr) 430px;gap:18px;align-items:start}
@media (max-width:1080px){ .qwrap{grid-template-columns:1fr} }
.convo{display:flex;flex-direction:column;gap:12px;min-width:0}
.judge{position:sticky;top:64px;display:flex;flex-direction:column;gap:12px}
@media (max-width:1080px){ .judge{position:static} }
.seg{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 15px}
.seg .lab{font-size:11.5px;color:var(--dim);margin-bottom:5px;display:flex;align-items:center;gap:8px}
.seg .txt{white-space:pre-wrap;word-break:break-word}
.seg .txt.empty{color:var(--dim);font-style:italic}
.seg.sum{background:var(--card2);border-style:dashed}
.qblock{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.qh{font-size:13.5px;font-weight:600;margin-bottom:9px}
.qh .hint{font-weight:400;color:var(--dim);font-size:11.5px;margin-left:8px}
.cats{display:flex;flex-direction:column;gap:6px}
.cats button{display:block;width:100%;text-align:left;padding:7px 11px;border-radius:9px}
.cats button b{display:block;font-size:13.5px}
.cats button span{display:block;font-size:11.5px;color:var(--dim);margin-top:1px}
.cats button.on{border-color:var(--blue);font-weight:600}
.cats button.on b{color:var(--blue)}
.cats button.on.good{background:rgba(63,185,80,.14);border-color:var(--ok)}
.cats button.on.good b{color:var(--ok)}
.cats button.on.bad{background:rgba(248,81,73,.13);border-color:var(--bad)}
.cats button.on.bad b{color:var(--bad)}
.cats button.on.unsure{background:rgba(210,153,34,.14);border-color:var(--warn)}
.cats button.on.unsure b{color:var(--warn)}
#q2block.dim{opacity:.55}
#q2block.dim .cats button{pointer-events:none}
.note{width:100%;background:var(--bg);border:1px solid var(--line);border-radius:9px;
  color:var(--txt);padding:8px 12px;font:inherit}
.note:focus{outline:1px solid var(--blue)}
.nav{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.nav .auto{color:var(--dim);font-size:12px;display:flex;align-items:center;gap:5px}
.nav #btn-next{margin-left:auto}
.toast{position:fixed;left:50%;transform:translateX(-50%);bottom:26px;z-index:40;max-width:min(760px,92vw);
  background:var(--card);border:1px solid var(--blue);border-radius:12px;padding:12px 16px;display:none;
  box-shadow:0 10px 30px rgba(0,0,0,.35);white-space:pre-wrap;font-size:13.5px}
.toast.show{display:block}
.toast.err{border-color:var(--bad)}
</style>
</head>
<body>
<header class="top">
  <div class="brand">W1 抓取率标注<span class="sub">__COUNT__ 条真实会话</span></div>
  <div class="prog"><div class="bar"><i id="fill"></i></div><span id="pcount" class="pcount">0/__COUNT__</span></div>
  <button id="btn-save" class="primary">保存到文件夹</button>
</header>
<div id="roundbar" class="roundbar" hidden></div>

<main>
  <section id="intro" class="panel">
    <h1>开始之前：先看这两问怎么点</h1>
    <div class="rules">
      <div>
        <h3>① 这条对话里有什么？（点一个）</h3>
        <p><b class="r">寒暄</b>：打招呼、感慨、闲聊</p>
        <p><b class="r">确认 / 答应</b>：「好的」「可以」「继续」「行」</p>
        <p><b class="r">一次性操作</b>：删 / 跑 / 改 / 发我 / 装一下 —— 没有新信息</p>
        <p><b class="y">提问 / 求解释</b>：解释一下、为什么、查一下（答案有没有信息看情况）</p>
        <p><b class="g">事实 / 数据</b>：谁说了什么、数字、结果</p>
        <p><b class="g">结论 / 评估 / 判断</b>：验证得出的结论、好坏评价</p>
        <p><b class="g">决定 / 约定</b>：定了做 X、以后按 Y 来</p>
        <p><b class="g">偏好 / 规矩</b>：以后一直要这样（口味、风格、纪律）</p>
        <p><b class="g">计划 / 待办</b>：下一步要做的事、排期</p>
      </div>
      <div>
        <h3>② 系统抓到的摘要，和这条对得上吗？</h3>
        <p class="muted">只有选「事实 / 结论 / 决定 / 偏好 / 计划」这五类才需要点这一问。</p>
        <p><b class="g">对得上</b>：摘要能看出是哪件事，关键信息都在</p>
        <p><b class="y">缺关键信息</b>：抓到了这件事，但写偏 / 漏了重点</p>
        <p><b class="r">对不上 / 没抓到</b>：摘要换了件事，或系统没抓（没摘要）</p>
      </div>
    </div>
    <p class="muted">一次一条，共 __COUNT__ 条；文本全部展开、不截断。选完自动跳下一条，←/→ 可回头改，1~9 键选类别、A~D 键选摘要质量。</p>
    <button id="btn-start" class="primary big">开始标注</button>
    <p id="resume" class="muted resume" hidden></p>
  </section>

  <section id="quiz" hidden>
    <div class="quizhead">
      <span id="idx" class="idx">1 / __COUNT__</span>
      <span id="qdate" class="muted"></span>
      <span id="qhit" class="badge"></span>
    </div>
    <div class="qwrap">
      <div class="convo">
        <div class="seg"><div class="lab">用户说</div><div class="txt" id="t-user"></div></div>
        <div class="seg"><div class="lab">助手回（全文，不截断）</div><div class="txt" id="t-asst"></div></div>
      </div>
      <aside class="judge">
        <div class="seg sum"><div class="lab">系统抓到的摘要</div><div class="txt" id="t-sum"></div></div>
        <div class="qblock">
          <div class="qh">① 这条对话里有什么？<span class="hint">点一个</span></div>
          <div class="cats" id="cats1"></div>
        </div>
        <div class="qblock" id="q2block">
          <div class="qh">② 摘要和这条对得上吗？<span class="hint" id="q2hint"></span></div>
          <div class="cats" id="cats2"></div>
        </div>
        <input id="note" class="note" placeholder="备注（可选）：判不准、或摘要哪里不对">
        <div class="nav">
          <button id="btn-prev">← 上一题</button>
          <button id="btn-skip" class="ghost">跳过</button>
          <label class="auto"><input type="checkbox" id="auto-next" checked> 自动下一题</label>
          <button id="btn-next" class="primary">下一题 →</button>
        </div>
      </aside>
    </div>
  </section>

  <section id="done" class="panel" hidden>
    <h1 id="done-title">全部标完了 🎉</h1>
    <p id="done-summary" class="muted"></p>
    <p class="muted">保存时浏览器会让你选一个目录，页面在里面自动建 <b>W1-标注-&lt;时间&gt;</b> 子文件夹
      （建议选 <b>D:\Deepseek Harness\scratch\W1</b>）。</p>
    <button id="btn-save2" class="primary big">保存到文件夹</button>
  </section>
</main>

<div class="toast" id="toast"></div>
<div id="selftest" hidden></div>

<script type="application/json" id="data">__DATA__</script>
<script>
(function(){
  "use strict";
  var DATA = JSON.parse(document.getElementById('data').textContent);
  var HEADERS = ["序号","日期","时间","用户原文(前160字)","助手原文(前160字)","系统是否抓","抓到摘要(前120字)","人工-该不该抓","人工-抓到没","人工-备注"];
  var EXTRA = ["人工-内容类别","人工-摘要质量","用户原文(全文)","助手原文(全文)"];
  var LS_KEY = 'libmem-w1-annot-v3-r' + ((DATA.meta && DATA.meta.round) || 1);

  // ① 内容类别（9 类，值 → 显示 + 判据颜色 + 是否需要第二问 + 映射到 W1 的二元口径）
  var Q1 = [
    {v:'寒暄',        label:'寒暄',              hint:'打招呼、感慨、闲聊',                       tone:'bad'},
    {v:'确认答应',    label:'确认 / 答应',        hint:'「好的」「可以」「继续」「行」',           tone:'bad'},
    {v:'一次性操作',  label:'一次性操作',          hint:'删 / 跑 / 改 / 发我 / 装一下 —— 没有新信息', tone:'bad'},
    {v:'提问求解释',  label:'提问 / 求解释',      hint:'解释一下、为什么、查一下（答案有没有信息看情况）', tone:'unsure'},
    {v:'事实数据',    label:'事实 / 数据',        hint:'谁说了什么、数字、结果',                   tone:'good'},
    {v:'结论评估',    label:'结论 / 评估 / 判断', hint:'验证得出的结论、好坏评价',                 tone:'good'},
    {v:'决定约定',    label:'决定 / 约定',        hint:'定了做 X、以后按 Y 来',                    tone:'good'},
    {v:'偏好规矩',    label:'偏好 / 规矩',        hint:'以后一直要这样（口味、风格、纪律）',        tone:'good'},
    {v:'计划待办',    label:'计划 / 待办',        hint:'下一步要做的事、排期',                     tone:'good'}
  ];
  // ② 摘要质量（只对 good 五类问）
  var Q2 = [
    {v:'对得上', label:'对得上',            hint:'摘要能看出是哪件事，关键信息都在', tone:'good'},
    {v:'缺关键', label:'缺关键信息',        hint:'抓到了这件事，但写偏 / 漏了重点',  tone:'warn'},
    {v:'对不上', label:'对不上 / 没抓到',   hint:'摘要换了件事，或系统没抓（没摘要）', tone:'bad'}
  ];
  var NEED_Q2 = {事实数据:1, 结论评估:1, 决定约定:1, 偏好规矩:1, 计划待办:1};

  var rows = DATA.rows || [];
  var state = {};
  try { state = JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {}; } catch(e){ state = {}; }
  var idx = 0, autoNext = true;
  var $ = function(id){ return document.getElementById(id); };
  var E = {
    fill:$('fill'), pcount:$('pcount'), idx:$('idx'), qdate:$('qdate'), qhit:$('qhit'),
    tUser:$('t-user'), tAsst:$('t-asst'), tSum:$('t-sum'), note:$('note'),
    cats1:$('cats1'), cats2:$('cats2'), q2block:$('q2block'), q2hint:$('q2hint'),
    intro:$('intro'), quiz:$('quiz'), done:$('done')
  };

  function hasSummary(r){ return !!(r.summary || '').trim(); }
  function st(seq){ if(!state[seq]) state[seq] = {cat:'', sum:'', note:''}; return state[seq]; }
  function needQ2(cat){ return !!NEED_Q2[cat]; }
  function answered(r){
    var s = state[r.seq];
    if (!s || !s.cat) return false;
    if (!hasSummary(r)) return true;          // 系统没抓（无摘要）：只判类别，天然算「没抓到」
    return needQ2(s.cat) ? !!s.sum : true;
  }
  function countAnswered(){ var n = 0; rows.forEach(function(r){ if (answered(r)) n++; }); return n; }
  function persist(){ try { localStorage.setItem(LS_KEY, JSON.stringify(state)); } catch(e){} }
  function show(name){
    E.intro.hidden = name !== 'intro'; E.quiz.hidden = name !== 'quiz'; E.done.hidden = name !== 'done';
    window.scrollTo(0, 0);
  }
  function toast(msg, isErr){
    var t = $('toast'); t.textContent = msg; t.className = 'toast show' + (isErr ? ' err' : '');
    clearTimeout(toast._t); toast._t = setTimeout(function(){ t.className = 'toast'; }, isErr ? 12000 : 9000);
  }

  // ---------- 选项按钮（一次建好，之后只改 class） ----------
  function mountCats(){
    Q1.forEach(function(o, i){
      var b = document.createElement('button');
      b.type = 'button'; b.dataset.q1 = o.v; b.dataset.tone = o.tone;
      b.innerHTML = '<b>' + o.label + ' <kbd>' + (i+1) + '</kbd></b><span>' + o.hint + '</span>';
      E.cats1.appendChild(b);
    });
    var q2keys = ['A', 'S', 'D'];
    Q2.forEach(function(o, i){
      var b = document.createElement('button');
      b.type = 'button'; b.dataset.q2 = o.v; b.dataset.tone = o.tone;
      b.innerHTML = '<b>' + o.label + ' <kbd>' + q2keys[i] + '</kbd></b><span>' + o.hint + '</span>';
      E.cats2.appendChild(b);
    });
  }
  function paintChoices(){
    var r = rows[idx], s = st(r.seq);
    E.cats1.querySelectorAll('button').forEach(function(b){
      b.classList.toggle('on', b.dataset.q1 === s.cat);
      b.classList.toggle(b.dataset.tone, b.dataset.q1 === s.cat);
    });
    var noQ2 = !hasSummary(r) || !needQ2(s.cat);
    E.q2block.classList.toggle('dim', noQ2);
    E.q2hint.textContent = !hasSummary(r)
      ? '（这条系统没抓，没有摘要可对）'
      : (noQ2 ? '（这一问不用点）' : '');
    E.cats2.querySelectorAll('button').forEach(function(b){
      b.disabled = noQ2;
      b.classList.toggle('on', !noQ2 && b.dataset.q2 === s.sum);
      b.classList.toggle(b.dataset.tone, !noQ2 && b.dataset.q2 === s.sum);
    });
  }
  function updateProgress(){
    var n = countAnswered();
    E.fill.style.width = (rows.length ? (n / rows.length * 100) : 0) + '%';
    E.pcount.textContent = n + '/' + rows.length;
  }
  function render(){
    var r = rows[idx];
    if (!r){ finish(); return; }
    E.idx.textContent = (idx + 1) + ' / ' + rows.length;
    E.qdate.textContent = r.date + (r.time ? ' ' + r.time : '');
    E.qhit.textContent = r.hit === '是' ? '系统：已抓' : '系统：未抓';
    E.qhit.className = 'badge ' + (r.hit === '是' ? 'hit' : 'miss');
    E.tUser.textContent = r.user || '（这条没有用户文本）';
    E.tAsst.textContent = r.assistant || '（助手没有文本回复）';
    E.tSum.textContent = r.summary || '（系统没有抓 / 没有摘要）';
    E.tUser.classList.toggle('empty', !r.user);
    E.tAsst.classList.toggle('empty', !r.assistant);
    E.tSum.classList.toggle('empty', !r.summary);
    E.note.value = st(r.seq).note || '';
    paintChoices(); updateProgress();
  }

  // ---------- 导航 ----------
  function firstUnanswered(){ for (var i = 0; i < rows.length; i++){ if (!answered(rows[i])) return i; } return -1; }
  function start(){
    var i = firstUnanswered();
    if (i < 0){ finish(); return; }
    idx = i; show('quiz'); render();
  }
  function next(){
    for (var i = idx + 1; i < rows.length; i++){ if (!answered(rows[i])){ idx = i; render(); return; } }
    if (countAnswered() < rows.length){
      var j = firstUnanswered(); if (j >= 0){ idx = j; render(); return; }
    }
    finish();
  }
  function prev(){ if (idx > 0){ idx--; render(); } else toast('已经是第一条了。'); }
  function skip(){ if (idx < rows.length - 1){ idx++; render(); } else toast('已经是最后一条。'); }
  function finish(){
    var n = countAnswered(), a = {该抓:0, 不该抓:0, 说不准:0}, g = {抓到:0, 部分:0, 没抓到:0};
    rows.forEach(function(r){
      var x = state[r.seq] || {};
      var sb = shouldBinary(x.cat); if (a[sb] !== undefined) a[sb]++;
      var gb = gotOf(r, x); if (g[gb] !== undefined) g[gb]++;
    });
    $('done-title').textContent = n === rows.length ? '全部标完了 🎉' : '已标 ' + n + ' / ' + rows.length;
    $('done-summary').textContent = '该抓 ' + a.该抓 + ' · 不该抓 ' + a.不该抓 + ' · 说不准 ' + a.说不准 +
      ' ｜ 抓到 ' + g.抓到 + ' · 部分 ' + g.部分 + ' · 没抓到 ' + g.没抓到;
    updateProgress(); show('done');
  }

  // ---------- 选择 ----------
  function choose(cat, sum){
    var r = rows[idx], s = st(r.seq), was = answered(r), now;
    if (cat !== undefined && cat !== null && cat !== ''){
      s.cat = (s.cat === cat) ? '' : cat;
      if (!hasSummary(r) || !needQ2(s.cat)) s.sum = '';
    } else if (sum !== undefined && sum !== null && sum !== ''){
      if (!hasSummary(r) || !needQ2(s.cat)) return;
      s.sum = (s.sum === sum) ? '' : sum;
    }
    persist(); paintChoices(); updateProgress();
    now = answered(r);
    if (!was && now && autoNext){ setTimeout(next, 240); }
  }

  document.addEventListener('click', function(ev){
    var b = ev.target.closest('button[data-q1],button[data-q2]');
    if (!b) return;
    if (b.dataset.q1) choose(b.dataset.q1, null);
    else choose(null, b.dataset.q2);
  });
  document.addEventListener('keydown', function(ev){
    if (E.quiz.hidden) return;
    if (document.activeElement === E.note) return;
    var k = ev.key;
    if (k >= '1' && k <= '9'){ ev.preventDefault(); choose(Q1[Number(k) - 1].v, null); return; }
    var kk = k.toLowerCase();
    if (kk === 'a'){ ev.preventDefault(); choose(null, Q2[0].v); }
    else if (kk === 's'){ ev.preventDefault(); choose(null, Q2[1].v); }
    else if (kk === 'd'){ ev.preventDefault(); choose(null, Q2[2].v); }
    else if (k === 'ArrowRight'){ ev.preventDefault(); next(); }
    else if (k === 'ArrowLeft'){ ev.preventDefault(); prev(); }
  });
  E.note.addEventListener('input', function(){ st(rows[idx].seq).note = E.note.value; persist(); });
  $('btn-start').addEventListener('click', start);
  $('btn-next').addEventListener('click', next);
  $('btn-prev').addEventListener('click', prev);
  $('btn-skip').addEventListener('click', skip);
  $('auto-next').addEventListener('change', function(){ autoNext = this.checked; });

  // ---------- 口径映射（页面显示具体类别，导出仍是交付书的两列二元口径） ----------
  var GOOD_CATS = {事实数据:1, 结论评估:1, 决定约定:1, 偏好规矩:1, 计划待办:1};
  var BAD_CATS = {寒暄:1, 确认答应:1, 一次性操作:1};
  function shouldBinary(cat){
    if (!cat) return '待填';
    if (GOOD_CATS[cat]) return '该抓';
    if (BAD_CATS[cat]) return '不该抓';
    return '说不准';                       // 提问求解释 = 答案有没有信息看情况，不计分母
  }
  function gotBinary(sum){
    if (!sum) return '';
    if (sum === '对得上') return '抓到';
    if (sum === '缺关键') return '部分';
    if (sum === '对不上') return '没抓到';
    return '';
  }
  // 系统没抓（无摘要）的记录：选了「该抓」类 = 没抓到（不用再问第二问）
  function gotOf(r, s){
    if (!hasSummary(r)) return GOOD_CATS[s.cat] ? '没抓到' : '';
    if (!needQ2(s.cat)) return '';
    return gotBinary(s.sum) || '待填';
  }
  function catLabel(v){ for (var i = 0; i < Q1.length; i++){ if (Q1[i].v === v) return Q1[i].label; } return ''; }
  function sumLabel(v){ for (var i = 0; i < Q2.length; i++){ if (Q2[i].v === v) return Q2[i].label; } return ''; }

  // ---------- 导出 ----------
  function pad(n){ return n < 10 ? '0' + n : '' + n; }
  function stamp(){
    var d = new Date();
    return d.getFullYear() + pad(d.getMonth()+1) + pad(d.getDate()) + '-' + pad(d.getHours()) + pad(d.getMinutes());
  }
  function buildJson(){
    var out = rows.map(function(r){
      var s = state[r.seq] || {};
      return {
        "序号": r.seq, "日期": r.date, "时间": r.time, "系统是否抓": r.hit,
        "用户原文(全文)": r.user, "助手原文(全文)": r.assistant, "抓到摘要": r.summary,
        "人工-内容类别": catLabel(s.cat), "人工-摘要质量": sumLabel(s.sum),
        "人工-该不该抓": shouldBinary(s.cat),
        "人工-抓到没": gotOf(r, s),
        "人工-备注": s.note || ''
      };
    });
    return { version: 2, table: DATA.table, savedAt: new Date().toISOString(),
             total: rows.length, done: countAnswered(), rows: out };
  }
  function csvCell(v){ v = String(v == null ? '' : v); return /[",\n\r]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }
  function buildCsv(){
    var lines = [HEADERS.concat(EXTRA).map(csvCell).join(',')];
    rows.forEach(function(r){
      var s = state[r.seq] || {};
      var got = gotOf(r, s);
      lines.push([
        r.seq, r.date, r.time,
        r.userCsv || r.user, r.asstCsv || r.assistant, r.hit, r.summaryCsv || r.summary,
        shouldBinary(s.cat), got, s.note || '',
        catLabel(s.cat), sumLabel(s.sum),
        r.user || '', r.assistant || ''
      ].map(csvCell).join(','));
    });
    return '\ufeff' + lines.join('\r\n') + '\r\n';
  }
  function readmeText(){
    return 'W1 抓取率标注结果\n' +
      '生成时间：' + new Date().toLocaleString('zh-CN') + '\n' +
      '进度：' + countAnswered() + '/' + rows.length + '\n\n' +
      'answers.json             机器读的完整结果（全文 + 类别 + 备注）\n' +
      'W1-标注表-50条-已填.csv   Excel 可开（含全文列）；也可直接算分：\n' +
      '  python bin/w1-sample.py --score "<这个 CSV 的路径>"\n\n' +
      '把这个文件夹的完整路径告诉助手（或说一句「标完了」，若保存在 scratch\\W1 下），即可复算 W1。\n';
  }
  async function writeFile(dir, name, text){
    var fh = await dir.getFileHandle(name, {create:true});
    var w = await fh.createWritable();
    await w.write(text); await w.close();
  }
  function downloadFiles(json, csv){
    [['W1-标注-' + stamp() + '-answers.json', json, 'application/json'],
     ['W1-标注-' + stamp() + '-已填.csv', csv, 'text/csv']].forEach(function(f){
      var blob = new Blob([f[1]], {type: f[2] + ';charset=utf-8'});
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = f[0];
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function(){ URL.revokeObjectURL(a.href); }, 3000);
    });
  }
  async function save(){
    if (countAnswered() === 0){ toast('还一条都没标 —— 先点两下再保存。', true); return; }
    var json = JSON.stringify(buildJson(), null, 1), csv = buildCsv(), name = 'W1-标注-' + stamp();
    if (!window.showDirectoryPicker){
      downloadFiles(json, csv);
      toast('这个打开方式下浏览器不允许网页直接写文件夹 → 已改为下载两个文件。\n要「自动建文件夹」：用 http://127.0.0.1:8799/W1-标注.html 打开本页。');
      return;
    }
    try{
      var root = await window.showDirectoryPicker({ mode:'readwrite', id:'libmem-w1-save' });
      var dir = await root.getDirectoryHandle(name, {create:true});
      await writeFile(dir, 'answers.json', json);
      await writeFile(dir, 'W1-标注表-50条-已填.csv', csv);
      await writeFile(dir, '给豆包.txt', readmeText());
      toast('✅ 已保存到文件夹「' + name + '」（在你选的位置下面）。\n把该文件夹完整路径发我，或如果选的 scratch\\W1，直接说“标完了”。');
    }catch(err){
      if (err && (err.name === 'AbortError' || err.name === 'NotAllowedError')) return;
      downloadFiles(json, csv);
      toast('写文件夹失败（' + (err && err.name || err) + '）→ 已改为下载两个文件。', true);
    }
  }
  $('btn-save').addEventListener('click', save);
  $('btn-save2').addEventListener('click', save);

  // ---------- 自测（?selftest=1：50 条状态/映射/导出全链路） ----------
  function runSelftest(){
    autoNext = false;
    var errs = [];
    var cats = ['寒暄','确认答应','一次性操作','提问求解释','事实数据','结论评估','决定约定','偏好规矩','计划待办'];
    var sums = ['对得上','缺关键','对不上'];
    rows.forEach(function(r, i){
      var c = cats[i % cats.length];
      var g = sums[i % sums.length];
      var s = st(r.seq);
      s.cat = c; s.sum = NEED_Q2[c] ? g : '';
    });
    rows.forEach(function(r, i){
      var s = st(r.seq);
      if (!NEED_Q2[s.cat] && s.sum !== '') errs.push('sum-not-cleared@' + r.seq);
    });
    if (countAnswered() !== rows.length) errs.push('answered=' + countAnswered());
    var json = buildJson();
    if (json.rows.length !== rows.length) errs.push('json-rows=' + json.rows.length);
    // 映射抽检：三类不该抓 → 不该抓且抓到没为空；五类该抓 → 该抓且有结果；提问 → 说不准
    for (var i = 0; i < rows.length; i++){
      var s = st(rows[i].seq), jr = json.rows[i];
      if (BAD_CATS[s.cat] && (jr['人工-该不该抓'] !== '不该抓' || jr['人工-抓到没'] !== '')) errs.push('map-bad@' + rows[i].seq);
      if (GOOD_CATS[s.cat] && (jr['人工-该不该抓'] !== '该抓' || !jr['人工-抓到没'])) errs.push('map-good@' + rows[i].seq);
      if (s.cat === '提问求解释' && jr['人工-该不该抓'] !== '说不准') errs.push('map-unsure@' + rows[i].seq);
    }
    var csv = buildCsv().split('\r\n');
    if ((csv[0] || '').replace('\ufeff', '') !== HEADERS.concat(EXTRA).join(',')) errs.push('csv-header');
    if (csv.length < rows.length + 2) errs.push('csv-lines=' + csv.length);
    // 全文必须进导出（用户要求"问题要全部导出"）：JSON 的全文列长度要等于原文长度
    if (json.rows[0]['助手原文(全文)'].length !== rows[0].assistant.length) errs.push('json-asst-len');
    if (json.rows[0]['用户原文(全文)'].length !== rows[0].user.length) errs.push('json-user-len');
    // 同理 CSV：全文列用同一份原文，抽第一行检查前 60 字
    var first = csv[1] || '';
    if (first.indexOf(rows[0].user.slice(0, 60)) < 0) errs.push('csv-no-full-user');
    updateProgress();
    var res = errs.length
      ? 'FAIL: ' + errs.slice(0, 6).join(' | ')
      : 'PASS rows=' + rows.length + ' json=' + json.rows.length + ' csv=' + (csv.length - 2) +
        ' progress=' + E.pcount.textContent;
    document.body.dataset.selftest = res;
    var el = $('selftest'); el.hidden = false; el.textContent = res;
    return res;
  }

  // ---------- 启动 ----------
  mountCats();
  (function(){
    var meta = DATA.meta || {};
    if (meta.banner){
      var rb = $('roundbar');
      rb.innerHTML = meta.banner;
      rb.hidden = false;
    }
  })();
  var qs = new URLSearchParams(location.search);
  if (qs.get('screen') === 'quiz'){
    idx = Math.max(0, Math.min(rows.length - 1, parseInt(qs.get('i') || '0', 10) || 0));
    show('quiz'); render();
  } else {
    var n = countAnswered();
    if (n > 0){
      $('btn-start').textContent = '继续标注（已标 ' + n + '/' + rows.length + '）';
      var rs = $('resume'); rs.hidden = false; rs.textContent = '上次的进度已经存在这台浏览器里，接着标就行。';
    }
    updateProgress();
  }
  if (qs.get('selftest') === '1'){ runSelftest(); }
})();
</script>
</body>
</html>
"""


def _row_of(r: dict, seq: int, hit: dict | None) -> dict:
    """一条冷库记录 → 页面/CSV 通用行（全文 + 截断列 + 是否已抓）。"""
    t = str(r.get("time") or "")
    return {
        "seq": seq,
        "id": r.get("id"),
        "ref": r.get("_ref"),
        "date": r["_date"],
        "time": t[11:16] if len(t) > 15 else "",
        "hit": "是" if hit else "否",
        # ★ 全文，不截断（2026-12-04 用户反馈：助手原文被截到 500 字，后半段看不到）
        "user": (r.get("user") or "").replace("\r", " ").strip(),
        "assistant": (r.get("assistant") or "").replace("\r", " ").strip(),
        "summary": ((hit or {}).get("summary") or "").strip(),
        "userCsv": _clip(r.get("user"), 160),
        "asstCsv": _clip(r.get("assistant"), 160),
        "summaryCsv": _clip((hit or {}).get("summary"), 120),
    }


def _write_html(rows: list[dict], out_dir: str, filename: str, table: str,
                seed: int, days: int, meta: dict | None = None) -> str:
    data = {"table": table, "seed": seed, "days": days, "rows": rows, "meta": meta or {}}
    html = (_HTML_TEMPLATE
            .replace("__COUNT__", str(len(rows)))
            .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, filename)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    return path


def build_html(days: int, n: int, seed: int, out_dir: str) -> str:
    """生成网页标注页（全文内嵌、逐题流程、具体类别；双击/静态服务都能开）。"""
    _, warm, picked = _sample(days, n, seed)
    rows = [_row_of(r, i, warm.get(r["_ref"])) for i, r in enumerate(picked, 1)]
    meta = {
        "round": 1,
        "banner": ("<b>第 1 轮 · 50 条</b> —— <b>同一批题，不是新题</b>。你已经把这一轮标完并保存到文件夹了"
                   "（结果已入库，<b>不用重标</b>）；这一页只用于查看/补标（浏览器进度键换了，显示 0/50 属正常）。"
                   "要标新一轮 → <a href=\"W1-第2轮-漏抓补测-20条.html\">第 2 轮 · 20 条新题（系统没抓到的记录）</a>"),
    }
    path = _write_html(rows, out_dir, "W1-第1轮-50条.html",
                       f"W1-标注表-{len(rows)}条.csv", seed, days, meta)
    # 兼容旧链接：同内容再写一份原名
    _write_html(rows, out_dir, "W1-标注.html",
                f"W1-标注表-{len(rows)}条.csv", seed, days, meta)
    covered = sum(1 for r in rows if r["hit"] == "是")
    max_u = max((len(r["user"]) for r in rows), default=0)
    max_a = max((len(r["assistant"]) for r in rows), default=0)
    print(f"✅ 网页标注页已生成：{path}")
    print(f"   {len(rows)} 条（窗口 {days} 天 / seed={seed}）；系统已抓 {covered} 条；全文入页（用户最长 {max_u} 字 / 助手最长 {max_a} 字）")
    print("   打开方式二选一：")
    print("     a) 在 scratch\\W1 起静态服务后访问 http://127.0.0.1:8799/W1-标注.html → 可直接「保存到文件夹」")
    print("     b) 直接双击 HTML（file://）→ 保存按钮退回下载文件模式")
    print("   自测：加 ?selftest=1 会跑一遍 50 条状态/映射/导出链路（<body data-selftest=...>）")
    return path


def build_miss_html(days: int, n: int, seed: int, out_dir: str) -> str:
    """生成「漏抓补测」标注页：只抽**没有温层条目**的冷库记录（直接测漏抓）。"""
    _, warm, _ = _sample(days, n, seed)
    all_cold = _load_cold(days)
    missing = [r for r in all_cold if r["_ref"] not in warm]
    if not missing:
        raise SystemExit("❌ 窗口内没有「无温层条目」的记录，无法做漏抓补测")
    picked = random.Random(seed).sample(missing, min(n, len(missing)))
    picked.sort(key=lambda r: (r["_date"], r.get("time") or ""))
    rows = [_row_of(r, i, None) for i, r in enumerate(picked, 1)]
    meta = {
        "round": 2,
        "banner": (f"<b>第 2 轮 · {len(rows)} 条新题</b> —— 这一批全是「系统没抓到」的记录"
                   f"（无温层条目），和第 1 轮那 50 条<b>按记录不重复（id 重叠 0）</b>。"
                   f"这些记录都没有摘要，所以只判第一问；选了「该抓」那一类就算漏抓。"
                   f"<a href=\"W1-第1轮-50条.html\">← 返回第 1 轮</a>"),
    }
    filename = f"W1-第2轮-漏抓补测-{len(rows)}条.html"
    path = _write_html(rows, out_dir, filename,
                       f"W1-漏抓补测-{len(rows)}条.csv", seed, days, meta)
    # 旧文件名保留一份，免得旧链接 404
    _write_html(rows, out_dir, "W1-漏抓补测.html",
                f"W1-漏抓补测-{len(rows)}条.csv", seed, days, meta)
    print(f"✅ 漏抓补测页已生成：{path}")
    print(f"   窗口 {days} 天：冷库 {len(all_cold)} 条，其中无温层条目 {len(missing)} 条（{len(missing)/len(all_cold):.1%}）")
    print(f"   随机抽 {len(rows)} 条做人工判「该不该抓」（这些全都没抓到，选了该抓类就是漏抓）")
    print(f"   打开：http://127.0.0.1:8799/{filename}")
    return path


def _wilson(k: float, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 95% 区间：小样本不假装点估计（避坑指南 五#6）。"""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def _rows_from_json(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rows = data.get("rows") or []
    out = []
    for r in rows:
        out.append({
            "序号": r.get("序号"), "人工-该不该抓": r.get("人工-该不该抓", "待填"),
            "人工-抓到没": r.get("人工-抓到没", "待填"), "人工-备注": r.get("人工-备注", ""),
        })
    return out


def _find_answers(path: str) -> tuple[str, list[dict]]:
    """--score 支持：已填 CSV / answers.json / 网页保存出来的那个文件夹。"""
    if os.path.isdir(path):
        for pat in ("W1-标注表-*已填.csv", "*.csv", "answers.json"):
            hits = sorted(glob.glob(os.path.join(path, pat)))
            if hits:
                return _find_answers(hits[-1])
        raise SystemExit(f"❌ 文件夹里没找到已填 CSV / answers.json：{path}")
    if path.lower().endswith(".json"):
        return path, _rows_from_json(path)
    with open(path, encoding="utf-8-sig", newline="") as f:
        return path, list(csv.DictReader(f))


def score(path: str) -> int:
    shown, rows = _find_answers(path)
    if not rows:
        print("❌ 表是空的")
        return 2

    should, caught, partial, missed = 0, 0, 0, 0
    unsure, not_should, pending = 0, 0, 0
    bad_rows = []
    for r in rows:
        a = (r.get("人工-该不该抓") or "").strip()
        b = (r.get("人工-抓到没") or "").strip()
        if a in ("待填", "") or (a == "该抓" and b in ("待填", "")):
            pending += 1
            continue
        if a == "该抓":
            should += 1
            if b == "抓到":
                caught += 1
            elif b == "部分":
                partial += 1
            else:
                missed += 1
        elif a == "说不准":
            unsure += 1
        elif a == "不该抓":
            not_should += 1
        else:
            bad_rows.append(r.get("序号"))

    print(f"表：{shown}")
    print(f"总 {len(rows)} 条 = 该抓 {should} + 不该抓 {not_should} + 说不准 {unsure} "
          f"+ 待填 {pending}")
    if bad_rows:
        print(f"⚠️ 「人工-该不该抓」有非法值，已忽略的行：{bad_rows}")
    if should == 0:
        print("❌ 没有「该抓」样本，算不了 W1")
        return 1

    score_sum = caught + 0.5 * partial
    w1 = score_sum / should
    lo, hi = _wilson(score_sum, should)
    verdict = "✅ 过闸门（≥90%）" if w1 >= 0.90 else "❌ 未过闸门（<90%，抓取链路需另立项）"
    print()
    print(f"W1 = {score_sum:.1f}/{should} = {w1:.1%}  "
          f"Wilson 95% 区间 [{lo:.1%}, {hi:.1%}]   {verdict}")
    print(f"   其中：抓到 {caught} / 部分 {partial} / 没抓到 {missed}")
    if should < 20:
        print("⚠️ 该抓样本 <20：按避坑指南 五#6 只能报区间，不当点估计")
    if unsure:
        print(f"⚠️ 还有 {unsure} 条「说不准」未计入分母，如实保留，不猜")
    if pending:
        print(f"⚠️ 还有 {pending} 条「待填」，标完再复算才作数")

    # 类别分布（网页导出带 人工-内容类别 时才有，纯 CSV 没有就跳过）
    cat_hits = {}
    for r in rows:
        c = (r.get("人工-内容类别") or "").strip()
        if c:
            cat_hits[c] = cat_hits.get(c, 0) + 1
    if cat_hits:
        print("   类别分布：" + " · ".join(f"{k} {v}" for k, v in cat_hits.items()))
    return 0 if w1 >= 0.90 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="W1 抓取率：抽样 / 网页标注页 / 复算")
    ap.add_argument("--days", type=int, default=21, help="冷库回溯天数（默认 21）")
    ap.add_argument("--n", type=int, default=50, help="抽样条数（默认 50，交付书口径）")
    ap.add_argument("--seed", type=int, default=20261204, help="随机种子（默认 20261204，可复现）")
    ap.add_argument("--out", default=os.path.abspath(DEFAULT_OUT), help="输出目录")
    ap.add_argument("--html", action="store_true", help="生成网页标注页（推荐）")
    ap.add_argument("--miss", action="store_true", help="生成漏抓补测页（只抽没有温层条目的记录）")
    ap.add_argument("--score", metavar="CSV|JSON|DIR", help="复算（支持已填 CSV / answers.json / 保存的文件夹）")
    args = ap.parse_args()
    if args.score:
        return score(args.score)
    if args.miss:
        build_miss_html(args.days, args.n, args.seed, os.path.abspath(args.out))
        return 0
    if args.html:
        build_html(args.days, args.n, args.seed, os.path.abspath(args.out))
        return 0
    build_table(args.days, args.n, args.seed, os.path.abspath(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
