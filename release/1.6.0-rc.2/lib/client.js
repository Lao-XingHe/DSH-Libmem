/**
 * dsh-libmem —— 界面入口（浏览器脚本）
 * ============================================================================
 * 「记忆」二级页面：照 `_design-preview/` 的效果稿还原（LibMem v1.4 骨架 +
 * 1.5 索引层只读展示：facts / status / 原文指针 / FTS 健康）。
 *
 * ★ 2026-12-11（1.6 前台二级菜单调整，本文件是 1.6 的替换件，不改生产）：
 *   菜单 7 页 = 总览 / 检索 / **状态（新增）** / 条目 / 馆藏 / 知识库 / 设置。
 *   「运行」不再占一级菜单：组件与路由**保留**（pages.runtime 仍可渲染），
 *   入口挪进「设置」页的「运行」区块。状态页是**最小只读版**，不写入任何数据。
 *
 * 结构（与效果稿的对应关系）：
 *   [C4] 页头（标题 / 版本徽章 / 服务状态 / 副标题）
 *   [C5] 纵向二级菜单：总览 / 检索 / 状态 / 条目 / 馆藏 / 知识库 / 设置
 *   [C6] 内容区：七个 pane 条件渲染，单页独立滚动（另保留 runtime 路由）
 *
 * 官方插槽契约（照 @verneuil/dsh-opencode-go-usage）：
 *   · sidebar.panellist —— 侧栏那一行（组件只画图标，文字由 label 给）
 *   · main（key = 侧栏行 id）—— 整页面板
 *
 * ★ 数据一律来自真实接口，不用示例值：
 *   GET  /libmem/status             服务 / 模型 / 自动回忆 / 写入侧
 *   GET  /libmem/facets             馆藏分布（类目 / 二级类 / 月份 / 高频词）
 *   GET  /libmem/search?q=          试搜（记忆；已合并 status/facts/原文指针）
 *   GET  /libmem/entry?id=          单条索引层数据（facts / status / ref）
 *   GET  /libmem/index-status       索引层体检（facts 覆盖 / 状态行边 / FTS 孤儿）
 *   GET  /libmem/flags              1.5 开关（值 + 来源 + loaded/missing）
 *   POST /libmem/action             facets / browse / recall / discipline /
 *                                   autoload / unload / load / extract / reindex /
 *                                   rebuild_fts（默认 dry-run）/
 *                                   set_feature（白名单 5 键，写前备份，需重启桥）
 *   ★ 没有真实时序数据的地方（如 24h 曲线）宁可不画，也不编造。
 *
 * 主题：设计令牌定义在 `.lm-root` 上，派生自效果稿的深色值；可手动切浅色，
 *      不依赖宿主变量（宿主未提供稳定的主题令牌）。
 * ============================================================================
 */

(function () {
  if (typeof window === 'undefined' || !window.__ModuleLoader__ ||
      typeof window.__ModuleLoader__.load !== 'function') {
    return
  }

  window.__ModuleLoader__.load({
    id: 'dsh-libmem',
    factory: function (require) {
      var module = { exports: {} }
      var exports = module.exports
      Object.defineProperty(exports, Symbol.toStringTag, { value: 'Module' })

      var React = null
      try {
        var seed = require('react')
        React = seed && seed.default ? seed.default : seed
      } catch (err) {
        React = null
      }

      var h = function () { return React.createElement.apply(React, arguments) }

      var SLOT_ROW = 'sidebar.panellist'
      var SLOT_PAGE = 'main'
      /** ★ 2026-12-01：会话输入区 —— 记忆总开关的日常操作面。 */
      var SLOT_DOCK = 'conversation.composer.dock'
      var TAB_ID = 'libmem'
      var TAB_ORDER = 31

      // ---------------------------------------------------------------- 样式
      // 全部类名带 lm- 前缀，变量挂在 .lm-root 上，避免污染宿主。
      var CSS = `
.lm-root{
  --lm-bg:#0d1116;--lm-stage:#0f141a;--lm-surface:#161c23;--lm-surface-2:#1b222b;
  --lm-surface-3:#222b35;--lm-surface-h:#202933;
  --lm-line:rgba(255,255,255,.075);--lm-line-2:rgba(255,255,255,.15);
  --lm-text:#e9eef4;--lm-text-2:#9ba7b4;--lm-text-3:#6d7a88;
  --lm-accent:#63d6bd;--lm-accent-rgb:99,214,189;--lm-accent-soft:rgba(99,214,189,.12);
  --lm-accent-line:rgba(99,214,189,.38);--lm-accent-ink:#0b1b18;
  --lm-blue:#84a9ff;--lm-blue-rgb:132,169,255;--lm-amber:#e7b87b;--lm-amber-rgb:231,184,123;
  --lm-red:#f28185;--lm-red-rgb:242,129,133;--lm-ok:#5fd39c;--lm-ok-rgb:95,211,156;
  --lm-radius:14px;--lm-radius-sm:10px;
  --lm-mono:"Cascadia Code","JetBrains Mono",Consolas,"SFMono-Regular",monospace;
  --lm-shadow-sm:0 2px 10px rgba(0,0,0,.22);
  --lm-shadow:0 14px 40px rgba(0,0,0,.34);
  font:13px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  font-variant-numeric:tabular-nums;
  color:var(--lm-text);background:var(--lm-stage);
  display:flex;flex-direction:column;height:100%;min-height:560px;overflow:hidden;
}
.lm-root[data-lm-theme="light"]{
  --lm-bg:#eef1f5;--lm-stage:#f5f7fa;--lm-surface:#fff;--lm-surface-2:#f6f8fa;
  --lm-surface-3:#edf1f5;--lm-surface-h:#eef3f6;
  --lm-line:rgba(20,32,48,.09);--lm-line-2:rgba(20,32,48,.17);
  --lm-text:#1a2531;--lm-text-2:#5b6878;--lm-text-3:#8693a2;
  --lm-accent:#0e8c78;--lm-accent-rgb:14,140,120;--lm-accent-soft:rgba(14,140,120,.09);
  --lm-accent-line:rgba(14,140,120,.32);--lm-accent-ink:#fff;
  --lm-blue:#3b67d8;--lm-blue-rgb:59,103,216;--lm-amber:#b67b22;--lm-amber-rgb:182,123,34;
  --lm-red:#cf4f55;--lm-red-rgb:207,79,85;--lm-ok:#17875c;--lm-ok-rgb:23,135,92;
  --lm-shadow-sm:0 2px 10px rgba(24,40,60,.07);--lm-shadow:0 16px 40px rgba(24,40,60,.13);
}
.lm-root *,.lm-root *::before,.lm-root *::after{box-sizing:border-box}
.lm-root button{font:inherit;color:inherit;cursor:pointer}
.lm-root input{font:inherit;color:inherit}
.lm-root svg{display:block}
.lm-root ::selection{background:rgba(var(--lm-accent-rgb),.28)}
.lm-topbar{height:46px;flex:0 0 auto;display:flex;align-items:center;justify-content:space-between;
  padding:0 30px;border-bottom:1px solid var(--lm-line)}
.lm-crumbs{display:flex;align-items:center;gap:8px;color:var(--lm-text-3);font-size:12px}
.lm-crumbs strong{color:var(--lm-text-2);font-weight:550}
.lm-crumbs .sep{opacity:.5}
.lm-top-actions{display:flex;align-items:center;gap:8px}
.lm-icon-btn{width:30px;height:30px;display:grid;place-items:center;border:1px solid var(--lm-line);
  border-radius:9px;background:var(--lm-surface);color:var(--lm-text-2)}
.lm-icon-btn:hover{color:var(--lm-text);border-color:var(--lm-line-2);background:var(--lm-surface-2)}
.lm-icon-btn.is-on{color:var(--lm-accent);border-color:var(--lm-accent-line);background:var(--lm-accent-soft)}
/* ★ 2026-12-01：顶栏「记忆 开/关」——绿=在用，红=已关闭（不检索、不写入） */
.lm-memory-btn{display:inline-flex;align-items:center;gap:7px;padding:6px 12px;cursor:pointer;
  border:1px solid rgba(var(--lm-ok-rgb),.3);border-radius:999px;
  background:rgba(var(--lm-ok-rgb),.08);color:var(--lm-ok);font-size:12px;font-weight:550;
  transition:background .15s ease,border-color .15s ease}
.lm-memory-btn:hover{background:rgba(var(--lm-ok-rgb),.15)}
.lm-memory-btn.is-off{border-color:rgba(var(--lm-red-rgb),.32);
  background:rgba(var(--lm-red-rgb),.08);color:var(--lm-red)}
.lm-memory-btn.is-off:hover{background:rgba(var(--lm-red-rgb),.15)}
/* 关闭时压在页头下面的一条横幅：不指望用户每次都抬头看顶栏那个小按钮 */
.lm-pause-banner{display:flex;align-items:center;gap:9px;margin:10px 0 0;
  padding:9px 13px;border:1px solid rgba(var(--lm-red-rgb),.32);border-radius:var(--lm-radius-sm);
  background:rgba(var(--lm-red-rgb),.07);color:var(--lm-red);font-size:12px}
.lm-page-head{flex:0 0 auto;padding:22px 34px 0}
.lm-head-line{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.lm-page-head h1{margin:0;font-size:25px;font-weight:680;letter-spacing:-.4px}
.lm-badge{padding:3px 9px;border:1px solid var(--lm-line-2);border-radius:999px;
  background:var(--lm-surface);color:var(--lm-text-2);font-size:11px;font-family:var(--lm-mono)}
.lm-head-sub{margin:5px 0 0;color:var(--lm-text-2);font-size:12.5px}
.lm-head-sub em{font-style:normal;color:var(--lm-text-3)}
.lm-health{margin-left:auto;display:flex;align-items:center;gap:7px;padding:5px 12px;
  border:1px solid rgba(var(--lm-ok-rgb),.28);border-radius:999px;
  background:rgba(var(--lm-ok-rgb),.08);color:var(--lm-ok);font-size:12px;font-weight:550}
.lm-health.is-down{border-color:rgba(var(--lm-red-rgb),.3);background:rgba(var(--lm-red-rgb),.07);color:var(--lm-red)}
.lm-body{flex:1 1 auto;min-height:0;display:grid;grid-template-columns:198px minmax(0,1fr);
  grid-template-rows:minmax(0,1fr);gap:26px;padding:18px 34px 0}
.lm-subnav{min-height:0;overflow:auto;padding-right:4px}
.lm-subnav-title{padding:4px 10px 10px;color:var(--lm-text-3);font-size:10.5px;
  letter-spacing:1.4px;text-transform:uppercase}
.lm-subnav-list{display:grid;gap:3px}
.lm-subnav-item{position:relative;display:flex;align-items:center;gap:11px;width:100%;
  padding:9px 11px;border:1px solid transparent;border-radius:10px;background:transparent;
  color:var(--lm-text-2);text-align:left;font-size:13px}
.lm-subnav-item .ico{flex:0 0 auto;opacity:.8}
.lm-subnav-item .lbl{flex:1 1 auto}
.lm-subnav-item .cnt{font-size:11px;color:var(--lm-text-3);font-family:var(--lm-mono)}
.lm-subnav-item:hover{background:var(--lm-surface);color:var(--lm-text)}
.lm-subnav-item.is-active{background:linear-gradient(100deg,var(--lm-accent-soft),transparent 92%);
  border-color:var(--lm-accent-line);color:var(--lm-text);font-weight:600}
.lm-subnav-item.is-active::before{content:"";position:absolute;left:-1px;top:9px;bottom:9px;
  width:3px;border-radius:3px;background:var(--lm-accent)}
.lm-subnav-item.is-active .ico,.lm-subnav-item.is-active .cnt{color:var(--lm-accent);opacity:1}
.lm-subnav-note{margin-top:22px;padding:12px;border:1px solid var(--lm-line);
  border-radius:var(--lm-radius-sm);background:var(--lm-surface)}
.lm-subnav-note .k{font-size:10.5px;color:var(--lm-text-3);letter-spacing:.6px}
.lm-subnav-note .v{font-size:12px;color:var(--lm-text-2);margin-top:5px;line-height:1.55}
.lm-view{min-height:0;overflow:auto;padding:0 4px 26px 0}
.lm-view-inner{max-width:1080px}
.lm-foot{flex:0 0 auto;display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:8px 34px;border-top:1px solid var(--lm-line);color:var(--lm-text-3);font-size:11.5px}
.lm-section-label{display:flex;align-items:center;gap:8px;margin:20px 0 12px;
  color:var(--lm-text-3);font-size:11px;letter-spacing:1px;text-transform:uppercase}
.lm-section-label:first-child{margin-top:0}
.lm-section-label::after{content:"";flex:1 1 auto;height:1px;background:var(--lm-line)}
.lm-card{position:relative;border:1px solid var(--lm-line);border-radius:var(--lm-radius);
  background:var(--lm-surface);padding:18px 20px;box-shadow:var(--lm-shadow-sm);overflow:hidden}
.lm-card-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:16px}
.lm-card-title{display:flex;align-items:center;gap:9px;font-size:13.5px;font-weight:620}
.lm-card-title .ico{color:var(--lm-accent)}
.lm-card-hint{color:var(--lm-text-3);font-size:11.5px}
.lm-card-foot{margin-top:14px;padding-top:12px;border-top:1px solid var(--lm-line);
  color:var(--lm-text-3);font-size:11.5px}
.lm-grid{display:grid;gap:14px}
.lm-grid-2{grid-template-columns:repeat(2,minmax(0,1fr))}
.lm-grid-3{grid-template-columns:repeat(3,minmax(0,1fr))}
.lm-grid-4{grid-template-columns:repeat(4,minmax(0,1fr))}
.lm-kpi{position:relative;border:1px solid var(--lm-line);border-radius:var(--lm-radius);
  background:linear-gradient(160deg,var(--lm-surface-2),var(--lm-surface) 62%);padding:15px 16px 14px;overflow:hidden}
.lm-kpi .kpi-label{display:flex;align-items:center;gap:7px;color:var(--lm-text-3);font-size:11.5px}
.lm-kpi .kpi-value{margin-top:9px;font-size:27px;font-weight:660;letter-spacing:-.8px;line-height:1.15}
.lm-kpi .kpi-value small{font-size:13px;font-weight:500;color:var(--lm-text-2);margin-left:3px}
.lm-kpi .kpi-sub{margin-top:6px;color:var(--lm-text-3);font-size:11.5px}
.lm-kpi .kpi-sub b{color:var(--lm-text-2);font-weight:550}
.lm-kpi.is-ok .kpi-value{color:var(--lm-ok)}
.lm-kpi.is-accent .kpi-value{color:var(--lm-accent)}
.lm-bar{height:5px;border-radius:999px;background:var(--lm-surface-3);overflow:hidden}
.lm-bar>i{display:block;height:100%;border-radius:inherit;
  background:linear-gradient(90deg,var(--lm-accent),rgba(var(--lm-accent-rgb),.45))}
.lm-bar.is-blue>i{background:linear-gradient(90deg,var(--lm-blue),rgba(var(--lm-blue-rgb),.45))}
.lm-bar.is-ok>i{background:linear-gradient(90deg,var(--lm-ok),rgba(var(--lm-ok-rgb),.45))}
.lm-dot{width:7px;height:7px;border-radius:50%;display:inline-block;flex:0 0 auto}
.lm-dot.ok{background:var(--lm-ok);box-shadow:0 0 0 3px rgba(var(--lm-ok-rgb),.13)}
.lm-dot.bad{background:var(--lm-red);box-shadow:0 0 0 3px rgba(var(--lm-red-rgb),.13)}
.lm-dot.off{background:var(--lm-text-3)}
.lm-dot.pulse{animation:lm-pulse 2.4s ease-in-out infinite}
@keyframes lm-pulse{0%,100%{opacity:1}50%{opacity:.45}}
.lm-chip{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;
  border:1px solid var(--lm-line-2);border-radius:999px;background:var(--lm-surface-2);
  color:var(--lm-text-2);font-size:11.5px;white-space:nowrap}
.lm-chip.accent{color:var(--lm-accent);border-color:var(--lm-accent-line);background:var(--lm-accent-soft)}
.lm-chip.ok{color:var(--lm-ok);border-color:rgba(var(--lm-ok-rgb),.3);background:rgba(var(--lm-ok-rgb),.08)}
.lm-chip.amber{color:var(--lm-amber);border-color:rgba(var(--lm-amber-rgb),.3);background:rgba(var(--lm-amber-rgb),.08)}
.lm-chip.blue{color:var(--lm-blue);border-color:rgba(var(--lm-blue-rgb),.3);background:rgba(var(--lm-blue-rgb),.08)}
.lm-chip.mono{font-family:var(--lm-mono);font-size:11px}
.lm-btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;padding:7px 13px;
  border:1px solid var(--lm-line-2);border-radius:9px;background:var(--lm-surface-2);
  color:var(--lm-text);font-size:12.5px;transition:background .15s ease,border-color .15s ease}
.lm-btn:hover{background:var(--lm-surface-h)}
.lm-btn:active{transform:translateY(1px)}
.lm-btn.primary{background:var(--lm-accent);color:var(--lm-accent-ink);border-color:transparent;font-weight:600}
.lm-btn.ghost{background:transparent;border-color:var(--lm-line);color:var(--lm-text-2)}
.lm-btn.danger{color:var(--lm-red);border-color:rgba(var(--lm-red-rgb),.3);background:rgba(var(--lm-red-rgb),.06)}
.lm-btn.sm{padding:5px 10px;font-size:11.5px}
.lm-btn:disabled{opacity:.45;cursor:not-allowed}
.lm-btn-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.lm-spin svg{animation:lm-spin .6s ease}
@keyframes lm-spin{to{transform:rotate(360deg)}}
.lm-kv{display:grid;grid-template-columns:118px minmax(0,1fr);gap:0 16px}
.lm-kv>div{padding:8px 0;border-top:1px solid var(--lm-line);font-size:12.5px}
.lm-kv>div:nth-child(-n+2){border-top:0}
.lm-kv .k{color:var(--lm-text-3)}
.lm-kv .v{color:var(--lm-text);word-break:break-all}
.lm-kv .v.mono{font-family:var(--lm-mono);font-size:11.5px;color:var(--lm-text-2)}
.lm-switch{position:relative;width:38px;height:21px;flex:0 0 auto;border:1px solid var(--lm-line-2);
  border-radius:999px;background:var(--lm-surface-3);padding:0}
.lm-switch::after{content:"";position:absolute;top:2px;left:2px;width:15px;height:15px;border-radius:50%;
  background:var(--lm-text-2);transition:transform .18s ease,background .18s ease}
.lm-switch[aria-checked="true"]{background:var(--lm-accent-soft);border-color:var(--lm-accent-line)}
.lm-switch[aria-checked="true"]::after{transform:translateX(17px);background:var(--lm-accent)}
.lm-setting-row{display:flex;align-items:center;justify-content:space-between;gap:18px;
  padding:13px 0;border-top:1px solid var(--lm-line)}
.lm-setting-row:first-of-type{border-top:0}
.lm-setting-row .s-title{font-size:13px;font-weight:550}
.lm-setting-row .s-desc{color:var(--lm-text-3);font-size:11.8px;margin-top:3px;line-height:1.6}
/* ★ 2026-12-10（1.5 简化）：实验项灰态 / 行尾状态 / 默认收起的高级信息 */
.lm-setting-row.is-locked{cursor:not-allowed;opacity:.5}
.lm-setting-row.is-off .s-title{color:var(--lm-text-2)}
.lm-row-end{display:flex;align-items:center;gap:10px;flex:0 0 auto}
.lm-switch:disabled{opacity:.38;cursor:not-allowed}
.lm-status-hero{display:flex;align-items:center;gap:13px;padding:16px 20px;
  border:1px solid var(--lm-line);border-radius:var(--lm-radius);
  background:linear-gradient(160deg,var(--lm-surface-2),var(--lm-surface) 68%);
  box-shadow:var(--lm-shadow-sm)}
.lm-status-hero .sh-main{min-width:0;flex:1 1 auto}
.lm-status-hero .sh-title{font-size:16px;font-weight:650;letter-spacing:-.2px}
.lm-status-hero .sh-sub{color:var(--lm-text-2);font-size:12px;margin-top:3px;line-height:1.6}
.lm-status-hero .sh-stamp{color:var(--lm-text-3);font-size:11px;font-family:var(--lm-mono);flex:0 0 auto}
.lm-status-hero.is-ok .sh-title{color:var(--lm-ok)}
.lm-status-hero.is-amber .sh-title{color:var(--lm-amber)}
.lm-status-hero.is-bad .sh-title{color:var(--lm-red)}
.lm-gloss{color:var(--lm-text-3);font-size:11.5px;line-height:1.7;margin:0 2px 14px}
.lm-adv{margin-top:4px;border:1px solid var(--lm-line);border-radius:var(--lm-radius);
  background:var(--lm-surface);overflow:hidden}
.lm-adv>summary{list-style:none;cursor:pointer;padding:12px 16px;color:var(--lm-text-2);
  font-size:12.5px;user-select:none;display:flex;align-items:center;gap:8px}
.lm-adv>summary::-webkit-details-marker{display:none}
.lm-adv>summary::before{content:"▸";color:var(--lm-text-3);font-size:11px;transition:transform .15s ease}
.lm-adv[open]>summary::before{content:"▾"}
.lm-adv>summary:hover{color:var(--lm-text);background:var(--lm-surface-2)}
.lm-adv-body{padding:2px 16px 16px;border-top:1px solid var(--lm-line)}
.lm-adv-body>.lm-card{margin-top:14px;box-shadow:none;background:var(--lm-surface-2)}
.lm-funnel{display:flex;align-items:stretch;gap:0}
.lm-funnel-step{flex:1 1 0;min-width:0;padding:2px 14px;border-right:1px solid var(--lm-line)}
.lm-funnel-step:first-child{padding-left:0}
.lm-funnel-step:last-child{border-right:0}
.lm-funnel-step .f-label{color:var(--lm-text-3);font-size:11.5px}
.lm-funnel-step .f-value{margin-top:4px;font-size:24px;font-weight:650;letter-spacing:-.5px}
.lm-funnel-step .f-value.muted{color:var(--lm-text-3)}
.lm-funnel-step .f-value.accent{color:var(--lm-accent)}
.lm-funnel-step .f-value.blue{color:var(--lm-blue)}
.lm-funnel-step .f-sub{color:var(--lm-text-3);font-size:10.5px;margin-top:2px}
.lm-timeline{position:relative;padding-left:20px}
.lm-timeline::before{content:"";position:absolute;left:5px;top:6px;bottom:6px;width:1px;background:var(--lm-line-2)}
.lm-tl-item{position:relative;padding:0 0 16px}
.lm-tl-item:last-child{padding-bottom:0}
.lm-tl-item .tl-dot{position:absolute;left:-19px;top:5px;width:9px;height:9px;border-radius:50%;
  background:var(--lm-surface-3);border:2px solid var(--lm-text-3)}
.lm-tl-item.is-active .tl-dot{background:var(--lm-accent);border-color:var(--lm-accent);
  box-shadow:0 0 0 4px var(--lm-accent-soft)}
.lm-tl-item .tl-time{color:var(--lm-text-3);font-size:11px;font-family:var(--lm-mono)}
.lm-tl-item .tl-main{margin-top:3px;font-size:12.8px}
.lm-quote{margin-top:12px;padding:11px 13px;border-left:2px solid var(--lm-accent-line);
  border-radius:0 8px 8px 0;background:var(--lm-surface-2);color:var(--lm-text-2);font-size:12.3px;line-height:1.7}
.lm-quote .q-label{display:block;color:var(--lm-text-3);font-size:10.5px;margin-bottom:4px}
.lm-chain{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.lm-chain-node{padding:10px 11px;border:1px solid var(--lm-line);border-radius:10px;background:var(--lm-surface-2)}
.lm-chain-node .cn-top{display:flex;align-items:center;gap:6px;color:var(--lm-text-2);font-size:11.5px}
.lm-chain-node .cn-val{margin-top:7px;font-size:15px;font-weight:620}
.lm-chain-node .cn-sub{color:var(--lm-text-3);font-size:10.5px;margin-top:2px}
.lm-search-hero{padding:22px;border:1px solid var(--lm-line);border-radius:var(--lm-radius);
  background:radial-gradient(560px 180px at 15% -40%,rgba(var(--lm-accent-rgb),.10),transparent 70%),var(--lm-surface)}
.lm-search-hero .s-title{font-size:14px;font-weight:620;margin-bottom:4px}
.lm-search-hero .s-sub{color:var(--lm-text-3);font-size:12px;margin-bottom:15px}
.lm-search-box{display:flex;align-items:center;gap:12px;padding:13px 16px;
  border:1px solid var(--lm-line-2);border-radius:var(--lm-radius);background:var(--lm-surface)}
.lm-search-box:focus-within{border-color:var(--lm-accent-line)}
.lm-search-box .ico{color:var(--lm-accent)}
.lm-search-box input{flex:1 1 auto;min-width:0;border:0;outline:0;background:transparent;font-size:14px}
.lm-search-box input::placeholder{color:var(--lm-text-3)}
.lm-kbd{padding:2px 7px;border:1px solid var(--lm-line-2);border-radius:6px;
  color:var(--lm-text-3);font-family:var(--lm-mono);font-size:10.5px}
.lm-suggest{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:12px 0 20px}
.lm-suggest .label{color:var(--lm-text-3);font-size:11.5px;margin-right:2px}
.lm-suggest button{padding:4px 11px;border-radius:999px;border:1px solid var(--lm-line);
  background:var(--lm-surface);color:var(--lm-text-2);font-size:11.5px}
.lm-suggest button:hover{color:var(--lm-accent);border-color:var(--lm-accent-line);background:var(--lm-accent-soft)}
.lm-result-head{display:flex;align-items:center;justify-content:space-between;margin:20px 0 10px;
  font-size:12px;color:var(--lm-text-2)}
.lm-result-head .r-count b{color:var(--lm-accent);font-weight:650}
.lm-hit{display:grid;grid-template-columns:minmax(0,1fr) 76px;gap:16px;padding:14px 16px;
  border:1px solid var(--lm-line);border-radius:var(--lm-radius-sm);background:var(--lm-surface);
  margin-bottom:10px;transition:border-color .15s ease}
.lm-hit:hover{border-color:var(--lm-accent-line)}
.lm-hit-meta{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:7px}
.lm-hit-meta .date{font-family:var(--lm-mono);font-size:11px;color:var(--lm-text-3)}
.lm-hit-text{font-size:12.8px;line-height:1.7;color:var(--lm-text)}
.lm-hit-text mark{background:var(--lm-accent-soft);color:var(--lm-accent);padding:0 2px;border-radius:3px}
.lm-hit-foot{margin-top:8px;color:var(--lm-text-3);font-size:11px}
.lm-hit-score{text-align:right}
.lm-hit-score .num{font-size:18px;font-weight:650;color:var(--lm-accent)}
.lm-hit-score .cap{color:var(--lm-text-3);font-size:10.5px}
.lm-hit-score .bar{margin-top:8px}
/* ★ 2026-12-10（1.5）：索引层只读展示 —— status 徽章 / facts 表 / 原文指针 */
.lm-status{display:inline-flex;align-items:center;gap:5px;margin-left:auto;padding:2px 9px;
  border:1px solid var(--lm-line-2);border-radius:999px;color:var(--lm-text-3);
  font-size:10.5px;font-weight:600;letter-spacing:.2px}
.lm-status.current{color:var(--lm-ok);border-color:rgba(var(--lm-ok-rgb),.32);background:rgba(var(--lm-ok-rgb),.08)}
.lm-status.superseded{color:var(--lm-amber);border-color:rgba(var(--lm-amber-rgb),.32);background:rgba(var(--lm-amber-rgb),.08)}
.lm-status.unknown{color:var(--lm-text-3)}
.lm-facts{margin-top:9px;border:1px solid var(--lm-line);border-radius:9px;overflow:hidden}
.lm-facts table{width:100%;border-collapse:collapse;font-size:11.5px}
.lm-facts th{text-align:left;padding:5px 9px;background:var(--lm-surface-2);
  color:var(--lm-text-3);font-weight:550;font-size:10.5px;white-space:nowrap}
.lm-facts td{padding:5px 9px;border-top:1px solid var(--lm-line);vertical-align:top;color:var(--lm-text-2)}
.lm-facts td.v{color:var(--lm-text)}
.lm-facts .q{display:block;margin-top:2px;color:var(--lm-text-3);font-size:10.5px;line-height:1.55}
.lm-hit-ref{display:flex;align-items:center;gap:6px;margin-top:7px;font-size:10.5px;
  color:var(--lm-text-3);word-break:break-all}
.lm-hit-ref .u-mono{font-family:var(--lm-mono)}
.lm-note-superseded{margin-top:8px;padding:6px 9px;border-left:2px solid var(--lm-amber);
  border-radius:0 7px 7px 0;background:rgba(var(--lm-amber-rgb),.07);
  color:var(--lm-amber);font-size:11.5px;line-height:1.6}
.lm-filter-chips{display:flex;flex-wrap:wrap;gap:7px;align-items:center;margin:0 0 12px}
.lm-filter-chips button{padding:4px 11px;border:1px solid var(--lm-line);border-radius:999px;
  background:var(--lm-surface-2);color:var(--lm-text-2);font-size:11.5px}
.lm-filter-chips button:hover{border-color:var(--lm-line-2);color:var(--lm-text)}
.lm-filter-chips button.is-active{border-color:var(--lm-accent-line);background:var(--lm-accent-soft);color:var(--lm-accent)}
.lm-filter-chips .n{opacity:.7;margin-left:5px;font-family:var(--lm-mono);font-size:10.5px}
.lm-empty{padding:36px 20px;text-align:center;border:1px dashed var(--lm-line-2);
  border-radius:var(--lm-radius);color:var(--lm-text-3);font-size:12.5px}
.lm-empty .ico{margin:0 auto 10px;opacity:.6}
.lm-cat-row{display:grid;grid-template-columns:100px minmax(0,1fr) 48px;align-items:center;
  gap:12px;width:100%;padding:9px 10px;border:1px solid transparent;border-radius:9px;
  background:transparent;text-align:left;color:var(--lm-text-2);font-size:12.3px}
.lm-cat-row:hover{background:var(--lm-surface-2);color:var(--lm-text)}
.lm-cat-row.is-active{background:var(--lm-accent-soft);border-color:var(--lm-accent-line);color:var(--lm-text)}
.lm-cat-row .n{text-align:right;font-family:var(--lm-mono);font-size:11.5px;color:var(--lm-text-3)}
.lm-cat-row.is-active .n{color:var(--lm-accent)}
.lm-cat-row .bar{height:6px}
.lm-cat-list{display:grid;gap:2px}
.lm-sub-chips{display:flex;flex-wrap:wrap;gap:7px;margin-bottom:12px}
.lm-sub-chips button{padding:4px 10px;border:1px solid var(--lm-line);border-radius:999px;
  background:var(--lm-surface-2);color:var(--lm-text-2);font-size:11.5px}
.lm-sub-chips button.is-active{border-color:var(--lm-accent-line);background:var(--lm-accent-soft);color:var(--lm-accent)}
.lm-entry{display:flex;gap:12px;padding:11px 12px;border-top:1px solid var(--lm-line)}
.lm-entry:first-child{border-top:0}
.lm-entry .e-date{flex:0 0 76px;color:var(--lm-text-3);font-family:var(--lm-mono);font-size:11px;padding-top:2px}
.lm-entry .e-body{min-width:0;flex:1 1 auto}
.lm-entry .e-text{font-size:12.5px;line-height:1.65;color:var(--lm-text)}
.lm-entry .e-tags{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.lm-tag{padding:1px 7px;border-radius:5px;background:var(--lm-surface-3);
  color:var(--lm-text-3);font-size:10.5px}
/* ---- 条目页（2026-12-01）：日期分组 + 按会话 + 逐条删除 ---- */
.lm-ent-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px}
.lm-ent-toolbar .spacer{flex:1 1 auto}
.lm-ent-hint{color:var(--lm-text-3);font-size:11.5px;line-height:1.6;margin:0 0 12px}
.lm-day-group{margin-bottom:16px;border:1px solid var(--lm-line);border-radius:var(--lm-radius);
  background:var(--lm-surface);overflow:hidden}
.lm-day-head{display:flex;align-items:center;gap:10px;padding:9px 13px;
  border-bottom:1px solid var(--lm-line);background:var(--lm-surface-2);
  color:var(--lm-text-2);font-size:12px;font-weight:600;font-family:var(--lm-mono)}
.lm-day-head .n{margin-left:auto;color:var(--lm-text-3);font-weight:400}
.lm-ent-row{display:flex;gap:12px;align-items:flex-start;padding:10px 13px;border-top:1px solid var(--lm-line)}
.lm-ent-row:first-child{border-top:0}
.lm-ent-row:hover{background:var(--lm-surface-2)}
.lm-ent-row .t{flex:0 0 44px;color:var(--lm-text-3);font-family:var(--lm-mono);font-size:11px;padding-top:3px}
.lm-ent-row .body{flex:1 1 auto;min-width:0}
.lm-ent-row .txt{font-size:12.5px;line-height:1.65;color:var(--lm-text)}
.lm-ent-row .tags{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px;align-items:center}
.lm-ent-row .acts{flex:0 0 auto;display:flex;gap:6px;align-items:center}
.lm-ent-row.is-busy{opacity:.5;pointer-events:none}
.lm-seg-list{display:grid;gap:6px;max-height:186px;overflow:auto;padding:2px 4px 2px 0}
.lm-seg-item{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:10px;align-items:center;
  width:100%;padding:8px 11px;border:1px solid var(--lm-line);border-radius:9px;
  background:var(--lm-surface-2);color:var(--lm-text-2);font-size:12px;text-align:left}
.lm-seg-item:hover{border-color:var(--lm-line-2);background:var(--lm-surface-h);color:var(--lm-text)}
.lm-seg-item.is-active{border-color:var(--lm-accent-line);background:var(--lm-accent-soft);color:var(--lm-text)}
.lm-seg-item .when{font-family:var(--lm-mono);font-size:11px;color:var(--lm-text-3);white-space:nowrap}
.lm-seg-item .ttl{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lm-seg-item .n{font-family:var(--lm-mono);font-size:11px;color:var(--lm-text-3)}
.lm-more{display:flex;justify-content:center;margin-top:14px}
.lm-catalog-grid{display:grid;grid-template-columns:minmax(240px,.82fr) minmax(0,1.4fr);
  gap:14px;align-items:start}
.lm-health-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.lm-health-item{padding:10px 12px;border:1px solid var(--lm-line);border-radius:10px;background:var(--lm-surface-2)}
.lm-health-item .h-k{color:var(--lm-text-3);font-size:11px}
.lm-health-item .h-v{margin-top:5px;font-size:14px;font-weight:620}
.lm-health-item .h-v.ok{color:var(--lm-ok)}
.lm-mode-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.lm-mode-card{position:relative;display:block;padding:13px 14px;border:1px solid var(--lm-line);
  border-radius:var(--lm-radius-sm);background:var(--lm-surface-2);cursor:pointer;
  transition:border-color .15s ease,background .15s ease;text-align:left}
.lm-mode-card:hover{border-color:var(--lm-line-2)}
.lm-mode-card.is-active{border-color:var(--lm-accent-line);background:var(--lm-accent-soft)}
.lm-mode-card .m-top{display:flex;align-items:center;gap:8px;font-size:12.8px;font-weight:600}
.lm-mode-card .m-key{font-family:var(--lm-mono);font-size:10.5px;color:var(--lm-text-3);
  font-weight:400;margin-left:6px}
.lm-mode-card .m-hint{margin-top:6px;color:var(--lm-text-3);font-size:11.5px;line-height:1.65}
.lm-mode-card .m-check{position:absolute;right:12px;top:12px;width:15px;height:15px;
  border-radius:50%;border:1px solid var(--lm-line-2)}
.lm-mode-card.is-active .m-check{border-color:var(--lm-accent);background:var(--lm-accent);
  box-shadow:inset 0 0 0 4px var(--lm-surface)}
.lm-metric-line{display:grid;grid-template-columns:84px minmax(0,1fr) 96px;align-items:center;
  gap:12px;padding:9px 0;border-top:1px solid var(--lm-line)}
.lm-metric-line:first-child{border-top:0}
.lm-metric-line .m-name{color:var(--lm-text-2);font-size:12.3px}
.lm-metric-line .m-val{text-align:right;font-size:12px;color:var(--lm-text-2);font-family:var(--lm-mono)}
.lm-metric-line .m-val.ok{color:var(--lm-ok)}
.lm-metric-line .m-val.off{color:var(--lm-text-3)}
.lm-stat-strip{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;border:1px solid var(--lm-line);
  border-radius:10px;overflow:hidden;background:var(--lm-line)}
.lm-stat-strip>div{background:var(--lm-surface-2);padding:11px 12px}
.lm-stat-strip .s-k{color:var(--lm-text-3);font-size:11px}
.lm-stat-strip .s-v{margin-top:4px;font-size:17px;font-weight:620}
.lm-callout{display:flex;gap:10px;align-items:flex-start;padding:11px 14px;
  border:1px solid var(--lm-line);border-radius:var(--lm-radius-sm);background:var(--lm-surface-2);
  color:var(--lm-text-2);font-size:12px;line-height:1.7}
.lm-callout .ico{flex:0 0 auto;color:var(--lm-amber);margin-top:2px}
.lm-callout.accent{border-color:var(--lm-accent-line);background:var(--lm-accent-soft)}
.lm-callout.accent .ico{color:var(--lm-accent)}
.lm-pathbar{display:flex;align-items:center;gap:10px;padding:10px 12px;border:1px solid var(--lm-line);
  border-radius:var(--lm-radius-sm);background:var(--lm-surface-2)}
.lm-pathbar .p-text{flex:1 1 auto;min-width:0;font-family:var(--lm-mono);font-size:11.5px;
  color:var(--lm-text-2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lm-pathbar .ico{color:var(--lm-text-3);flex:0 0 auto}
.lm-toast{position:fixed;bottom:28px;left:50%;transform:translate(-50%,18px);padding:9px 16px;
  border:1px solid var(--lm-line-2);border-radius:999px;background:var(--lm-surface-3);
  color:var(--lm-text);box-shadow:var(--lm-shadow);font-size:12.5px;
  opacity:0;pointer-events:none;transition:opacity .2s ease,transform .2s ease;z-index:60}
.lm-toast.is-on{opacity:1;transform:translate(-50%,0)}
.lm-root ::-webkit-scrollbar{width:9px;height:9px}
.lm-root ::-webkit-scrollbar-thumb{background:var(--lm-line-2);border:3px solid transparent;
  background-clip:content-box;border-radius:999px}
.lm-root ::-webkit-scrollbar-track{background:transparent}
@media (max-width:1080px){
  .lm-body{grid-template-columns:168px minmax(0,1fr);padding-left:22px;padding-right:22px}
  .lm-grid-4,.lm-grid-3{grid-template-columns:repeat(2,minmax(0,1fr))}
  .lm-catalog-grid,.lm-mode-grid{grid-template-columns:1fr}
  .lm-page-head,.lm-topbar,.lm-foot{padding-left:22px;padding-right:22px}
}
@media (max-width:780px){
  .lm-body{grid-template-columns:1fr;gap:14px}
  .lm-subnav{overflow:visible}
  .lm-subnav-title,.lm-subnav-note{display:none}
  .lm-subnav-list{display:flex;overflow-x:auto;gap:6px;padding-bottom:4px}
  .lm-subnav-item{width:auto;white-space:nowrap;padding:7px 12px}
  .lm-subnav-item .cnt{display:none}
  .lm-subnav-item.is-active::before{display:none}
  .lm-grid-2,.lm-grid-3,.lm-grid-4{grid-template-columns:1fr}
  .lm-chain{grid-template-columns:repeat(2,1fr)}
  .lm-hit{grid-template-columns:1fr}
  .lm-hit-score{text-align:left}
  .lm-health{display:none}
  .lm-stat-strip{grid-template-columns:repeat(2,1fr)}
  .lm-health-grid{grid-template-columns:1fr}
  .lm-funnel{flex-wrap:wrap;row-gap:14px}
  .lm-funnel-step{flex:1 1 45%}
}

/* ---------- 会话界面里的记忆开关 chip（conversation.composer.dock） ----------
   它活在记忆页外面，**不能用 .lm-root 的令牌**（那套颜色只对页面生效）；
   这里只用继承色 + 中性描边，深浅主题都成立。 */
.lm-memchip{
  display:inline-flex;align-items:center;gap:6px;height:26px;padding:0 10px;
  border:1px solid rgba(127,127,127,.34);border-radius:999px;background:transparent;
  color:inherit;font:12px/1 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  cursor:pointer;opacity:.8;transition:opacity .15s,border-color .15s,background .15s;
  font-variant-numeric:tabular-nums;white-space:nowrap;
}
.lm-memchip:hover{opacity:1;background:rgba(127,127,127,.10)}
.lm-memchip:disabled{opacity:.45;cursor:default}
.lm-memchip .dot{width:7px;height:7px;border-radius:50%;background:#3fb950;
  box-shadow:0 0 0 3px rgba(63,185,80,.16);flex:0 0 auto}
.lm-memchip.is-off{color:#f85149;border-color:rgba(248,81,73,.5)}
.lm-memchip.is-off .dot{background:#f85149;box-shadow:0 0 0 3px rgba(248,81,73,.16)}
/* ---------- 知识库页（1.5.1，2026-12-10）：文件卡 / 命中卡 / 导入条 ---------- */
.lm-kb-file{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:14px;padding:12px 14px;
  border:1px solid var(--lm-line);border-radius:var(--lm-radius-sm);
  background:var(--lm-surface);margin-bottom:8px}
.lm-kb-file:hover{border-color:var(--lm-accent-line)}
.lm-kb-file .kf-top{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:5px}
.lm-kb-file .kf-title{font-size:13.2px;font-weight:600;color:var(--lm-text);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%}
.lm-kb-file .kf-sub{display:flex;align-items:center;gap:9px;flex-wrap:wrap;
  color:var(--lm-text-3);font-size:11.2px}
.lm-kb-file .kf-sub .mono{font-family:var(--lm-mono);font-size:10.8px}
.lm-kb-file .kf-src{margin-top:6px;color:var(--lm-text-3);font-size:10.6px;
  font-family:var(--lm-mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;opacity:.82}
.lm-kb-file .kf-act{display:flex;flex-direction:column;gap:6px;align-items:flex-end;justify-content:center}
.lm-kb-body{padding:12px 14px;border:1px dashed var(--lm-line-2);border-radius:var(--lm-radius-sm);
  background:var(--lm-surface-2);margin:0 0 10px}
.lm-kb-body .kb-chunk{padding:9px 0;border-top:1px solid var(--lm-line);font-size:12.4px;
  line-height:1.72;color:var(--lm-text);white-space:pre-wrap;word-break:break-word}
.lm-kb-body .kb-chunk:first-of-type{border-top:0;padding-top:2px}
.lm-kb-body .kb-chunk .ch-head{color:var(--lm-text-3);font-size:10.8px;font-family:var(--lm-mono);
  margin-bottom:4px;white-space:normal}
.lm-kb-import{padding:14px 16px;border:1px solid var(--lm-line);border-radius:var(--lm-radius-sm);
  background:var(--lm-surface);margin-bottom:14px}
.lm-kb-import .ki-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.lm-kb-import input{flex:1 1 320px;min-width:0;padding:8px 11px;border-radius:9px;
  border:1px solid var(--lm-line-2);background:var(--lm-surface-2);font-size:12.3px}
.lm-kb-import .ki-hint{color:var(--lm-text-3);font-size:11.3px;line-height:1.6;margin-top:8px}
.lm-kb-import .ki-out{margin-top:10px;font-size:11.6px;color:var(--lm-text-2);line-height:1.7;
  font-family:var(--lm-mono);white-space:pre-wrap;word-break:break-word}
.lm-kb-scope{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:0 0 12px;
  color:var(--lm-text-3);font-size:11.4px}
`

      var CSS_ID = 'dsh-libmem-ui-css'
      function ensureStyle () {
        if (typeof document === 'undefined') return
        if (document.getElementById(CSS_ID)) return
        var el = document.createElement('style')
        el.id = CSS_ID
        el.textContent = CSS
        document.head.appendChild(el)
      }

      // ---------------------------------------------------------------- 图标
      var ICONS = {
        grid: [['rect', { x: 3, y: 3, width: 7, height: 7, rx: 1.5 }], ['rect', { x: 14, y: 3, width: 7, height: 7, rx: 1.5 }], ['rect', { x: 3, y: 14, width: 7, height: 7, rx: 1.5 }], ['rect', { x: 14, y: 14, width: 7, height: 7, rx: 1.5 }]],
        book: [['path', { d: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20' }], ['path', { d: 'M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z' }]],
        search: [['circle', { cx: 11, cy: 11, r: 7 }], ['path', { d: 'm20 20-3.6-3.6' }]],
        layers: [['path', { d: 'm12 2 9 5-9 5-9-5 9-5z' }], ['path', { d: 'm3 12 9 5 9-5' }], ['path', { d: 'm3 17 9 5 9-5' }]],
        activity: [['path', { d: 'M3 12h4l3-8 4 16 3-8h4' }]],
        settings: [['circle', { cx: 12, cy: 12, r: 3 }], ['path', { d: 'M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-2.8 2.8-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21h-4v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1L4.2 17l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3v-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9L4.2 7 7 4.2l.1.1a1.7 1.7 0 0 0 1.9.3 1.7 1.7 0 0 0 1-1.5V3h4v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1L19.8 7l-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.5 1h.1v4h-.1a1.7 1.7 0 0 0-1.5 1z' }]],
        refresh: [['path', { d: 'M20 11a8 8 0 0 0-13.7-5.7L4 8' }], ['path', { d: 'M4 4v4h4' }], ['path', { d: 'M4 13a8 8 0 0 0 13.7 5.7L20 16' }], ['path', { d: 'M20 20v-4h-4' }]],
        sun: [['circle', { cx: 12, cy: 12, r: 4 }], ['path', { d: 'M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4' }]],
        moon: [['path', { d: 'M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z' }]],
        info: [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M12 11v5M12 8h.01' }]],
        clock: [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M12 7v5l3 2' }]],
        zap: [['path', { d: 'M13 2 4 14h7l-1 8 9-12h-7l1-8z' }]],
        shield: [['path', { d: 'M12 2 4 5v6c0 5 3.4 8.7 8 11 4.6-2.3 8-6 8-11V5l-8-3z' }], ['path', { d: 'm9 12 2 2 4-4' }]],
        database: [['ellipse', { cx: 12, cy: 5, rx: 8, ry: 3 }], ['path', { d: 'M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5' }], ['path', { d: 'M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3' }]],
        folder: [['path', { d: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z' }]],
        copy: [['rect', { x: 9, y: 9, width: 11, height: 11, rx: 2 }], ['path', { d: 'M5 15V5a2 2 0 0 1 2-2h8' }]],
        alert: [['path', { d: 'M12 3 2 20h20L12 3z' }], ['path', { d: 'M12 9v5M12 17h.01' }]],
        check: [['path', { d: 'm5 12 5 5L20 7' }]],
        list: [['path', { d: 'M8 6h13M8 12h13M8 18h13' }], ['path', { d: 'M3 6h.01M3 12h.01M3 18h.01' }]],
        trash: [['path', { d: 'M3 6h18' }], ['path', { d: 'M8 6V4.5A1.5 1.5 0 0 1 9.5 3h5A1.5 1.5 0 0 1 16 4.5V6' }], ['path', { d: 'M6.5 6 7.4 19a1.5 1.5 0 0 0 1.5 1.4h6.2a1.5 1.5 0 0 0 1.5-1.4L17.5 6' }]]
      }

      function Icon (p) {
        var shapes = ICONS[p.name] || []
        var size = p.size || 15
        return h('svg', {
          className: 'ico', width: size, height: size, viewBox: '0 0 24 24',
          style: { fill: 'none', stroke: 'currentColor', strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round' },
          'aria-hidden': 'true'
        }, shapes.map(function (s, i) {
          return h(s[0], Object.assign({ key: i }, s[1]))
        }))
      }

      // ---------------------------------------------------------------- 工具
      function esc (s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
          return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
        })
      }

      function nowText () {
        var d = new Date()
        var p = function (n) { return String(n).padStart(2, '0') }
        return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds())
      }

      function num (v) {
        if (v == null || v === '') return '—'
        return String(v).replace(/\B(?=(\d{3})+(?!\d))/g, ',')
      }

      // ---------------------------------------------------------------- 数据层
      function getJson (path) {
        var paths = [path, '/' + path]
        var i = 0
        function next () {
          if (i >= paths.length) return Promise.resolve(null)
          var p = paths[i++]
          return fetch(p, { headers: { accept: 'application/json' } })
            .then(function (r) { return r.ok ? r.json() : null })
            .then(function (j) { return j || next() })
            .catch(function () { return next() })
        }
        return next()
      }

      function postAction (payload) {
        var body = JSON.stringify(payload)
        var paths = ['libmem/action', '/libmem/action']
        var i = 0
        function next () {
          if (i >= paths.length) return Promise.resolve(null)
          var p = paths[i++]
          return fetch(p, {
            method: 'POST',
            headers: { 'content-type': 'application/json', accept: 'application/json' },
            body: body
          })
            .then(function (r) { return r.json().catch(function () { return null }) })
            .then(function (j) { return j || next() })
            .catch(function () { return next() })
        }
        return next()
      }

      /** 状态轮询：每 15 秒一次（可用开关关掉）。 */
      function useStatus (enabled) {
        var s = React.useState({ status: null, at: 0, error: null })
        var load = React.useCallback(function () {
          return getJson('libmem/status').then(function (j) {
            s[1]({ status: j, at: Date.now(), error: j ? null : 'status 接口不可用' })
          })
        }, [])
        React.useEffect(function () {
          load()
          if (enabled === false) return function () {}
          var t = setInterval(load, 15000)
          return function () { clearInterval(t) }
        }, [load, enabled])
        return [s[0], load]
      }

      /** 馆藏分布：只有拿到时才有内容；失败给空态，不编造。 */
      function useFacets (on) {
        var s = React.useState({ facets: null, loading: false })
        var load = React.useCallback(function () {
          if (!on) return Promise.resolve()
          s[1](function (prev) { return { facets: prev.facets, loading: true } })
          return getJson('libmem/facets').then(function (j) {
            var f = null
            if (j) f = j.classes || j.items_total != null ? j : (j.result || null)
            if (f && f.ok === false && !(f.classes || []).length) f = null
            s[1]({ facets: f, loading: false })
          })
        }, [on])
        React.useEffect(function () { load() }, [load])
        return [s[0], load]
      }

      /**
       * ★ 2026-12-10（1.5）：索引层数据（只读）。
       *
       * 三个接口分开拉，**任何一个失败都不影响其他页**：
       *   /libmem/index-status  运行页「索引层 1.5」卡（facts 覆盖 / 状态行边 / FTS）
       *   /libmem/flags         设置页「1.5 开关（只读）」卡（含 loaded/missing）
       *   /libmem/entry         检索命中卡的 facts / status / 原文指针（由 search 合并）
       *
       * 旧进程（没有这些工具）时接口回 ok:false，页面画「未挂载」而不是崩溃。
       */
      function useIndexStatus (nonce) {
        var s = React.useState({ data: null, loading: false })
        var load = React.useCallback(function () {
          s[1](function (prev) { return { data: prev.data, loading: true } })
          return getJson('libmem/index-status').then(function (j) {
            s[1]({ data: j, loading: false })
          })
        }, [])
        React.useEffect(function () { load() }, [load, nonce])
        return [s[0], load]
      }

      function useFlags (nonce) {
        var s = React.useState({ data: null, loading: false })
        var load = React.useCallback(function () {
          s[1](function (prev) { return { data: prev.data, loading: true } })
          return getJson('libmem/flags').then(function (j) {
            s[1]({ data: j, loading: false })
          })
        }, [])
        React.useEffect(function () { load() }, [load, nonce])
        return [s[0], load]
      }

      // ---------------------------------------------------------------- 原子件
      function Dot (p) {
        return h('span', { className: 'lm-dot ' + (p.tone || 'ok') + (p.pulse ? ' pulse' : '') })
      }

      function Chip (p) {
        return h('span', { className: 'lm-chip ' + (p.tone || '') + (p.mono ? ' mono' : '') }, p.children)
      }

      function Btn (p) {
        return h('button', {
          type: 'button',
          className: 'lm-btn ' + (p.variant || '') + (p.sm ? ' sm' : ''),
          disabled: p.disabled,
          onClick: p.onClick,
          title: p.title
        }, p.icon ? h(Icon, { name: p.icon, size: 13 }) : null, p.children)
      }

      function Card (p) {
        return h('section', { className: 'lm-card' + (p.className ? ' ' + p.className : '') },
          p.title || p.hint
            ? h('div', { className: 'lm-card-head' },
                h('div', { className: 'lm-card-title' },
                  p.icon ? h(Icon, { name: p.icon, size: 16 }) : null, p.title),
                p.hint ? h('span', { className: 'lm-card-hint' }, p.hint) : null)
            : null,
          p.children,
          p.foot ? h('div', { className: 'lm-card-foot' }, p.foot) : null)
      }

      function Kpi (p) {
        return h('div', { className: 'lm-kpi' + (p.tone ? ' is-' + p.tone : '') },
          h('div', { className: 'kpi-label' }, p.icon ? h(Icon, { name: p.icon, size: 13 }) : null, p.label),
          h('div', { className: 'kpi-value' }, p.value, p.unit ? h('small', null, p.unit) : null),
          p.sub ? h('div', { className: 'kpi-sub' }, p.sub) : null,
          p.bar != null ? h('div', { className: 'lm-bar ' + (p.barTone ? 'is-' + p.barTone : ''), style: { marginTop: '10px' } },
            h('i', { style: { width: Math.max(0, Math.min(100, p.bar)) + '%' } })) : null)
      }

      function KV (p) {
        var rows = p.rows.filter(function (r) { return r })
        var out = []
        rows.forEach(function (r, i) {
          out.push(h('div', { key: 'k' + i, className: 'k' }, r[0]))
          out.push(h('div', { key: 'v' + i, className: 'v' + (r[2] ? ' mono' : '') }, r[1]))
        })
        return h('div', { className: 'lm-kv' }, out)
      }

      function Pathbar (p) {
        return h('div', { className: 'lm-pathbar', style: p.style },
          h(Icon, { name: 'folder', size: 15 }),
          h('span', { className: 'p-text', title: p.value || '' }, p.value || '—'),
          p.copyable ? h(Btn, { sm: true, variant: 'ghost', icon: 'copy', onClick: p.onCopy }, '复制') : null)
      }

      function Callout (p) {
        return h('div', { className: 'lm-callout' + (p.accent ? ' accent' : '') },
          h(Icon, { name: p.icon || 'alert', size: 15 }),
          h('div', null, p.children))
      }

      function Empty (p) {
        return h('div', { className: 'lm-empty' },
          h(Icon, { name: p.icon || 'search', size: 26 }),
          p.children)
      }

      function Switch (p) {
        return h('button', {
          type: 'button', className: 'lm-switch', role: 'switch',
          'aria-checked': p.on ? 'true' : 'false',
          'aria-label': p.label,
          disabled: p.disabled,
          onClick: p.onClick
        })
      }

      function SettingRow (p) {
        var cls = 'lm-setting-row' + (p.locked ? ' is-locked' : '') + (p.off ? ' is-off' : '')
        return h('div', {
          className: cls,
          title: p.locked ? '需在「记忆增强」总开关里启用（或改高级配置）' : undefined,
          onClick: p.onClick || undefined
        },
          h('div', null,
            h('div', { className: 's-title' }, p.title),
            p.desc ? h('div', { className: 's-desc' }, p.desc) : null),
          p.children)
      }

      function SectionLabel (p) {
        return h('div', { className: 'lm-section-label' }, p.children)
      }

      // ---------------------------------------------------------------- 七个页面
      // ★ 2026-12-11（1.6）：菜单按 1.6 新标准重排 —— 「状态」升为第 3 页（新增、只读），
      //   「运行」不再占一级菜单；组件与路由保留（见 HIDDEN_VIEWS），入口并进「设置」页。
      var VIEWS = [
        { id: 'overview', label: '总览', icon: 'activity', no: '01' },
        { id: 'search', label: '检索', icon: 'search', no: '02' },
        { id: 'state', label: '状态', icon: 'shield', no: '03' },
        { id: 'entries', label: '条目', icon: 'list', no: '04' },
        { id: 'catalog', label: '馆藏', icon: 'layers', no: '05' },
        // ★ 2026-12-10（1.5.1）：知识库 —— 收集的资料（原文入库 + 索引层），
        //   与「检索」页的分工：检索查记忆，知识库查资料。
        { id: 'knowledge', label: '知识库', icon: 'book', no: '06' },
        { id: 'settings', label: '设置', icon: 'settings', no: '07' }
      ]
      // 不在菜单里、但路由与组件都还在的页面（「运行」→ 设置页区块 + 完整页仍可达）。
      var HIDDEN_VIEWS = [
        { id: 'runtime', label: '运行' }
      ]

      /** 面包屑要用：菜单 + 隐藏路由一起查，查不到才回落到「总览」。 */
      function viewLabel (id) {
        var i
        for (i = 0; i < VIEWS.length; i++) if (VIEWS[i].id === id) return VIEWS[i].label
        for (i = 0; i < HIDDEN_VIEWS.length; i++) if (HIDDEN_VIEWS[i].id === id) return HIDDEN_VIEWS[i].label
        return '总览'
      }

      function modelText (m) {
        if (!m) return { text: '未探测', tone: 'off' }
        if (m.ok) return { text: 'ok · ' + m.ms + ' ms', tone: 'ok' }
        return { text: '✗ ' + (m.error || '不可用'), tone: 'off' }
      }

      // 本地 4B 的状态在 modelsCtl.router 上（2026-11 起字段名是 router，不再是 local）
      function localTone (ctl) {
        var v = ctl && ctl.router && ctl.router.value
        if (v === 'loaded') return { text: '已加载（占显存）', tone: 'ok' }
        if (v === 'sleeping') return { text: '睡眠（权重已出显存）', tone: 'off' }
        if (v === 'unloaded') return { text: '已卸载', tone: 'off' }
        if (v === 'missing') return { text: '路由里没有', tone: 'off' }
        return { text: v ? String(v) : '—', tone: 'off' }
      }

      function fmtDate (s) {
        if (!s) return '—'
        return String(s).slice(0, 10)
      }

      // ★ 2026-12-10（1.5）：状态三态。显式给「未知」，不用空值让界面自己猜。
      var STATUS_LABEL = { current: '现行', superseded: '已作废', unknown: '未知' }

      function statusTone (status) {
        if (status === 'current') return 'ok'
        if (status === 'superseded') return 'amber'
        return ''
      }

      // ---- 总览
      function Overview (p) {
        var d = p.status || {}
        var svc = d.service || {}
        var mod = d.models || {}
        var ctl = d.modelsCtl || {}
        var rec = d.recall || {}
        var write = d.write || null
        var f = p.facets || {}
        var classes = f.classes || []
        var total = f.items_total != null ? f.items_total : null
        var embed = modelText(mod.embed)
        var rerank = modelText(mod.rerank)
        var local = localTone(ctl)
        var ld = rec.lastDecision || null
        var last = rec.last || null

        return h('div', null,
          h(SectionLabel, null, '此刻'),
          h('div', { className: 'lm-grid lm-grid-4', style: { marginBottom: '14px' } },
            h(Kpi, {
              label: '服务状态', icon: 'activity',
              value: svc.up ? '在线' : '离线',
              tone: svc.up ? 'ok' : null,
              sub: (svc.mode || '—') + ' · ' + (d.tools != null ? d.tools + ' 个工具' : '工具数未知')
            }),
            h(Kpi, {
              label: '馆藏条数', icon: 'layers',
              value: total != null ? num(total) : '—',
              sub: classes.length + ' 个一级类 · 冷库 + 知识库款目'
            }),
            h(Kpi, {
              label: '嵌入延迟 · bge-m3', tone: 'accent',
              value: mod.embed && mod.embed.ok ? mod.embed.ms : '—', unit: 'ms',
              bar: mod.embed && mod.embed.ok ? Math.min(100, Math.round(mod.embed.ms / 3)) : 0
            }),
            h(Kpi, {
              label: '重排延迟 · reranker',
              value: mod.rerank && mod.rerank.ok ? mod.rerank.ms : '—', unit: 'ms',
              bar: mod.rerank && mod.rerank.ok ? Math.min(100, Math.round(mod.rerank.ms / 4)) : 0,
              barTone: 'blue'
            })),

          h(Card, {
            icon: 'zap', title: '自动回忆 · 决策漏斗',
            hint: h('span', { style: { display: 'flex', gap: '7px' } },
              h(Chip, { tone: 'accent' }, rec.enabled ? '自动判断 · ' + (rec.mode || '') : '已关闭'),
              h(Chip, { tone: rec.discipline ? 'ok' : '' }, '纪律 ' + (rec.discipline ? '开' : '关')))
          },
            h('div', { className: 'lm-funnel' },
              h('div', { className: 'lm-funnel-step' },
                h('div', { className: 'f-label' }, '判断'),
                h('div', { className: 'f-value' }, num(rec.decisions)),
                h('div', { className: 'f-sub' }, '点名 ' + num(rec.explicit))),
              h('div', { className: 'lm-funnel-step' },
                h('div', { className: 'f-label' }, '翻记忆'),
                h('div', { className: 'f-value accent' }, num(rec.recalls)),
                h('div', { className: 'f-sub' }, '跳过 ' + num(rec.skipped))),
              h('div', { className: 'lm-funnel-step' },
                h('div', { className: 'f-label' }, '注入'),
                h('div', { className: 'f-value blue' }, num(rec.injections)),
                h('div', { className: 'f-sub' }, '累计条数')),
              h('div', { className: 'lm-funnel-step' },
                h('div', { className: 'f-label' }, '采用'),
                h('div', { className: 'f-value muted' }, num(rec.adopted)),
                h('div', { className: 'f-sub' }, '待回报')),
              h('div', { className: 'lm-funnel-step' },
                h('div', { className: 'f-label' }, '失败'),
                h('div', { className: 'f-value ' + (rec.failures ? 'accent' : 'muted') }, num(rec.failures)),
                h('div', { className: 'f-sub' }, '冷启动 ' + num(rec.coldStarts)))),
            h('div', { className: 'lm-card-foot' },
              h('span', null, '档位 '),
              h('span', { className: 'u-mono' }, rec.mode || '—'),
              h('span', null, '（' + (rec.modeLabel || '') + '）—— ' + (rec.modeHint || '')))),

          h('div', { className: 'lm-grid lm-grid-2', style: { marginTop: '14px' } },
            h(Card, { icon: 'clock', title: '最近判断', hint: '状态接口只存最近一次' },
              ld
                ? h('div', { className: 'lm-timeline' },
                    h('div', { className: 'lm-tl-item is-active' },
                      h('span', { className: 'tl-dot' }),
                      h('div', { className: 'tl-time' }, p.updatedAt || '—'),
                      h('div', { className: 'tl-main' },
                        h('strong', null, ld.recall ? '翻' : '不翻'),
                        h('span', { className: 'u-dim', style: { color: 'var(--lm-text-3)' } },
                          ' · ' + (ld.why || '—') + ' · ' + (ld.chars || 0) + ' 字'))))
                : h(Empty, { icon: 'clock' }, '还没有判断记录'),
              last && last.query
                ? h('div', { className: 'lm-quote' },
                    h('span', { className: 'q-label' }, '最近翻到'),
                    last.query + (String(last.query).length > 90 ? '…' : ''))
                : null),

            h(Card, { icon: 'activity', title: '链路健康', hint: write ? '写入侧已接' : null },
              h('div', { className: 'lm-chain' },
                h('div', { className: 'lm-chain-node' },
                  h('div', { className: 'cn-top' }, h(Dot, { tone: 'ok' }), '冷库'),
                  h('div', { className: 'cn-val' }, num(write && write.pairsWritten != null ? write.pairsWritten : null)),
                  h('div', { className: 'cn-sub' }, '已写轮数')),
                h('div', { className: 'lm-chain-node' },
                  h('div', { className: 'cn-top' }, h(Dot, { tone: 'ok' }), '温提炼'),
                  h('div', { className: 'cn-val' }, num(rec.decisions)),
                  h('div', { className: 'cn-sub' }, '判断次数')),
                h('div', { className: 'lm-chain-node' },
                  h('div', { className: 'cn-top' }, h(Dot, { tone: mod.embed && mod.embed.ok ? 'ok' : 'bad' }), '检索'),
                  h('div', { className: 'cn-val' }, mod.embed && mod.embed.ok ? mod.embed.ms : '—', h('small', { style: { fontSize: '11px', color: 'var(--lm-text-3)' } }, ' ms')),
                  h('div', { className: 'cn-sub' }, '嵌入耗时')),
                h('div', { className: 'lm-chain-node' },
                  h('div', { className: 'cn-top' }, h(Dot, { tone: 'ok' }), '编目'),
                  h('div', { className: 'cn-val' }, classes.length || '—'),
                  h('div', { className: 'cn-sub' }, '一级类目'))),
              h('div', { className: 'lm-card-foot' },
                '模型：嵌入 ' + embed.text + ' · 重排 ' + rerank.text + ' · 本地 4B ' + local.text)),

            null),

          h('div', { style: { marginTop: '14px' } },
            h(Pathbar, {
              value: svc.baseDir || (svc.coldVault ? svc.coldVault : null),
              copyable: true,
              onCopy: p.onCopy
            })))
      }

      // ---- 状态（1.6 新增：最小只读版）
      /**
       * 状态层四数：claims / verified / conflict / stale。
       *
       * 数据源只认**已经挂上的只读接口**：/libmem/status（页面同源 GET）。
       * 后端现在已经挂上：`status.state` = `{claims, verified, conflict, stale,
       * enabled, db, as_of}`，由 1.6 桥的 `GET /state` 只读查询 `state2.db`
       * （fact_state_v2 快照）后拼进来。找不到仍按「接口未挂载」处理 ——
       * 刻意不做任何兜底估算：界面上每个数字都必须能指回报文里的一个字段。
       */
      var STATE_METRICS = [
        { key: 'claims', label: 'claims 总数', icon: 'database', hint: '状态层事实行（fact_state_v2）' },
        { key: 'verified', label: 'verified · 已核实', icon: 'check', hint: '用户显式确认 / 权威源写入' },
        { key: 'conflict', label: 'conflict · 冲突', icon: 'alert', hint: '同主体同属性、有效期重叠且值不同' },
        { key: 'stale', label: 'stale · 过期', icon: 'clock', hint: '超过该属性阈值未更新（只提示，不改值）' }
      ]

      /**
       * 从 /libmem/status 报文里找状态统计：按「最可能 → 最兜底」试几个位置，
       * 只认真的带数字四键的对象；一个都没有 = 没挂，返回 null，不猜。
       */
      function pickStateStats (status) {
        if (!status) return null
        var cands = [
          status.state, status.stateStats, status.stateLayer, status.state_layer,
          status.service && status.service.state,
          status.service && status.service.stateLayer,
          status.service && status.service.state_layer
        ]
        for (var i = 0; i < cands.length; i++) {
          var c = cands[i]
          if (!c || typeof c !== 'object') continue
          var hit = false
          var out = { enabled: c.enabled !== false, at: c.at || c.updatedAt || c.as_of || null, db: c.db || c.path || null }
          for (var j = 0; j < STATE_METRICS.length; j++) {
            var k = STATE_METRICS[j].key
            var v = c[k]
            if (v != null && v !== '' && isFinite(Number(v))) { out[k] = Number(v); hit = true }
            else out[k] = null
          }
          if (hit) return out
        }
        return null
      }

      function StatePage (p) {
        var st = pickStateStats(p.status)
        var answered = Boolean(p.status)
        var mounted = Boolean(st)
        return h('div', null,
          h(Callout, { accent: true, icon: 'info' },
            '这里只读；要问「现在是什么」，用 memory_now 工具/侧栏，不在此页写入。'),

          h('div', { className: 'lm-grid lm-grid-4', style: { marginTop: '14px' } },
            STATE_METRICS.map(function (m) {
              return h(Kpi, {
                key: m.key,
                label: m.label,
                icon: m.icon,
                tone: mounted && m.key === 'verified' ? 'ok' : (mounted && (m.key === 'conflict' || m.key === 'stale') ? 'accent' : null),
                value: mounted && st[m.key] != null ? num(st[m.key]) : '—',
                sub: mounted
                  ? (st[m.key] != null ? m.hint : '报文里没有这个字段')
                  : (answered ? '接口未挂载' : '正在读取…')
              })
            })),

          h('div', { style: { marginTop: '14px' } },
            h(Card, { icon: 'shield', title: '状态层 · 只读概览', hint: h(Chip, { tone: 'accent' }, '只读') },
              mounted
                ? h(KV, { rows: [
                    ['数据源', 'GET /libmem/status → state', true],
                    ['状态层开关', st.enabled === false ? '关（LIBMEM_STATE_LAYER=false）' : '开'],
                    ['快照时间', st.at || '—', true],
                    ['状态库', st.db || '—', true]
                  ] })
                : h('div', null,
                    h(Callout, { icon: 'alert' },
                      answered
                        ? '状态层统计接口未挂载：GET /libmem/status 目前没有 claims / verified / conflict / stale 字段。4 个数字一律显示「—」，不拿别的数凑。'
                        : '正在读取 /libmem/status…'),
                    h('div', { className: 'lm-card-foot' },
                      '接线位置：状态层在 1.6 的 state2.db（fact_state_v2），后端只要在 /libmem/status 里加一个 state 对象，本页不用改。')),
              h('div', { className: 'lm-card-foot' },
                '只读：不写状态层、不删条目。冲突只报数、不替你裁决；过期只提示、不自动改值。')))
        )
      }

      // ---- 检索
      /**
       * facts 表（≤5 行，逐字引文一行小字）。
       *
       * 为什么限 5 行：一条记忆的 facts 最多 5 条（B2 抽取侧就截到 5），界面再截一次
       * 是防老库里的脏数据把命中卡撑爆。没有 facts 时**不装死**：写明为什么空 ——
       * 真实库第一阶段就是 0/1569，空态本身是信息（warm_facts 关着 / 没抽到）。
       */
      function FactsTable (p) {
        var facts = Array.isArray(p.facts) ? p.facts.slice(0, 5) : []
        if (!facts.length) {
          return h('div', { className: 'lm-hit-ref' },
            h(Icon, { name: 'info', size: 12 }),
            ' 无 facts：warm_facts 关着时为正常（真实库当前 0 条），打开后只随新写入增长')
        }
        return h('div', { className: 'lm-facts' },
          h('table', null,
            h('thead', null,
              h('tr', null,
                h('th', null, '主体'), h('th', null, '属性'), h('th', null, '值'), h('th', null, '日期'))),
            h('tbody', null, facts.map(function (f, i) {
              return h('tr', { key: i },
                h('td', null, f.subject || '—'),
                h('td', null, f.attribute || '—'),
                h('td', { className: 'v' },
                  f.value || '—',
                  f.source_quote ? h('span', { className: 'q' }, '「' + f.source_quote + '」') : null),
                h('td', { className: 'v' }, fmtDate(f.date)))
            }))))
      }

      function HitCard (p) {
        var it = p.item
        var score = it.score != null ? Number(it.score) : null
        var status = it.status || 'unknown'
        var showIndex = p.indexReady !== false
        return h('article', { className: 'lm-hit' },
          h('div', null,
            h('div', { className: 'lm-hit-meta' },
              h('span', { className: 'date' }, fmtDate(it.source_date)),
              h(Chip, null, '记忆'),
              it.task_type ? h(Chip, { tone: 'blue' }, it.task_type) : null,
              // ★ 索引层只在接口可用时画：「开关关」时是「未知」，不冒充旧版。
              showIndex ? h('span', { className: 'lm-status ' + status }, STATUS_LABEL[status] || '未知') : null),
            h('div', { className: 'lm-hit-text' }, it.summary || '（无摘要）'),
            showIndex && it.superseded_note
              ? h('div', { className: 'lm-note-superseded' }, it.superseded_note)
              : null,
            showIndex ? h(FactsTable, { facts: it.facts }) : null,
            showIndex && it.ref
              ? h('div', { className: 'lm-hit-ref', title: it.ref },
                  h(Icon, { name: 'folder', size: 12 }),
                  ' 原文 ',
                  h('span', { className: 'u-mono' }, it.ref +
                    (it.char_start != null ? ' · @' + it.char_start : '')))
              : null,
            h('div', { className: 'lm-hit-foot' },
              h(Icon, { name: 'book', size: 12 }),
              ' 出处 ',
              h('span', { className: 'u-mono', style: { fontFamily: 'var(--lm-mono)' } }, it.memory_id || '—'))),
          h('div', { className: 'lm-hit-score' },
            h('div', { className: 'num' }, score != null ? score.toFixed(2) : '—'),
            h('div', { className: 'cap' }, score != null ? '相关度' : '无分数'),
            score != null ? h('div', { className: 'lm-bar' }, h('i', { style: { width: Math.round(score * 100) + '%' } })) : null))
      }

      function SearchPage (p) {
        var s = React.useState({ q: '', items: null, ms: 0, loading: false, indexReady: true })
        var st = s[0]
        var set = s[1]
        var sFilter = React.useState('all')
        var statusFilter = sFilter[0]
        var setStatusFilter = sFilter[1]
        var inputRef = React.useRef(null)

        var run = React.useCallback(function (q) {
          set(function (prev) {
            return { q: q, items: prev.items, ms: 0, loading: true, indexReady: prev.indexReady }
          })
          var t0 = Date.now()
          return getJson('libmem/search?q=' + encodeURIComponent(q))
            .then(function (j) {
              var items = j && Array.isArray(j.items) ? j.items : []
              set({
                q: q, items: items, ms: Date.now() - t0, loading: false,
                // 接口没带这个字段（旧进程）就按 false 画：宁可少画，不假装有索引层。
                indexReady: Boolean(j && j.indexReady)
              })
            })
        }, [])

        React.useEffect(function () {
          function onKey (e) {
            if ((e.ctrlKey || e.metaKey) && String(e.key).toLowerCase() === 'k') {
              e.preventDefault()
              if (inputRef.current) inputRef.current.focus()
            }
          }
          document.addEventListener('keydown', onKey)
          return function () { document.removeEventListener('keydown', onKey) }
        }, [])

        var examples = ['流云太极 无极', 'LibMem 记忆', '联网搜索 额度', '上次 检索速度']
        var items = st.items

        // 状态筛选的计数**由本次结果现算**（点击只做本地过滤，不重新检索）。
        var counts = { all: 0, current: 0, superseded: 0, unknown: 0 }
        ;(items || []).forEach(function (it) {
          counts.all += 1
          var key = it.status === 'current' || it.status === 'superseded' ? it.status : 'unknown'
          counts[key] += 1
        })
        var filters = [
          { key: 'all', label: '全部' },
          { key: 'current', label: '现行' },
          { key: 'superseded', label: '已作废' },
          { key: 'unknown', label: '未知' }
        ]
        var visible = (items || []).filter(function (it) {
          if (statusFilter === 'all') return true
          var key = it.status === 'current' || it.status === 'superseded' ? it.status : 'unknown'
          return key === statusFilter
        })
        // 冲突 = 一个（主体, 属性）槽同时出现现行值与旧值。**按槽数，不按条数**：
        //   有 G2 说明行时，说明只挂在现行条上 → 一条说明 = 一个冲突槽；
        //   G2 关着时没有说明行，就退而数「已作废」条目（旧值一侧，近似槽数）。
        // 否则同一对会被数成 2 处（旧值一条 + 现行一条），把人吓一跳。
        var noted = (items || []).filter(function (it) { return Boolean(it.superseded_note) })
        var conflicts = noted.length
          ? noted
          : (items || []).filter(function (it) { return it.status === 'superseded' })

        return h('div', null,
          h('div', { className: 'lm-search-hero' },
            h('div', { className: 's-title' }, '试搜一句'),
            h('div', { className: 's-sub' }, '查一次记忆库，命中会标出来源与日期 · 走 /libmem/search'),
            h('div', { className: 'lm-search-box' },
              h(Icon, { name: 'search', size: 18 }),
              h('input', {
                ref: inputRef,
                type: 'text',
                placeholder: '输入一句话，回车检索记忆…',
                value: st.q,
                autoComplete: 'off',
                onChange: function (e) { set(function (prev) { var n = Object.assign({}, prev); n.q = e.target.value; return n }) },
                onKeyDown: function (e) { if (e.key === 'Enter') run(String(st.q || '').trim()) }
              }),
              h('span', { className: 'lm-kbd' }, 'Ctrl K'),
              h(Btn, { variant: 'primary', sm: true, onClick: function () { run(String(st.q || '').trim()) } }, '检索')),
            h('div', { className: 'lm-suggest' },
              h('span', { className: 'label' }, '试试'),
              examples.map(function (q) {
                return h('button', { key: q, type: 'button', onClick: function () { run(q); if (inputRef.current) inputRef.current.focus() } }, q)
              }))),

          h('div', { className: 'lm-result-head' },
            h('span', { className: 'r-count' },
              items == null
                ? '输入关键词后检索'
                : h('span', null,
                    statusFilter === 'all'
                      ? h('span', null, '命中 ', h('b', null, items.length), ' 条')
                      : h('span', null, '筛选后 ', h('b', null, visible.length), ' / ', items.length, ' 条'),
                    ' · 耗时 ',
                    h('span', { className: 'u-mono', style: { fontFamily: 'var(--lm-mono)' } }, st.ms + ' ms'))),
            h('span', { style: { display: 'flex', gap: '7px' } },
              h(Chip, { tone: st.indexReady ? 'ok' : 'amber' },
                st.indexReady ? '索引层 1.5 · 只读' : '索引层未挂载'),
              h(Chip, null, '记忆'),
              h(Chip, { tone: 'blue' }, '双门检索'))),

          // 状态筛选：点击只过滤已交付结果，不重新检索（计数是本次结果现算的）。
          // 旧进程没有索引层时**整排不画** —— 否则会显示「未知 1」，像是检索出了状态，
          // 其实只是接口没挂载（旧版页面里根本没有这排）。
          items != null && st.indexReady
            ? h('div', { className: 'lm-filter-chips' }, filters.map(function (f) {
                return h('button', {
                  key: f.key, type: 'button',
                  className: f.key === statusFilter ? 'is-active' : '',
                  onClick: function () { setStatusFilter(f.key) }
                }, f.label, h('span', { className: 'n' }, counts[f.key]))
              }))
            : null,

          items != null && !st.indexReady
            ? h('div', { style: { marginBottom: '12px' } },
                h(Callout, { accent: true, icon: 'info' },
                  '索引层接口未挂载（运行中的桥还是旧代码）：本页只显示摘要 / 日期 / 相关度。重启插件后才会出现 status 徽章、facts 与原文指针。'))
            : null,

          // 冲突提示：只有命中的条目里出现「已作废」或「另有旧值」才出现；固定写清 G2 的边界。
          conflicts.length
            ? h('div', { style: { marginBottom: '12px' } },
                h(Callout, { icon: 'alert' },
                  h('div', null,
                    h('div', null, h('b', null, conflicts.length + ' 处冲突'), '：同一（主体, 属性）同时出现现行值与旧值。'),
                    conflicts.slice(0, 2).map(function (it, i) {
                      var short = String(it.summary || '').replace(/[。；;.\s]+$/, '').slice(0, 46)
                      return h('div', { key: i, style: { marginTop: '4px' } },
                        '· ' + short + '…',
                        it.superseded_note ? h('span', { style: { color: 'var(--lm-amber)' } }, ' — ' + it.superseded_note) : null)
                    }),
                    h('div', { style: { marginTop: '4px', color: 'var(--lm-text-3)' } },
                      'G2 只把现行值提上来并加说明，不删旧值；旧值仍然可检索、可点开。'))))
            : null,

          visible.length
            ? h('div', null, visible.map(function (it, i) {
                return h(HitCard, { key: it.memory_id || i, item: it, indexReady: st.indexReady })
              }))
            : items && items.length
              ? h(Empty, { icon: 'list' }, '这个状态下没有条目。切回「全部」看看。')
              : items && !items.length
                ? h(Empty, null, '没有命中。换个说法，或者只留一个关键词试试呢。')
                : null,

          h('div', { style: { marginTop: '16px' } },
            h(Callout, { accent: true, icon: 'shield' },
              '检索护栏：模型服务不可用时检索会退化成噪声分，但不会返回空；结果里同时给出 enrichment（该对象的全集条数 / 引文边），提醒「你看到的只是冰山一角」。')))
      }

      // ---- 馆藏
      function CatalogPage (p) {
        var f = p.facets || {}
        var classes = f.classes || []
        var subs = f.subclasses || []
        var total = f.items_total != null ? f.items_total : 0

        var s0 = React.useState(0)
        var activeCat = s0[0]
        var setActiveCat = s0[1]
        var s1 = React.useState('全部')
        var activeSub = s1[0]
        var setActiveSub = s1[1]
        var s2 = React.useState({ items: null, loading: false })
        var browse = s2[0]
        var setBrowse = s2[1]

        var cats = classes.slice(0, 14)
        var maxCount = cats.reduce(function (m, c) { return Math.max(m, c.count || 0) }, 1)
        var cur = cats[activeCat] || null

        React.useEffect(function () {
          if (!cur) return
          setBrowse({ items: null, loading: true })
          postAction({ action: 'browse', class_name: cur.class, sub_class: activeSub === '全部' ? '' : activeSub, limit: 20 })
            .then(function (j) {
              var r = j && j.ok ? j.result : null
              setBrowse({ items: r && Array.isArray(r.items) ? r.items : [], loading: false })
            })
        }, [cur ? cur.class : '', activeSub])

        var subsOf = cur ? subs.filter(function (x) { return x.class === cur.class }).map(function (x) { return x.sub_class }) : []
        var unclear = subs.filter(function (x) { return x.sub_class === '未细分' }).reduce(function (a, x) { return a + (x.count || 0) }, 0)
        var unclearPct = total ? Math.round(unclear / total * 1000) / 10 : 0
        var maxShare = total ? Math.round(maxCount / total * 1000) / 10 : 0
        var avgSubs = classes.length ? (subs.length / classes.length).toFixed(1) : '—'

        return h('div', null,
          h(SectionLabel, null, '馆藏总览'),
          h('div', { className: 'lm-grid lm-grid-3', style: { marginBottom: '14px' } },
            h(Kpi, { label: '总条数', value: num(total), sub: '冷库 + 知识库款目' }),
            h(Kpi, { label: '一级类目', value: classes.length || '—', sub: '含「其他」兜底类' }),
            h(Kpi, {
              label: '未细分比例', tone: unclearPct <= 15 ? 'ok' : null,
              value: total ? unclearPct : '—', unit: total ? '%' : null,
              sub: '健康值 ≤ 15%'
            })),

          h('div', { className: 'lm-catalog-grid' },
            h(Card, { icon: 'layers', title: '分类分布', hint: '点击翻目录' },
              cats.length
                ? h('div', { className: 'lm-cat-list' }, cats.map(function (c, i) {
                    return h('button', {
                      key: c.class + i, type: 'button',
                      className: 'lm-cat-row' + (i === activeCat ? ' is-active' : ''),
                      onClick: function () { setActiveCat(i); setActiveSub('全部') }
                    },
                      h('span', null, c.class || '未分类'),
                      h('span', { className: 'lm-bar' }, h('i', { style: { width: Math.round((c.count || 0) / maxCount * 100) + '%' } })),
                      h('span', { className: 'n' }, num(c.count)))
                  }))
                : h(Empty, { icon: 'layers' }, '馆藏分布接口还没返回数据')),

            h(Card, {
              icon: 'book', title: (cur ? cur.class : '馆藏') + ' · 最近条目',
              hint: cur ? num(cur.count) + ' 条' : null
            },
              h('div', { className: 'lm-sub-chips' },
                ['全部'].concat(subsOf).map(function (name) {
                  return h('button', {
                    key: name, type: 'button',
                    className: name === activeSub ? 'is-active' : '',
                    onClick: function () { setActiveSub(name) }
                  }, name)
                })),
              browse.loading
                ? h(Empty, { icon: 'clock' }, '正在翻目录…')
                : browse.items && browse.items.length
                  ? h('div', null, browse.items.map(function (e, i) {
                      return h('div', { key: e.item_id || i, className: 'lm-entry' },
                        h('div', { className: 'e-date' }, fmtDate(e.created_at)),
                        h('div', { className: 'e-body' },
                          h('div', { className: 'e-text' }, e.summary || '（无摘要）'),
                          h('div', { className: 'e-tags' },
                            e.sub_class ? h('span', { className: 'lm-tag' }, e.sub_class) : null,
                            e.task_type ? h('span', { className: 'lm-tag' }, e.task_type) : null,
                            e.call_no ? h('span', { className: 'lm-tag' }, e.call_no) : null)))
                    }))
                  : h(Empty, { icon: 'book' }, '这个二级类下暂时没有条目'),
              h('div', { className: 'lm-card-foot' }, '二级类目来自通用骨架 + 馆藏高频词；三级不做，再往下用「主题词 + 时间」浏览。'))),

          h(SectionLabel, null, '目录健康'),
          h('div', { className: 'lm-health-grid' },
            h('div', { className: 'lm-health-item' },
              h('div', { className: 'h-k' }, '未细分比例'),
              h('div', { className: 'h-v ' + (unclearPct <= 15 ? 'ok' : '') }, unclearPct + '% · ' + (unclearPct <= 15 ? '健康' : '偏高'))),
            h('div', { className: 'lm-health-item' },
              h('div', { className: 'h-k' }, '单一大类占比'),
              h('div', { className: 'h-v ' + (maxShare <= 60 ? 'ok' : '') }, maxShare + '% · ' + (maxShare <= 60 ? '健康' : '偏集中'))),
            h('div', { className: 'lm-health-item' },
              h('div', { className: 'h-k' }, '每类二级数'),
              h('div', { className: 'h-v ok' }, avgSubs + ' 个'))),
          h('div', { style: { marginTop: '14px' } },
            h(Callout, null,
              '目录每半年复审一次（做梦模式让 4B 提方案、人工确认）；「未细分」占比超过 15% 说明词表覆盖不足。')))
      }

      // ---- 条目（2026-12-01：带日期 / 按会话查 / 逐条删除）
      //
      // 为什么要有这一页：检索页只回答"哪条最像"，馆藏页只按类目翻 —— 两者都
      // 不能一条一条看"这东西记了什么、哪天记的、该不该留"。这一页就是台账：
      // 按日期分组、可切「按会话」（库里的对话段）、每条右边一个删除。
      function dayStr (offset) {
        var d = new Date()
        d.setDate(d.getDate() + (offset || 0))
        var p = function (n) { return String(n).padStart(2, '0') }
        return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
      }

      function EntriesPage (p) {
        var sRange = React.useState('30'); var range = sRange[0]; var setRange = sRange[1]
        var sGroup = React.useState('day'); var group = sGroup[0]; var setGroup = sGroup[1]
        var sSeg = React.useState(''); var segId = sSeg[0]; var setSegId = sSeg[1]
        var sQ = React.useState(''); var q = sQ[0]; var setQ = sQ[1]
        var sSent = React.useState(''); var sent = sSent[0]; var setSent = sSent[1]
        var sData = React.useState({ items: [], total: 0, loading: false, error: null })
        var data = sData[0]; var setData = sData[1]
        var sSegs = React.useState({ items: [], loading: false })
        var segs = sSegs[0]; var setSegs = sSegs[1]
        var sBusy = React.useState(''); var busy = sBusy[0]; var setBusy = sBusy[1]

        function fromDate () { return range === 'all' ? '' : dayStr(-(Number(range) - 1)) }

        function query (offset) {
          var url = 'libmem/entries?limit=60&offset=' + (offset || 0)
          var f = fromDate()
          if (f) url += '&from=' + f
          if (group === 'session' && segId) url += '&segment=' + encodeURIComponent(segId)
          if (sent) url += '&q=' + encodeURIComponent(sent)
          setData(function (prev) { return { items: prev.items, total: prev.total, loading: true, error: null } })
          getJson(url).then(function (j) {
            if (!j || j.ok === false) {
              setData({ items: [], total: 0, loading: false, error: (j && (j.message || j.error)) || '条目接口不可用' })
              return
            }
            var list = (offset || 0) > 0 ? data.items.concat(j.items || []) : (j.items || [])
            setData({ items: list, total: j.total || 0, loading: false, error: null })
          })
        }

        React.useEffect(function () { query(0) }, [range, group, segId, sent])

        // 段清单只在「按会话」时才拉：一次 40 段，够翻最近的
        React.useEffect(function () {
          if (group !== 'session') return
          setSegs(function (prev) { return { items: prev.items, loading: true } })
          var url = 'libmem/sessions?limit=40'
          var f = fromDate()
          if (f) url += '&from=' + f
          getJson(url).then(function (j) { setSegs({ items: (j && j.items) || [], loading: false }) })
        }, [group, range])

        /**
         * 删除：默认**连冷库原文一起删**（2026-12-01 用户选定）。
         * 二次确认里写明删哪几层 —— 用户点的是"不可恢复"这个操作，不能只给一个"确定吗"。
         */
        function remove (it) {
          var text = '删除这一条记忆？\n\n' + String(it.summary || '').slice(0, 120) + '\n\n' +
            '会一起删掉：记忆条目 · 检索索引 · 分段 · 向量缓存' +
            (it.has_raw ? ' · 冷库里的原始对话' : '（这条在冷库里没有原文）') +
            '\n\n不可恢复。'
          if (typeof window.confirm === 'function' && !window.confirm(text)) return
          setBusy(it.memory_id)
          postAction({ action: 'delete_entry', memory_id: it.memory_id, delete_source: true })
            .then(function (j) {
              setBusy('')
              if (j && j.ok) {
                if (p.toast) p.toast('已删除 ' + it.memory_id)
                setData(function (prev) {
                  return {
                    items: prev.items.filter(function (x) { return x.memory_id !== it.memory_id }),
                    total: Math.max(0, (prev.total || 1) - 1), loading: false, error: null
                  }
                })
              } else {
                var why = (j && (j.message || j.error)) || '接口无响应'
                if (p.toast) p.toast('删除失败：' + why)
              }
            })
        }

        function row (it) {
          var segLabel = ''
          if (group === 'day' && it.segment_id) {
            segLabel = '会话 ' + (it.segment_start || '?') +
              (it.segment_end && it.segment_end !== it.segment_start ? '–' + it.segment_end : '')
            if (it.segment_turns > 1) segLabel += ' · ' + it.segment_turns + ' 轮'
          }
          return h('div', {
            key: it.memory_id,
            className: 'lm-ent-row' + (busy === it.memory_id ? ' is-busy' : '')
          },
            h('div', { className: 't' }, it.time || '—'),
            h('div', { className: 'body' },
              h('div', { className: 'txt' }, it.summary || '（无摘要）'),
              h('div', { className: 'tags' },
                it.task_type ? h('span', { className: 'lm-tag' }, it.task_type) : null,
                it.class
                  ? h('span', { className: 'lm-tag' },
                      it.class + (it.sub_class && it.sub_class !== '未细分' ? ' · ' + it.sub_class : ''))
                  : null,
                segLabel ? h('span', { className: 'lm-tag', title: it.segment_id }, segLabel) : null,
                h('span', { className: 'lm-tag' }, it.layer || 'cold'),
                h('span', { className: 'lm-tag', style: { fontFamily: 'var(--lm-mono)' } }, it.memory_id))),
            h('div', { className: 'acts' },
              h(Btn, {
                variant: 'danger', sm: true, icon: 'trash',
                disabled: busy === it.memory_id,
                onClick: function () { remove(it) }
              }, busy === it.memory_id ? '删除中' : '删除')))
        }

        var viaRanges = [
          { k: '7', t: '近 7 天' }, { k: '30', t: '近 30 天' }, { k: 'all', t: '全部' }
        ]
        var groups = []
        if (group === 'day') {
          var byDate = {}
          data.items.forEach(function (it) {
            var d = it.source_date || '未知日期'
            if (!byDate[d]) byDate[d] = []
            byDate[d].push(it)
          })
          Object.keys(byDate).sort().reverse().forEach(function (d) {
            groups.push({ key: d, label: d, items: byDate[d] })
          })
        } else if (segId) {
          groups.push({ key: segId, label: segId, items: data.items })
        }

        return h('div', null,
          h('div', { className: 'lm-ent-toolbar' },
            h('div', { className: 'lm-sub-chips', style: { margin: 0 } },
              viaRanges.map(function (r) {
                return h('button', {
                  key: r.k, type: 'button',
                  className: range === r.k ? 'is-active' : '',
                  onClick: function () { setRange(r.k) }
                }, r.t)
              })),
            h('span', { className: 'spacer' }),
            h('div', { className: 'lm-sub-chips', style: { margin: 0 } },
              h('button', {
                type: 'button', className: group === 'day' ? 'is-active' : '',
                onClick: function () { setGroup('day'); setSegId('') }
              }, '按日期'),
              h('button', {
                type: 'button', className: group === 'session' ? 'is-active' : '',
                onClick: function () { setGroup('session') }
              }, '按会话'))),

          h('div', { className: 'lm-ent-toolbar' },
            h('input', {
              type: 'text', value: q,
              placeholder: '在摘要里找（回车生效）…',
              style: {
                flex: '1 1 220px', minWidth: '180px', padding: '7px 11px',
                border: '1px solid var(--lm-line-2)', borderRadius: '9px',
                background: 'var(--lm-surface-2)', color: 'var(--lm-text)',
                fontSize: '12.5px', outline: 'none'
              },
              onChange: function (e) { setQ(e.target.value) },
              onKeyDown: function (e) { if (e.key === 'Enter') setSent(String(q).trim()) }
            }),
            h(Btn, { sm: true, onClick: function () { setSent(String(q).trim()) } }, '查找'),
            sent ? h(Btn, { sm: true, variant: 'ghost', onClick: function () { setQ(''); setSent('') } }, '清除关键词') : null,
            h('span', { className: 'lm-card-hint' },
              data.loading ? '正在读…' : ('共 ' + num(data.total) + ' 条' +
                (data.items.length < data.total ? ' · 已列出 ' + data.items.length : '')))),

          group === 'session'
            ? h('div', { style: { marginBottom: '14px' } },
                h('div', { className: 'lm-day-head', style: { border: '1px solid var(--lm-line)', borderRadius: 'var(--lm-radius)', marginBottom: '8px' } },
                  h(Icon, { name: 'clock', size: 13 }),
                  ' 这段对话：',
                  h('span', { style: { fontWeight: 400, color: 'var(--lm-text-3)' } },
                    segId ? segId : '还没选（点下面任意一段）')),
                segs.loading
                  ? h(Empty, { icon: 'clock' }, '正在读会话段…')
                  : segs.items && segs.items.length
                    ? h('div', { className: 'lm-seg-list' }, segs.items.map(function (s) {
                        return h('button', {
                          key: s.segment_id, type: 'button',
                          className: 'lm-seg-item' + (s.segment_id === segId ? ' is-active' : ''),
                          onClick: function () { setSegId(s.segment_id) }
                        },
                          h('span', { className: 'when' },
                            (s.date || '').slice(5) + ' ' + (s.start || '') +
                            (s.end && s.end !== s.start ? '–' + s.end : '')),
                          h('span', { className: 'ttl', title: s.title }, s.title),
                          h('span', { className: 'n' }, num(s.count) + ' 条'))
                      }))
                    : h(Empty, { icon: 'layers' }, '还没有会话段（分段库为空，或是这段日期里没有）'))
            : null,

          data.error
            ? h(Callout, { icon: 'alert' }, '条目接口报错：' + data.error)
            : null,

          !data.loading && !data.error && !groups.length
            ? h(Empty, { icon: 'list' },
                group === 'session' && !segId ? '先在上面选一段对话' : '这个范围里没有条目')
            : null,

          groups.map(function (g) {
            return h('div', { key: g.key, className: 'lm-day-group' },
              h('div', { className: 'lm-day-head' },
                h(Icon, { name: group === 'day' ? 'clock' : 'layers', size: 13 }),
                ' ' + (group === 'day' ? g.label : (g.label + ' · 这一段')),
                h('span', { className: 'n' }, num(g.items.length) + ' 条')),
              g.items.map(row))
          }),

          data.items.length < data.total
            ? h('div', { className: 'lm-more' },
                h(Btn, {
                  sm: true, disabled: data.loading,
                  onClick: function () { query(data.items.length) }
                }, data.loading ? '加载中…' : '再看 60 条'))
            : null,

          h('div', { style: { marginTop: '18px' } },
            h(Callout, { icon: 'alert' },
              h('div', null,
                h('div', null, '「按会话」用的是库里自动切出的对话段（9-21 之后才有），不是 DSH 的会话 ID —— 真会话 ID 那一列至今是空的。'),
                h('div', { style: { marginTop: '5px' } },
                  '删除是连冷库原文一起删，点之前会二次确认；删完检索、馆藏、会话都会立刻看不到它。'))))
        )
      }

      // ---- 运行
      /**
       * 「索引层 1.5」卡（只读 + 一个维护动作）。
       *
       * 画什么、为什么这么画：
       *   * 4 个 KPI：facts 覆盖 / 状态行 / 沿革边 / FTS 孤儿 —— 这是 1.5 新增的四件事；
       *   * 明细表把「空数组 vs NULL」「fact_status vs 1.4 声明层」分开写，避免把
       *     「还没启用」误读成「引擎坏了」；
       *   * 重建按钮先 dry-run 报数，再让用户确认 —— 见 MemPage.rebuildFts。
       */
      function IndexLayerCard (p) {
        var d = p.data || {}
        var st = d.status || {}
        var facts = d.facts || {}
        var dec = d.declarations || {}
        var fts = d.fts || {}
        var scope = d.scope || {}
        var cache = d.cache || {}
        var sum = fts.summary || {}
        var raw = fts.raw || {}
        var total = Number(facts.total || 0)
        var withFacts = Number(facts.withFacts || 0)
        var pct = total ? (withFacts / total * 100).toFixed(1) : '0.0'
        var orphans = Number(sum.orphans || 0) + Number(raw.orphans || 0)
        var hint = d.measuredAt ? '实测 ' + String(d.measuredAt).slice(0, 19).replace('T', ' ') : '只读'

        if (p.loading && !p.data) {
          return h(Card, { icon: 'layers', title: '索引层 1.5', hint: hint },
            h(Empty, { icon: 'clock' }, '正在读索引层…'))
        }
        if (!p.data || d.ok === false) {
          return h(Card, { icon: 'layers', title: '索引层 1.5', hint: hint },
            h(Callout, { icon: 'alert' },
              d.mounted === false
                ? '索引层接口未挂载（运行中的桥还是旧代码）：重启插件后可用，页面其他区块照常。'
                : ('索引层接口不可用：' + (d.error || '没有返回数据'))),
            h('div', { className: 'lm-card-foot' }, 'GET /libmem/index-status · 只读'))
        }

        return h(Card, { icon: 'layers', title: '索引层 1.5', hint: hint },
          h('div', { className: 'lm-grid lm-grid-4', style: { marginBottom: '14px' } },
            h(Kpi, {
              label: 'facts 覆盖', tone: withFacts ? 'ok' : null,
              value: pct, unit: '%',
              sub: num(withFacts) + ' / ' + num(total) + ' 条有可校验三元组',
              bar: Number(pct)
            }),
            h(Kpi, {
              label: '状态行 · fact_status', tone: st.table ? 'ok' : null,
              value: st.table ? num(st.rows) : '未建表', unit: st.table ? ' 行' : null,
              sub: st.table
                ? num(st.current) + ' 现行 / ' + num(st.superseded) + ' 已作废 · ' + num(st.conflicts) + ' 冲突组'
                : 'G1 没在真实库跑过'
            }),
            h(Kpi, {
              label: '沿革边', tone: st.edgesTable ? 'ok' : null,
              value: st.edgesTable ? num(st.edges) : '未建表', unit: st.edgesTable ? ' 条' : null,
              sub: 'G1 一条边 = 一次值变更'
            }),
            h(Kpi, {
              label: 'FTS 孤儿行', tone: orphans ? 'accent' : null,
              value: (!sum.table && !raw.table) ? '未建表' : num(orphans),
              unit: (!sum.table && !raw.table) ? null : ' 行',
              sub: '摘要 ' + (sum.table ? num(sum.orphans) : '未建表') +
                ' + 原文 ' + (raw.table ? num(raw.orphans) : '未建表')
            })),

          h(KV, { rows: [
            ['memories.facts 非空', num(withFacts) + ' 条（' + pct + '%）'],
            ['facts 空值',
              '空数组 ' + num(facts.emptyArray) + ' · NULL ' + num(facts.nullRows) +
              ' · 坏 JSON ' + num(facts.invalid),
              '空数组是「抽了但没留下」，NULL 是「压根没抽」，坏 JSON 是脏数据'],
            ['fact_status', st.table
              ? num(st.rows) + ' 行 · 冲突组 ' + num(st.conflicts)
              : '未建表（G1 从未在真实库跑过）'],
            ['fact_succession_edges', st.edgesTable ? num(st.edges) + ' 条' : '未建表'],
            ['1.4 旧声明层', dec.table
              ? num(dec.rows) + ' 行 / ' + num(dec.edges) + ' 边 · 与 G1 不同源'
              : '无'],
            ['FTS 摘要索引', sum.table
              ? num(sum.rows) + ' 行 · 孤儿 ' + num(sum.orphans)
              : '未建表'],
            ['FTS 原文索引', raw.table
              ? num(raw.rows) + ' 行 · meta ' + num(raw.meta) + ' · 孤儿 ' + num(raw.orphans)
              : '未建表'],
            ['来源范围（scope）',
              num(scope.current) + ' 本插件目录 / ' + num(scope.legacy) + ' 旧工程目录 / ' +
              num(scope.unknown) + ' 判断不了',
              '只影响“这条记忆从哪来”的展示，不影响检索'],
            ['向量缓存（embed cache）',
              cache.enabled === false
                ? '已关闭'
                : (num(cache.entries) + ' 条 · ' + (cache.size_mb != null ? cache.size_mb : 0) + ' MB'),
              '检索时复用已算过的向量，省重复计算'],
            ['实测时间', d.measuredAt || '—', true]
          ] }),

          !withFacts || !st.table
            ? h('div', { style: { marginTop: '12px' } },
                h(Callout, { accent: true, icon: 'info' },
                  !withFacts
                    ? 'facts 覆盖 0 = 索引层已就绪但还没积累（不是故障）：warm_facts 已开，只随新写入增长（明确不做历史回填）。'
                    : 'fact_status 未建表：G1（write_side_status）还没在真实库跑过 —— 状态徽章会全部显示「未知」。'))
            : null,

          h('div', { className: 'lm-btn-row', style: { marginTop: '12px' } },
            h(Btn, { sm: true, icon: 'refresh', onClick: p.onRebuildFts }, '重建 FTS（先预检）')),
          h('div', { className: 'lm-card-foot' },
            '重建 = 摘要索引 + 原文索引一起重扫分词（约 3~5 秒，期间词法检索可能短暂变慢），孤儿顺带清掉；空数组与「未建表」不会被这个动作改掉。'))
      }

      function RuntimePage (p) {
        var d = p.status || {}
        var svc = d.service || {}
        var mod = d.models || {}
        var ctl = d.modelsCtl || {}
        var write = d.write || null
        var embed = modelText(mod.embed)
        var rerank = modelText(mod.rerank)
        var local = localTone(ctl)
        var autoload = ctl && ctl.autoload != null ? ctl.autoload : null
        var ix = p.index && p.index.data
        var mounted = Boolean(ix && ix.ok !== false && ix.mounted !== false)
        var facts = (ix && ix.facts) || {}
        var total = Number(facts.total || 0)
        var withFacts = Number(facts.withFacts || 0)
        var pct = total ? (withFacts / total * 100).toFixed(1) : '0.0'
        var st = v15State(p.flags && p.flags.data)
        var mood = runtimeMood(d, p.index, p.flags && p.flags.data, p.paused)
        var retrieveOk = Boolean(mod.embed && mod.embed.ok && mod.rerank && mod.rerank.ok)
        var retrieveWhy = retrieveOk
          ? '语义 + 重排都在线'
          : (!mod.embed || !mod.embed.ok ? '语义检索模型没就绪' : '重排模型没就绪')
        var flagText = st.available
          ? (st.allOn ? '5 / 5 开（1.5 默认）' : st.on + ' / 5 开')
          : (p.flags && p.flags.data && p.flags.data.ok === false ? '接口不可用' : '进程未加载')

        return h('div', null,
          // ---- ① 一句用户级状态 ----
          h('div', { className: 'lm-status-hero is-' + mood.tone },
            h('span', { className: 'sh-dot' }, h(Dot, { tone: mood.tone === 'ok' ? 'ok' : (mood.tone === 'bad' ? 'bad' : 'amber'), pulse: mood.tone === 'ok' })),
            h('div', { className: 'sh-main' },
              h('div', { className: 'sh-title' }, mood.label),
              h('div', { className: 'sh-sub' }, mood.detail)),
            h('span', { className: 'sh-stamp' },
              p.status && p.status.at ? '更新 ' + String(p.status.at).slice(11, 19) : '')),

          // ---- ② 三张用户看得懂的卡 ----
          h('div', { className: 'lm-grid lm-grid-3', style: { margin: '14px 0' } },
            h(Kpi, {
              label: '记忆条数', icon: 'layers',
              value: mounted ? num(total) : '—', unit: mounted ? ' 条' : null,
              sub: mounted ? '本机记住的事（冷库 + 温层）' : '索引层未加载，数字暂时读不到'
            }),
            h(Kpi, {
              label: '索引层 · 事实要点', icon: 'database', tone: withFacts ? 'ok' : null,
              value: mounted ? num(withFacts) : '—', unit: mounted ? ' 条' : null,
              sub: mounted
                ? '覆盖 ' + pct + '% 的记忆 · 事实 = 从记忆里抽出的可检索要点'
                : '索引层未加载（桥是旧代码）',
              bar: mounted ? Number(pct) : 0
            }),
            h(Kpi, {
              label: '检索', icon: 'search', tone: retrieveOk ? 'ok' : null,
              value: retrieveOk ? '正常' : '降级',
              sub: retrieveWhy + (mounted ? '' : ' · 索引层未加载')
            })),

          h('div', { className: 'lm-gloss' }, GLOSSARY),

          // ---- ③ 技术指标与运维：默认折叠，一个都不删 ----
          h('details', { className: 'lm-adv' },
            h('summary', null, '高级信息 · 技术指标与运维（默认收起，排查时看）'),
            h('div', { className: 'lm-adv-body' },
              h(KV, { rows: [
                ['增强开关', flagText + (st.missing ? ' · 进程未加载 ' + st.missing + ' 个' : '')],
                ['检索链路', retrieveOk ? '语义 / 重排在线' : retrieveWhy],
                ['已弃用', '冲突交付（实验失败，已移除；代码保留、默认关，不在「实验项」里）']
              ] }),

              h('div', { style: { marginTop: '14px' } },
                h('div', { className: 'lm-grid lm-grid-2' },
                  h(Card, { icon: 'activity', title: '服务', hint: h(Chip, { tone: svc.up ? 'ok' : '' }, h(Dot, { tone: svc.up ? 'ok' : 'bad' }), svc.up ? '健康' : '离线') },
                    h(KV, { rows: [
                      ['状态', (svc.up ? '在线 · ' : '离线 · ') + (svc.mode || '—')],
                      ['PID', svc.pid || '—', true],
                      ['版本', svc.version || '—', true],
                      ['调用 / 失败', num(svc.calls) + ' 次 / ' + num(svc.failures) + ' 次'],
                      ['重启', num(svc.restarts) + ' 次'],
                      ['冷库轮询', svc.poller && svc.poller.state ? svc.poller.state + ' · ' + (svc.poller.detail || '') : '—']
                    ] }),
                    h('div', { style: { marginTop: '14px' } },
                      h(Pathbar, { value: svc.coldVault || svc.baseDir, copyable: true, onCopy: p.onCopy }))),

                  h(Card, { icon: 'zap', title: '模型服务', hint: '真探活' },
                    h('div', { className: 'lm-metric-line' },
                      h('span', { className: 'm-name' }, '嵌入 bge-m3'),
                      h('div', { className: 'lm-bar is-ok' }, h('i', { style: { width: mod.embed && mod.embed.ok ? Math.min(100, Math.round(mod.embed.ms / 3)) + '%' : '0%' } })),
                      h('span', { className: 'm-val ' + (embed.tone === 'ok' ? 'ok' : 'off') }, embed.text)),
                    h('div', { className: 'lm-metric-line' },
                      h('span', { className: 'm-name' }, '重排 reranker'),
                      h('div', { className: 'lm-bar is-blue' }, h('i', { style: { width: mod.rerank && mod.rerank.ok ? Math.min(100, Math.round(mod.rerank.ms / 4)) + '%' : '0%' } })),
                      h('span', { className: 'm-val ' + (rerank.tone === 'ok' ? 'ok' : 'off') }, rerank.text)),
                    h('div', { className: 'lm-metric-line' },
                      h('span', { className: 'm-name' }, '本地 4B'),
                      h('div', { className: 'lm-bar' }, h('i', { style: { width: local.tone === 'ok' ? '100%' : '0%' } })),
                      h('span', { className: 'm-val ' + (local.tone === 'ok' ? 'ok' : 'off') }, local.text)),
                    h('div', { style: { marginTop: '10px' } },
                      h(SettingRow, {
                        title: '需要时自动拉起',
                        desc: '卸载后第一次检索 / 提炼自动把模型拉回来（约 2 秒）'
                      },
                        h(Switch, {
                          label: '需要时自动拉起',
                          on: autoload !== false,
                          disabled: autoload === null,
                          onClick: p.onAutoload
                        }))),
                    h('div', { className: 'lm-btn-row', style: { marginTop: '12px' } },
                      h(Btn, { variant: 'danger', sm: true, disabled: !(ctl && ctl.router), onClick: p.onUnload }, '卸载模型'),
                      h(Btn, { variant: 'ghost', sm: true, disabled: !(ctl && ctl.router), onClick: p.onLoad }, '拉起模型'))))),

              h('div', { style: { marginTop: '14px' } },
                h(IndexLayerCard, {
                  data: p.index && p.index.data,
                  loading: p.index && p.index.loading,
                  onRebuildFts: p.onRebuildFts
                })),

              h('div', { style: { marginTop: '14px' } },
                h(Card, { icon: 'database', title: '写入侧 · 冷库', hint: '会话落盘' },
                  h('div', { className: 'lm-stat-strip' },
                  h('div', null, h('div', { className: 's-k' }, '已写'), h('div', { className: 's-v' }, num(write && write.pairsWritten), h('small', { style: { fontSize: '11px', color: 'var(--lm-text-3)' } }, ' 轮'))),
                  h('div', null, h('div', { className: 's-k' }, '跳过'), h('div', { className: 's-v' }, num(write && write.pairsSkipped))),
                  h('div', null, h('div', { className: 's-k' }, '失败'), h('div', { className: 's-v' }, num(write && write.pairsFailed))),
                  h('div', null, h('div', { className: 's-k' }, '轮询文件'), h('div', { className: 's-v' }, num(write && write.pollFiles)))),
                  h('div', { className: 'lm-card-foot' },
                    '最近落盘 ' + (write && write.lastWrite
                      ? (write.lastWrite.ref || write.lastWrite.at || '有')
                      : '—') + ' · 会话 ' + num(write && write.sessionsSeen)))),

              h('div', { style: { marginTop: '14px' } },
                h(Card, { icon: 'refresh', title: '运维操作', hint: h(Chip, { tone: 'amber' }, '有副作用 · 需确认') },
                  h('div', { className: 'lm-btn-row' },
                    h(Btn, { sm: true, onClick: p.onExtract }, '温提炼'),
                    h(Btn, { sm: true, onClick: p.onReindex }, '重建知识库索引'),
                    h(Btn, { variant: 'ghost', sm: true, onClick: p.onReload }, '刷新状态')),
                  h('div', { style: { marginTop: '14px' } },
                    h(Callout, { icon: 'shield' },
                      '这些动作走 /libmem/action，只接受回环 Host + 同源 Origin；执行前都会二次确认。')))),
              h('div', { className: 'lm-card-foot' },
                '上面这些是排查用的技术指标（FTS 行 / 孤儿、状态行 / 边、来源范围、向量缓存）；日常只需要看顶部一句状态。')))
        )
      }

      // 设置页「实验项」的 5 个安全开关（键 / 人话名 / 一句话说明）。
      // ⚠️ 与 v2/services/shared/features.py 的 DEFAULTS、lib/panel.js 的
      //    V15_FLAGS、v2/.../libmem_tools.py 的 V15_FLAGS 保持同步。
      // ★ 2026-12-10 用户拍板：conflict_delivery（G2 冲突交付）实验失败，
      //   已移出 1.5 功能面 —— 不在这里出现（只在运行页「已弃用」一行留痕）。
      var V15_FLAG_ROWS = [
        ['warm_facts', '事实提炼', '从每条记忆里抽出可检索的要点（谁 · 什么属性 · 什么值）'],
        ['write_side_status', '新旧版本标注', '新记忆入库时自动标出哪条是现行、哪条被替代'],
        ['delivery_k10', '多给几条', '时间线 / 多步问题一次多交付几条，避免漏掉上一版'],
        ['subject_gate', '按人过滤', '问「我」的时候，不把家人 / 同事的记录混进来'],
        ['rerank_facts_gate', '值查询精排', '问「多少 / 哪个版本」时，让排序也看一眼事实要点']
      ]

      // 术语首现的一句人话解释（页面里出现这些词时都能就近看到）。
      var GLOSSARY = '「事实」= 从记忆里抽出的可检索要点；「索引层」= 专门存放这些要点的检索层。'

      function flagOf (flagsData, key) {
        var flags = flagsData && flagsData.flags ? flagsData.flags : null
        var got = flags ? flags[key] : null
        if (got) return got
        return {
          name: key,
          enabled: false,
          source: (flagsData && flagsData.ok === false) ? 'missing' : 'unknown'
        }
      }

      /**
       * 5 个安全开关的整体状态。
       * `anyOn` = 至少一项开着（此时允许逐项改）；全关 = 灰态锁死。
       * `missing` = 进程没加载这个键（旧桥）—— 灰态 + 「需重启桥」。
       */
      function v15State (flagsData) {
        var flags = flagsData && flagsData.flags ? flagsData.flags : null
        var rows = V15_FLAG_ROWS.map(function (row) {
          var flag = flagOf(flagsData, row[0])
          return { key: row[0], name: row[1], desc: row[2], flag: flag }
        })
        var on = rows.filter(function (r) { return r.flag.enabled === true }).length
        var missing = rows.filter(function (r) { return !flags || r.flag.source === 'missing' }).length
        return {
          rows: rows,
          on: on,
          total: rows.length,
          allOn: on === rows.length && missing === 0,
          anyOn: on > 0,
          missing: missing,
          available: Boolean(flagsData && flagsData.ok !== false && flags) && missing === 0
        }
      }

      // ---- 运行页：用户级状态（不用术语）----
      function runtimeMood (d, index, flagsData, paused) {
        var svc = (d && d.service) || {}
        if (!svc.up) {
          return { tone: 'bad', label: '需注意', detail: '记忆服务没连上：检索与写入都不可用，先看下面的服务状态。' }
        }
        if (paused) {
          return { tone: 'amber', label: '需注意', detail: '记忆已关闭：不自动检索、不写入冷库（这段对话不会被记住）。' }
        }
        var ix = index && index.data
        var mounted = Boolean(ix && ix.ok !== false && ix.mounted !== false)
        if (!mounted) {
          return { tone: 'amber', label: '需注意', detail: '索引层接口未加载（桥还是旧代码）：基础记忆正常，重启桥后能看到事实与索引层。' }
        }
        var st = v15State(flagsData)
        var withFacts = Number((ix.facts && ix.facts.withFacts) || 0)
        if (st.missing > 0) {
          return { tone: 'amber', label: '需注意', detail: '有 ' + st.missing + ' 个增强开关没被进程加载：重启桥后才会生效。' }
        }
        if (st.anyOn) {
          return withFacts > 0
            ? { tone: 'ok', label: '索引层已启用', detail: '事实要点正在积累；检索会优先用上它们。' }
            : { tone: 'ok', label: '索引层已启用', detail: '增强已开；等新记忆进来后开始积累事实要点（不回填历史）。' }
        }
        return { tone: 'ok', label: '记忆正常', detail: '基础记忆读写正常；「记忆增强」关着，行为与 1.4 一致。' }
      }

      // ---- 设置
      /**
       * 「记忆增强」总开关（1.5 默认开）。
       *
       * 它不是第 6 个功能开关，而是**一次性设置 5 个安全默认**：开 = 5 项全 true，
       * 关 = 5 项全 false。单项微调在下面的「实验项」里。
       */
      function EnhanceCard (p) {
        var st = p.state || { rows: [], on: 0, total: 5, allOn: false, anyOn: false, missing: 0, available: false }
        var loading = p.loading && !p.data
        var hint = st.allOn ? '已开启' : (st.anyOn ? st.on + ' / ' + st.total + ' 开启' : '已关闭')

        if (loading) {
          return h(Card, { icon: 'zap', title: '记忆增强', hint: '读取中' },
            h(Empty, { icon: 'clock' }, '正在读开关状态…'))
        }
        if (!p.data || p.data.ok === false) {
          return h(Card, { icon: 'zap', title: '记忆增强', hint: '不可用' },
            h(Callout, { icon: 'alert' },
              '开关接口不可用：' + ((p.data && p.data.error) || '没有返回数据') +
              '。这通常是运行中的桥还是旧代码 —— 重启插件 / 桥后再看。'),
            h('div', { className: 'lm-card-foot' }, 'GET /libmem/flags · 只读查询；写入走 POST /libmem/action'))
        }

        return h(Card, {
          icon: 'zap', title: '记忆增强',
          hint: h(Chip, { tone: st.allOn ? 'ok' : '' }, hint)
        },
        h(Callout, { accent: true, icon: 'info' },
          '这是 1.5 的总开关：一次设置 5 项安全增强。关掉就回到 1.4 的行为，随时可以再打开。'),

        h(SettingRow, {
          title: '记忆增强（1.5）',
          desc: '打开 = 事实提炼 / 新旧标注 / 多给几条 / 按人过滤 / 值查询精排 五项全开；关闭 = 五项全关。'
        },
          h('div', { className: 'lm-row-end' },
            h(Chip, { tone: st.allOn ? 'ok' : (st.anyOn ? 'amber' : '') }, hint),
            h(Btn, {
              sm: true, variant: 'ghost',
              disabled: p.busy || !st.available,
              onClick: function () { p.onToggle(!st.allOn) }
            }, st.allOn ? '全部关闭' : '全部打开'),
            h(Switch, {
              label: '记忆增强', on: st.allOn,
              disabled: p.busy || !st.available,
              onClick: function () { p.onToggle(!st.allOn) }
            }))),

        st.missing > 0
          ? h('div', { style: { marginTop: '12px' } },
              h(Callout, { icon: 'alert' },
                '有 ' + st.missing + ' 个开关没被当前进程加载（桥是旧代码）：写进配置也不会生效，重启桥后会加载。'))
          : null,

        h('div', { className: 'lm-card-foot' },
          '写配置前会自动备份；改完需重启桥（3–5 秒）才生效 —— 没重启前页面仍显示进程里的旧值，这是正常的。'))
      }

      /**
       * 「实验项」折叠区：5 行，人话名 + 状态 + 说明。
       *
       * 灰态规则（用户要求）：
       *   * 总开关全关 → 5 行灰、不可点；点行给一句「需在高级里启用」；
       *   * 进程没加载（旧桥）→ 同样灰、不可点；
       *   * 总开关开着 → 每行可单独开关（写配置后仍需重启桥）。
       */
      function ExperimentsCard (p) {
        var st = p.state || { rows: [], missing: 0, anyOn: false, available: false }
        if (p.loading && !p.data) {
          return h(Card, { icon: 'shield', title: '实验项', hint: '读取中' },
            h(Empty, { icon: 'clock' }, '正在读开关状态…'))
        }
        if (!p.data || p.data.ok === false) {
          return h(Card, { icon: 'shield', title: '实验项', hint: '不可用' },
            h(Callout, { icon: 'alert' }, '开关接口不可用：' + ((p.data && p.data.error) || '没有返回数据')))
        }

        var locked = !st.anyOn || st.missing > 0
        var lockText = st.missing > 0
          ? '需重启桥（进程没加载这些开关）'
          : '需在高级里启用'
        var lockDetail = st.missing > 0
          ? lockText + '：当前桥进程不认识这些开关（旧代码）。重启桥后它们会被加载；或者到 v2/config.yaml → features 里改。'
          : lockText + '：实验项只在「记忆增强」总开关打开时可改。也可以直接改 v2/config.yaml → features（改完需重启桥）。'

        return h(Card, { icon: 'shield', title: '实验项', hint: h(Chip, { tone: 'amber' }, '高级') },
          h('details', { className: 'lm-adv' },
            h('summary', null, '实验项 · 5 个开关（点开看说明）'),
            h('div', { className: 'lm-adv-body' },
              locked
                ? h('div', { style: { marginBottom: '10px' } },
                    h(Callout, { icon: 'alert' }, lockDetail))
                : null,
              st.rows.map(function (row) {
                var off = row.flag.enabled !== true
                // ★ 关闭项灰、不可点（用户要求）：单独一项关着 = 只能通过总开关
                //   「全部打开」或高级配置重新启用；开着的一项可以单独关掉。
                var rowLocked = locked || off
                return h(SettingRow, {
                  key: row.key,
                  title: row.name,
                  locked: rowLocked,
                  off: off,
                  desc: row.key + ' · ' + row.desc + ' · 状态：' +
                    (row.flag.source === 'missing' ? '进程未加载' : (row.flag.enabled ? '开' : '关')) +
                    (row.flag.source === 'config' ? '（配置文件）' : row.flag.source === 'default' ? '（默认值）' : ''),
                  onClick: rowLocked
                    ? function () { p.onLocked(off && !locked ? '这一项关着：要到「记忆增强」总开关里全部打开，或改高级配置才能重新启用' : lockText) }
                    : null
                },
                  h('div', { className: 'lm-row-end' },
                    h(Chip, { tone: row.flag.enabled ? 'ok' : '' }, row.flag.enabled ? '开' : '关'),
                    h(Switch, {
                      label: row.name, on: row.flag.enabled === true,
                      disabled: rowLocked || p.busy,
                      onClick: function () { p.onFeature(row.key, !row.flag.enabled) }
                    })))
              }),
              h('div', { className: 'lm-card-foot' },
                '关闭项为什么灰：实验项只在「记忆增强」总开关打开时可改；灰着时点一下会给提示。' +
                '所有改动都写 v2/config.yaml → features（写前备份），并需重启桥生效。'))))
      }

      // ---- 知识库（1.5.1，2026-12-10）：原文入库 + 索引层
      //   与「检索」页的区别：检索页查的是**记忆**；这里查的是**你收集的资料**。
      //   数据来自 /libmem/kb/status · /libmem/kb/docs · /libmem/kb/search · /libmem/kb/doc，
      //   写动作只有两个（增量入库 / 导入指定文件），都**默认 dry-run 只报数**。
      var KB_KIND_LABEL = { plan: 'AI 计划', spec: '设定', note: '笔记', doc: '文档' }
      var KB_KIND_ORDER = ['plan', 'spec', 'note', 'doc']

      function fmtSize (bytes) {
        if (bytes == null) return '—'
        if (bytes < 1024) return bytes + ' B'
        if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB'
        return (bytes / 1048576).toFixed(1) + ' MB'
      }

      /** 一行式的导入结果（dry-run 与真跑共用同一份口径）。 */
      function kbImportSummary (r) {
        if (!r) return '接口无响应'
        if (r.ok === false && r.mounted === false) return '知识库接口未挂载（运行中的桥还是旧代码）'
        var lines = []
        var verb = r.dry_run ? '预检（未写入）' : '已入库'
        var imported = (r.imported || []).length
        lines.push(verb + '：新增 ' + imported + ' 份 · 正文块 ' + (r.chunks_added || 0) +
          ' · 重复 ' + ((r.duplicates || []).length) + ' · 跳过 ' + ((r.skipped || []).length))
        if (r.tables) {
          lines.push('库现状：款目 ' + r.tables.knowledge_docs + ' · 块 ' + r.tables.knowledge_chunks +
            ' · FTS ' + r.tables.knowledge_fts + ' · 向量 ' + r.tables.knowledge_embeddings)
        }
        if (r.embed_backfill && r.embed_backfill.missing) {
          lines.push('补向量：缺 ' + r.embed_backfill.missing + ' 块 · 写 ' + (r.embed_backfill.written || 0))
        }
        ;(r.skipped || []).slice(0, 3).forEach(function (s) {
          lines.push('跳过「' + s.name + '」：' + s.reason)
        })
        ;(r.errors || []).slice(0, 2).forEach(function (e) {
          lines.push('警告「' + e.name + '」：' + (e.embed || ''))
        })
        return lines.join('\n')
      }

      function KnowledgePage (p) {
        var sStat = React.useState({ data: null, loading: true })
        var stat = sStat[0]
        var setStat = sStat[1]
        var sList = React.useState({ data: null, loading: true })
        var list = sList[0]
        var setList = sList[1]
        var sKind = React.useState('')
        var kind = sKind[0]
        var setKind = sKind[1]
        var sQ = React.useState('')
        var q = sQ[0]
        var setQ = sQ[1]
        var sRes = React.useState(null)
        var res = sRes[0]
        var setRes = sRes[1]
        var sOpen = React.useState(null)
        var open = sOpen[0]
        var setOpen = sOpen[1]
        var sBusy = React.useState(false)
        var busy = sBusy[0]
        var setBusy = sBusy[1]
        var sPaths = React.useState('')
        var paths = sPaths[0]
        var setPaths = sPaths[1]
        var sOut = React.useState('')
        var out = sOut[0]
        var setOut = sOut[1]
        var sNonce = React.useState(0)
        var nonce = sNonce[0]
        var setNonce = sNonce[1]

        var loadStatus = React.useCallback(function () {
          return getJson('libmem/kb/status').then(function (j) {
            setStat({ data: j, loading: false })
          })
        }, [])

        var loadDocs = React.useCallback(function (k) {
          setList(function (prev) { return { data: prev.data, loading: true } })
          var qs = 'libmem/kb/docs?limit=60' + (k ? '&kind=' + encodeURIComponent(k) : '')
          return getJson(qs).then(function (j) {
            setList({ data: j, loading: false })
          })
        }, [])

        React.useEffect(function () { loadStatus() }, [loadStatus, nonce])
        React.useEffect(function () { loadDocs(kind) }, [loadDocs, kind, nonce])

        function search (text) {
          var query = String(text == null ? q : text).trim()
          setQ(query)
          if (!query) { setRes(null); return }
          var qs = 'libmem/kb/search?q=' + encodeURIComponent(query) + (kind ? '&kind=' + encodeURIComponent(kind) : '')
          getJson(qs).then(function (j) { setRes(j || { ok: false, found: false, hits: [] }) })
        }

        function openDoc (docId) {
          if (!docId) return
          setOpen({ loading: true, doc_id: docId, data: null })
          getJson('libmem/kb/doc?id=' + encodeURIComponent(docId) + '&count=3').then(function (j) {
            setOpen({ loading: false, doc_id: docId, data: j })
          })
        }

        function runImport (dryRun) {
          if (busy) return
          var files = String(paths || '').split(/[\n,;]+/).map(function (s) { return s.trim() }).filter(Boolean)
          var label = dryRun ? '预检' : '执行入库'
          if (!dryRun && typeof window.confirm === 'function') {
            if (!window.confirm('把文件导入知识库？\n\n' +
              (files.length ? ('文件：' + files.join('\n')) : '范围：整个知识库目录（只补还没入库的）') +
              '\n\n入库会解析 docx/pdf、写正文与索引；原文件不会被改动。继续？')) return
          }
          setBusy(true)
          setOut(label + '中…')
          var payload = files.length
            ? { action: 'kb_import', paths: files, dry_run: dryRun }
            : { action: 'kb_rebuild', dry_run: dryRun }
          postAction(payload).then(function (r) {
            setBusy(false)
            setOut(kbImportSummary(r))
            setNonce(function (n) { return n + 1 })
          })
        }

        var d = (stat.data || {})
        var mounted = !(d.ok === false && d.mounted === false)
        var docs = d.docs != null ? d.docs : 0
        var chunks = d.chunks != null ? d.chunks : 0
        var filesOnDisk = d.files_on_disk != null ? d.files_on_disk : 0
        var embRows = d.embed_rows != null ? d.embed_rows : 0
        var byKind = d.by_kind || {}
        var embedRatio = chunks ? Math.round((embRows / chunks) * 100) : 0

        var items = (list.data && list.data.items) || []
        var total = (list.data && list.data.total) || 0
        var hits = (res && res.hits) || []

        return h('div', null,
          h(SectionLabel, null, '知识库 · 原文入库 + 索引层'),
          h('div', { className: 'lm-grid lm-grid-4', style: { marginBottom: '14px' } },
            h(Kpi, {
              label: '盘上文件', icon: 'folder',
              value: num(filesOnDisk), sub: 'v2/data/knowledge 下的原文件'
            }),
            h(Kpi, {
              label: '库内款目', icon: 'book', tone: 'accent',
              value: num(docs), sub: '同内容按 hash 合并成一条'
            }),
            h(Kpi, {
              label: '正文块', icon: 'layers', value: num(chunks),
              sub: 'FTS ' + (d.fts_rows != null ? d.fts_rows : '—') + ' 行 · 可跳回原文件'
            }),
            h(Kpi, {
              label: '向量覆盖 · bge-m3', value: chunks ? embedRatio : '—', unit: chunks ? '%' : '',
              sub: embRows + ' / ' + chunks + ' 块', bar: embedRatio, barTone: 'blue'
            })),

          !mounted
            ? h(Callout, { accent: true, icon: 'alert' },
                '知识库接口未挂载（运行中的桥还是旧代码）：本页只显示空态。' +
                '1.4 的 knowledge_search 仍可用；重启桥后这页才会读库。')
            : null,

          h('div', { className: 'lm-search-hero' },
            h('div', { className: 's-title' }, '在资料里找一句话'),
            h('div', { className: 's-sub' },
              '语义 + 关键词双路，按问题选路 · 命中会给出文件、块号、页码与字符区间，能跳回原文'),
            h('div', { className: 'lm-search-box' },
              h(Icon, { name: 'search', size: 18 }),
              h('input', {
                type: 'text', placeholder: '例如：受控语言 规范化 / 七步创作方法论 / SF-Frame',
                value: q, autoComplete: 'off',
                onChange: function (e) { setQ(e.target.value) },
                onKeyDown: function (e) { if (e.key === 'Enter') search() }
              }),
              h(Btn, { variant: 'primary', sm: true, onClick: function () { search() } }, '检索'))),

          h('div', { className: 'lm-filter-chips' },
            h('button', {
              type: 'button', className: kind === '' ? 'is-active' : '',
              onClick: function () { setKind(''); setRes(null) }
            }, '全部', h('span', { className: 'n' }, docs)),
            KB_KIND_ORDER.map(function (k) {
              return h('button', {
                key: k, type: 'button', className: kind === k ? 'is-active' : '',
                onClick: function () { setKind(k); setRes(null) }
              }, KB_KIND_LABEL[k] || k, h('span', { className: 'n' }, byKind[k] || 0))
            })),

          res != null
            ? h('div', null,
                h('div', { className: 'lm-result-head' },
                  h('span', { className: 'r-count' },
                    res.found
                      ? h('span', null, '命中 ', h('b', null, hits.length), ' 块 · ',
                          h('span', { className: 'u-mono', style: { fontFamily: 'var(--lm-mono)' } },
                            (res.elapsed_ms || 0) + ' ms'))
                      : h('span', null, res.message || '未找到')),
                  h('span', { style: { display: 'flex', gap: '7px' } },
                    h(Chip, { tone: 'blue' }, (res.route && res.route.why) || '双路检索'),
                    res.counts
                      ? h(Chip, null, '候选 ' + res.counts.chunks + ' 块')
                      : null)),
                !res.found
                  ? h(Empty, { icon: 'search' }, res.message || '未找到：知识库里没有匹配的片段。')
                  : hits.map(function (hit, i) {
                      return h('div', { key: (hit.doc_id || '') + '#' + i, className: 'lm-kb-file' },
                        h('div', null,
                          h('div', { className: 'kf-top' },
                            h(Chip, { tone: hit.kind === 'plan' ? 'amber' : 'accent' },
                              KB_KIND_LABEL[hit.kind] || hit.kind || '文档'),
                            h('span', { className: 'kf-title' }, hit.title || hit.path),
                            h(Chip, { mono: true }, hit.matched_by || '命中')),
                          h('div', { className: 'kf-sub' },
                            h('span', null, hit.project || '根目录'),
                            h('span', null, '·'),
                            h('span', null, '第 ' + (hit.chunk + 1) + ' 块'),
                            hit.page != null ? h('span', null, '· 第 ' + hit.page + ' 页') : null,
                            h('span', { className: 'mono' },
                              '· 字符 ' + hit.char_start + '–' + hit.char_end),
                            hit.sim != null
                              ? h('span', { className: 'mono' }, '· 语义 ' + hit.sim)
                              : null,
                            hit.rerank != null
                              ? h('span', { className: 'mono' }, '· 重排 ' + hit.rerank)
                              : null),
                          h('div', { className: 'lm-hit-text', style: { marginTop: '7px' } },
                            hit.snippet || ''),
                          h('div', { className: 'kf-src', title: hit.source }, hit.source)),
                        h('div', { className: 'kf-act' },
                          h(Btn, { sm: true, onClick: function () { openDoc(hit.doc_id) } }, '打开原文')))
                    }))
            : null,

          h('div', { style: { marginTop: '16px' } },
            h('div', { className: 'lm-result-head' },
              h('span', { className: 'r-count' },
                list.data == null
                  ? '正在读库…'
                  : h('span', null, '库内文件 ', h('b', null, total), ' 条',
                      kind ? '（类型：' + (KB_KIND_LABEL[kind] || kind) + '）' : '')),
              h('span', { style: { display: 'flex', gap: '7px' } },
                h(Chip, { tone: mounted ? 'ok' : 'amber' }, mounted ? '库已挂载' : '接口未挂载'),
                h(Chip, { mono: true }, '不编造：只列已入库的'))),

            items.length
              ? items.map(function (it) {
                  return h('div', { key: it.doc_id, className: 'lm-kb-file' },
                    h('div', null,
                      h('div', { className: 'kf-top' },
                        h(Chip, { tone: it.kind === 'plan' ? 'amber' : 'accent' },
                          KB_KIND_LABEL[it.kind] || it.kind || '文档'),
                        h('span', { className: 'kf-title', title: it.title }, it.title || it.path),
                        it.status === 'superseded' ? h(Chip, { tone: 'amber' }, '已被新版取代') : null),
                      h('div', { className: 'kf-sub' },
                        h('span', null, it.genre || '未分类'),
                        h('span', null, '·'),
                        h('span', null, it.project || '根目录'),
                        h('span', null, '·'),
                        h('span', { className: 'mono' }, fmtDate(it.created_at)),
                        h('span', null, '·'),
                        h('span', null, fmtSize(it.size)),
                        h('span', null, '·'),
                        h('span', null, (it.chunks || 0) + ' 块'),
                        it.page != null ? null : null),
                      h('div', { className: 'kf-src', title: it.source }, it.source)),
                    h('div', { className: 'kf-act' },
                      h(Btn, { sm: true, onClick: function () { openDoc(it.doc_id) } }, '打开原文')))
                })
              : (list.data && mounted)
                ? h(Empty, { icon: 'folder' },
                    '库里还没有文件。下面「增量入库」会把知识库目录里的文件导进来（先跑预检看数）。')
                : null),

          open
            ? h('div', { style: { marginTop: '14px' } },
                h(Card, {
                  icon: 'book',
                  title: open.loading ? '读取中…' : ((open.data && open.data.title) || '原文'),
                  hint: open.data && open.data.found
                    ? h('span', { style: { display: 'flex', gap: '7px' } },
                        h(Chip, null, (open.data.chunks_total || 0) + ' 块 · 显示前 ' + (open.data.chunks || []).length),
                        h(Chip, { tone: 'accent' }, '正文来自库内，不读原文件'))
                    : null,
                  foot: open.data && open.data.found
                    ? ('原文件：' + (open.data.source || '—') +
                       (open.data.exists_on_disk ? '' : '（原文件已不在盘上，库内正文仍在）'))
                    : null
                },
                  open.data && open.data.found
                    ? h('div', { className: 'lm-kb-body' },
                        (open.data.chunks || []).map(function (c) {
                          return h('div', { key: c.seq, className: 'kb-chunk' },
                            h('div', { className: 'ch-head' },
                              '第 ' + (c.seq + 1) + ' 块' +
                              (c.page != null ? ' · 第 ' + c.page + ' 页' : ' · 页码未知（该格式不提供分页）') +
                              ' · 字符 ' + c.char_start + '–' + c.char_end +
                              ' · ' + c.token_count + ' 分词'),
                            c.text)
                        }))
                    : h(Callout, { accent: true, icon: 'alert' },
                        (open.data && (open.data.message || open.data.error)) || '读不到这份文档')))
            : null,

          h('div', { style: { marginTop: '16px' } },
            h(Card, {
              icon: 'database', title: '入库 / 重建索引',
              hint: h(Chip, { tone: 'accent' }, '默认只预检，不写库')
            },
              h('div', { className: 'lm-kb-import' },
                h('div', { className: 'ki-row' },
                  h('input', {
                    type: 'text', value: paths, placeholder: '可选：指定文件绝对路径（多个用逗号分隔）；留空 = 扫整个知识库目录',
                    onChange: function (e) { setPaths(e.target.value) }
                  }),
                  h(Btn, { sm: true, disabled: busy, onClick: function () { runImport(true) } }, '预检（dry-run）'),
                  h(Btn, { sm: true, variant: 'primary', disabled: busy, onClick: function () { runImport(false) } }, '执行入库')),
                h('div', { className: 'ki-hint' },
                  '预检只报数：会新增几份、多少块、谁重复、谁跳过（带原因）。执行才写库。' +
                  '导入按内容 hash 去重；同名文件内容变了算新文档，旧版保留标「已被新版取代」，不覆盖。'),
                out ? h('div', { className: 'ki-out' }, out) : null))),

          h('div', { style: { marginTop: '14px' } },
            h(Callout, { icon: 'shield' },
              '原文件永远留在 v2/data/knowledge：库里的正文是为了「重建索引不用重解析」和「能跳回出处」，' +
              '不是替代原文件。这一页不做删除、不做同步、不做在线编辑。')))
      }

      // ---- 设置页旧只读卡已由「记忆增强 / 实验项」取代（2026-12-10 简化）。
      //   保留旧组件名会让人以为还有第二个开关面，直接删掉更清楚。

      /**
       * 「提炼引擎（索引层）」（2026-12-10）：选本地 9B 还是云端，云端要填 Base URL / 模型 / Key。
       *
       * 数据来自 POST /libmem/action {action:'extract_status'}；保存走 set_extract_backend；
       * 测试走 test_extract_backend（真发一次 8 token 的请求）。改完都需重启桥才生效。
       */
      function ExtractEngineCard (p) {
        var s0 = React.useState({ loading: true, data: null, error: '', mode: 'local', baseUrl: '', model: '', key: '', busy: false, msg: '', test: null })
        var s = s0[0]
        var set = s0[1]
        function patch (obj) { set(function (prev) { return Object.assign({}, prev, obj) }) }
        var load = React.useCallback(function () {
          postAction({ action: 'extract_status' }).then(function (j) {
            if (!j || j.ok === false) {
              patch({ loading: false, error: (j && j.error) || '接口不可用' })
              return
            }
            patch({
              loading: false, error: '', data: j, mode: j.mode || 'local',
              baseUrl: j.baseUrl || '', model: j.model || '', key: ''
            })
          }).catch(function (e) { patch({ loading: false, error: String(e) }) })
        }, [])
        React.useEffect(function () { load() }, [load])

        function save () {
          patch({ busy: true, msg: '', test: null })
          postAction({
            action: 'set_extract_backend', mode: s.mode,
            base_url: s.baseUrl, model: s.model, api_key: s.key
          }).then(function (j) {
            if (!j || j.ok === false) { patch({ busy: false, msg: '保存失败：' + ((j && j.error) || '未知错误') }); return }
            patch({ busy: false, msg: '已保存，需重启桥才生效（3–5 秒）', key: '' })
            load()
            if (p.toast) p.toast('提炼引擎已改为' + (s.mode === 'cloud' ? '云端' : '本地 9B') + '，重启桥后生效')
          }).catch(function (e) { patch({ busy: false, msg: '保存失败：' + String(e) }) })
        }

        function test () {
          patch({ busy: true, test: null, msg: '' })
          postAction({ action: 'test_extract_backend', base_url: s.baseUrl, model: s.model, api_key: s.key })
            .then(function (j) { patch({ busy: false, test: j || { ok: false, error: '无返回' } }) })
            .catch(function (e) { patch({ busy: false, test: { ok: false, error: String(e) } }) })
        }

        var cur = s.data || {}
        var isCloud = s.mode === 'cloud'
        var hint = s.loading ? '读取中' : (isCloud ? '云端' : '本地 9B')
        var keyHint = cur.keySet
          ? ('已保存（尾号 ' + cur.keyTail + '），留空不覆盖')
          : (cur.keyPlaceholder ? '配置文件里还是占位符，请填一个真 Key' : '还没有保存过 Key')

        return h(Card, { icon: 'cpu', title: '提炼引擎（索引层）', hint: h(Chip, { tone: isCloud ? 'ok' : '' }, hint) },
          h(Callout, { accent: true, icon: 'info' },
            '本地 9B 免费但引用只有 61% 逐字；云端更准（实测 48/48 逐字、闭集 0 违规）。' +
            '没配 Key 或云端失败时，提炼会自动回落本地 9B，不会中断。'),

          s.error ? h(Callout, { icon: 'alert' }, '读不到配置：' + s.error) : null,

          h(SettingRow, {
            title: '使用云端提炼',
            desc: '开 = 新记忆用云端模型提炼（需要 Key）；关 = 本机 9B。只影响新写入，不改历史数据。'
          }, h(Switch, {
            label: '使用云端提炼', on: isCloud, disabled: s.loading || s.busy,
            onClick: function () { patch({ mode: isCloud ? 'local' : 'cloud' }) }
          })),

          isCloud
            ? h('div', { style: { display: 'grid', gap: '8px', marginTop: '10px' } },
                h('input', {
                  type: 'text', value: s.baseUrl,
                  placeholder: 'Base URL，例如 https://api.deepseek.com',
                  onChange: function (e) { patch({ baseUrl: e.target.value }) }
                }),
                h('input', {
                  type: 'text', value: s.model,
                  placeholder: '模型名，例如 deepseek-v4-flash',
                  onChange: function (e) { patch({ model: e.target.value }) }
                }),
                h('input', {
                  type: 'password', value: s.key, autoComplete: 'off',
                  placeholder: 'API Key —— ' + keyHint,
                  onChange: function (e) { patch({ key: e.target.value }) }
                }),
                h('div', { style: { display: 'flex', gap: '8px', alignItems: 'center' } },
                  h(Btn, { variant: 'primary', sm: true, disabled: s.busy, onClick: save }, s.busy ? '保存中…' : '保存'),
                  h(Btn, { sm: true, disabled: s.busy, onClick: test }, '测试连接'),
                  s.test
                    ? h(Chip, { tone: s.test.ok ? 'ok' : 'amber' },
                        s.test.ok ? ('通 · ' + s.test.ms + 'ms') : ('失败：' + (s.test.error || ('HTTP ' + s.test.status))))
                    : null))
            : h('div', { style: { marginTop: '10px', display: 'flex', gap: '8px' } },
                h(Btn, { variant: 'primary', sm: true, disabled: s.busy, onClick: save }, s.busy ? '保存中…' : '切回本地 9B')),

          s.msg ? h('div', { className: 'lm-card-foot' }, s.msg) : null,
          h('div', { className: 'lm-card-foot' },
            '改动写进 v2/config.yaml（写前自动备份）；重启桥 3–5 秒后生效。' +
            'Key 只存在本机配置文件里，不会上传；面板只回显尾号。'))
      }
      // ---- 设置页里的「运行」区块（★ 2026-12-11 1.6）
      /**
       * 「运行」不再占一级菜单，但它的信息还是每天要看：这里做**紧凑摘要**，
       * 完整页（RuntimePage）原样保留，按钮切过去。数据源与运行页同一份。
       */
      function RuntimeBlock (p) {
        var d = p.status || {}
        var svc = d.service || {}
        var mod = d.models || {}
        var ctl = d.modelsCtl || {}
        var embed = modelText(mod.embed)
        var rerank = modelText(mod.rerank)
        var local = localTone(ctl)
        var ix = p.index && p.index.data
        var mounted = Boolean(ix && ix.ok !== false && ix.mounted !== false)
        var facts = (ix && ix.facts) || {}
        var total = Number(facts.total || 0)
        var withFacts = Number(facts.withFacts || 0)
        var pct = total ? (withFacts / total * 100).toFixed(1) : '0.0'
        return h(Card, {
          icon: 'activity', title: '运行',
          hint: h(Chip, { tone: svc.up ? 'ok' : '' }, h(Dot, { tone: svc.up ? 'ok' : 'bad' }), svc.up ? '在线' : '离线')
        },
          h(KV, { rows: [
            ['服务', (svc.up ? '在线 · ' : '离线 · ') + (svc.mode || '—')],
            ['桥版本 / PID', (svc.version || '—') + ' / ' + (svc.pid != null ? svc.pid : '—'), true],
            ['调用 / 失败', num(svc.calls) + ' 次 / ' + num(svc.failures) + ' 次'],
            ['本地模型', '嵌入 ' + embed.text + ' · 重排 ' + rerank.text + ' · 4B ' + local.text],
            ['索引层 facts', mounted ? num(withFacts) + ' / ' + num(total) + '（覆盖 ' + pct + '%）' : '未加载']
          ] }),
          h('div', { style: { marginTop: '12px', display: 'flex', gap: '8px', flexWrap: 'wrap' } },
            h(Btn, { sm: true, icon: 'refresh', onClick: p.onReload }, '刷新'),
            h(Btn, { sm: true, variant: 'ghost', icon: 'database', onClick: p.onOpenRuntime }, '打开完整「运行」页')),
          h('div', { className: 'lm-card-foot' },
            '完整页仍保留（路由 runtime，组件 RuntimePage）；「运行」只是不再占一级菜单。'))
      }

      function SettingsPage (p) {
        var d = p.status || {}
        var rec = d.recall || {}
        var modes = rec.modes || []
        var svc = d.service || {}
        var ctl = d.modelsCtl || {}
        var autoload = ctl && ctl.autoload != null ? ctl.autoload : null
        var pluginVersion = d.pluginVersion || null
        var featureState = v15State(p.flags && p.flags.data)

        return h('div', null,
          h(Card, { icon: 'zap', title: '自动回忆档位', hint: h(Chip, { tone: 'accent' }, '当前 ' + (rec.mode || '—')) },
            h('div', { className: 'lm-mode-grid' },
              modes.map(function (m) {
                return h('button', {
                  key: m.key, type: 'button',
                  className: 'lm-mode-card' + (m.key === rec.mode ? ' is-active' : ''),
                  onClick: function () { p.onMode(m.key) }
                },
                  h('span', { className: 'm-check' }),
                  h('div', { className: 'm-top' }, m.label, h('span', { className: 'm-key' }, m.key)),
                  h('div', { className: 'm-hint' }, m.hint))
              })),
            h('div', { style: { marginTop: '14px' } },
              rec.alwaysQuery
                ? h(Callout, { accent: true, icon: 'alert' },
                    'V1.4「全查」开着：任何输入都会先检索，上面四档只在 off 时起作用。' +
                    '要恢复「按档位判断」，把 cordis.patch.yml 里的 recall.always_query 改成 false 再重启。')
                : null,
              h(Callout, { accent: true, icon: 'info' },
                '切换立即生效，重启后回到 cordis.patch.yml 的配置值。四档文案直接取自 lib/recall.js 的 RECALL_MODES，界面不另编。'))),

          h('div', { style: { marginTop: '14px' } },
            h(EnhanceCard, {
              data: p.flags && p.flags.data,
              loading: p.flags && p.flags.loading,
              state: featureState,
              busy: p.featureBusy,
              onToggle: p.onEnhance
            })),

          h('div', { style: { marginTop: '14px' } },
            h(ExperimentsCard, {
              data: p.flags && p.flags.data,
              loading: p.flags && p.flags.loading,
              state: featureState,
              busy: p.featureBusy,
              onFeature: p.onFeature,
              onLocked: function (text) { p.toast(text) }
            })),

          // ★ 2026-12-10：提炼引擎（本地 / 云端 + Key）。放在「实验项」之后、「运行期开关」之前。
          h('div', { style: { marginTop: '14px' } },
            h(ExtractEngineCard, { toast: p.toast })),

          h('div', { className: 'lm-grid lm-grid-2', style: { marginTop: '14px' } },
            h(Card, { icon: 'settings', title: '运行期开关' },
              h(SettingRow, {
                title: '记忆总开关',
                desc: '关掉：不自动检索、不写入冷库（这段对话不会被记住）；工具仍可手动用；重启后保持'
              },
                h(Switch, {
                  label: '记忆总开关', on: !p.paused,
                  onClick: function () { p.onMemorySwitch(p.paused) }
                })),
              h(SettingRow, { title: '记忆纪律', desc: '要求读块 / 引用出处 / 用了就回报' },
                h(Switch, {
                  label: '记忆纪律', on: Boolean(rec.discipline),
                  onClick: function () { p.onDiscipline(!rec.discipline) }
                })),
              h(SettingRow, { title: '模型自动拉起', desc: '卸载后按需把 bge 与 4B 拉回显存' },
                h(Switch, {
                  label: '模型自动拉起', on: autoload !== false, disabled: autoload === null,
                  onClick: p.onAutoload
                })),
              h(SettingRow, { title: '状态自动刷新', desc: '每 15 秒拉一次 status' },
                h(Switch, {
                  label: '状态自动刷新', on: p.autoRefresh,
                  onClick: function () { p.onAutoRefresh(!p.autoRefresh) }
                }))),

            h(Card, { icon: 'info', title: '只读信息' },
              h(KV, { rows: [
                // ★ 2026-12-10：插件版本与桥版本**分两行**，都来自真实报文
                //   （pluginVersion 由宿主读 package.json；svc.version 由 Python 桥 /health 自报）。
                ['插件版本', pluginVersion ? 'v' + pluginVersion : '—', true],
                ['桥版本', svc.version || '—', true],
                ['配置来源', 'cordis.patch.yml → recall.mode / always_query', true],
                ['全查（V1.4）', rec.alwaysQuery == null ? '—'
                  : (rec.alwaysQuery ? '开 · 每轮都检索' : '关 · 按档位判断'), true],
                ['数据根目录', svc.baseDir || '—', true],
                ['接口前缀', '/libmem/status · facets · search · entries · sessions · flags · index-status · entry · action', true],
                ['工具数', d.tools != null ? d.tools + ' 个' : '—']
              ] }))),

          // ★ 2026-12-11（1.6）：运行信息并入设置页（原「运行」一级页降为区块，
          //   完整页与路由保留，按钮在区块右下角）。
          h('div', { style: { marginTop: '14px' } },
            h(RuntimeBlock, {
              status: p.status, index: p.index,
              onReload: p.onReload, onOpenRuntime: p.onOpenRuntime
            })),

          h('div', { style: { marginTop: '14px' } },
            h(Callout, { icon: 'alert' },
              '档位切换是内存态：重启 DSH 会回到 profile 的配置值。要持久化请改 cordis.patch.yml 的 recall.mode。')))
      }

      // ---------------------------------------------------------------- 整页
      function MemPage () {
        ensureStyle()
        var sTheme = React.useState('dark')
        var theme = sTheme[0]
        var setTheme = sTheme[1]
        var sAuto = React.useState(true)
        var autoRefresh = sAuto[0]
        var setAutoRefresh = sAuto[1]
        var sView = React.useState('overview')
        var view = sView[0]
        var setView = sView[1]
        var sToast = React.useState(null)
        var toastMsg = sToast[0]
        var setToast = sToast[1]
        var sSpin = React.useState(false)
        var spin = sSpin[0]
        var setSpin = sSpin[1]
        var viewRef = React.useRef(null)
        var toastTimer = React.useRef(null)

        var sNonce = React.useState(0)
        var nonce = sNonce[0]
        var setNonce = sNonce[1]
        // ★ 2026-12-10：写配置是异步的（5 项要逐项写），忙碌时禁用实验项开关。
        var sFeatureBusy = React.useState(false)
        var featureBusy = sFeatureBusy[0]
        var setFeatureBusy = sFeatureBusy[1]

        var data = useStatus(autoRefresh)
        var status = data[0].status
        var reload = data[1]
        var facetsData = useFacets(true)
        var facets = facetsData[0].facets
        // ★ 2026-12-10（1.5）：索引层与开关各自拉、各自失败，互不影响。
        var indexData = useIndexStatus(nonce)
        var flagsData = useFlags(nonce)

        function toast (msg) {
          setToast(msg)
          if (toastTimer.current) clearTimeout(toastTimer.current)
          toastTimer.current = setTimeout(function () { setToast(null) }, 2400)
        }

        function refresh () {
          setSpin(true)
          setNonce(function (n) { return n + 1 })
          reload().then(function () { setTimeout(function () { setSpin(false) }, 600) })
        }

        function copyPath (text) {
          if (!text) { toast('没有可复制的路径'); return }
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(function () { toast('已复制：' + text) }, function () { toast('复制失败，请手动选中') })
          } else {
            toast('当前环境不支持剪贴板')
          }
        }

        /** 有副作用的动作统一走这里：先确认，再 POST，最后回到刷新。 */
        function act (confirmText, payload, okText) {
          if (confirmText && typeof window.confirm === 'function' && !window.confirm(confirmText)) return
          postAction(payload).then(function (j) {
            if (j && j.ok) toast(okText || '已执行')
            else toast('失败：' + ((j && (j.message || j.error)) || '接口无响应'))
            reload()
          })
        }

        function setMode (mode) {
          act('切换到 ' + mode + '？（内存态，重启后回到配置值）', { action: 'recall', mode: mode }, '已切换到 ' + mode)
        }

        function setDiscipline (on) {
          postAction({ action: 'discipline', enabled: on }).then(function (j) {
            toast(j && j.ok ? '记忆纪律已' + (on ? '打开' : '关闭') : '切换失败')
            reload()
          })
        }

        function setAutoload () {
          var cur = status && status.modelsCtl ? status.modelsCtl.autoload : null
          postAction({ action: 'autoload', enabled: cur === false }).then(function (j) {
            toast(j && j.ok ? '自动拉起已' + (j.autoload ? '打开' : '关闭') : '切换失败')
            reload()
          })
        }

        function unloadModels () { act('卸载本地模型？下一次检索 / 提炼会自动拉回（若自动拉起开着）。', { action: 'unload' }, '已卸载本地模型') }
        function loadModels () { act(null, { action: 'load' }, '正在拉起本地模型…') }
        function extract () { act('跑一次温提炼？会扫描冷库并写索引。', { action: 'extract' }, '温提炼已启动') }
        function reindex () { act('重建知识库索引？会扫描知识库目录，可能耗时较久。', { action: 'reindex' }, '知识库索引重建已启动') }

        /** 写完一项就重读 /libmem/flags，让页面跟着实际配置走（不硬编码）。 */
        function refreshFlags () {
          setNonce(function (n) { return n + 1 })
        }

        /**
         * ★ 2026-12-10（1.5 设置页）：改一项 features 开关。
         * 后端白名单 + 备份 + restartRequired；界面拿到返回后只做两件事：
         * 重读 flags、把「需重启桥生效」说到用户脸上。
         */
        function setFeature (key, on) {
          if (featureBusy) return
          setFeatureBusy(true)
          postAction({ action: 'set_feature', key: key, enabled: on }).then(function (j) {
            setFeatureBusy(false)
            if (j && j.ok) {
              refreshFlags()
              toast('已写入配置：' + key + ' = ' + (on ? '开' : '关') + ' · 需重启桥（3–5 秒）才生效')
            } else {
              toast('写入失败：' + ((j && (j.error || j.message)) || '接口无响应'))
            }
          })
        }

        /** 总开关：一次性写 5 个安全默认（逐项写，任何一项失败都如实报）。 */
        function setEnhance (on) {
          if (featureBusy) return
          var keys = V15_FLAG_ROWS.map(function (row) { return row[0] })
          var tip = '将把 5 项记忆增强全部' + (on ? '打开' : '关闭') +
            '，并写入 v2/config.yaml（写前自动备份）。\n\n改完需重启桥（3–5 秒）才生效。继续？'
          if (typeof window.confirm === 'function' && !window.confirm(tip)) return
          setFeatureBusy(true)
          var failed = []
          var i = 0
          function step () {
            if (i >= keys.length) {
              setFeatureBusy(false)
              refreshFlags()
              toast(failed.length
                ? '部分失败：' + failed.join('、') + '；其余已写入，需重启桥生效'
                : ('已' + (on ? '打开' : '关闭') + ' 5 项增强 · 需重启桥生效'))
              return
            }
            var key = keys[i++]
            postAction({ action: 'set_feature', key: key, enabled: on }).then(function (j) {
              if (!j || !j.ok) failed.push(key)
              step()
            })
          }
          step()
        }

        /**
         * ★ 2026-12-10：重建 FTS —— **先 dry-run 报数，再让用户确认**。
         *
         * 为什么不在一个请求里直接干：这个动作会 DELETE + 全库重分词（约 3~5 秒），
         * 期间词法检索可能短暂变慢。用户点按钮时应当先看到「将重建多少行、清多少孤儿」，
         * 而不是先承担副作用再看到数字。
         */
        function rebuildFts () {
          postAction({ action: 'rebuild_fts', dry_run: true }).then(function (j) {
            if (!j || !j.ok) {
              toast('FTS 预检失败：' + ((j && (j.error || j.message)) || '接口无响应'))
              return
            }
            var sum = j.summary || {}
            var raw = j.raw || {}
            var text = '重建 FTS 索引？\n\n预检：摘要索引 ' + (sum.rows || 0) + ' 行 / 原文索引 ' +
              (raw.rows || 0) + ' 行 · 孤儿 ' + (j.orphansRemoved || 0) + ' 条。\n' +
              '会重扫全库分词（约 3~5 秒），期间词法检索可能短暂变慢；孤儿会一起清掉。\n\n确定执行？'
            if (typeof window.confirm === 'function' && !window.confirm(text)) return
            postAction({ action: 'rebuild_fts', dry_run: false }).then(function (r) {
              if (r && r.ok) {
                toast('FTS 已重建：摘要 ' + r.summary_rows + ' 行 / 原文 ' + r.raw_rows +
                  ' 行 · 清孤儿 ' + (r.orphans_removed || 0))
              } else {
                toast('FTS 重建失败：' + ((r && (r.error || r.message)) || '接口无响应'))
              }
              refresh()
            })
          })
        }

        /**
         * ★ 2026-12-01：**记忆总开关**。
         * 关掉 = 不自动检索、不写入冷库（这段对话不会被记住）；工具仍可手动用，
         * 否则面板自己的条目页与删除按钮会一起瘫。开关**持久**（写 memory-switch.json）。
         * @param {boolean} on - true = 记忆开着；false = 关闭。
         */
        function setMemorySwitch (on) {
          act(on ? null
            : '关闭记忆？\n\n关闭后：不再自动检索、不再往冷库写（这段对话不会被记住）。\n' +
              '手动查记忆的工具仍然可用（面板本身要用）。\n\n这个开关会保留，重启后仍是关闭。',
          { action: 'memory_switch', enabled: on },
          on ? '记忆已打开' : '记忆已关闭')
        }

        var updatedAt = data[0].at ? new Date(data[0].at) : null
        var stamp = updatedAt
          ? [updatedAt.getHours(), updatedAt.getMinutes(), updatedAt.getSeconds()]
              .map(function (n) { return String(n).padStart(2, '0') }).join(':')
          : '—'
        var svc = (status && status.service) || {}
        var up = Boolean(svc.up)
        var paused = Boolean(status && status.paused)
        var curLabel = viewLabel(view)

        var pages = {
          overview: h(Overview, { status: status, facets: facets, updatedAt: stamp, onCopy: copyPath }),
          search: h(SearchPage, null),
          // ★ 2026-12-11（1.6）：状态页只读，只吃 /libmem/status 的报文，自己不发写请求。
          state: h(StatePage, { status: status }),
          entries: h(EntriesPage, { toast: toast }),
          catalog: h(CatalogPage, { facets: facets }),
          knowledge: h(KnowledgePage, { toast: toast }),
          // 「运行」不在菜单里，但路由与组件都保留：设置页「运行」区块的按钮会切到这里。
          runtime: h(RuntimePage, {
            status: status, onCopy: copyPath, onAutoload: setAutoload,
            onUnload: unloadModels, onLoad: loadModels,
            onExtract: extract, onReindex: reindex, onReload: refresh,
            index: indexData[0], onRebuildFts: rebuildFts,
            flags: flagsData[0], paused: paused
          }),
          settings: h(SettingsPage, {
            status: status, onMode: setMode, onDiscipline: setDiscipline, onAutoload: setAutoload,
            paused: paused, onMemorySwitch: setMemorySwitch,
            autoRefresh: autoRefresh, onAutoRefresh: setAutoRefresh,
            flags: flagsData[0], featureBusy: featureBusy,
            onEnhance: setEnhance, onFeature: setFeature, toast: toast,
            // ★ 2026-12-11（1.6）：运行区块的数据源与入口（「运行」不再占一级菜单）
            index: indexData[0], onReload: refresh,
            onOpenRuntime: function () { setView('runtime') }
          })
        }

        return h('div', { className: 'lm-root', 'data-lm-theme': theme },
          h('div', { className: 'lm-topbar' },
            h('div', { className: 'lm-crumbs' },
              h('span', null, '应用'), h('span', { className: 'sep' }, '/'),
              h('strong', null, '记忆'), h('span', { className: 'sep' }, '/'),
              h('span', null, curLabel)),
            h('div', { className: 'lm-top-actions' },
              h('button', {
                type: 'button',
                className: 'lm-memory-btn' + (paused ? ' is-off' : ''),
                title: paused
                  ? '记忆已关闭：不自动检索、不写入冷库。点一下打开'
                  : '记忆开着：点一下关闭（之后不自动检索、不写入冷库）',
                onClick: function () { setMemorySwitch(paused) }
              },
                h(Dot, { tone: paused ? 'bad' : 'ok', pulse: !paused }),
                paused ? '记忆 关' : '记忆 开'),
              h('span', { className: 'lm-chip mono', title: '上次拉取状态的时间' }, '上次更新 ' + stamp),
              h('button', {
                type: 'button', className: 'lm-icon-btn' + (spin ? ' lm-spin' : ''),
                title: '刷新', onClick: refresh
              }, h(Icon, { name: 'refresh', size: 15 })),
              h('button', {
                type: 'button', className: 'lm-icon-btn',
                title: theme === 'dark' ? '切换到浅色主题' : '切换到深色主题',
                onClick: function () { setTheme(theme === 'dark' ? 'light' : 'dark') }
              }, h(Icon, { name: theme === 'dark' ? 'sun' : 'moon', size: 15 })))),

          h('div', { className: 'lm-page-head' },
            h('div', { className: 'lm-head-line' },
              h('h1', null, '记忆'),
              // ★ 2026-12-10：版本徽章不再写死。插件版本来自宿主读的 package.json；
              //   桥版本在「运行/设置」页单列，两个数分开看（不再是 1.4.1/1.4.3/1.4.6 三个数）。
              h('span', { className: 'lm-badge' },
                status && status.pluginVersion ? 'LibMem v' + status.pluginVersion : 'LibMem'),
              h('span', { className: 'lm-health' + (up ? '' : ' is-down') },
                h(Dot, { tone: up ? 'ok' : 'bad', pulse: up }),
                up ? '服务在线' : '服务离线')),
            h('p', { className: 'lm-head-sub' },
              '基于图书馆学 LIS 的长期记忆系统 ',
              h('em', null, '—— 冷库 / 温提炼 / 检索 / 编目')),
            paused
              ? h('div', { className: 'lm-pause-banner' },
                  h(Icon, { name: 'alert', size: 14 }),
                  h('span', null, '记忆已关闭：这一轮不自动检索、也不写入冷库（这段对话不会被记住）。'),
                  h(Btn, {
                    sm: true, onClick: function () { setMemorySwitch(true) }
                  }, '打开记忆'))
              : null),

          h('div', { className: 'lm-body' },
            h('nav', { className: 'lm-subnav', 'aria-label': '记忆二级菜单' },
              h('div', { className: 'lm-subnav-title' }, '记忆工作台'),
              h('div', { className: 'lm-subnav-list' },
                VIEWS.map(function (v) {
                  return h('button', {
                    key: v.id, type: 'button',
                    className: 'lm-subnav-item' + (v.id === view ? ' is-active' : ''),
                    onClick: function () {
                      setView(v.id)
                      if (viewRef.current) viewRef.current.scrollTop = 0
                    }
                  },
                    h(Icon, { name: v.icon, size: 16 }),
                    h('span', { className: 'lbl' }, v.label),
                    h('span', { className: 'cnt' }, v.no))
                })),
              h('div', { className: 'lm-subnav-note' },
                h('div', { className: 'k' }, '内核链路'),
                h('div', { className: 'v' }, '冷库 → 温提炼 → 双门检索 → 编目'),
                h('div', { className: 'v', style: { color: up ? 'var(--lm-ok)' : 'var(--lm-red)', marginTop: '4px' } },
                  up ? '四个环节均在线' : '服务离线，链路中断'))),

            h('main', { className: 'lm-view', ref: viewRef },
              h('div', { className: 'lm-view-inner' }, pages[view]))),

          h('div', { className: 'lm-foot' },
            h('span', null, '数据来自本机 LibMem · 每 15 秒自动刷新' + (autoRefresh ? '' : '（已暂停）')),
            h('span', null, '七个二级页面 · 状态页只读 · 1.5 记忆增强（默认开，改完需重启桥）· 知识库原文入库 · 条目可删')),

          toastMsg ? h('div', { className: 'lm-toast is-on' }, toastMsg) : null)
      }

      // ---------------------------------------------------------------- 会话里的记忆开关
      /**
       * 输入框旁边的小 chip：`● 记忆 开 / 关`，点一下切总开关。
       *
       * 为什么放这儿：开关是**边聊边用**的东西 —— 想临时不记这一段时人正停在输入框上，
       * 不该再导航到侧栏里去点。状态也必须一直看得见：关着的时候最怕的是
       * 「以为在记，其实没记」和「以为关了，其实在记」。
       *
       * 与记忆页的开关**共用同一个状态源**（memory-switch.json，走 /libmem/action →
       * memory_switch），不另造一份，两处永远一致。
       */
      function MemoryChip () {
        var s = React.useState({ paused: null, busy: false, offline: false })
        var st = s[0]
        var setSt = s[1]
        var alive = React.useRef(true)

        function pull () {
          return getJson('libmem/status').then(function (j) {
            if (!alive.current) return
            if (!j) {
              setSt(function (p) { return { paused: p.paused, busy: p.busy, offline: true } })
              return
            }
            setSt(function (p) { return { paused: Boolean(j.paused), busy: p.busy, offline: false } })
          })
        }

        React.useEffect(function () {
          alive.current = true
          ensureStyle()
          pull()
          var t = setInterval(pull, 15000)
          return function () { alive.current = false; clearInterval(t) }
        }, [])

        function toggle () {
          if (st.paused === null || st.busy || st.offline) return
          var next = st.paused   // 关着 → 打开；开着 → 关闭
          setSt({ paused: st.paused, busy: true, offline: false })
          postAction({ action: 'memory_switch', enabled: next }).then(function (j) {
            if (!alive.current) return
            if (!j || j.ok === false) {
              setSt({ paused: st.paused, busy: false, offline: false })
              return
            }
            setSt({ paused: !next, busy: false, offline: false })
            pull()
          })
        }

        var paused = st.paused === true
        var label = st.paused === null ? '记忆 …' : (paused ? '记忆 关' : '记忆 开')
        var title = st.offline
          ? 'LibMem 服务不在线，开关暂时不可用'
          : (paused
              ? '记忆已关闭：不自动检索、不写入冷库。点一下打开'
              : '记忆开着：点一下关闭（之后不自动检索、不写入冷库）')

        return h('button', {
          type: 'button',
          className: 'lm-memchip' + (paused ? ' is-off' : ''),
          title: title,
          'aria-pressed': paused ? 'true' : 'false',
          disabled: st.paused === null || st.busy || st.offline,
          onClick: toggle
        }, h('span', { className: 'dot' }), label)
      }

      // ---------------------------------------------------------------- 侧栏行图标
      function SidebarIcon (props) {
        var size = (props && props.size) || 16
        return h('svg', {
          width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
          stroke: 'currentColor', strokeWidth: 1.7,
          strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': 'true'
        },
        h('path', { d: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20' }),
        h('path', { d: 'M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z' }))
      }

      exports.inject = ['slots']
      exports.apply = function (ctx) {
        if (!React || !ctx || !ctx.slots || typeof ctx.slots.register !== 'function') return
        ensureStyle()

        ctx.slots.inject(SLOT_ROW, function () {
          return ctx.slots.register(
            { name: SLOT_ROW, id: TAB_ID, order: TAB_ORDER, label: function () { return '记忆' } },
            SidebarIcon
          )
        })

        ctx.slots.inject(SLOT_PAGE, function () {
          return ctx.slots.register({ name: SLOT_PAGE, key: TAB_ID }, MemPage)
        })

        // ★ 2026-12-01：会话输入区的记忆开关。它不依赖记忆页是否打开过，
        //   chip 自己 ensureStyle() 一次，样式与页面共用同一份 CSS。
        ctx.slots.inject(SLOT_DOCK, function () {
          return ctx.slots.register(
            { name: SLOT_DOCK, id: TAB_ID + '-switch', order: 40 },
            MemoryChip
          )
        })
      }

      return module.exports
    }
  })
})()
