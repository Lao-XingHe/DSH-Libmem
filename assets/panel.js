/**
 * LibMem 面板（浏览器侧，纯 JS，无依赖）。
 *
 * 它由宿主插件 `lib/panel.js` 通过「结构化注入行」塞进页面（桌面端唯一能生效的通道），
 * 数据一律走**相对路径** `/libmem/*`（与页面同源，所以不需要处理跨域 —— 与小鲸鱼同一做法）。
 *
 * 面板能做什么：看状态（服务 / 模型 / 自动回忆 / 写入侧）、试搜一句、温提炼、重建知识库索引、
 * 开关自动回忆。**只做这些** —— 它是"少问我一句"用的，不是管理台。
 *
 * ★ 2026-12-10（1.5）：增加**索引层只读展示**（facts 覆盖 / 状态行 / FTS 孤儿 +
 *   1.5 开关的 loaded/missing），试搜命中带上 status 徽章与一行 facts。
 *   仍然不做写操作 —— 改配置走 config.yaml，重建索引走二级页面「运行」页。
 */
;(function () {
  'use strict'

  var API = '/libmem'
  var ID = 'libmem-panel'
  if (document.getElementById(ID)) return

  // ---------------------------------------------------------------- 样式
  var css = [
    '#' + ID + '{position:fixed;right:18px;bottom:96px;z-index:2147483000;font:13px/1.5 system-ui,"Segoe UI",sans-serif;color:#e6edf3}',
    '#' + ID + ' .lm-btn{display:flex;align-items:center;gap:6px;padding:8px 12px;border-radius:999px;border:1px solid rgba(255,255,255,.18);background:rgba(22,27,34,.92);color:#e6edf3;cursor:grab;touch-action:none;user-select:none;box-shadow:0 6px 20px rgba(0,0,0,.35);backdrop-filter:blur(6px)}',
    '#' + ID + ' .lm-btn:active{cursor:grabbing}',
    '#' + ID + ' .lm-btn:hover{border-color:rgba(255,255,255,.35)}',
    '#' + ID + ' .lm-dot{width:8px;height:8px;border-radius:50%;background:#8b949e}',
    '#' + ID + ' .lm-dot.ok{background:#3fb950}',
    '#' + ID + ' .lm-dot.bad{background:#f85149}',
    '#' + ID + ' .lm-dot.warn{background:#d29922}',
    '#' + ID + ' .lm-card{position:absolute;right:0;bottom:46px;width:340px;max-height:70vh;overflow:auto;border-radius:12px;border:1px solid rgba(255,255,255,.14);background:rgba(22,27,34,.97);box-shadow:0 12px 40px rgba(0,0,0,.45);padding:12px 14px;display:none}',
    '#' + ID + ' .lm-card.open{display:block}',
    '#' + ID + ' h4{margin:0 0 8px;font-size:13px;font-weight:600;display:flex;justify-content:space-between;align-items:center}',
    '#' + ID + ' .lm-sec{margin:10px 0 0;padding-top:8px;border-top:1px solid rgba(255,255,255,.08)}',
    '#' + ID + ' .lm-kv{display:grid;grid-template-columns:76px 1fr;gap:2px 8px;white-space:pre-wrap;word-break:break-all}',
    '#' + ID + ' .lm-k{color:#8b949e}',
    '#' + ID + ' .lm-row{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}',
    '#' + ID + ' .lm-row button,#' + ID + ' .lm-row a{padding:4px 9px;border-radius:6px;border:1px solid rgba(255,255,255,.18);background:rgba(255,255,255,.04);color:#e6edf3;cursor:pointer;font-size:12px;text-decoration:none}',
    '#' + ID + ' .lm-row button:hover{background:rgba(255,255,255,.12)}',
    '#' + ID + ' input.lm-q{width:100%;box-sizing:border-box;margin-top:8px;padding:6px 8px;border-radius:6px;border:1px solid rgba(255,255,255,.18);background:rgba(0,0,0,.25);color:#e6edf3}',
    '#' + ID + ' .lm-hit{margin:6px 0 0;padding:6px 8px;border-radius:6px;background:rgba(255,255,255,.04)}',
    '#' + ID + ' .lm-stat{display:inline-block;margin-left:5px;padding:0 6px;border-radius:999px;border:1px solid rgba(255,255,255,.18);color:#8b949e;font-size:10.5px}',
    '#' + ID + ' .lm-stat.current{color:#3fb950;border-color:rgba(63,185,80,.38)}',
    '#' + ID + ' .lm-stat.superseded{color:#d29922;border-color:rgba(210,153,34,.38)}',
    '#' + ID + ' .lm-mut{color:#8b949e;font-size:12px}',
    '#' + ID + ' .lm-err{color:#f85149}',
  ].join('\n')

  var style = document.createElement('style')
  style.textContent = css
  document.head.appendChild(style)

  // ---------------------------------------------------------------- 骨架
  var root = document.createElement('div')
  root.id = ID
  root.innerHTML = [
    '<div class="lm-card" id="' + ID + '-card"></div>',
    '<button class="lm-btn" id="' + ID + '-toggle" title="LibMem 记忆插件">',
    '<span class="lm-dot" id="' + ID + '-dot"></span><span>记忆</span></button>',
  ].join('')
  ;(document.body || document.documentElement).appendChild(root)

  var card = document.getElementById(ID + '-card')
  var dot = document.getElementById(ID + '-dot')
  var toggle = document.getElementById(ID + '-toggle')
  var state = { data: null, busy: false, note: '', query: '', hits: null, error: '',
                facets: null, browse: null, index: null, flags: null }

  // ---------------------------------------------------------------- 位置：可拖动 + 记住
  // 需求原话：「旁边会话框的那个记忆小块能不能改成可移动」。
  // 做法：按住按钮拖动（pointer 事件，鼠标/触屏都行），松手把位置存进 localStorage。
  // 拖动超过 4px 就判定为"拖动"，不再触发展开面板 —— 否则一拖就把面板打开了。
  var POS_KEY = ID + '-pos'

  // 2026-11-05：侧栏模式下不再使用「贴边小胶囊」的定位逻辑（见 openFromSidebar）
  var sidebarMode = false

  function loadPos () {
    try {
      var p = JSON.parse(localStorage.getItem(POS_KEY) || 'null')
      if (p && typeof p.left === 'number' && typeof p.top === 'number') return p
    } catch (e) {}
    return null
  }

  function savePos (p) {
    try { localStorage.setItem(POS_KEY, JSON.stringify(p)) } catch (e) {}
  }

  function clamp (v, min, max) {
    return Math.min(Math.max(v, min), Math.max(min, max))
  }

  /** 把 left/top 夹回视口内（窗口缩小、或存的位置已出界时用）。 */
  function place (left, top) {
    if (sidebarMode) return
    var w = root.offsetWidth || 90
    var h = root.offsetHeight || 36
    var l = clamp(left, 4, window.innerWidth - w - 4)
    var t = clamp(top, 4, window.innerHeight - h - 4)
    root.style.left = l + 'px'
    root.style.top = t + 'px'
    root.style.right = 'auto'
    root.style.bottom = 'auto'
    return { left: l, top: t }
  }

  var drag = null
  var suppressClick = false

  toggle.addEventListener('pointerdown', function (e) {
    var rect = root.getBoundingClientRect()
    drag = { id: e.pointerId, x: e.clientX, y: e.clientY, left: rect.left, top: rect.top, moved: false }
    try { toggle.setPointerCapture(e.pointerId) } catch (err) {}
  })

  toggle.addEventListener('pointermove', function (e) {
    if (!drag || e.pointerId !== drag.id) return
    var dx = e.clientX - drag.x
    var dy = e.clientY - drag.y
    if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 4) return
    drag.moved = true
    place(drag.left + dx, drag.top + dy)
  })

  function endDrag (e) {
    if (!drag) return
    if (drag.moved) {
      var rect = root.getBoundingClientRect()
      savePos({ left: rect.left, top: rect.top })
      suppressClick = true
      setTimeout(function () { suppressClick = false }, 0)
    }
    drag = null
    try { toggle.releasePointerCapture(e.pointerId) } catch (err) {}
  }

  toggle.addEventListener('pointerup', endDrag)
  toggle.addEventListener('pointercancel', endDrag)

  window.addEventListener('resize', function () {
    if (!root.style.left) return
    var rect = root.getBoundingClientRect()
    place(rect.left, rect.top)
  })

  // 启动时应用记住的位置
  ;(function () {
    var p = loadPos()
    if (p) place(p.left, p.top)
  })()

  // ---------------------------------------------------------------- 通信
  function api (path, options) {
    return fetch(API + path, options).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status)
      return r.json()
    })
  }

  function refresh () {
    if (state.busy) return
    state.busy = true
    state.error = ''
    // 状态是主接口；索引层与开关是 1.5 的旁路 —— **任何一个失败都不阻塞主面板**
    // （旧进程没有这两个接口时，面板照旧显示 1.4 的内容）。
    Promise.all([
      api('/status').catch(function (e) {
        state.error = String(e && e.message || e)
        return null
      }),
      api('/index-status').catch(function () { return null }),
      api('/flags').catch(function () { return null }),
    ]).then(function (res) {
      state.data = res[0] || state.data
      state.index = res[1]
      state.flags = res[2]
    }).then(function () {
      state.busy = false
      render()
    })
  }

  /**
   * 发一个动作，然后重新拉状态。
   *
   * ⚠️ 2026-10-16 修：原来成功分支直接 `return refresh()`，而 `refresh()` 开头
   * 有 `if (state.busy) return` —— 于是**每次点完动作 busy 就永远停在 true**，
   * 面板一直显示"读取中…"，刷新按钮也从此失效（卸载/拉起要靠重新拉状态才知道
   * 结果，这个坑会让按钮看起来"按了没反应"）。现在先清 busy 再 refresh。
   *
   * @param {string} action
   * @param {object|null} [extra] - 附加字段。
   * @param {string} [note] - 忙的时候显示在标题右侧的说明。
   */
  function act (action, extra, note) {
    state.busy = true
    state.note = note || ''
    state.error = ''
    render()
    var body = Object.assign({ action: action }, extra || {})
    api('/action', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
    }).then(function (res) {
      if (res && res.message) state.error = res.message
      // 动作可能改了显存占用（卸载/拉起），必须重新拉一次状态，按钮才会跟着换。
      state.busy = false
      state.note = ''
      return refresh()
    }).catch(function (e) {
      state.error = String(e && e.message || e)
      state.busy = false
      state.note = ''
      render()
    })
  }

  function loadFacets () {
    state.busy = true
    state.note = '读目录…'
    render()
    api('/action', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ action: 'facets' }),
    }).then(function (res) {
      if (res && res.ok) state.facets = res.result
      else state.error = (res && res.message) || '读目录失败'
    }).catch(function (e) { state.error = String(e && e.message || e) })
      .then(function () { state.busy = false; state.note = ''; render() })
  }

  function loadBrowse (cls, sub) {
    state.busy = true
    state.note = '翻目录…'
    render()
    api('/action', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ action: 'browse', class_name: cls || '', sub_class: sub || '', limit: 20 }),
    }).then(function (res) {
      if (res && res.ok && res.result) {
        state.browse = { class_name: cls || '', sub_class: sub || '', items: res.result.items || [] }
      } else state.error = (res && res.message) || '翻目录失败'
    }).catch(function (e) { state.error = String(e && e.message || e) })
      .then(function () { state.busy = false; state.note = ''; render() })
  }

  function search () {
    var q = state.query.trim()
    if (!q) return
    state.busy = true
    state.error = ''
    state.hits = null
    render()
    api('/search?q=' + encodeURIComponent(q)).then(function (res) {
      state.hits = (res && res.items) || []
      if (res && res.error) state.error = res.error
    }).catch(function (e) {
      state.error = String(e && e.message || e)
    }).then(function () {
      state.busy = false
      render()
    })
  }

  // ---------------------------------------------------------------- 渲染
  function esc (s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]
    })
  }

  function kv (pairs) {
    return '<div class="lm-kv">' + pairs.map(function (p) {
      return '<div class="lm-k">' + esc(p[0]) + '</div><div>' + (p[2] ? p[1] : esc(p[1])) + '</div>'
    }).join('') + '</div>'
  }

  /**
   * 4B（在 llama.cpp 路由上）此刻是什么状态。
   * @param {object} r - status 报文里的 modelsCtl.router
   */
  function routerText (r) {
    if (!r) return '未知'
    if (!r.ok) return '路由不可达'
    if (r.value === 'loaded') return '已加载（占显存）'
    if (r.value === 'sleeping') return '睡眠（权重已出显存，进程还在）'
    if (r.value === 'unloaded') return '已卸载'
    if (r.value === 'missing') return '路由里没有这个模型'
    return String(r.value || '未知')
  }

  /**
   * 两个 bge（独立进程）此刻是什么状态。
   * @param {object} s - status 报文里的 modelsCtl.embed / .rerank
   */
  function serverText (s) {
    if (!s) return '未知'
    if (!s.up) return '已卸载（进程不在）'
    return s.sleeping ? '睡眠（权重已出显存，进程还在）' : '在线（占显存）'
  }

  function render () {
    var d = state.data
    // 状态点
    var cls = 'lm-dot'
    if (state.error) cls += ' bad'
    else if (!d) cls += ''
    else if (!d.service || !d.service.up) cls += ' bad'
    else if (d.models && d.models.degraded) cls += ' warn'
    else cls += ' ok'
    dot.className = cls

    if (!card.classList.contains('open')) return

    // ★ 2026-12-10：版本号跟插件走（宿主读 package.json），不再是面板自己编。
    var ver = d && d.pluginVersion ? ' v' + d.pluginVersion : ''
    var html = ['<h4><span>LibMem 记忆' + esc(ver) + '</span><span class="lm-mut">' + (state.busy ? esc(state.note || '读取中…') : '') + '</span></h4>']
    html.push('<div class="lm-mut" style="margin:-4px 0 6px">基于图书馆系统 LIS 做的长期记忆系统</div>')
    if (state.error) html.push('<div class="lm-err">' + esc(state.error) + '</div>')

    if (!d) {
      html.push('<div class="lm-mut">拿不到状态。若刚重启过，等几秒再刷新。</div>')
    } else {
      var s = d.service || {}
      html.push('<div class="lm-sec">服务</div>')
      html.push(kv([
        ['状态', s.up ? ('在线 · ' + (s.mode || '')) : '离线'],
        ['版本', s.version || '—'],
        ['PID', s.pid == null ? '—' : String(s.pid)],
        ['工具', (d.tools == null ? '—' : d.tools + ' 个')],
      ]))
      if (s.baseDir) html.push(kv([['数据', s.baseDir]]))

      var m = d.models || {}
      html.push('<div class="lm-sec">模型服务</div>')
      html.push(kv([
        ['嵌入', m.embed ? (m.embed.ok ? ('ok ' + m.embed.ms + 'ms') : ('✗ ' + (m.embed.error || '不可用'))) : '未探测'],
        ['重排', m.rerank ? (m.rerank.ok ? ('ok ' + m.rerank.ms + 'ms') : ('✗ ' + (m.rerank.error || '不可用'))) : '未探测'],
      ]))
      if (m.degraded) html.push('<div class="lm-mut">⚠️ 模型服务不可用：检索结果会变差（护栏保证不返回空）</div>')

      // ★ 2026-10-16：本地模型显存控制（用户要求：「一个卸载模型按钮 + 后面跟一个
      //   需要的时候自动拉起的按钮」）。
      //   说清楚语义再给控件 —— 这两个按钮合起来才是完整的一件事：
      //   卸载只负责"现在就把显存还回来"，回不回来由那个开关决定。
      var mc = d.modelsCtl
      if (mc) {
        html.push('<div class="lm-sec">本地模型显存</div>')
        html.push(kv([
          ['4B', routerText(mc.router)],
          ['嵌入', serverText(mc.embed)],
          ['重排', serverText(mc.rerank)],
        ]))
        html.push('<div class="lm-mut">' +
          (mc.holds ? '还有模型占着显存。点「卸载模型」立刻释放（4B 走路由卸载，两个 bge 结束进程）。'
            : '三个模型都不占显存了。下次用到记忆时按下面的开关决定要不要自动拉回来。') +
          '</div>')
        html.push('<div class="lm-mut">' +
          (mc.autoload
            ? '自动拉起=开：卸载后第一次检索/提炼会自己把模型拉回来（约 2 秒）。'
            : '自动拉起=关：卸载之后**不会再自动拉起**，要用就点「拉起模型」。') +
          '</div>')
      }

      var r = d.recall || {}
      html.push('<div class="lm-sec">自动回忆</div>')
      html.push(kv([
        ['档位', r.enabled ? ((r.modeLabel || r.mode || '') + '（' + (r.mode || '') + '）') : '关'],
        ['统计', '判断 ' + (r.decisions || 0) + ' · 翻 ' + (r.recalls || 0) + ' · 点名 ' + (r.explicit || 0) +
          ' · 注入 ' + (r.injections || 0) + ' · 采用 ' + (r.adopted || 0) + ' · 失败 ' + (r.failures || 0)],
        ['纪律', r.discipline ? '开（要求模型读块、引用出处、用了就回报）' : '关（只贴块，不约束模型）'],
      ]))
      if (r.modeHint) html.push('<div class="lm-mut">' + esc(r.modeHint) + '</div>')

      // ★ 2026-10-12：档位选择 —— 照千问绘图那个「生图判断」四档做的。
      //   切换后由服务端白名单校验，界面只负责发指令。
      var modes = r.modes || []
      if (modes.length) {
        html.push('<div class="lm-mut" style="margin-top:6px">切换档位（立即生效，重启回到配置值）</div>')
        html.push('<div class="lm-row">' + modes.map(function (m) {
          var on = m.key === r.mode
          return '<button data-act="mode" data-mode="' + esc(m.key) + '"' +
            (on ? ' style="border-color:#3fb950;color:#3fb950"' : '') + '>' +
            (on ? '● ' : '') + esc(m.label) + '</button>'
        }).join('') + '</div>')
      }

      var ld = r.lastDecision
      if (ld) html.push('<div class="lm-mut">最近判断：' + (ld.recall ? '翻' : '不翻') + '（' + esc(ld.why || '') + '，' + (ld.chars || 0) + ' 字）' + (ld.coldStart ? ' · 会话开局' : '') + '</div>')
      if (r.last && r.last.query) html.push('<div class="lm-mut">最近翻到：' + esc(r.last.query) + '…（' + esc(r.last.why || '') + '）</div>')
      if (r.lastFeedback) html.push('<div class="lm-mut">最近采用：' + (r.lastFeedback.count || 0) + ' 条 ' + esc((r.lastFeedback.ids || []).join(', ')) + '</div>')

      var w = d.write || {}
      html.push('<div class="lm-sec">写入侧（冷库）</div>')
      html.push(kv([
        ['已写', (w.pairsWritten || 0) + ' 轮（跳过 ' + (w.pairsSkipped || 0) + ' / 失败 ' + (w.pairsFailed || 0) + '）'],
        ['轮询', (w.pollFiles || 0) + ' 个文件'],
      ]))
      if (w.lastWrite) html.push('<div class="lm-mut">最近落盘：' + esc(w.lastWrite.ref || JSON.stringify(w.lastWrite).slice(0, 80)) + '</div>')

      // ★ 2026-12-10（1.5）：索引层只读两行。
      //   为什么不给数字加颜色判断：空态（facts 0）是**正常的第一步**，不是故障。
      var ix = state.index
      var fl = state.flags
      if (ix || fl) {
        html.push('<div class="lm-sec">索引层 1.5（只读）</div>')
        if (ix && ix.ok !== false) {
          var fx = ix.facts || {}
          var stx = ix.status || {}
          var ftsx = ix.fts || {}
          var sx = ftsx.summary || {}
          var rx = ftsx.raw || {}
          var totalFacts = fx.total || 0
          var withFacts = fx.withFacts || 0
          var pct = totalFacts ? (withFacts * 100 / totalFacts).toFixed(1) : '0.0'
          html.push(kv([
            ['facts', withFacts + '/' + totalFacts + '（' + pct + '%' + (withFacts ? '' : ' · 未启用') + '）'],
            ['状态', stx.table
              ? (stx.rows + ' 行 · 冲突 ' + (stx.conflicts || 0) + ' 组')
              : '未建表（G1 没跑过）'],
            ['FTS 孤儿', ((sx.orphans || 0) + (rx.orphans || 0)) + ' 行'],
          ]))
        } else if (ix) {
          html.push('<div class="lm-mut">索引层接口未挂载（进程是旧代码），重启后可用。</div>')
        }
        if (fl && fl.ok !== false) {
          var onCount = 0
          var flagKeys = ['warm_facts', 'write_side_status', 'conflict_delivery', 'delivery_k10', 'subject_gate']
          for (var fi = 0; fi < flagKeys.length; fi++) {
            if (fl.flags && fl.flags[flagKeys[fi]] && fl.flags[flagKeys[fi]].enabled) onCount++
          }
          var miss = (fl.missing || []).length
          html.push(kv([['开关', onCount + '/5 开' + (miss ? ' · 进程未加载 ' + miss : '')]]))
        } else if (fl) {
          html.push('<div class="lm-mut">开关接口不可用。</div>')
        }
      }

      // ★ 2026-10-24（P3）：馆藏目录 —— 一级类 → 二级类 → 条目清单。
      //   面板原来只能"搜"，不能"翻"；这一块补的是浏览（图书馆的目录卡）。
      html.push('<div class="lm-sec">馆藏目录</div>')
      if (!state.facets) {
        html.push('<div class="lm-mut">还没读目录。点下面按钮拉一次分类分布。</div>')
        html.push('<div class="lm-row"><button data-act="read-facets">读目录</button></div>')
      } else {
        var fac = state.facets
        html.push('<div class="lm-mut">共 ' + (fac.items_total || 0) + ' 条 · 点一级类翻目录</div>')
        html.push('<div class="lm-row">' + (fac.classes || []).slice(0, 8).map(function (c) {
          var on = state.browse && state.browse.class_name === c.class
          return '<button data-act="browse-class" data-cls="' + esc(c.class) + '"' +
            (on ? ' style="border-color:#3fb950;color:#3fb950"' : '') + '>' +
            esc(c.class) + ' ' + c.count + '</button>'
        }).join('') + '</div>')
        var b = state.browse
        if (b && b.class_name) {
          var subs = (fac.subclasses || []).filter(function (s) { return s.class === b.class_name }).slice(0, 8)
          if (subs.length) {
            html.push('<div class="lm-mut" style="margin-top:6px">二级类目：</div>')
            html.push('<div class="lm-row">' + subs.map(function (s) {
              var on2 = b.sub_class === s.sub_class && s.sub_class !== '未细分'
              return '<button data-act="browse-sub" data-cls="' + esc(b.class_name) + '" data-sub="' + esc(s.sub_class) + '"' +
                (on2 ? ' style="border-color:#3fb950;color:#3fb950"' : '') + '>' +
                esc(s.sub_class) + ' ' + s.count + '</button>'
            }).join('') + '</div>')
          }
          html.push('<div class="lm-mut" style="margin-top:6px">' +
            (b.items && b.items.length ? ('最近 ' + b.items.length + ' 条：') : '（这一类还没有条目）') + '</div>')
          for (var bi = 0; bi < (b.items || []).length; bi++) {
            var it = b.items[bi]
            html.push('<div class="lm-hit">[' + esc((it.created_at || '').slice(0, 10)) +
              (it.sub_class ? '·' + esc(it.sub_class) : '') + (it.task_type ? '·' + esc(it.task_type) : '') + '] ' +
              esc(it.summary || '') + '</div>')
          }
          html.push('<div class="lm-row"><button data-act="read-facets">刷新目录</button>' +
            '<button data-act="clear-browse">收起</button></div>')
        }
      }

      html.push('<div class="lm-sec">试搜一句</div>')
      html.push('<input class="lm-q" placeholder="回车搜索记忆…" value="' + esc(state.query) + '">')
      if (state.hits) {
        if (!state.hits.length) html.push('<div class="lm-mut">没有命中。</div>')
        var STATUS_TEXT = { current: '现行', superseded: '已作废', unknown: '未知' }
        for (var i = 0; i < state.hits.length; i++) {
          var h = state.hits[i]
          // ★ 2026-12-10（1.5）：status 徽章 + 一行 facts（只取第 1 条；没有就不显示）。
          var badge = ''
          if (h.status && STATUS_TEXT[h.status]) {
            badge = '<span class="lm-stat ' + esc(h.status) + '">' + STATUS_TEXT[h.status] + '</span>'
          }
          var factLine = ''
          var f0 = h.facts && h.facts.length ? h.facts[0] : null
          if (f0) {
            var val = String(f0.value == null ? '' : f0.value)
            if (val.length > 30) val = val.slice(0, 30) + '…'
            factLine = '<div class="lm-mut">' + esc(f0.subject || '') + '·' + esc(f0.attribute || '') +
              ' = ' + esc(val) + (f0.date ? '（' + esc(String(f0.date).slice(0, 10)) + '）' : '') + '</div>'
          }
          html.push('<div class="lm-hit">[' + esc(h.source_date || '') + (h.task_type ? '·' + esc(h.task_type) : '') + '] ' +
            esc(h.summary || '') + badge + factLine + '</div>')
        }
      }

      html.push('<div class="lm-sec">操作</div>')
      // ★ 2026-10-16：这两个按钮是一对，排在最前面（用户要的"卸载 + 后面跟一个自动拉起"）。
      //   第一个按钮是**同一个位置的两个状态**：还有东西占显存时是「卸载模型」，
      //   卸干净之后变成「拉起模型」—— 这样即使自动拉起是关的，也总有手动回来的路，
      //   不会出现"点了卸载就再也回不来"。
      if (mc) {
        html.push('<div class="lm-row">' +
          '<button data-act="' + (mc.holds ? 'unload' : 'load') + '"' +
          (mc.holds ? '' : ' style="border-color:#3fb950;color:#3fb950"') + '>' +
          (mc.holds ? '卸载模型' : '拉起模型') + '</button>' +
          '<button data-act="autoload"' +
          (mc.autoload ? ' style="border-color:#3fb950;color:#3fb950"' : '') + '>' +
          (mc.autoload ? '● ' : '') + '需要时自动拉起：' + (mc.autoload ? '开' : '关') + '</button>' +
          '</div>')
      }
      html.push('<div class="lm-row">' +
        '<button data-act="refresh">刷新</button>' +
        '<button data-act="extract">温提炼</button>' +
        '<button data-act="reindex">重建知识库索引</button>' +
        '<button data-act="discipline-toggle">' + (r.discipline ? '关掉记忆纪律' : '打开记忆纪律') + '</button>' +
        '</div>')
    }

    card.innerHTML = html.join('')
    anchorCard()   // 按钮被拖到边上时，卡片改从另一侧展开

    // 事件绑定（每次重渲染都重绑，避免持有旧节点）
    var q = card.querySelector('input.lm-q')
    if (q) {
      q.addEventListener('input', function (e) { state.query = e.target.value })
      q.addEventListener('keydown', function (e) { if (e.key === 'Enter') search() })
    }
    Array.prototype.forEach.call(card.querySelectorAll('button[data-act]'), function (b) {
      b.addEventListener('click', function () {
        var a = b.getAttribute('data-act')
        if (a === 'refresh') refresh()
        else if (a === 'extract') act('extract')
        else if (a === 'reindex') act('reindex')
        else if (a === 'unload') act('unload', null, '正在卸载模型…')
        else if (a === 'load') act('load', null, '正在拉起模型…')
        else if (a === 'autoload') {
          act('autoload',
            { enabled: !(state.data && state.data.modelsCtl && state.data.modelsCtl.autoload) },
            '正在切换开关…')
        }
        else if (a === 'read-facets') loadFacets()
        else if (a === 'browse-class') loadBrowse(b.getAttribute('data-cls'), '')
        else if (a === 'browse-sub') loadBrowse(b.getAttribute('data-cls'), b.getAttribute('data-sub'))
        else if (a === 'clear-browse') { state.browse = null; render() }
        else if (a === 'mode') act('recall', { mode: b.getAttribute('data-mode') })
        else if (a === 'discipline-toggle') {
          act('discipline', { enabled: !(state.data && state.data.recall && state.data.recall.discipline) })
        }
      })
    })
  }

  toggle.addEventListener('click', function () {
    // 刚才那一下是"拖动"而不是"点击"时，不展开面板（见 pointerup 里的 suppressClick）
    if (suppressClick) return
    card.classList.toggle('open')
    if (card.classList.contains('open')) refresh()
    else render()
  })

  /**
   * 面板卡片贴在按钮的哪一侧：按钮在屏幕左半边就朝右展开，反之朝左 ——
   * 这样把按钮拖到边上时，卡片不会被推出屏幕。
   */
  function anchorCard () {
    if (sidebarMode) return
    var rect = root.getBoundingClientRect()
    var leftHalf = rect.left + rect.width / 2 < window.innerWidth / 2
    card.style.left = leftHalf ? '0' : 'auto'
    card.style.right = leftHalf ? 'auto' : '0'
  }

  // 打开时拉一次状态（让状态点在没点开前也有颜色）
  refresh()

  /* ==========================================================================
   * 侧栏入口（2026-11-05）
   * --------------------------------------------------------------------------
   * 用户要的位置是**左侧栏一级条目**（和「OCG 余量查询」并列），不是设置里的标签页。
   *
   * ⚠️ 这条路是**注入**，不是官方插槽：查过 `client-ui-settings` 的槽表，
   *    插件能注册的只有 settings 内部（trigger/header/action/section/plugins.tab/
   *    onboarding），**侧栏一级条目没有对应槽**（工作区 5 个插件里也没有一个注册过）。
   *    所以只能按文案找到那一行、克隆一个出来。代价：DSH 改结构就可能失效 ——
   *    **失效是"按钮不见了"，不会崩**；设置里那个官方「记忆」标签页仍在（兜底）。
   *
   * 结构上刻意只依赖**文字**（`OCG 余量查询`），不依赖 class 名（那是混淆过的）。
   * ========================================================================== */
  var SIDEBAR_ANCHOR_TEXT = 'OCG 余量查询'
  var SIDEBAR_LABEL = '记忆'
  var sidebarEntry = null

  /**
   * 从侧栏打开面板。
   *
   * ⚠️ 2026-11-05 修：第一版只加了 `.open`，结果**点了没反应** ——
   *    卡片是 `position:absolute`，定位基准是 `#ID` 那个 `fixed; right:18px; bottom:96px`
   *    的小盒子；胶囊一隐藏，盒子变成零尺寸，卡片就被算到屏幕外去了。
   *    现在改成 `position:fixed` + 屏幕居中，不再依赖那个盒子。
   */
  /**
   * 视觉 v2（2026-11-05）—— 照「OCG 余量查询」那种页面内弹层的质感：
   *   标题栏 + 分组卡片 + 底栏状态。只加样式与外壳结构，不动 render() 的数据逻辑。
   */
  function ensureV2Style () {
    if (document.getElementById(ID + '-style2')) return
    var s2 = document.createElement('style')
    s2.id = ID + '-style2'
    s2.textContent = [
      /* ★ 二级页面：铺满内容区，实心、无圆角、无投影 —— 像换了一页，不像弹窗 */
      '#' + ID + ' .lm-card.lm-page{position:fixed;left:0;right:0;top:0;bottom:0;' +
        'width:auto;max-width:none;margin:0;padding:26px 34px 40px;display:block;' +
        'overflow:auto;border:0;border-radius:0;box-shadow:none;' +
        'background:#16191d}',
      /* 页面标题 */
      '#' + ID + ' .lm-page h4{font-size:22px;font-weight:650;letter-spacing:.2px;' +
        'margin:0 0 2px;padding:0 0 14px;border-bottom:1px solid rgba(255,255,255,.08);' +
        'display:flex;align-items:center;justify-content:space-between}',
      /* 分组卡片 */
      '#' + ID + ' .lm-page .lm-sec{margin:22px 0 0;padding:16px 18px;border-radius:12px;' +
        'border:1px solid rgba(255,255,255,.08);background:rgba(255,255,255,.022)}',
      '#' + ID + ' .lm-page .lm-kv{display:grid;grid-template-columns:150px 1fr;' +
        'gap:10px 16px;white-space:pre-wrap;word-break:break-all}',
      '#' + ID + ' .lm-page .lm-k{color:#8b949e}',
      '#' + ID + ' .lm-page .lm-row{margin-top:14px;gap:8px}',
      '#' + ID + ' .lm-page .lm-row button,#' + ID + ' .lm-page .lm-row a{padding:6px 12px;' +
        'border-radius:8px;border:1px solid rgba(255,255,255,.16);background:rgba(255,255,255,.05);' +
        'color:#e6edf3;cursor:pointer;font-size:12px}',
      '#' + ID + ' .lm-page .lm-row button:hover{background:rgba(255,255,255,.13)}',
      '#' + ID + ' .lm-page input.lm-q{margin-top:10px;padding:8px 10px;border-radius:8px;' +
        'border:1px solid rgba(255,255,255,.16);background:rgba(0,0,0,.28);color:#e6edf3}',
      '#' + ID + ' .lm-page .lm-hit{margin:8px 0 0;padding:8px 10px;border-radius:8px;' +
        'background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.06)}',
      '#' + ID + ' .lm-page .lm-mut{color:#8b949e;font-size:12px}',
      /* 页头右侧的返回按钮 */
      '#' + ID + ' .lm-page .lm-back{font-size:12px;font-weight:400;color:#8b949e;' +
        'border:1px solid rgba(255,255,255,.16);background:transparent;border-radius:8px;' +
        'padding:5px 12px;cursor:pointer}',
      '#' + ID + ' .lm-page .lm-back:hover{color:#e6edf3;background:rgba(255,255,255,.08)}'
    ].join('\n')
    document.head.appendChild(s2)
  }

  /** 实测侧栏宽度：让页面从侧栏右边开始，换机器/换字号也不会错位。 */
  function sidebarWidth () {
    var el = sidebarEntry
    var box = el && el.parentElement ? el.parentElement : null
    if (box) {
      var r = box.getBoundingClientRect()
      if (r && r.right > 80) return Math.round(r.right)
    }
    return 264
  }

  /** 打开二级页面（铺满内容区，不是浮层）。 */
  function openFromSidebar () {
    ensureV2Style()
    sidebarMode = true
    var left = sidebarWidth()
    root.style.cssText = 'position:fixed;left:0;top:0;right:0;bottom:0;z-index:2147483000;' +
      'pointer-events:none;font:13px/1.6 system-ui,"Segoe UI",sans-serif;color:#e6edf3'
    card.style.cssText = ''
    card.classList.add('open', 'lm-page')
    card.style.left = left + 'px'
    card.style.pointerEvents = 'auto'
    refresh()
  }

  function closeFromSidebar () {
    sidebarMode = false
    card.classList.remove('lm-page', 'open')
    card.style.cssText = ''
    root.style.cssText = ''
    render()
  }

  /** 关闭键：固定贴右上。懒创建，避免被 render 的 innerHTML 冲掉。 */
  var closeBtn = null
  function ensureCloseBtn () {
    if (closeBtn && document.body.contains(closeBtn)) return closeBtn
    closeBtn = document.createElement('button')
    closeBtn.type = 'button'
    closeBtn.title = '关闭记忆面板（Esc）'
    closeBtn.textContent = '✕'
    closeBtn.setAttribute('data-libmem-close', '1')
    closeBtn.style.cssText = [
      'position:fixed', 'top:78px', 'right:30px', 'z-index:2147483002',
      'width:26px', 'height:26px', 'padding:0', 'border-radius:50%',
      'border:1px solid rgba(255,255,255,.18)', 'background:rgba(22,27,34,.96)',
      'color:#e6edf3', 'cursor:pointer', 'font-size:13px', 'line-height:1',
      'display:none'
    ].join(';')
    closeBtn.addEventListener('click', function (e) {
      e.preventDefault()
      e.stopPropagation()
      closeFromSidebar()
    })
    document.body.appendChild(closeBtn)
    return closeBtn
  }

  // Esc 关闭（不依赖按钮能不能点到）
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && card.classList.contains('open')) closeFromSidebar()
  })

  /** 找到「OCG 余量查询」那一行（按可见文字精确匹配）。 */
  function findSidebarAnchor () {
    var nodes = document.querySelectorAll('button, a, li, div[role="button"]')
    for (var i = 0; i < nodes.length; i++) {
      if ((nodes[i].textContent || '').trim() === SIDEBAR_ANCHOR_TEXT) return nodes[i]
    }
    return null
  }

  /**
   * 插一个「记忆」条目到它后面。
   *
   * ⚠️ 不再克隆那一行：克隆出来的节点没有 React 的 fiber，点击会被壳的手势吞掉
   *    （第一版就是"有是有了，点不动"）。这里自己造一个普通按钮，事件完全归我们。
   * 图标用**书页**（用户要求），内联 SVG，不依赖字体或图片资源。
   */
  function injectSidebarEntry () {
    if (sidebarEntry && document.body.contains(sidebarEntry)) return true
    var anchor = findSidebarAnchor()
    if (!anchor || !anchor.parentNode) return false

    var btn = document.createElement('button')
    btn.type = 'button'
    btn.setAttribute('data-libmem-sidebar', '1')
    btn.title = '记忆状态'
    btn.style.cssText = [
      'display:flex', 'align-items:center', 'gap:8px', 'width:100%',
      'padding:8px 10px', 'margin:0', 'border:0', 'border-radius:8px',
      'background:transparent', 'color:inherit', 'font:inherit',
      'text-align:left', 'cursor:pointer', 'line-height:1.4'
    ].join(';')
    btn.innerHTML =
      '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" ' +
      'style="flex:none;opacity:.9">' +
      '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>' +
      '<path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>' +
      '</svg><span>' + SIDEBAR_LABEL + '</span>'

    btn.addEventListener('mouseenter', function () { btn.style.background = 'rgba(255,255,255,.06)' })
    btn.addEventListener('mouseleave', function () { btn.style.background = 'transparent' })
    btn.addEventListener('click', function (e) {
      e.preventDefault()
      e.stopPropagation()
      if (card.classList.contains('open')) closeFromSidebar()
      else openFromSidebar()
    }, true)

    anchor.parentNode.insertBefore(btn, anchor.nextSibling)
    sidebarEntry = btn

    // 侧栏入口到位后，把左下角那个小胶囊收起来（它本来就是"没地方放"时的临时方案）
    if (toggle) toggle.style.display = 'none'
    return true
  }

  // React 重渲染会把这行冲掉 —— 盯着 DOM，掉了就补回去。
  var injectTries = 0
  function ensureSidebar () {
    if (injectSidebarEntry()) return
    if (++injectTries > 120) return          // 约 60 秒还没找到就放弃（不影响胶囊）
    setTimeout(ensureSidebar, 500)
  }
  // 2026-11-05：原生 settings.section 已能提供侧栏条目，DOM 注入这套停用。
  // 需要回滚就把 false 改回 true（注入逻辑本身保留着）。
  var ENABLE_DOM_SIDEBAR = false
  if (ENABLE_DOM_SIDEBAR) ensureSidebar()

  try {
    var mo = new MutationObserver(function () {
      if (!sidebarEntry || !document.body.contains(sidebarEntry)) {
        injectTries = 0
        ensureSidebar()
      }
      // 胶囊被重新显示时也再收一次（只在侧栏入口存在时）
      if (sidebarEntry && document.body.contains(sidebarEntry) && toggle &&
          toggle.style.display !== 'none') {
        toggle.style.display = 'none'
      }
    })
    mo.observe(document.body, { childList: true, subtree: true })
  } catch (err) { /* 观察失败就只靠首次注入 */ }
})()
