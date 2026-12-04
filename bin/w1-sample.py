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
1. 网页点选（推荐）：`python bin/w1-sample.py --html`
   生成 `scratch/W1/W1-标注.html` —— **逐题流程**：先看判据 → 开始 → 一题一题选
   （选完自动跳下一条，←/→ 可回头改，1~6 键也能选）→ 保存到文件夹。
   保存时浏览器让你选一个目录，页面自动建 `W1-标注-<时间>/` 子文件夹，
   写入 `answers.json` + 已填 CSV + 一段说明。
   （写目录需要 `showDirectoryPicker`：用 `http://127.0.0.1` 起静态服务打开即可；
     直接双击 file:// 打开会退回"下载两个文件"模式。）

2. CSV（备用，给 Excel 用）：`python bin/w1-sample.py`
   填完执行 `python bin/w1-sample.py --score <CSV / answers.json / 那个文件夹>`

**标注口径**（网页里也有）
==========================
`该不该抓`：该抓 = 含下次还会用到的信息（事实/偏好/决定/状态/结论）；
            不该抓 = 寒暄、确认、纯指令、无可复用信息；说不准 = 不猜，不计入分母。
`抓到没`  ：抓到 = 有对应温层条目且摘要能认出哪件事；部分 = 抓了但缺关键信息/走样；
            没抓到 = 没抓或抓错。
W1 = (抓到 + 0.5×部分) / 该抓条数；样本 <20 一律报 Wilson 区间（避坑指南 五#6）。

**页面自测**：`--html` 生成后可用无头浏览器验：
    W1-标注.html                       → 应看到「开始标注」按钮
    W1-标注.html?screen=quiz           → 应看到第 1 题与两组选项
    W1-标注.html?selftest=1            → <body data-selftest="PASS ...">（50 条状态/导出全链路）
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
# 网页标注页（2026-12-04，逐题流程）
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
  font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  padding-bottom:40px}
header.top{position:sticky;top:0;z-index:20;background:var(--bg);border-bottom:1px solid var(--line);
  padding:10px 22px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.brand{font-weight:700;font-size:15px;white-space:nowrap}
.brand .sub{font-weight:400;color:var(--dim);font-size:12px;margin-left:8px}
.prog{flex:1;display:flex;align-items:center;gap:10px;min-width:200px}
.bar{flex:1;height:7px;border-radius:4px;background:var(--card2);overflow:hidden}
.bar>i{display:block;height:100%;width:0;background:var(--ok);transition:width .2s}
.pcount{color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--card2);color:var(--txt);
  border-radius:9px;padding:6px 14px}
button:hover{border-color:#4b5566}
button:disabled{opacity:.38;cursor:default}
button.primary{background:var(--ok);border-color:var(--ok);color:#fff;font-weight:600}
button.primary:hover{filter:brightness(1.08)}
button.ghost{background:transparent}
button.big{font-size:16px;padding:11px 30px;border-radius:11px}
kbd{background:rgba(127,127,127,.16);border:1px solid var(--line);border-radius:4px;
  padding:0 5px;font-size:10.5px;margin-left:5px;color:var(--dim);font-family:inherit}
main{max-width:900px;margin:22px auto 0;padding:0 22px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px 24px}
.panel h1{font-size:19px;margin:0 0 6px}
.muted{color:var(--dim);font-size:13px}
.rules{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin:16px 0 18px}
@media (max-width:720px){ .rules{grid-template-columns:1fr} }
.rules h3{font-size:14px;margin:0 0 7px}
.rules p{margin:5px 0;font-size:13.5px;color:var(--dim)}
.rules b.g{color:var(--ok)} .rules b.y{color:var(--warn)} .rules b.r{color:var(--bad)}
#intro button.big{margin-top:6px}
.resume{margin-top:12px}
.quizhead{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:10px}
.idx{font-weight:700;font-size:15px;font-variant-numeric:tabular-nums}
.badge{padding:1px 9px;border-radius:999px;border:1px solid var(--line);font-size:11.5px}
.badge.hit{color:var(--ok);border-color:rgba(63,185,80,.45)}
.badge.miss{color:var(--dim)}
.card{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--line);
  border-radius:13px;padding:14px 17px}
.seg{margin-top:10px;background:var(--card2);border-radius:9px;padding:9px 12px}
.seg:first-child{margin-top:0}
.seg .lab{font-size:11.5px;color:var(--dim);margin-bottom:3px}
.seg .txt{white-space:pre-wrap;word-break:break-word;max-height:14em;overflow:auto}
.seg .txt.empty{color:var(--dim);font-style:italic}
.seg.sum{background:transparent;border:1px dashed var(--line)}
.choice{display:flex;align-items:center;gap:9px;flex-wrap:wrap;margin-top:14px}
.choice .q{color:var(--dim);font-size:13px;min-width:110px}
.choice button{padding:6px 18px;border-radius:999px;font-size:14px}
[data-group="should"] button.on[data-v="该抓"],[data-group="got"] button.on[data-v="抓到"]{
  background:var(--ok);border-color:var(--ok);color:#fff;font-weight:600}
[data-group="should"] button.on[data-v="不该抓"],[data-group="got"] button.on[data-v="没抓到"]{
  background:var(--bad);border-color:var(--bad);color:#fff;font-weight:600}
[data-group="should"] button.on[data-v="说不准"],[data-group="got"] button.on[data-v="部分"]{
  background:var(--warn);border-color:var(--warn);color:#fff;font-weight:600}
.note{width:100%;margin-top:12px;background:var(--bg);border:1px solid var(--line);border-radius:9px;
  color:var(--txt);padding:8px 12px;font:inherit}
.note:focus{outline:1px solid var(--blue)}
.nav{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:16px 0 30px}
.nav .auto{margin-left:auto;color:var(--dim);font-size:12.5px;display:flex;align-items:center;gap:6px}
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

<main>
  <section id="intro" class="panel">
    <h1>开始之前：先看这 6 行判据</h1>
    <div class="rules">
      <div>
        <h3>这条该不该记？</h3>
        <p><b class="g">该抓</b>：含下次还会用到的信息 —— 事实 / 偏好 / 决定 / 结论 / 状态 / 约定。</p>
        <p><b class="r">不该抓</b>：寒暄（好的、继续）、确认、纯操作指令、没有可复用信息。</p>
        <p><b class="y">说不准</b>：拿不准就点它，<b>不计入分母</b>，不猜。</p>
      </div>
      <div>
        <h3>系统抓到了没？（只对「该抓 / 说不准」）</h3>
        <p><b class="g">抓到</b>：系统抓了，且摘要能认出说的是哪件事。</p>
        <p><b class="y">部分</b>：抓了但摘要缺关键信息 / 走样 / 只有半句。</p>
        <p><b class="r">没抓到</b>：系统没抓，或抓了但完全不是这件事。</p>
      </div>
    </div>
    <p class="muted">一次一条，共 __COUNT__ 条。每条点两下（选完自动跳下一条）；←/→ 可回头改，1~6 键也能选。</p>
    <button id="btn-start" class="primary big">开始标注</button>
    <p id="resume" class="muted resume" hidden></p>
  </section>

  <section id="quiz" hidden>
    <div class="quizhead">
      <span id="idx" class="idx">1 / __COUNT__</span>
      <span id="qdate" class="muted"></span>
      <span id="qhit" class="badge"></span>
    </div>
    <article class="card">
      <div class="seg"><div class="lab">用户说</div><div class="txt" id="t-user"></div></div>
      <div class="seg"><div class="lab">助手回</div><div class="txt" id="t-asst"></div></div>
      <div class="seg sum"><div class="lab">系统抓到的摘要（判断「抓到了没」就看它）</div><div class="txt" id="t-sum"></div></div>
      <div class="choice" data-group="should">
        <span class="q">这条该不该记？</span>
        <button data-v="该抓">该抓<kbd>1</kbd></button>
        <button data-v="不该抓">不该抓<kbd>2</kbd></button>
        <button data-v="说不准">说不准<kbd>3</kbd></button>
      </div>
      <div class="choice" data-group="got">
        <span class="q" id="got-q">抓到了没？</span>
        <button data-v="抓到">抓到<kbd>4</kbd></button>
        <button data-v="部分">部分<kbd>5</kbd></button>
        <button data-v="没抓到">没抓到<kbd>6</kbd></button>
      </div>
      <input id="note" class="note" placeholder="备注（可选）：哪里走样、或你觉得判不准的地方">
    </article>
    <div class="nav">
      <button id="btn-prev">← 上一题</button>
      <button id="btn-skip" class="ghost">跳过这题</button>
      <label class="auto"><input type="checkbox" id="auto-next" checked> 选完自动下一题</label>
      <button id="btn-next" class="primary">下一题 →</button>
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
  var LS_KEY = 'libmem-w1-annot-v2';
  var rows = DATA.rows || [];
  var state = {};
  try { state = JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {}; } catch(e){ state = {}; }
  var idx = 0, autoNext = true;
  var $ = function(id){ return document.getElementById(id); };
  var E = {
    fill:$('fill'), pcount:$('pcount'), idx:$('idx'), qdate:$('qdate'), qhit:$('qhit'),
    tUser:$('t-user'), tAsst:$('t-asst'), tSum:$('t-sum'), note:$('note'), gotQ:$('got-q'),
    intro:$('intro'), quiz:$('quiz'), done:$('done')
  };

  function st(seq){ if(!state[seq]) state[seq] = {should:'', got:'', note:''}; return state[seq]; }
  function answered(r){ var s = state[r.seq]; return !!(s && s.should && (s.should === '不该抓' || s.got)); }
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

  // ---------- 渲染当前题 ----------
  function paintChoices(){
    var r = rows[idx], s = st(r.seq);
    document.querySelectorAll('[data-group="should"] button').forEach(function(b){
      b.classList.toggle('on', b.dataset.v === s.should);
    });
    var noNeed = s.should === '不该抓';
    document.querySelectorAll('[data-group="got"] button').forEach(function(b){
      b.disabled = noNeed;
      b.classList.toggle('on', !noNeed && b.dataset.v === s.got);
    });
    E.gotQ.textContent = noNeed ? '（不该记，这题不用判）' : '抓到了没？';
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
    var n = countAnswered(), s = {该抓:0, 不该抓:0, 说不准:0}, g = {抓到:0, 部分:0, 没抓到:0};
    rows.forEach(function(r){
      var x = state[r.seq] || {};
      if (s[x.should] !== undefined) s[x.should]++;
      if (g[x.got] !== undefined) g[x.got]++;
    });
    $('done-title').textContent = n === rows.length ? '全部标完了 🎉' : '已标 ' + n + ' / ' + rows.length;
    $('done-summary').textContent = '该抓 ' + s.该抓 + ' · 不该抓 ' + s.不该抓 + ' · 说不准 ' + s.说不准 +
      ' ｜ 抓到 ' + g.抓到 + ' · 部分 ' + g.部分 + ' · 没抓到 ' + g.没抓到;
    updateProgress(); show('done');
  }

  // ---------- 选择 ----------
  function choose(group, v){
    var r = rows[idx], s = st(r.seq), was = answered(r), now;
    if (group === 'should'){
      s.should = (s.should === v) ? '' : v;
      if (s.should === '不该抓') s.got = '';
    } else {
      if (s.should === '不该抓') return;
      s.got = (s.got === v) ? '' : v;
    }
    persist(); paintChoices(); updateProgress();
    now = answered(r);
    if (!was && now && autoNext){ setTimeout(next, 240); }
  }

  document.addEventListener('click', function(ev){
    var b = ev.target.closest('button[data-v]');
    if (!b) return;
    var box = b.closest('.choice');
    if (!box) return;
    choose(box.dataset.group, b.dataset.v);
  });
  document.addEventListener('keydown', function(ev){
    if (E.quiz.hidden) return;
    if (document.activeElement === E.note) return;
    var map = {'1':['should','该抓'],'2':['should','不该抓'],'3':['should','说不准'],
               '4':['got','抓到'],'5':['got','部分'],'6':['got','没抓到']};
    if (map[ev.key]){ ev.preventDefault(); choose(map[ev.key][0], map[ev.key][1]); }
    else if (ev.key === 'ArrowRight'){ ev.preventDefault(); next(); }
    else if (ev.key === 'ArrowLeft'){ ev.preventDefault(); prev(); }
  });
  E.note.addEventListener('input', function(){ st(rows[idx].seq).note = E.note.value; persist(); });
  $('btn-start').addEventListener('click', start);
  $('btn-next').addEventListener('click', next);
  $('btn-prev').addEventListener('click', prev);
  $('btn-skip').addEventListener('click', skip);
  $('auto-next').addEventListener('change', function(){ autoNext = this.checked; });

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
        "用户原文": r.user, "助手原文": r.assistant, "抓到摘要": r.summary,
        "人工-该不该抓": s.should || '待填',
        "人工-抓到没": s.got || '待填',
        "人工-备注": s.note || ''
      };
    });
    return { version: 1, table: DATA.table, savedAt: new Date().toISOString(),
             total: rows.length, done: countAnswered(), rows: out };
  }
  function csvCell(v){ v = String(v == null ? '' : v); return /[",\n\r]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }
  function buildCsv(){
    var lines = [HEADERS.map(csvCell).join(',')];
    rows.forEach(function(r){
      var s = state[r.seq] || {};
      lines.push([
        r.seq, r.date, r.time,
        r.userCsv || r.user, r.asstCsv || r.assistant, r.hit, r.summaryCsv || r.summary,
        s.should || '待填', (s.should === '不该抓' ? '' : (s.got || '待填')), s.note || ''
      ].map(csvCell).join(','));
    });
    return '\ufeff' + lines.join('\r\n') + '\r\n';
  }
  function readmeText(){
    return 'W1 抓取率标注结果\n' +
      '生成时间：' + new Date().toLocaleString('zh-CN') + '\n' +
      '进度：' + countAnswered() + '/' + rows.length + '\n\n' +
      'answers.json             机器读的完整结果（含备注与原文）\n' +
      'W1-标注表-50条-已填.csv   Excel 可开；也可直接算分：\n' +
      '  python bin/w1-sample.py --score "<这个 CSV 的路径>"\n\n' +
      '把这个文件夹的完整路径告诉助手（或说一句「标完了」并保存在 scratch\\W1 下），即可复算 W1。\n';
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

  // ---------- 自测（?selftest=1，无头浏览器验完整链路） ----------
  function runSelftest(){
    autoNext = false;
    var errs = [];
    rows.forEach(function(r, i){
      var should = (i % 5 === 4) ? '不该抓' : ((i % 11 === 7) ? '说不准' : '该抓');
      var got = (i % 7 === 0) ? '部分' : '抓到';
      var s = st(r.seq);
      s.should = should;
      s.got = (should === '不该抓') ? '' : got;
    });
    rows.forEach(function(r, i){
      if (i % 5 === 4 && st(r.seq).got !== '') errs.push('got-not-cleared@' + r.seq);
    });
    if (countAnswered() !== rows.length) errs.push('answered=' + countAnswered());
    var json = buildJson();
    if (json.rows.length !== rows.length) errs.push('json-rows=' + json.rows.length);
    if (json.rows.filter(function(r){ return r['人工-该不该抓'] === '待填'; }).length) errs.push('json-pending');
    var csv = buildCsv().split('\r\n');
    if ((csv[0] || '').replace('\ufeff', '') !== HEADERS.join(',')) errs.push('csv-header');
    if (csv.length < rows.length + 2) errs.push('csv-lines=' + csv.length);
    updateProgress();
    var res = errs.length
      ? 'FAIL: ' + errs.join(' | ')
      : 'PASS rows=' + rows.length + ' json=' + json.rows.length + ' csv=' + (csv.length - 2) +
        ' progress=' + E.pcount.textContent;
    document.body.dataset.selftest = res;
    var el = $('selftest'); el.hidden = false; el.textContent = res;
    return res;
  }

  // ---------- 启动 ----------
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


def build_html(days: int, n: int, seed: int, out_dir: str) -> str:
    """生成网页标注页（数据内嵌，逐题流程；双击/静态服务都能开）。"""
    _, warm, picked = _sample(days, n, seed)
    rows = []
    for i, r in enumerate(picked, 1):
        hit = warm.get(r["_ref"])
        t = str(r.get("time") or "")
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
    print("     b) 直接双击 HTML（file://）→ 保存按钮退回下载文件模式")
    print("   自测：加 ?selftest=1 会跑一遍 50 条状态/导出链路（<body data-selftest=...>）")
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
