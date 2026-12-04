r"""WP3.1 沿革边抽检 · 网页生成器（2026-12-04）

**用途**：把「候选真换值边」做成一个可在浏览器里逐条点选（真换值 / 假链 / 拿不准）的页面。
用户标完保存到文件夹，我再跑 `--score <文件夹>` 算真换值率（交付书 §3.3 #1：抽检 ≥30 条、≥80%）。

**怎么抽样（写死、可复现）**
============================
* 锚点 2 条：定稿复核里已知的「1 真（重排模型选型）+ 1 假（Electron，已撤回）」——
  用来校准用户判断与我们的记录是否一致。
* 候选池 28 条：`scratch/libmem-wp/workkey-extract/candidate-edges.csv`（LLM 抽三元组 + 四条规则合成，
  共 57 条）随机抽 28 条，固定种子 20261204。
* 合计 30 条。真换值率 = 真换值 / 已判条数（不含「拿不准」），带 Wilson 区间。

**页面里每条给什么**
====================
* 对象/属性 + 旧值/新值（AI 抽的，供参考）
* 旧条、新条的**完整摘要**（不截断）
* 能定位到原文时给**原文片段**（用户+助手各 600 字），摘要只认事、判断要看原文
* 「AI 初判」折叠块（默认收起，避免先入为主）
* 键盘 1/2/3 选，←/→ 翻页，自动存 localStorage；「保存到文件夹」生成
  `沿革边抽检-已填/`（answers.json + CSV + 给豆包.txt）

用法：
    python bin/libmem-edge-review-page.py                  # 生成页面
    python bin/libmem-edge-review-page.py --serve 8799     # 生成并起本地静态服务
    python bin/libmem-edge-review-page.py --score <文件夹>  # 标完后算真换值率
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PLUGIN_ROOT, "v2"))
SCRATCH = os.path.abspath(os.path.join(PLUGIN_ROOT, "..", "scratch", "libmem-wp"))
OUT_DIR = os.path.join(SCRATCH, "workkey-review")
SEED = 20261204
N_CANDIDATE = 28


def _load_memories(ids: set) -> dict:
    import sqlite3
    db = os.path.join(PLUGIN_ROOT, "v2", "data", "index", "header.db")
    conn = sqlite3.connect("file:%s?mode=ro" % db.replace("\\", "/"), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        out = {}
        ids = [i for i in ids if i]
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            ph = ",".join("?" * len(chunk))
            for r in conn.execute(
                    f"SELECT memory_id, summary, content_path, source_date FROM memories "
                    f"WHERE memory_id IN ({ph})", chunk):
                out[r[0]] = dict(r)
        return out
    finally:
        conn.close()


def _orig_text(row: dict, max_chars: int = 700) -> str:
    """按 memory_id 在 content_path 原文里定位那一行，返回 user+assistant 片段。"""
    path = (row or {}).get("content_path") or ""
    mid = (row or {}).get("memory_id") or ""
    if not path or not os.path.isfile(path) or not mid:
        return ""
    try:
        from services.B3_header_engine.cold_locate import date_from_path, memory_id_for, source_text
        date = date_from_path(path)
        text = open(path, encoding="utf-8", errors="replace").read()
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            rid = str(obj.get("id") or obj.get("entry_id") or "")
            if rid and date and memory_id_for(date, rid) == mid:
                body, _src = source_text(obj)
                return (body or "").strip()[:max_chars]
    except Exception:                                        # noqa: BLE001
        return ""
    return ""


def _row_of(src: dict, seq: int, kind: str) -> dict:
    old_id = src.get("旧id") or src.get("旧memory_id") or ""
    new_id = src.get("新id") or src.get("新memory_id") or ""
    return {
        "seq": seq,
        "kind": kind,                       # anchor / candidate
        "object": src.get("对象") or src.get("object") or "",
        "property": src.get("属性") or src.get("property") or "",
        "old_value": src.get("旧值") or src.get("old_value") or "",
        "new_value": src.get("新值") or src.get("new_value") or "",
        "old_date": src.get("旧日期") or "",
        "new_date": src.get("新日期") or "",
        "old_id": old_id,
        "new_id": new_id,
        "old_summary": (src.get("旧摘要") or "").strip(),
        "new_summary": (src.get("新摘要") or "").strip(),
        "old_text": "",
        "new_text": "",
        "ai_verdict": src.get("人工判定") or src.get("规则初判") or "",
        "ai_reason": src.get("人工备注") or src.get("规则理由") or "",
        "source_ref": src.get("来源") or "",
    }


def _wilson(k: float, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return (max(0.0, c - h), min(1.0, c + h))


def build_rows() -> list[dict]:
    # 锚点来自定稿复核
    anchors = []
    fix = list(csv.DictReader(open(os.path.join(OUT_DIR, "沿革边复核-定稿.csv"), encoding="utf-8-sig")))
    by_seq = {r["序号"]: r for r in fix}
    for seq, kind in (("9", "anchor_true"), ("6", "anchor_false")):
        r = by_seq[seq]
        row = _row_of({"旧id": r["旧memory_id"], "新id": r["新memory_id"],
                       "旧日期": r["旧日期"], "新日期": r["新日期"],
                       "旧摘要": r["旧摘要"], "新摘要": r["新摘要"],
                       "人工判定": r["人工判定"],
                       "人工备注": "锚点：" + (r.get("人工备注") or "")[:180],
                       "对象": "重排模型" if seq == "9" else "Electron 打包形态",
                       "属性": "选型" if seq == "9" else "打包方式"}, 0, kind)
        anchors.append(row)

    # 候选池随机抽 28
    cand = list(csv.DictReader(open(os.path.join(SCRATCH, "workkey-extract", "candidate-edges.csv"),
                                    encoding="utf-8-sig")))
    rng = random.Random(SEED)
    picked = rng.sample(cand, min(N_CANDIDATE, len(cand)))
    rows = anchors + [_row_of(r, 0, "candidate") for r in picked]
    rng.shuffle(rows)                     # 打散，锚点不固定在前
    for i, r in enumerate(rows, 1):
        r["seq"] = i

    # 补摘要与原文
    ids = set()
    for r in rows:
        ids |= {r["old_id"], r["new_id"]}
    mem = _load_memories(ids)
    for r in rows:
        old = mem.get(r["old_id"], {})
        new = mem.get(r["new_id"], {})
        r["old_summary"] = (r["old_summary"] or old.get("summary") or "").strip()
        r["new_summary"] = (r["new_summary"] or new.get("summary") or "").strip()
        r["old_text"] = _orig_text(old) if old else ""
        r["new_text"] = _orig_text(new) if new else ""
    return rows


TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>沿革边抽检 · 30 条</title>
<style>
:root{--bg:#0f1419;--card:#161b22;--card2:#1b2430;--line:#2a3441;--fg:#e6edf3;--dim:#9aa7b4;
--blue:#58a6ff;--green:#3fb950;--red:#f85149;--amber:#d29922}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.6 "Segoe UI","Microsoft YaHei",sans-serif}
.top{display:flex;align-items:center;gap:14px;padding:10px 22px;border-bottom:1px solid var(--line);
background:#11161c;position:sticky;top:0;z-index:9}
.brand{font-weight:700;letter-spacing:.5px}
.brand small{color:var(--dim);font-weight:400;margin-left:8px}
.fill{flex:1}
.bar{height:6px;background:#222b36;border-radius:3px;width:220px;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:var(--green);transition:width .2s}
.pcount{color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}
.btn{background:var(--card2);color:var(--fg);border:1px solid var(--line);border-radius:8px;
padding:8px 14px;font-size:14px;cursor:pointer}
.btn:hover{border-color:var(--blue)}
.btn.primary{background:var(--green);border-color:var(--green);color:#06220d;font-weight:700}
.btn.small{padding:5px 10px;font-size:13px}
.roundbar{padding:9px 22px;background:rgba(88,166,255,.10);border-bottom:1px solid var(--line);font-size:13px}
.roundbar b{color:var(--blue)}
main{max-width:1180px;margin:0 auto;padding:22px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px 22px;margin-bottom:16px}
.panel h2{margin:0 0 8px;font-size:17px}
.muted{color:var(--dim);font-size:13px}
.tag{display:inline-block;font-size:12px;padding:2px 9px;border-radius:20px;border:1px solid var(--line);color:var(--dim)}
.seq{font-size:13px;color:var(--dim);font-variant-numeric:tabular-nums}
.obj{font-size:18px;font-weight:700}
.obj em{font-style:normal;color:var(--blue)}
.qa{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:14px}
.side{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.side h4{margin:0 0 6px;font-size:12px;color:var(--dim);font-weight:600;letter-spacing:.4px}
.side .date{font-size:12px;color:var(--amber);margin-bottom:4px}
.side .sum{font-size:14px}
.side details{margin-top:8px}
.side summary{cursor:pointer;color:var(--blue);font-size:12px}
.side .orig{white-space:pre-wrap;font-size:13px;color:#c9d4de;background:#0d1217;border:1px solid var(--line);
border-radius:8px;padding:10px;margin-top:8px;max-height:340px;overflow:auto}
.qtitle{font-size:15px;margin:18px 0 10px;font-weight:600}
.answers{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px}
.ans{text-align:left;padding:12px 14px;border-radius:10px;border:1px solid var(--line);background:var(--card2);
cursor:pointer;color:var(--fg);font-size:15px}
.ans b{display:block;font-size:15px;margin-bottom:2px}
.ans small{color:var(--dim);font-size:12px;display:block}
.ans[data-v="真换值"]:hover{border-color:var(--green)}
.ans[data-v="假链"]:hover{border-color:var(--red)}
.ans[data-v="拿不准"]:hover{border-color:var(--amber)}
.ans.sel[data-v="真换值"]{border-color:var(--green);background:rgba(63,185,80,.12)}
.ans.sel[data-v="假链"]{border-color:var(--red);background:rgba(248,81,73,.12)}
.ans.sel[data-v="拿不准"]{border-color:var(--amber);background:rgba(210,153,34,.12)}
.note{margin-top:12px;width:100%;background:#0d1217;border:1px solid var(--line);border-radius:8px;
color:var(--fg);padding:9px 12px;font:14px/1.5 inherit;resize:vertical;min-height:44px}
.foot{display:flex;align-items:center;gap:12px;margin-top:16px}
.foot .muted{margin-left:auto}
.ai{margin-top:10px;font-size:13px}
.ai summary{cursor:pointer;color:var(--dim)}
.ai .box{margin-top:6px;color:var(--dim);background:#0d1217;border:1px dashed var(--line);border-radius:8px;padding:8px 10px}
.done{text-align:center;padding:26px}
.done h2{color:var(--green)}
.hidden{display:none}
kbd{background:#0d1217;border:1px solid var(--line);border-radius:5px;padding:0 5px;font-size:12px}
@media(max-width:800px){.qa{grid-template-columns:1fr}.answers{grid-template-columns:1fr}}
</style></head><body>
<header class="top">
  <div class="brand">WP3.1 沿革边抽检 <small>30 条 · 真换值率</small></div>
  <div class="bar"><i id="bar"></i></div><div class="pcount" id="pcount">0/30</div>
  <button class="btn primary" id="save">保存到文件夹</button>
</header>
<div id="roundbar" class="roundbar" hidden></div>
<main>
  <section id="intro" class="panel">
    <h2>开始之前：只看一件事</h2>
    <p><b>这两条记忆，是不是「同一件东西的同一个属性」的值，被后一条改掉了？</b></p>
    <ul>
      <li><b>真换值</b>：同一个对象、同一个属性，后一条明确把值改了（如「每 3 小时」→「每 30 分钟」、「用 bge」→「换 Qwen3」）。</li>
      <li><b>假链</b>：只是同主题/同词出现、讲的是不同事；或者只是复述同一方案；或者值根本没变。</li>
      <li><b>拿不准</b>：两条原文都看了还是定不了 —— 选这个，不要硬猜。</li>
    </ul>
    <p class="muted">建议：先看摘要，再点「看原文」核对；两边的原文和日期都给了。共 30 条，标完自动存，可随时点右上角保存到文件夹。</p>
    <p class="muted">键盘：<kbd>1</kbd> 真换值 · <kbd>2</kbd> 假链 · <kbd>3</kbd> 拿不准 · <kbd>←</kbd><kbd>→</kbd> 翻页。</p>
    <p><button class="btn primary" id="start">开始抽检</button></p>
  </section>
  <section id="quiz" class="hidden"></section>
  <section id="done" class="panel done hidden">
    <h2>标完了 ✅</h2>
    <p class="muted">点右上角「保存到文件夹」把结果交给我；也可直接下载。</p>
    <p><button class="btn primary" id="save2">保存到文件夹</button></p>
  </section>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
var DATA = JSON.parse(document.getElementById('data').textContent);
var rows = DATA.rows, meta = DATA.meta;
var LS_KEY = 'libmem-edge-review-v1-' + meta.version;
var state = {};
try { state = JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {}; } catch(e){ state = {}; }
var idx = 0;
document.getElementById('roundbar').innerHTML = meta.banner;
document.getElementById('roundbar').hidden = false;

function $(id){ return document.getElementById(id); }
function pcount(){ var n=0; rows.forEach(function(r){ if(state[r.seq]) n++; }); return n; }
function persist(){ try{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }catch(e){} }
function refreshBar(){ var n=pcount(); $('bar').style.width=(n/rows.length*100)+'%'; $('pcount').textContent=n+'/'+rows.length; }

function esc(s){ return (s||'').replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }

function render(){
  var r = rows[idx], s = state[r.seq];
  var h = '';
  h += '<div class="panel">';
  h += '<div style="display:flex;align-items:baseline;gap:12px;flex-wrap:wrap">';
  h += '<span class="seq">' + (idx+1) + ' / ' + rows.length + '</span>';
  h += '<span class="obj">' + esc(r.object) + ' <em>· ' + esc(r.property) + '</em></span>';
  h += '<span class="tag">' + (r.kind.indexOf('anchor')===0 ? '锚点' : '候选') + '</span>';
  h += '</div>';
  h += '<div class="qa">';
  h += sideHTML('旧条（被取代的那条）', r.old_date, r.old_summary, r.old_text, r.old_value);
  h += sideHTML('新条（后来那条）', r.new_date, r.new_summary, r.new_text, r.new_value);
  h += '</div>';
  h += '<div class="qtitle">这两条是「同一对象 + 同一属性 + 值被后一条改了」吗？</div>';
  h += '<div class="answers">';
  h += ansHTML('真换值','是真换值：值被后一条推翻/改掉','真换值',s);
  h += ansHTML('假链','不是：同主题不同事、复述、或值没变','假链',s);
  h += ansHTML('拿不准','两条都看了，还是定不了','拿不准',s);
  h += '</div>';
  h += '<textarea class="note" id="note" placeholder="备注（可选，比如：这其实是同一个方案说了两遍）">' + esc((s&&s.note)||'') + '</textarea>';
  h += '<details class="ai"><summary>AI 初判（参考，可能会错，别被带偏）</summary><div class="box">' + esc(r.ai_verdict || '无') + (r.ai_reason ? '：' + esc(r.ai_reason) : '') + '</div></details>';
  h += '<div class="foot"><button class="btn" id="prev">← 上一条</button><button class="btn" id="next">下一条 →</button>';
  h += '<span class="muted">' + (s ? '这条已标：' + esc(s.v) : '还没标') + '</span></div>';
  h += '</div>';
  $('quiz').innerHTML = h;
  $('quiz').classList.remove('hidden');
  $('intro').classList.add('hidden');
  var sel = $('quiz').querySelectorAll('.ans');
  for (var i=0;i<sel.length;i++) (function(btn){ btn.addEventListener('click', function(){ pick(btn.getAttribute('data-v')); }); })(sel[i]);
  $('prev').addEventListener('click', function(){ go(-1); });
  $('next').addEventListener('click', function(){ go(1); });
  $('note').addEventListener('input', function(e){ var st=state[r.seq]||(state[r.seq]={v:''}); st.note=e.target.value; persist(); });
  if (s && idx === rows.length-1) maybeDone();
  refreshBar();
}
function sideHTML(title, date, summary, text, value){
  var h = '<div class="side"><h4>' + title + '</h4>';
  if (date) h += '<div class="date">' + esc(date) + '</div>';
  h += '<div class="sum">' + (summary ? esc(summary) : '<span class="muted">（无摘要）</span>') + '</div>';
  if (text) h += '<details><summary>看原文（前 700 字）</summary><div class="orig">' + esc(text) + '</div></details>';
  if (value) h += '<div class="muted" style="margin-top:8px">AI 抽的值：' + esc(value) + '</div>';
  h += '</div>';
  return h;
}
function ansHTML(v, label, sub, s){
  var cls = 'ans' + (s && s.v === v ? ' sel' : '');
  return '<button class="' + cls + '" data-v="' + v + '"><b>' + label + '</b><small>' + sub + '</small></button>';
}
function pick(v){
  var r = rows[idx];
  state[r.seq] = state[r.seq] || {};
  state[r.seq].v = v;
  var note = $('note'); if (note) state[r.seq].note = note.value;
  persist(); refreshBar();
  if (idx < rows.length - 1) { idx += 1; render(); } else { render(); maybeDone(); }
}
function go(d){ var n=idx+d; if(n<0||n>=rows.length) return; idx=n; render(); }
function maybeDone(){
  var n = pcount();
  if (n < rows.length) return;
  $('quiz').classList.add('hidden'); $('done').classList.remove('hidden'); $('intro').classList.add('hidden');
}

function exportFolder(){
  var payload = buildPayload();
  if (window.showDirectoryPicker) {
    window.showDirectoryPicker({ mode: 'readwrite' }).then(function(dir){
      return dir.getDirectoryHandle('沿革边抽检-已填', { create: true }).then(function(sub){
        return writeAll(sub, payload);
      });
    }).then(function(){ alert('已保存到文件夹：沿革边抽检-已填/'); })
    .catch(function(e){ if (String(e).indexOf('AbortError')<0) { alert('保存失败，改用下载：' + e); download(payload); } });
  } else { download(payload); }
}
function writeAll(dir, payload){
  var files = [
    ['answers.json', JSON.stringify(payload, null, 2)],
    ['沿革边抽检-30条-已填.csv', payload.csv],
    ['给豆包.txt', payload.txt]
  ];
  return files.reduce(function(p, f){
    return p.then(function(){ return dir.getFileHandle(f[0], {create:true}).then(function(fh){
      return fh.createWritable().then(function(w){ return w.write(f[1]).then(function(){ return w.close(); }); });
    }); });
  }, Promise.resolve());
}
function download(payload){
  function dl(name, text, type){
    var a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], {type:type||'text/plain;charset=utf-8'}));
    a.download = name; a.click(); setTimeout(function(){ URL.revokeObjectURL(a.href); }, 1000);
  }
  dl('沿革边抽检-answers.json', JSON.stringify(payload, null, 2), 'application/json');
  dl('沿革边抽检-30条-已填.csv', payload.csv, 'text/csv;charset=utf-8');
  dl('给豆包.txt', payload.txt);
}
function csvCell(s){ s = String(s==null?'':s); return '"' + s.replace(/"/g, '""') + '"'; }
function buildPayload(){
  var lines = ['序号,对象,属性,旧条日期,新条日期,旧摘要,新摘要,AI初判,人工判定,人工备注,来源,旧id,新id'];
  rows.forEach(function(r){
    var s = state[r.seq] || {};
    lines.push([r.seq, r.object, r.property, r.old_date, r.new_date, r.old_summary, r.new_summary,
      r.ai_verdict, s.v || '', s.note || '', r.kind, r.old_id, r.new_id].map(csvCell).join(','));
  });
  var txt = '沿革边抽检结果\n'
    + '数据集：' + meta.title + '\n'
    + '已标：' + pcount() + ' / ' + rows.length + '\n'
    + '判据：真换值=同对象+同属性+值被后一条改了；假链=同主题不同事/复述/值没变；拿不准=定不了。\n'
    + '保存时间：' + new Date().toLocaleString('zh-CN') + '\n';
  return { meta: meta, answers: state, rowCount: rows.length, answered: pcount(), csv: lines.join('\n'), txt: txt,
           savedAt: new Date().toISOString() };
}
$('start').addEventListener('click', function(){ render(); });
$('save').addEventListener('click', exportFolder);
$('save2').addEventListener('click', exportFolder);
document.addEventListener('keydown', function(e){
  if (e.target.tagName === 'TEXTAREA') return;
  if (e.key === '1') pick('真换值');
  else if (e.key === '2') pick('假链');
  else if (e.key === '3') pick('拿不准');
  else if (e.key === 'ArrowLeft') go(-1);
  else if (e.key === 'ArrowRight') go(1);
});
refreshBar();
</script></body></html>"""


def _score(folder: str) -> int:
    path = os.path.join(folder, "answers.json")
    if not os.path.isfile(path):
        raise SystemExit(f"找不到 {path}")
    data = json.load(open(path, encoding="utf-8-sig"))
    answers = data.get("answers") or {}
    rows = build_rows()
    real = fake = unsure = 0
    detail = []
    for r in rows:
        a = answers.get(str(r["seq"])) or {}
        v = (a.get("v") or "").strip()
        detail.append((r["seq"], r["kind"], v))
        if v == "真换值":
            real += 1
        elif v == "假链":
            fake += 1
        elif v == "拿不准":
            unsure += 1
    judged = real + fake
    print(f"已判 {judged} 条 = 真换值 {real} + 假链 {fake}；拿不准 {unsure}")
    if judged == 0:
        print("❌ 没有已判样本")
        return 1
    rate = real / judged
    lo, hi = _wilson(real, judged)
    print(f"真换值率 = {real}/{judged} = {rate:.1%}  Wilson 95% [{lo:.1%}, {hi:.1%}]")
    verdict = "✅ 达标（≥80%）" if judged >= 30 and rate >= 0.80 else (
        "⚠️ 已判样本不足 30 条，只报区间" if judged < 30 else "❌ 未达标（<80%），按交付书报实际值")
    print(verdict)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="WP3.1 沿革边抽检网页")
    ap.add_argument("--out", default=os.path.join(OUT_DIR, "沿革边抽检-30条.html"))
    ap.add_argument("--serve", type=int, default=0, help="生成后起本地静态服务（端口）")
    ap.add_argument("--score", metavar="FOLDER", help="标完后算真换值率")
    args = ap.parse_args()
    if args.score:
        return _score(args.score)

    rows = build_rows()
    # 数据版本：让浏览器缓存/旧进度不串
    import hashlib
    version = hashlib.md5(json.dumps([r["old_id"] + r["new_id"] for r in rows],
                                     ensure_ascii=False).encode()).hexdigest()[:8]
    meta = {
        "title": "WP3.1 沿革边抽检（30 条）",
        "version": version,
        "banner": ("<b>WP3.1 沿革边抽检 · 30 条</b> —— 判断「两条记忆是不是同一对象同一属性的值被后一条改了」。"
                   "锚点 2 条 + 候选池随机 28 条（种子 20261204）。标完点右上角保存到文件夹。"),
    }
    html = TEMPLATE.replace("__DATA__", json.dumps({"meta": meta, "rows": rows}, ensure_ascii=False))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    print(f"✅ 抽检页已生成：{args.out}")
    print(f"   共 {len(rows)} 条（锚点 {sum(1 for r in rows if r['kind'].startswith('anchor'))} + "
          f"候选 {sum(1 for r in rows if r['kind'] == 'candidate')}）；有原文 {sum(1 for r in rows if r['old_text'] or r['new_text'])} 条")
    if args.serve:
        import http.server
        import functools
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=os.path.dirname(args.out))
        print(f"   服务：http://127.0.0.1:{args.serve}/{os.path.basename(args.out)}")
        http.server.ThreadingHTTPServer(("127.0.0.1", args.serve), handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
