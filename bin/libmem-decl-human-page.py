# -*- coding: utf-8 -*-
"""生成「人工判断页」：15 条声明，普通人一题一卡判断「原文有没有明确说这个值」。

设计（按 2026-12-06 用户要求）：
- 一题一卡，只问一句话；给「原文里的一句」+「机器声称的一句」；
- 三个按钮：是 / 不是 / 看不懂；
- 开头一句话说明「不是判对错，是判原文有没有明确说这个值」；
- 两个练习例子；
- 自动存 localStorage，可下载答案 JSON。
"""
from __future__ import annotations

import glob
import json
import os
import random
import sys

ROOT = r"D:\Deepseek Harness\dsh-libmem"
sys.path.insert(0, os.path.join(ROOT, "v2"))
sys.stdout.reconfigure(encoding="utf-8")

CLOUD = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-cloud")
OUT = os.path.join(ROOT, "..", "scratch", "libmem-wp", "decl-human", "判断页-15条-v2.html")


def cold_texts(date: str) -> dict:
    path = os.path.join(ROOT, "v2", "data", "cold_vault", f"{date}.jsonl")
    out = {}
    if not os.path.isfile(path):
        return out
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.strip()
        if line:
            try:
                rec = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            if rec.get("id"):
                out[str(rec["id"])] = (rec.get("user") or "") + "\n" + (rec.get("assistant") or "")
    return out


def collect() -> list[dict]:
    from services.B8_catalog import state_declarations as D
    rows = []
    for f in sorted(glob.glob(os.path.join(CLOUD, "batch-*.jsonl"))):
        date = os.path.basename(f)[len("batch-"):-len(".jsonl")]
        texts = cold_texts(date)
        for line in open(f, encoding="utf-8-sig"):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:                                # noqa: BLE001
                continue
            d.setdefault("date", date)
            body = texts.get(str(d.get("record_id") or ""), "")
            decl = {"memory_id": "x", "object": d.get("object"), "attribute": d.get("attribute"),
                    "value": d.get("value"), "speech_act": d.get("speech_act")}
            ok, _ = D.validate(decl, allow_provisional=True)
            if not (ok and D.grounded(decl, [body])):
                continue
            obj = str(d.get("object") or "")
            owner = str(d.get("owner_raw") or "").strip()
            quote = str(d.get("evidence_quote") or "")
            scope_words = ("测试端", "实验台", "临时", "历史", "那天", "回顾", "汇总")
            if any(w in quote for w in scope_words):
                continue                      # 范围不是生产/现在的，不出题
            if any(w in quote for w in ("下一步", "计划", "准备", "将要", "待", "建议")):
                continue                      # 计划/建议句，不出题
            if obj in ("许可证", "版本号", "向量源", "默认条数", "工具数量", "交付条数") and not owner:
                continue                      # 缺主语的泛称，不出题
            d["_body"] = body
            rows.append(d)
    return rows


def build() -> list[dict]:
    rows = collect()
    # 固定先放进已知的许可证误收样本（让人工有机会抓到）
    must = [r for r in rows if r.get("object") == "许可证" and r.get("value") == "CC-BY-NC-4.0"]
    rest = [r for r in rows if r not in must]
    random.Random(20261206).shuffle(rest)
    picked = (must[:1] + rest)[:15]
    items = []
    for i, d in enumerate(picked, 1):
        items.append({
            "seq": i,
            "object": d.get("object"),
            "attribute": d.get("attribute"),
            "value": d.get("value"),
            "quote": (d.get("evidence_quote") or "").strip()[:160],
            "date": d.get("date"),
            "record_id": d.get("record_id"),
        })
    return items


TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>帮你判 15 条：原文有没有明确说这个值</title>
<style>
:root{--bg:#0f1419;--card:#161b22;--card2:#1b2430;--line:#2a3441;--fg:#e6edf3;--dim:#9aa7b4;
--blue:#58a6ff;--green:#3fb950;--red:#f85149;--amber:#d29922}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.7 "Segoe UI","Microsoft YaHei",sans-serif}
.top{display:flex;align-items:center;gap:14px;padding:12px 22px;border-bottom:1px solid var(--line);
background:#11161c;position:sticky;top:0;z-index:9}
.brand{font-weight:700}
.bar{height:8px;background:#222b36;border-radius:4px;width:220px;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:var(--green);transition:width .2s}
.pcount{color:var(--dim);font-size:14px}
.btn{background:var(--card2);color:var(--fg);border:1px solid var(--line);border-radius:8px;
padding:9px 16px;font-size:15px;cursor:pointer}
.btn.primary{background:var(--green);border-color:var(--green);color:#06220d;font-weight:700}
main{max-width:900px;margin:0 auto;padding:24px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:24px 26px;margin-bottom:16px}
.panel h1{font-size:22px;margin:0 0 8px}
.qbig{font-size:20px;font-weight:700}
.claim{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:14px 0}
.claim b{color:var(--blue)}
.quote{background:#0d1217;border-left:4px solid var(--blue);padding:12px 14px;border-radius:6px;
white-space:pre-wrap;font-size:16px}
.answers{display:grid;grid-template-columns:1fr 1fr 1fr;gap:12px;margin-top:18px}
.ans{padding:16px;border-radius:10px;border:1px solid var(--line);background:var(--card2);
font-size:17px;cursor:pointer;color:var(--fg)}
.ans:hover{border-color:var(--blue)}
.ans.sel[data-v="能支持"]{border-color:var(--green);background:rgba(63,185,80,.12)}
.ans.sel[data-v="不能支持"]{border-color:var(--red);background:rgba(248,81,73,.12)}
.ans.sel[data-v="看不懂"]{border-color:var(--amber);background:rgba(210,153,34,.12)}
.muted{color:var(--dim);font-size:14px}
.ex{background:var(--card2);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0}
.foot{display:flex;gap:12px;align-items:center;margin-top:18px}
.hidden{display:none}
@media(max-width:700px){.answers{grid-template-columns:1fr}}
</style></head><body>
<header class="top">
  <div class="brand">人工判断 · 15 条</div>
  <div class="bar"><i id="bar"></i></div><div class="pcount" id="pcount">0/15</div>
  <button class="btn primary" id="save">保存答案</button>
</header>
<main>
<section id="intro" class="panel">
  <h1>只判一件事：<u>② 原文这一句，能不能支持 ① 机器的说法？</u></h1>
  <p>① 是<b>机器从对话里抽出来的说法</b>（待核对）；② 是<b>原文里的一句</b>（证据）。<b>你只判 ② 够不够支持 ①，不用管 ① 本身对不对，也不用改它。</b></p>
  <div class="ex"><b>练习 A（答案是「能支持」）</b><br>
    ① 机器说：<b>重排模型 · 选型 = bge-reranker-v2-m3</b><br>
    ② 原文一句：「最终结论是不换，保留 bge-reranker-v2-m3」<br>
    <span class="muted">→ 原文这句直接写着「保留 bge-reranker-v2-m3」，能支持 ①，点「能支持」。</span></div>
  <div class="ex"><b>练习 B（答案是「不能支持」）</b><br>
    ① 机器说：<b>许可证 · 许可 = MIT</b><br>
    ② 原文一句：「bge-m3 模型卡（MIT 许可）」<br>
    <span class="muted">→ 原文说的是 <b>bge-m3 这个模型</b>的许可，不是「项目许可证」，② 支持不了 ①，点「不能支持」。</span></div>
  <p class="muted">判定规则：<b>② 里能直接看到这个东西（或它的具体名字）和这个值 → 能支持；② 没提这个东西、值不一样、或只是提到别的东西 → 不能支持；句子读不懂/拿不准 → 看不懂。</b>原文用具体名字代替泛称（例如用「9B/4B」代替「本地模型」）算能支持；需要你脑补才成立的不算。拿不准就点「看不懂」，不要硬猜。<b>注意：本页只放“说清了是谁的/哪个范围”的声明；缺主语或缺范围的已在上游被剔除。</b><br>
    键盘：1=能支持，2=不能支持，3=看不懂。</p>
  <p><button class="btn primary" id="start">开始（15 条）</button></p>
</section>
<section id="quiz" class="hidden"></section>
<section id="done" class="panel hidden">
  <h2>判完了 ✅</h2>
  <p class="muted">点右上角「保存答案」，把 JSON 文件交给我。</p>
  <button class="btn primary" id="save2">保存答案</button>
</section>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
var DATA = JSON.parse(document.getElementById('data').textContent);
var items = DATA.items, meta = DATA.meta;
var LS_KEY = 'decl-human-v1-' + meta.version;
var state = {};
try { state = JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {}; } catch(e){ state = {}; }
var idx = 0;
function $(id){ return document.getElementById(id); }
function esc(s){ return (s||'').replace(/[&<>"]/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }
function pcount(){ var n=0; items.forEach(function(r){ if(state[r.seq]) n++; }); return n; }
function persist(){ try{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }catch(e){} }
function refresh(){ var n=pcount(); $('bar').style.width=(n/items.length*100)+'%'; $('pcount').textContent=n+'/'+items.length; }
function render(){
  var r = items[idx], s = state[r.seq];
  var h = '<div class="panel">';
  h += '<div class="muted">第 ' + (idx+1) + ' 条 / 共 ' + items.length + ' 条</div>';
  h += '<div class="claim">① 机器说：<b>' + esc(r.object) + ' · ' + esc(r.attribute) + ' = ' + esc(r.value) + '</b></div>';
  h += '<div class="muted" style="margin-bottom:6px">② 原文里的一句（证据）：</div>';
  h += '<div class="quote">' + esc(r.quote) + '</div>';
  h += '<div class="qbig" style="margin-top:18px">② 这句原文，能不能支持 ① 的说法？</div>';
  h += '<div class="answers">';
  ['能支持','不能支持','看不懂'].forEach(function(v){
    h += '<button class="ans' + (s && s.v===v ? ' sel' : '') + '" data-v="' + v + '">' + v + '</button>';
  });
  h += '</div>';
  h += '<div class="foot"><button class="btn" id="prev">← 上一条</button><button class="btn" id="next">下一条 →</button>';
  h += '<span class="muted">' + (s && s.v ? '已答：' + esc(s.v) : '还没答') + '</span></div>';
  h += '</div>';
  $('quiz').innerHTML = h; $('quiz').classList.remove('hidden'); $('intro').classList.add('hidden');
  var btns = $('quiz').querySelectorAll('.ans');
  for (var i=0;i<btns.length;i++) (function(b){ b.addEventListener('click', function(){ pick(b.getAttribute('data-v')); }); })(btns[i]);
  $('prev').addEventListener('click', function(){ go(-1); });
  $('next').addEventListener('click', function(){ go(1); });
  refresh();
}
function pick(v){
  var r = items[idx]; state[r.seq] = {v:v}; persist(); refresh();
  if (idx < items.length-1) { idx += 1; render(); }
  else { render(); if (pcount() === items.length) { $('quiz').classList.add('hidden'); $('done').classList.remove('hidden'); } }
}
function go(d){ var n=idx+d; if(n<0||n>=items.length) return; idx=n; render(); }
function save(){
  var payload = {meta:meta, answers:state, count:items.length, answered:pcount(),
                 savedAt:new Date().toISOString()};
  var a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(payload,null,2)], {type:'application/json'}));
  a.download = '人工判断-15条-答案.json'; a.click();
  setTimeout(function(){ URL.revokeObjectURL(a.href); }, 1000);
}
$('start').addEventListener('click', render);
$('save').addEventListener('click', save);
$('save2').addEventListener('click', save);
document.addEventListener('keydown', function(e){
  if (e.key === '1') pick('能支持'); else if (e.key === '2') pick('不能支持');
  else if (e.key === '3') pick('看不懂');
  else if (e.key === 'ArrowLeft') go(-1); else if (e.key === 'ArrowRight') go(1);
});
refresh();
</script></body></html>"""


def main() -> int:
    items = build()
    meta = {"title": "人工判断 · 15 条声明", "version": "v1",
            "question": "原文有没有明确说「对象.属性 = 值」"}
    html = TEMPLATE.replace("__DATA__", json.dumps({"meta": meta, "items": items}, ensure_ascii=False))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8", newline="\n").write(html)
    print(f"已生成 {OUT}（{len(items)} 条）")
    for it in items[:5]:
        print(f"  {it['seq']:02d} {it['object']}.{it['attribute']}={it['value']} | {it['quote'][:50]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
