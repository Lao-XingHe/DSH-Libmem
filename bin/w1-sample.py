r"""W1 抓取率 · 抽样 / 网页标注 / 复算（2026-12-04，三项交付书 WP1.2.1）

**它解决什么问题**
==================
三项交付书 WP1 的前置闸门：先测 W1（抓取率），≥90% 才允许动写入侧；<90% 说明
问题在"该抓的没抓"，那是抓取链路的事，要另立项。

W1 的定义（交付书 §1.3 验收 #1）：
    从真实会话抽 50 条人工标注「该抓的抓到了没」。
    W1 = 标为「该抓」的样本里，实际抓到的比例。

**两种标法**
============
1. 网页点选（推荐，2026-12-04 加）：
       python bin/w1-sample.py --html
   生成 `scratch/W1/W1-标注.html`。在浏览器里点选「该不该记 / 抓到了没」，
   点「保存到文件夹」→ 浏览器让你选一个目录，页面自动建 `W1-标注-<时间>/`
   子文件夹，写入 `answers.json` + 已填 CSV + 一段说明。
   （写目录需要 `showDirectoryPicker`：用 `http://127.0.0.1` 起个静态服务打开即可；
     直接双击 file:// 打开会退回"下载文件"模式。）

2. CSV（备用，给 Excel 用）：
       python bin/w1-sample.py            # 只出 CSV
   填完执行：
       python bin/w1-sample.py --score <CSV 或 answers.json 或那个文件夹>

**标注口径**（网页里也有）
==========================
`该不该抓`：该抓 = 含下次还会用到的信息（事实/偏好/决定/状态/结论）；
            不该抓 = 寒暄、确认、纯指令、无可复用信息；说不准 = 不猜，不计入分母。
`抓到没`  ：抓到 = 有对应温层条目且摘要能认出哪件事；部分 = 抓了但缺关键信息/走样；
            没抓到 = 没抓或抓错。
W1 = (抓到 + 0.5×部分) / 该抓条数；样本 <20 一律报 Wilson 区间（避坑指南 五#6）。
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


def _sample(days: int, n: int, seed: int) -> tuple[list[dict], dict, list[dict]]:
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
# 网页标注页（2026-12-04）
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
  --dim:#9aa3b2; --ok:#3fb950; --bad:#f85149; --warn:#d29922; --blue:#58a6ff; --purple:#bc8cff;
}
@media (prefers-color-scheme: light){
  :root{ --bg:#f6f7f9; --card:#fff; --card2:#f0f2f5; --line:#d8dde5; --txt:#1c2128;
         --dim:#5b6473; --ok:#1a7f37; --bad:#cf222e; --warn:#9a6700; --blue:#0969da; --purple:#8250df; }
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);
  font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
header.top{position:sticky;top:0;z-index:20;background:var(--bg);border-bottom:1px solid var(--line);
  padding:10px 20px 8px;display:flex;flex-wrap:wrap;align-items:center;gap:12px}
header .grow{flex:1}
.title{font-weight:700;font-size:15px}
.title .sub{font-weight:400;color:var(--dim);font-size:12px;margin-left:8px}
.bar{width:100%;height:6px;border-radius:3px;background:var(--card2);overflow:hidden}
.bar>i{display:block;height:100%;width:0;background:var(--ok);transition:width .2s}
.counts{color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums}
.counts b{color:var(--txt)}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--card2);color:var(--txt);
  border-radius:8px;padding:5px 12px}
button:hover{border-color:#4b5566}
button:disabled{opacity:.38;cursor:default}
button.primary{background:var(--ok);border-color:var(--ok);color:#fff;font-weight:600}
button.primary:hover{filter:brightness(1.08)}
button.ghost{background:transparent}
.toolbar{max-width:980px;margin:14px auto 0;padding:0 20px;display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.tabs{display:flex;gap:6px}
.tabs button.on{background:var(--blue);border-color:var(--blue);color:#fff;font-weight:600}
details.legend{flex:1;min-width:260px;color:var(--dim);font-size:12.5px}
details.legend summary{cursor:pointer;color:var(--blue)}
details.legend .box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin-top:6px}
details.legend b{color:var(--txt)}
main{max-width:980px;margin:14px auto 80px;padding:0 20px;display:flex;flex-direction:column;gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--line);
  border-radius:12px;padding:12px 15px}
.card.done{border-left-color:var(--ok)}
.card.hidden{display:none}
.meta{display:flex;align-items:center;gap:10px;flex-wrap:wrap;color:var(--dim);font-size:12px}
.meta .seq{font-weight:700;color:var(--txt);font-variant-numeric:tabular-nums}
.badge{padding:1px 8px;border-radius:999px;border:1px solid var(--line);font-size:11.5px}
.badge.hit{color:var(--ok);border-color:rgba(63,185,80,.45)}
.badge.miss{color:var(--dim)}
.seg{margin-top:9px;background:var(--card2);border-radius:8px;padding:8px 11px}
.seg .lab{font-size:11.5px;color:var(--dim);margin-bottom:2px}
.seg .txt{white-space:pre-wrap;word-break:break-word}
.seg .txt.clamp{max-height:6.4em;overflow:hidden}
.seg .txt.clamp + .more{color:var(--blue);font-size:11.5px;cursor:pointer;user-select:none}
.seg .txt.empty{color:var(--dim);font-style:italic}
.seg.sum{background:transparent;border:1px dashed var(--line)}
.choice{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px}
.choice .q{color:var(--dim);font-size:12.5px;min-width:96px}
.choice button{padding:4px 13px;border-radius:999px;font-size:13px}
.choice button.on[data-v="该抓"],.choice button.on[data-v="抓到"]{background:var(--ok);border-color:var(--ok);color:#fff;font-weight:600}
.choice button.on[data-v="不该抓"],.choice button.on[data-v="没抓到"]{background:var(--bad);border-color:var(--bad);color:#fff;font-weight:600}
.choice button.on[data-v="说不准"],.choice button.on[data-v="部分"]{background:var(--warn);border-color:var(--warn);color:#fff;font-weight:600}
.note{width:100%;margin-top:8px;background:var(--bg);border:1px solid var(--line);border-radius:8px;
  color:var(--txt);padding:6px 10px;font:inherit}
.note:focus{outline:1px solid var(--blue)}
.savebar{position:fixed;left:0;right:0;bottom:0;z-index:30;background:rgba(15,17,21,.92);
  border-top:1px solid var(--line);padding:10px 20px;display:flex;gap:10px;justify-content:flex-end;flex-wrap:wrap;align-items:center}
@media (prefers-color-scheme: light){ .savebar{background:rgba(246,247,249,.95)} }
.savebar .tip{flex:1;color:var(--dim);font-size:12px;min-width:240px}
.toast{position:fixed;left:50%;transform:translateX(-50%);bottom:74px;z-index:40;max-width:min(720px,90vw);
  background:var(--card);border:1px solid var(--blue);border-radius:12px;padding:12px 16px;display:none;
  box-shadow:0 10px 30px rgba(0,0,0,.35);white-space:pre-wrap}
.toast.show{display:block}
.toast.err{border-color:var(--bad)}
footer{color:var(--dim);text-align:center;font-size:12px;padding:0 20px 90px}
kbd{background:var(--card2);border:1px solid var(--line);border-radius:4px;padding:0 5px;font-size:11.5px}
</style>
</head>
<body>
<header class="top">
  <div class="grow">
    <div class="title">W1 抓取率标注
      <span class="sub">__COUNT__ 条真实会话 · 点选即可 · 标完点右下角「保存到文件夹」</span></div>
  </div>
  <div class="counts" id="counts">已标 <b>0</b> / __COUNT__</div>
  <div class="bar" style="flex-basis:100%"><i id="fill"></i></div>
</header>

<div class="toolbar">
  <div class="tabs">
    <button data-filter="all" class="on">全部</button>
    <button data-filter="pending">未标</button>
    <button data-filter="done">已标</button>
  </div>
  <details class="legend">
    <summary>判据（先看这 6 行，省得反复）</summary>
    <div class="box">
      <b>该不该记？</b><br>
      · <b>该抓</b>：含下次还会用到的信息 —— 事实 / 偏好 / 决定 / 结论 / 状态 / 约定。<br>
      · <b>不该抓</b>：寒暄（好的、继续）、确认、纯操作指令、没有可复用信息。<br>
      · <b>说不准</b>：拿不准就点它，<b>不计入分母</b>，不猜。<br>
      <b>抓到了没？</b>（只对「该抓 / 说不准」有意义）<br>
      · <b>抓到</b>：系统抓了，且摘要能认出说的是哪件事。<br>
      · <b>部分</b>：抓了但摘要缺关键信息 / 写走样 / 只有半句。<br>
      · <b>没抓到</b>：系统没抓，或抓了但完全不是这件事。
    </div>
  </details>
</div>

<main id="list"></main>

<div class="toast" id="toast"></div>

<footer>
  进度会自动存在本机浏览器里（关掉页面再打开还在）。保存时浏览器会让你选一个目录，页面在里面自动建
  <b>W1-标注-&lt;时间&gt;</b> 子文件夹 —— 建议直接选 <b>D:\Deepseek Harness\scratch\W1</b>。
</footer>

<div class="savebar">
  <div class="tip" id="tip">标一条点两下；标完点右边按钮保存。保存后把文件夹路径（或一句「标完了」）发给助手即可。</div>
  <button class="ghost" id="btn-download">下载备份</button>
  <button class="ghost" id="btn-reset">清空重来</button>
  <button class="primary" id="btn-save">保存到文件夹</button>
</div>

<template id="tpl-row">
  <article class="card">
    <div class="meta">
      <span class="seq"></span>
      <span class="dt"></span>
      <span class="badge"></span>
    </div>
    <div class="seg"><div class="lab">用户说</div><div class="txt u"></div><div class="more" hidden>展开 ▾</div></div>
    <div class="seg"><div class="lab">助手回</div><div class="txt a"></div><div class="more" hidden>展开 ▾</div></div>
    <div class="seg sum"><div class="lab">系统抓到的摘要（判断「抓到了没」就看它）</div><div class="txt s"></div></div>
    <div class="choice" data-group="should">
      <span class="q">这条该不该记？</span>
      <button data-v="该抓">该抓</button>
      <button data-v="不该抓">不该抓</button>
      <button data-v="说不准">说不准</button>
    </div>
    <div class="choice" data-group="got">
      <span class="q">抓到了没？</span>
      <button data-v="抓到">抓到</button>
      <button data-v="部分">部分</button>
      <button data-v="没抓到">没抓到</button>
    </div>
    <input class="note" placeholder="备注（可选）：哪里走样、或你觉得判不准的地方">
  </article>
</template>

<script type="application/json" id="data">__DATA__</script>
<script>
(function(){
  "use strict";
  var DATA = JSON.parse(document.getElementById('data').textContent);
  var HEADERS = ["序号","日期","时间","用户原文(前160字)","助手原文(前160字)","系统是否抓","抓到摘要(前120字)","人工-该不该抓","人工-抓到没","人工-备注"];
  var LS_KEY = 'libmem-w1-annot-v1';
  var rows = DATA.rows || [];
  var state = {};
  try { state = JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {}; } catch(e){ state = {}; }
  var listEl = document.getElementById('list');
  var tpl = document.getElementById('tpl-row');
  var toastEl = document.getElementById('toast');
  var filter = 'all';

  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]);
    });
  }
  function st(seq){ if(!state[seq]) state[seq] = {should:'', got:'', note:''}; return state[seq]; }
  function isDone(r){ var s = state[r.seq]; return !!(s && s.should && (s.should === '不该抓' || s.got)); }
  function persist(){ try{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }catch(e){} }

  function toast(msg, isErr){
    toastEl.textContent = msg;
    toastEl.classList.toggle('err', !!isErr);
    toastEl.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(function(){ toastEl.classList.remove('show'); }, isErr ? 12000 : 9000);
  }

  // ---------- 渲染卡片（一次性建好，之后只改状态类，避免输入框失焦） ----------
  function mount(){
    var frag = document.createDocumentFragment();
    rows.forEach(function(r){
      var node = tpl.content.firstElementChild.cloneNode(true);
      node.dataset.seq = r.seq;
      node.querySelector('.seq').textContent = '#' + r.seq;
      node.querySelector('.dt').textContent = r.date + (r.time ? ' ' + r.time : '');
      var badge = node.querySelector('.badge');
      badge.textContent = r.hit === '是' ? '系统：已抓' : '系统：未抓';
      badge.classList.add(r.hit === '是' ? 'hit' : 'miss');
      fillText(node.querySelector('.u'), r.user, '（这条没有用户文本）');
      fillText(node.querySelector('.a'), r.assistant, '（助手没有文本回复）');
      fillText(node.querySelector('.s'), r.summary, '（系统没有抓 / 没有摘要）');
      var note = node.querySelector('.note');
      note.value = st(r.seq).note || '';
      note.addEventListener('input', function(){ st(r.seq).note = note.value; persist(); });
      frag.appendChild(node);
    });
    listEl.appendChild(frag);
    paintAll();
  }
  function fillText(el, text, emptyHint){
    if (!text){ el.textContent = emptyHint; el.classList.add('empty'); return; }
    el.textContent = text;
    var more = el.parentElement.querySelector('.more');
    // 先量是否真的溢出
    requestAnimationFrame(function(){
      if (el.scrollHeight > el.clientHeight + 4){ el.classList.add('clamp'); more.hidden = false; }
    });
    more.addEventListener('click', function(){
      var clamped = el.classList.toggle('clamp');
      more.textContent = clamped ? '展开 ▾' : '收起 ▴';
    });
  }

  function paintCard(r){
    var node = listEl.querySelector('[data-seq="' + r.seq + '"]');
    if (!node) return;
    var s = st(r.seq);
    node.classList.toggle('done', isDone(r));
    var shouldBtns = node.querySelectorAll('[data-group="should"] button');
    shouldBtns.forEach(function(b){ b.classList.toggle('on', b.dataset.v === s.should); });
    var gotBtns = node.querySelectorAll('[data-group="got"] button');
    var noNeed = s.should === '不该抓';
    gotBtns.forEach(function(b){
      b.disabled = noNeed;
      b.classList.toggle('on', !noNeed && b.dataset.v === s.got);
    });
    node.querySelector('[data-group="got"] .q').textContent = noNeed ? '（不该记，无需判断）' : '抓到了没？';
    applyFilter(node, r);
  }
  function paintAll(){
    rows.forEach(paintCard);
    var done = rows.filter(isDone).length;
    document.getElementById('counts').innerHTML = '已标 <b>' + done + '</b> / ' + rows.length;
    document.getElementById('fill').style.width = (rows.length ? (done / rows.length * 100) : 0) + '%';
    var s = {该抓:0,不该抓:0,说不准:0};
    var g = {抓到:0,部分:0,没抓到:0};
    rows.forEach(function(r){ var x = state[r.seq] || {}; if (s[x.should] !== undefined) s[x.should]++; if (g[x.got] !== undefined) g[x.got]++; });
    document.getElementById('tip').textContent =
      '该抓 ' + s.该抓 + ' · 不该抓 ' + s.不该抓 + ' · 说不准 ' + s.说不准 +
      ' ｜ 抓到 ' + g.抓到 + ' · 部分 ' + g.部分 + ' · 没抓到 ' + g.没抓到;
  }
  function applyFilter(node, r){
    var show = true;
    if (filter === 'pending') show = !isDone(r);
    if (filter === 'done') show = isDone(r);
    node.classList.toggle('hidden', !show);
  }

  // ---------- 点选 ----------
  listEl.addEventListener('click', function(ev){
    var b = ev.target.closest('button[data-group]');
    if (!b) return;
    var card = b.closest('.card');
    var seq = Number(card.dataset.seq);
    var s = st(seq);
    var group = b.dataset.group;
    var v = b.dataset.v;
    if (group === 'should'){
      s.should = (s.should === v) ? '' : v;
      if (s.should === '不该抓') s.got = '';
    } else {
      s.got = (s.got === v) ? '' : v;
    }
    persist();
    paintAll();
  });

  // ---------- 导出 ----------
  function pad(n){ return n < 10 ? '0' + n : '' + n; }
  function stamp(){
    var d = new Date();
    return d.getFullYear() + pad(d.getMonth()+1) + pad(d.getDate()) + '-' + pad(d.getHours()) + pad(d.getMinutes());
  }
  function buildJson(){
    var out = [];
    rows.forEach(function(r){
      var s = state[r.seq] || {};
      out.push({
        "序号": r.seq, "日期": r.date, "时间": r.time, "系统是否抓": r.hit,
        "用户原文": r.user, "助手原文": r.assistant, "抓到摘要": r.summary,
        "人工-该不该抓": s.should || '待填',
        "人工-抓到没": s.got || '待填',
        "人工-备注": s.note || ''
      });
    });
    var done = rows.filter(isDone).length;
    return { version: 1, table: DATA.table, savedAt: new Date().toISOString(),
             total: rows.length, done: done, rows: out };
  }
  function csvCell(v){ v = String(v == null ? '' : v); return /[",\n\r]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }
  function buildCsv(){
    var lines = [HEADERS.map(csvCell).join(',')];
    rows.forEach(function(r){
      var s = state[r.seq] || {};
      lines.push([
        r.seq, r.date, r.time,
        r.userCsv || r.user, r.asstCsv || r.assistant,
        r.hit, r.summaryCsv || r.summary,
        s.should || '待填', (s.should === '不该抓' ? '' : (s.got || '待填')), s.note || ''
      ].map(csvCell).join(','));
    });
    return '\ufeff' + lines.join('\r\n') + '\r\n';
  }
  function readmeText(){
    var done = rows.filter(isDone).length;
    return 'W1 抓取率标注结果\n' +
      '生成时间：' + new Date().toLocaleString('zh-CN') + '\n' +
      '进度：' + done + '/' + rows.length + '\n\n' +
      'answers.json            机器读的完整结果（含备注与原文）\n' +
      'W1-标注表-50条-已填.csv   Excel 可开；也可直接算分：\n' +
      '  python bin/w1-sample.py --score "<这个 CSV 的路径>"\n\n' +
      '把本文件夹的完整路径告诉助手（或说一句「标完了」并选在 scratch\\W1 下），即可复算 W1。\n';
  }
  async function writeFile(dir, name, text){
    var fh = await dir.getFileHandle(name, {create:true});
    var w = await fh.createWritable();
    await w.write(text);
    await w.close();
  }
  async function saveToFolder(){
    if (!isDone(rows[0]) && rows.filter(isDone).length === 0){
      toast('还一条都没标 —— 先点两下再保存。', true); return;
    }
    var json = JSON.stringify(buildJson(), null, 1);
    var csv = buildCsv();
    var name = 'W1-标注-' + stamp();
    if (!window.showDirectoryPicker){
      downloadFiles(json, csv);
      toast('当前浏览器不给网页直接写文件夹（file:// 打开时常见）→ 已改为下载两个文件。\n想要「自动建文件夹」：用 http://127.0.0.1:8799/W1-标注.html 打开本页。');
      return;
    }
    try{
      var root = await window.showDirectoryPicker({ mode:'readwrite', id:'libmem-w1-save' });
      var dir = await root.getDirectoryHandle(name, {create:true});
      await writeFile(dir, 'answers.json', json);
      await writeFile(dir, 'W1-标注表-50条-已填.csv', csv);
      await writeFile(dir, '给豆包.txt', readmeText());
      toast('✅ 已保存到文件夹「' + name + '」（你刚选的位置下面）。\n里面：answers.json + 已填 CSV + 说明。\n把该文件夹完整路径发我，或如果选的是 scratch\\W1，直接说“标完了”。');
    }catch(err){
      if (err && (err.name === 'AbortError' || err.name === 'NotAllowedError')) return;
      downloadFiles(json, csv);
      toast('写文件夹失败（' + (err && err.name || err) + '）→ 已改为下载两个文件。', true);
    }
  }
  function downloadFiles(json, csv){
    var files = [
      ['W1-标注-' + stamp() + '-answers.json', json, 'application/json'],
      ['W1-标注-' + stamp() + '-已填.csv', csv, 'text/csv']
    ];
    files.forEach(function(f){
      var blob = new Blob([f[1]], {type: f[2] + ';charset=utf-8'});
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = f[0];
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function(){ URL.revokeObjectURL(a.href); }, 3000);
    });
  }

  // ---------- 绑定 ----------
  document.getElementById('btn-save').addEventListener('click', saveToFolder);
  document.getElementById('btn-download').addEventListener('click', function(){
    downloadFiles(JSON.stringify(buildJson(), null, 1), buildCsv());
  });
  document.getElementById('btn-reset').addEventListener('click', function(){
    if (!confirm('清空全部标注（不可撤销）？')) return;
    state = {}; persist(); localStorage.removeItem(LS_KEY); paintAll(); toast('已清空。');
  });
  document.querySelectorAll('.tabs button').forEach(function(b){
    b.addEventListener('click', function(){
      filter = b.dataset.filter;
      document.querySelectorAll('.tabs button').forEach(function(x){ x.classList.toggle('on', x === b); });
      paintAll();
    });
  });

  mount();
  var done = rows.filter(isDone).length;
  if (done > 0) toast('已恢复上次进度：' + done + '/' + rows.length + ' 条。');
})();
</script>
</body>
</html>
"""


def build_html(days: int, n: int, seed: int, out_dir: str) -> str:
    """生成网页标注页（数据内嵌，双击/静态服务都能开）。"""
    _, warm, picked = _sample(days, n, seed)
    rows = []
    for i, r in enumerate(picked, 1):
        hit = warm.get(r["_ref"])
        t = str(r.get("time") or "")
        # 网页上给更长的原文（判「摘要认不认得出」需要上下文），CSV 列仍按原口径截断
        rows.append({
            "seq": i,
            "date": r["_date"],
            "time": t[11:16] if len(t) > 15 else "",
            "hit": "是" if hit else "否",
            "user": _clip(r.get("user"), 700),
            "assistant": _clip(r.get("assistant"), 500),
            "summary": _clip((hit or {}).get("summary"), 200),
            "userCsv": _clip(r.get("user"), 160),
            "asstCsv": _clip(r.get("assistant"), 160),
            "summaryCsv": _clip((hit or {}).get("summary"), 120),
        })
    data = {"table": f"W1-标注表-{len(rows)}条.csv", "seed": seed, "days": days, "rows": rows}
    html = (_HTML_TEMPLATE
            .replace("__COUNT__", str(len(rows)))
            .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")))
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "W1-标注.html")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    covered = sum(1 for r in rows if r["hit"] == "是")
    print(f"✅ 网页标注页已生成：{path}")
    print(f"   {len(rows)} 条（窗口 {days} 天 / seed={seed}）；其中系统已抓 {covered} 条")
    print("   打开方式二选一：")
    print("     a) 在 scratch\\W1 起静态服务后访问 http://127.0.0.1:8799/W1-标注.html → 可直接「保存到文件夹」")
    print("     b) 直接双击 HTML（file://）→ 保存按钮会退回下载文件模式")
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
    return 0 if w1 >= 0.90 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="W1 抓取率：抽样 / 网页标注页 / 复算")
    ap.add_argument("--days", type=int, default=21, help="冷库回溯天数（默认 21）")
    ap.add_argument("--n", type=int, default=50, help="抽样条数（默认 50，交付书口径）")
    ap.add_argument("--seed", type=int, default=20261204, help="随机种子（默认 20261204，可复现）")
    ap.add_argument("--out", default=os.path.abspath(DEFAULT_OUT), help="输出目录")
    ap.add_argument("--html", action="store_true", help="生成网页标注页（推荐）")
    ap.add_argument("--score", metavar="CSV|JSON|DIR", help="复算（支持已填 CSV / answers.json / 保存的文件夹）")
    args = ap.parse_args()
    if args.score:
        return score(args.score)
    if args.html:
        build_html(args.days, args.n, args.seed, os.path.abspath(args.out))
        return 0
    build_table(args.days, args.n, args.seed, os.path.abspath(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
