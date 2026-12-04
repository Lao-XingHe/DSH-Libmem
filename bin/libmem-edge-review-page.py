r"""WP3.1 沿革边抽检 · 网页生成器（2026-12-04，v2 讲人话版）

**用途**：把「候选真换值边」做成浏览器里逐条点选的页面（改了 / 没改 / 拿不准）。
用户标完保存到文件夹，我再跑 `--score <文件夹>` 算真换值率（交付书 §3.3 #1）。

**怎么抽样（写死、可复现）**
* 锚点 2 条放在最前（1 真 1 假），当成校准题，让用户先熟悉题型。
* 候选池 28 条：`scratch/libmem-wp/workkey-extract/candidate-edges.csv` 随机抽（种子 20261204）。
* 合计 30 条；真换值率 = 改了 / (改了 + 没改)，不含「拿不准」。

**页面只问一句话**：晚的那条，有没有把早的那条改掉？
用法：
    python bin/libmem-edge-review-page.py
    python bin/libmem-edge-review-page.py --serve 8799
    python bin/libmem-edge-review-page.py --score <文件夹>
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


def _orig_text(row: dict, max_chars: int = 900) -> str:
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
        "seq": seq, "kind": kind,
        "object": src.get("对象") or "",
        "property": src.get("属性") or "",
        "old_value": src.get("旧值") or "",
        "new_value": src.get("新值") or "",
        "old_date": src.get("旧日期") or "",
        "new_date": src.get("新日期") or "",
        "old_id": old_id, "new_id": new_id,
        "old_summary": (src.get("旧摘要") or "").strip(),
        "new_summary": (src.get("新摘要") or "").strip(),
        "old_text": "", "new_text": "",
        "ai_verdict": src.get("人工判定") or "",
        "ai_reason": src.get("人工备注") or "",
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
    anchors = []
    fix = list(csv.DictReader(open(os.path.join(OUT_DIR, "沿革边复核-定稿.csv"), encoding="utf-8-sig")))
    by_seq = {r["序号"]: r for r in fix}
    for seq, kind in (("9", "anchor_true"), ("6", "anchor_false")):
        r = by_seq[seq]
        row = _row_of({"旧id": r["旧memory_id"], "新id": r["新memory_id"],
                       "旧日期": r["旧日期"], "新日期": r["新日期"],
                       "旧摘要": r["旧摘要"], "新摘要": r["新摘要"],
                       "人工判定": r["人工判定"], "人工备注": r.get("人工备注") or "",
                       "对象": "重排模型" if seq == "9" else "Electron 打包形态",
                       "属性": "选型" if seq == "9" else "打包方式"}, 0, kind)
        anchors.append(row)
    cand = list(csv.DictReader(open(os.path.join(SCRATCH, "workkey-extract", "candidate-edges.csv"),
                                    encoding="utf-8-sig")))
    rng = random.Random(SEED)
    picked = rng.sample(cand, min(N_CANDIDATE, len(cand)))
    candidates = [_row_of(r, 0, "candidate") for r in picked]
    rng.shuffle(candidates)
    rows = anchors + candidates            # 锚点固定在前两条，先熟悉题型
    for i, r in enumerate(rows, 1):
        r["seq"] = i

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
<title>记忆对错抽检 · 30 对</title>
<style>
:root{--bg:#0f1419;--card:#161b22;--card2:#1b2430;--line:#2a3441;--fg:#e6edf3;--dim:#9aa7b4;
--blue:#58a6ff;--green:#3fb950;--red:#f85149;--amber:#d29922}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.65 "Segoe UI","Microsoft YaHei",sans-serif}
.top{display:flex;align-items:center;gap:14px;padding:10px 22px;border-bottom:1px solid var(--line);
background:#11161c;position:sticky;top:0;z-index:9}
.brand{font-weight:700;letter-spacing:.5px}
.brand small{color:var(--dim);font-weight:400;margin-left:8px}
.bar{height:6px;background:#222b36;border-radius:3px;width:220px;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:var(--green);transition:width .2s}
.pcount{color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}
.btn{background:var(--card2);color:var(--fg);border:1px solid var(--line);border-radius:8px;
padding:8px 14px;font-size:14px;cursor:pointer}
.btn:hover{border-color:var(--blue)}
.btn.primary{background:var(--green);border-color:var(--green);color:#06220d;font-weight:700}
.roundbar{padding:9px 22px;background:rgba(88,166,255,.10);border-bottom:1px solid var(--line);font-size:13px}
.roundbar b{color:var(--blue)}
main{max-width:1120px;margin:0 auto;padding:22px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px 24px;margin-bottom:16px}
.panel h2{margin:0 0 10px;font-size:20px}
.muted{color:var(--dim);font-size:13px}
.tag{display:inline-block;font-size:12px;padding:2px 9px;border-radius:20px;border:1px solid var(--line);color:var(--dim)}
.ex{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:10px 0}
.ex b{color:var(--blue)}
.ex .q{color:var(--dim);font-size:13px;margin-top:4px}
.seq{font-size:14px;color:var(--dim);font-variant-numeric:tabular-nums}
.qa{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:14px}
.side{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:14px 16px;position:relative}
.side h4{margin:0 0 2px;font-size:15px;color:var(--fg)}
.side .date{font-size:13px;color:var(--amber);margin-bottom:8px}
.side .sum{font-size:15px;line-height:1.7}
.side .orig{white-space:pre-wrap;font-size:13px;color:#c9d4de;background:#0d1217;border:1px solid var(--line);
border-radius:8px;padding:10px 12px;margin-top:10px;max-height:300px;overflow:auto}
.side .more{margin-top:6px}
.side .more summary{cursor:pointer;color:var(--blue);font-size:12px}
.qtitle{font-size:19px;margin:22px 0 6px;font-weight:700}
.hint{color:var(--dim);font-size:13px;margin:0 0 14px}
.hint b{color:var(--fg)}
.answers{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px}
.ans{text-align:left;padding:14px 16px;border-radius:10px;border:1px solid var(--line);background:var(--card2);
cursor:pointer;color:var(--fg)}
.ans b{display:block;font-size:17px;margin-bottom:3px}
.ans small{color:var(--dim);font-size:12px;display:block;line-height:1.45}
.ans[data-v="改了"]:hover{border-color:var(--green)}
.ans[data-v="没改"]:hover{border-color:var(--red)}
.ans[data-v="拿不准"]:hover{border-color:var(--amber)}
.ans.sel[data-v="改了"]{border-color:var(--green);background:rgba(63,185,80,.12)}
.ans.sel[data-v="没改"]{border-color:var(--red);background:rgba(248,81,73,.12)}
.ans.sel[data-v="拿不准"]{border-color:var(--amber);background:rgba(210,153,34,.12)}
.note{margin-top:14px;width:100%;background:#0d1217;border:1px solid var(--line);border-radius:8px;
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
  <div class="brand">记忆对错抽检 <small>30 对 · 改没改</small></div>
  <div class="bar"><i id="bar"></i></div><div class="pcount" id="pcount">0/30</div>
  <button class="btn primary" id="save">保存到文件夹</button>
</header>
<div id="roundbar" class="roundbar" hidden></div>
<main>
  <section id="intro" class="panel">
    <h2>这是一道很简单的题：<u>晚的那条，有没有把早的那条改掉？</u></h2>
    <p>每个题给你两条记忆：一条早的、一条晚的。你只需要回答：<b>晚的那条，是不是把早的那条说的「同一件事」改了？</b></p>
    <div class="ex"><b>例 1 · 改了</b><br>
      早：「重排模型最终选 <b>Qwen3-Reranker-0.6B</b>」<br>
      晚：「实测后推翻，最终决定不换模型，<b>保留 bge-reranker-v2-m3</b>」<br>
      <div class="q">同一个东西（重排模型选哪个），晚的把早的决定换掉了 → 点「改了」。</div></div>
    <div class="ex"><b>例 2 · 没改</b><br>
      早：「书房 OS 只有 319KB，体积小，适合当宣传素材」<br>
      晚：「书房 OS v0.1 准备面世，前端 UI 已就绪」<br>
      <div class="q">两条说的不是同一件事（一个是体积/素材，一个是发布进度）→ 点「没改」。</div></div>
    <div class="ex"><b>例 3 · 没改（只是又说了一遍）</b><br>
      早：「决定用 v2 方案（分块入库）替代 v1」<br>
      晚：「决定采用 v2 方案（分块入库）」<br>
      <div class="q">同一个结论说了两遍，值没变 → 点「没改」。</div></div>
    <p class="muted">判断顺序：① 两条是不是在说同一个东西的同一件事？ → ② 晚的那条的结论/数字和早的不一样吗？<br>
      两个都是「是」= 改了；不是同一个东西 = 没改；看完原文还分不清 = 拿不准（选这个不丢人，不要硬猜）。</p>
    <p class="muted">最前面 2 对是我已知答案的「校准题」，你可以照常判；后面 28 对是随机抽的。
      建议点开「看原话」核对，摘要可能写得偏。键盘：<kbd>1</kbd> 改了 · <kbd>2</kbd> 没改 · <kbd>3</kbd> 拿不准 · <kbd>←</kbd><kbd>→</kbd> 翻页。</p>
    <p><button class="btn primary" id="start">开始（共 30 对）</button></p>
  </section>
  <section id="quiz" class="hidden"></section>
  <section id="done" class="panel done hidden">
    <h2>标完了 ✅</h2>
    <p class="muted">点右上角「保存到文件夹」把结果交给我；也可以直接下载。</p>
    <p><button class="btn primary" id="save2">保存到文件夹</button></p>
  </section>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
var DATA = JSON.parse(document.getElementById('data').textContent);
var rows = DATA.rows, meta = DATA.meta;
var LS_KEY = 'libmem-edge-review-v2-' + meta.version;
var state = {};
try { state = JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {}; } catch(e){ state = {}; }
var idx = 0;
document.getElementById('roundbar').innerHTML = meta.banner;
document.getElementById('roundbar').hidden = false;
function $(id){ return document.getElementById(id); }
function pcount(){ var n=0; rows.forEach(function(r){ if(state[r.seq] && state[r.seq].v) n++; }); return n; }
function persist(){ try{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }catch(e){} }
function refreshBar(){ var n=pcount(); $('bar').style.width=(n/rows.length*100)+'%'; $('pcount').textContent=n+'/'+rows.length; }
function esc(s){ return (s||'').replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }

function sideHTML(who, date, summary, text, value, open){
  var h = '<div class="side"><h4>' + who + '</h4>';
  if (date) h += '<div class="date">' + esc(date) + '</div>';
  h += '<div class="sum">' + (summary ? esc(summary) : '<span class="muted">（没有摘要）</span>') + '</div>';
  if (text) {
    var head = text.slice(0, 260);
    h += '<div class="orig">' + esc(head) + (text.length > 260 ? '…' : '') + '</div>';
    if (text.length > 260) h += '<details class="more"><summary>展开完整原话（共 ' + text.length + ' 字）</summary><div class="orig">' + esc(text) + '</div></details>';
  }
  if (value) h += '<div class="muted" style="margin-top:8px">AI 从这句里抽到的值：' + esc(value) + '</div>';
  return h + '</div>';
}
function ansHTML(v, label, sub){
  return '<button class="ans" data-v="' + v + '"><b>' + label + '</b><small>' + sub + '</small></button>';
}

function render(){
  var r = rows[idx], s = state[r.seq];
  var h = '<div class="panel">';
  h += '<div style="display:flex;align-items:baseline;gap:12px;flex-wrap:wrap">';
  h += '<span class="seq">第 ' + (idx+1) + ' 对 / 共 ' + rows.length + ' 对</span>';
  h += '<span class="tag">' + (r.kind.indexOf('anchor')===0 ? '校准题' : '随机抽') + '</span>';
  h += '</div>';
  h += '<div class="qa">';
  h += sideHTML('① 早的那条', r.old_date, r.old_summary, r.old_text, r.old_value);
  h += sideHTML('② 晚的那条', r.new_date, r.new_summary, r.new_text, r.new_value);
  h += '</div>';
  h += '<div class="qtitle">晚的那条，有没有把早的那条改掉？</div>';
  h += '<p class="hint">先看两条是不是在说<b>同一个东西的同一件事</b>（同一个模型、同一个配置、同一个方案…）；再看晚的那条结论/数字是不是和早的不一样。</p>';
  h += '<div class="answers">';
  h += ansHTML('改了','改了','同一个东西，晚的把结论/数字换掉了');
  h += ansHTML('没改','没改','不是同一件事，或只是把同一件事又说了一遍');
  h += ansHTML('拿不准','拿不准','看完原话还是分不清（不硬猜）');
  h += '</div>';
  h += '<textarea class="note" id="note" placeholder="备注（可选）">' + esc((s&&s.note)||'') + '</textarea>';
  h += '<details class="ai"><summary>AI 认为这一对在比什么（可能抽错，以原话为准）</summary><div class="box">'
     + esc(r.object) + ' · ' + esc(r.property) + '（AI 初判：' + esc(r.ai_verdict||'无') + '）</div></details>';
  h += '<div class="foot"><button class="btn" id="prev">← 上一对</button><button class="btn" id="next">下一对 →</button>';
  h += '<span class="muted">' + (s && s.v ? '已标：' + esc(s.v) : '还没标') + '</span></div>';
  h += '</div>';
  $('quiz').innerHTML = h;
  $('quiz').classList.remove('hidden');
  $('intro').classList.add('hidden');
  var sel = $('quiz').querySelectorAll('.ans');
  for (var i=0;i<sel.length;i++) (function(btn){ btn.addEventListener('click', function(){ pick(btn.getAttribute('data-v')); }); })(sel[i]);
  $('prev').addEventListener('click', function(){ go(-1); });
  $('next').addEventListener('click', function(){ go(1); });
  $('note').addEventListener('input', function(e){ var st=state[r.seq]||(state[r.seq]={}); st.note=e.target.value; persist(); });
  refreshBar();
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
  if (pcount() < rows.length) return;
  $('quiz').classList.add('hidden'); $('done').classList.remove('hidden');
}

function exportFolder(){
  var payload = buildPayload();
  if (window.showDirectoryPicker) {
    window.showDirectoryPicker({ mode: 'readwrite' }).then(function(dir){
      return dir.getDirectoryHandle('沿革边抽检-已填', { create: true }).then(function(sub){ return writeAll(sub, payload); });
    }).then(function(){ alert('已保存到文件夹：沿革边抽检-已填/'); })
    .catch(function(e){ if (String(e).indexOf('AbortError')<0) { alert('保存失败，改用下载：' + e); download(payload); } });
  } else { download(payload); }
}
function writeAll(dir, payload){
  var files = [['answers.json', JSON.stringify(payload, null, 2)],
               ['沿革边抽检-30条-已填.csv', payload.csv],
               ['给豆包.txt', payload.txt]];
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
  var lines = ['序号,早条日期,晚条日期,早条摘要,晚条摘要,AI认为在比什么,AI初判,我的判断,备注,类型,早id,晚id'];
  rows.forEach(function(r){
    var s = state[r.seq] || {};
    lines.push([r.seq, r.old_date, r.new_date, r.old_summary, r.new_summary,
      r.object + '·' + r.property, r.ai_verdict, s.v || '', s.note || '', r.kind, r.old_id, r.new_id].map(csvCell).join(','));
  });
  var txt = '记忆对错抽检结果\n数据集：' + meta.title + '\n已标：' + pcount() + ' / ' + rows.length
    + '\n题目：晚的那条，有没有把早的那条改掉？（改了/没改/拿不准）\n保存时间：' + new Date().toLocaleString('zh-CN') + '\n';
  return { meta: meta, answers: state, rowCount: rows.length, answered: pcount(),
           csv: lines.join('\n'), txt: txt, savedAt: new Date().toISOString() };
}
$('start').addEventListener('click', function(){ render(); });
$('save').addEventListener('click', exportFolder);
$('save2').addEventListener('click', exportFolder);
document.addEventListener('keydown', function(e){
  if (e.target.tagName === 'TEXTAREA') return;
  if (e.key === '1') pick('改了');
  else if (e.key === '2') pick('没改');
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
    changed = same = unsure = 0
    for r in rows:
        v = ((answers.get(str(r["seq"])) or {}).get("v") or "").strip()
        if v == "改了":
            changed += 1
        elif v == "没改":
            same += 1
        elif v == "拿不准":
            unsure += 1
    judged = changed + same
    print(f"已判 {judged} 条 = 改了 {changed} + 没改 {same}；拿不准 {unsure}")
    if judged == 0:
        print("❌ 没有已判样本")
        return 1
    rate = changed / judged
    lo, hi = _wilson(changed, judged)
    print(f"真换值率 = {changed}/{judged} = {rate:.1%}  Wilson 95% [{lo:.1%}, {hi:.1%}]")
    if judged >= 30 and rate >= 0.80:
        print("✅ 达标（≥80%）")
    elif judged < 30:
        print(f"⚠️ 已判样本不足 30 条（{judged}），只报区间")
    else:
        print("❌ 未达标（<80%），按交付书报实际值")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="WP3.1 沿革边抽检网页（讲人话版）")
    ap.add_argument("--out", default=os.path.join(OUT_DIR, "沿革边抽检-30条.html"))
    ap.add_argument("--serve", type=int, default=0)
    ap.add_argument("--score", metavar="FOLDER")
    args = ap.parse_args()
    if args.score:
        return _score(args.score)
    rows = build_rows()
    import hashlib
    version = hashlib.md5(json.dumps([r["old_id"] + r["new_id"] for r in rows],
                                     ensure_ascii=False).encode()).hexdigest()[:8]
    meta = {
        "title": "记忆对错抽检（30 对）",
        "version": version,
        "banner": ("<b>只看一件事：晚的那条，有没有把早的那条改掉？</b> —— 改了 / 没改 / 拿不准。"
                   "最前 2 对是校准题，后面 28 对随机抽；标完点右上角「保存到文件夹」。"),
    }
    html = TEMPLATE.replace("__DATA__", json.dumps({"meta": meta, "rows": rows}, ensure_ascii=False))
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    print(f"✅ 抽检页已生成：{args.out}")
    print(f"   共 {len(rows)} 对（锚点 {sum(1 for r in rows if r['kind'].startswith('anchor'))} + "
          f"候选 {sum(1 for r in rows if r['kind']=='candidate')}）；有原文 {sum(1 for r in rows if r['old_text'] or r['new_text'])} 对")
    if args.serve:
        import functools
        import http.server
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=os.path.dirname(args.out))
        print(f"   服务：http://127.0.0.1:{args.serve}/{os.path.basename(args.out)}")
        http.server.ThreadingHTTPServer(("127.0.0.1", args.serve), handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
