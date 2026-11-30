/* ==========================================================================
   [D2] app.js — 全部交互（IIFE，零依赖、零网络请求）
   --------------------------------------------------------------------------
   实现顺序（对应下面的分区编号）：
     [A1] 工具函数 esc / icon / toast
     [A2] 二级菜单：VIEWS 表 → switchView() → 高亮 + 显隐 + 面包屑 + hash
     [A3] 主题：applyTheme() 只改 <html data-theme>，图标与 localStorage 同步
     [A4] 抽屉 / 刷新 / 复制路径
     [A5] 检索：关键词切分 → 本地过滤 → 高亮 → 渲染命中卡
     [A6] 馆藏：activeCat / activeSub 两个状态 → 重绘类目条与条目列表
     [A7] 设置：档位卡选中、开关、演示按钮（只弹 toast，不执行副作用）
     [A8] 快捷键 Ctrl+K / Esc，末尾统一初始化

   状态只有 4 个：current（当前页）、theme（存在 DOM 属性上）、
                activeCat（一级类索引）、activeSub（二级类名）。
   没有框架、没有虚拟 DOM：状态变化 = 改 DOM 属性 / 重绘对应容器的 innerHTML。
   跨技术栈时把它们换成组件 state，渲染函数换成列表 map，事件绑定换成回调，
   逻辑顺序完全不用变。

   事件清单：
     点击 .subnav-item / hashchange → 切页；点击 #btn-theme → 切主题
     #btn-search / 输入框回车 / .suggest → 检索；Ctrl+K → 跳检索并聚焦
     .cat-row → 换一级类；.sub-chips button → 换二级类
     .mode-card → 选中档位；.switch → 翻转 aria-checked
     [data-demo] → 只弹提示；#btn-notes / 遮罩 / Esc → 抽屉开关
   ========================================================================== */
;(function () {
  'use strict'

  var M = window.LIBMEM_MOCK
  var $ = function (sel, root) { return (root || document).querySelector(sel) }
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)) }

  function esc (s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    })
  }
  function icon (id, size) {
    return '<svg width="' + (size || 15) + '" height="' + (size || 15) + '" style="fill:none;stroke:currentColor;stroke-width:1.7"><use href="#' + id + '"/></svg>'
  }

  /* [A1] 工具：HTML 转义 / 图标片段 / toast */
  var toastTimer
  function toast (msg) {
    var el = $('#toast')
    el.textContent = msg
    el.classList.add('is-on')
    clearTimeout(toastTimer)
    toastTimer = setTimeout(function () { el.classList.remove('is-on') }, 2200)
  }

  /* [A2] 二级菜单切页 */
  var VIEWS = {
    overview: '总览', search: '检索', catalog: '馆藏',
    runtime: '运行', settings: '设置'
  }
  var current = 'overview'

  function switchView (name, fromHash) {
    if (!VIEWS[name]) name = 'overview'
    current = name
    $$('#subnav .subnav-item').forEach(function (b) {
      b.classList.toggle('is-active', b.dataset.view === name)
    })
    $$('.pane').forEach(function (p) {
      p.hidden = p.id !== 'pane-' + name
    })
    $('#crumb-current').textContent = VIEWS[name]
    $('#view').scrollTop = 0
    if (!fromHash) history.replaceState(null, '', '#' + name)
  }

  $$('#subnav .subnav-item').forEach(function (b) {
    b.addEventListener('click', function () { switchView(b.dataset.view) })
  })
  window.addEventListener('hashchange', function () {
    switchView(location.hash.replace('#', ''), true)
  })

  /* [A3] 深浅主题 */
  var themeBtn = $('#btn-theme')
  function applyTheme (t) {
    document.documentElement.setAttribute('data-theme', t)
    var id = t === 'dark' ? 'i-sun' : 'i-moon'
    themeBtn.innerHTML = '<svg width="15" height="15" style="fill:none;stroke:currentColor;stroke-width:1.8"><use href="#' + id + '"/></svg>'
    themeBtn.title = t === 'dark' ? '切换到浅色主题' : '切换到深色主题'
    try { localStorage.setItem('libmem-preview-theme', t) } catch (e) {}
  }
  var saved = 'dark'
  try { saved = localStorage.getItem('libmem-preview-theme') || 'dark' } catch (e) {}
  /* 也支持 ?theme=light 直达，方便对比两套配色 */
  var forced = new URLSearchParams(location.search).get('theme')
  applyTheme(forced === 'light' || forced === 'dark' ? forced : saved)
  themeBtn.addEventListener('click', function () {
    applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark')
  })

  /* [A4] 抽屉 / 刷新 / 复制路径 */
  var drawer = $('#drawer')
  var mask = $('#drawer-mask')
  function setDrawer (open) {
    drawer.classList.toggle('is-open', open)
    mask.classList.toggle('is-open', open)
    $('#btn-notes').classList.toggle('is-on', open)
  }
  $('#btn-notes').addEventListener('click', function () { setDrawer(!drawer.classList.contains('is-open')) })
  $('#btn-drawer-close').addEventListener('click', function () { setDrawer(false) })
  mask.addEventListener('click', function () { setDrawer(false) })


  function nowText () {
    var d = new Date()
    var p = function (n) { return String(n).padStart(2, '0') }
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds())
  }
  $('#btn-refresh').addEventListener('click', function () {
    var b = this
    $('#stamp').textContent = '上次更新 ' + nowText()
    b.classList.add('spin')
    setTimeout(function () { b.classList.remove('spin') }, 600)
    toast('已刷新（演示：示例数据不会变化）')
  })

  $('#btn-copy').addEventListener('click', function () {
    var text = $('#data-path').textContent
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { toast('已复制数据路径') }, function () { toast('复制失败，请手动选中') })
    } else {
      toast('当前环境不支持剪贴板，请手动选中')
    }
  })

  /* [A5] 检索：过滤 + 高亮 + 命中卡 */
  var searchInput = $('#search-input')
  var hitList = $('#hit-list')
  var hitEmpty = $('#hit-empty')

  function markText (text, words) {
    var out = esc(text)
    words.forEach(function (w) {
      if (!w) return
      var safe = esc(w).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      try {
        out = out.replace(new RegExp('(' + safe + ')', 'gi'), '<mark>$1</mark>')
      } catch (e) {}
    })
    return out
  }

  function renderHits (q) {
    var words = String(q || '').trim().split(/\s+/).filter(Boolean)
    var hits
    if (!words.length) {
      hits = M.HITS.slice(0, 3)
    } else {
      var lower = words.map(function (w) { return w.toLowerCase() })
      hits = M.HITS.filter(function (h) {
        var hay = (h.text + ' ' + h.keywords.join(' ')).toLowerCase()
        return lower.some(function (w) { return hay.indexOf(w) >= 0 })
      })
    }
    $('#hit-count').textContent = hits.length
    hitEmpty.hidden = hits.length > 0
    hitList.innerHTML = hits.map(function (h) {
      return '<article class="hit">' +
        '<div>' +
          '<div class="hit-meta">' +
            '<span class="date">' + esc(h.date) + '</span>' +
            '<span class="chip">' + esc(h.source) + '</span>' +
            '<span class="chip blue">' + esc(h.type) + '</span>' +
          '</div>' +
          '<div class="hit-text">' + markText(h.text, words) + '</div>' +
          '<div class="hit-foot">' + icon('i-book', 12) + ' 出处 <span class="u-mono">' + esc(h.ref) + '</span></div>' +
        '</div>' +
        '<div class="hit-score">' +
          '<div class="num">' + h.score.toFixed(2) + '</div>' +
          '<div class="cap">相关度</div>' +
          '<div class="bar"><i style="width:' + Math.round(h.score * 100) + '%"></i></div>' +
        '</div>' +
      '</article>'
    }).join('')
  }

  function doSearch () { renderHits(searchInput.value) }
  $('#btn-search').addEventListener('click', doSearch)
  searchInput.addEventListener('keydown', function (e) { if (e.key === 'Enter') doSearch() })
  $$('.suggest button').forEach(function (b) {
    b.addEventListener('click', function () {
      searchInput.value = b.dataset.q
      doSearch()
      searchInput.focus()
    })
  })

  /* [A6] 馆藏：一级类 / 二级类联动 */
  var activeCat = 0
  var activeSub = '全部'
  var maxCount = Math.max.apply(null, M.CATEGORIES.map(function (c) { return c.count }))

  function renderCatList () {
    $('#cat-list').innerHTML = M.CATEGORIES.map(function (c, i) {
      return '<button class="cat-row' + (i === activeCat ? ' is-active' : '') + '" data-cat="' + i + '">' +
        '<span>' + esc(c.name) + '</span>' +
        '<span class="bar"><i style="width:' + Math.round(c.count / maxCount * 100) + '%"></i></span>' +
        '<span class="n">' + c.count + '</span>' +
      '</button>'
    }).join('')
    $$('#cat-list .cat-row').forEach(function (b) {
      b.addEventListener('click', function () {
        activeCat = Number(b.dataset.cat)
        activeSub = '全部'
        renderCatList()
        renderEntries()
      })
    })
  }

  function renderEntries () {
    var c = M.CATEGORIES[activeCat]
    $('#cat-title').textContent = c.name
    $('#cat-count').textContent = c.count + ' 条'
    $('#sub-chips').innerHTML = ['全部'].concat(c.subs).map(function (s) {
      return '<button data-sub="' + esc(s) + '"' + (s === activeSub ? ' class="is-active"' : '') + '>' + esc(s) + '</button>'
    }).join('')
    $$('#sub-chips button').forEach(function (b) {
      b.addEventListener('click', function () {
        activeSub = b.dataset.sub
        renderEntries()
      })
    })
    var list = c.entries.filter(function (e) { return activeSub === '全部' || e.sub === activeSub })
    $('#entry-list').innerHTML = list.length
      ? list.map(function (e) {
          return '<div class="entry">' +
            '<div class="e-date">' + esc(e.date) + '</div>' +
            '<div class="e-body">' +
              '<div class="e-text">' + esc(e.text) + '</div>' +
              '<div class="e-tags"><span class="tag">' + esc(e.sub) + '</span><span class="tag">' + esc(e.type) + '</span></div>' +
            '</div>' +
          '</div>'
        }).join('')
      : '<div class="empty" style="padding:22px">这个二级类下暂时没有条目</div>'
  }

  /* [A7] 设置：档位卡 / 开关 / 演示按钮 */
  function renderModes () {
    $('#mode-grid').innerHTML = M.MODES.map(function (m) {
      return '<button class="mode-card' + (m.key === 'smart' ? ' is-active' : '') + '" data-mode="' + m.key + '">' +
        '<span class="m-check"></span>' +
        '<div class="m-top">' + esc(m.label) + ' <span class="m-key">' + esc(m.key) + '</span></div>' +
        '<div class="m-hint">' + esc(m.hint) + '</div>' +
      '</button>'
    }).join('')
    $$('#mode-grid .mode-card').forEach(function (b) {
      b.addEventListener('click', function () {
        $$('#mode-grid .mode-card').forEach(function (x) { x.classList.remove('is-active') })
        b.classList.add('is-active')
        var chip = $('#pane-settings .card-head .chip.accent')
        if (chip) chip.textContent = '当前 ' + b.dataset.mode
        toast('切换到 ' + b.dataset.mode + '（演示：不写回配置）')
      })
    })
  }

  $$('.switch').forEach(function (s) {
    s.addEventListener('click', function () {
      var on = s.getAttribute('aria-checked') === 'true'
      s.setAttribute('aria-checked', on ? 'false' : 'true')
      toast((s.getAttribute('aria-label') || '开关') + '已' + (on ? '关闭' : '打开') + '（演示）')
    })
  })

  $$('[data-demo]').forEach(function (b) {
    b.addEventListener('click', function () { toast('「' + b.dataset.demo + '」仅演示，不会真的执行') })
  })

  /* [A8] 快捷键 + 启动初始化 */
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      if (drawer.classList.contains('is-open')) { setDrawer(false); return }
      if (document.activeElement === searchInput) searchInput.blur()
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault()
      switchView('search')
      searchInput.focus()
    }
  })


  renderHits('')
  renderCatList()
  renderEntries()
  renderModes()
  switchView(location.hash.replace('#', '') || 'overview', true)
})()
