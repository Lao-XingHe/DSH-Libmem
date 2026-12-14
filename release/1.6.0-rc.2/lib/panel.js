/**
 * LibMem 面板的**宿主侧**：往界面里塞一个小面板，并提供它要用的同源接口。
 *
 * 为什么是"注入一小段脚本"而不是写一个正经的客户端插件
 * ------------------------------------------------------
 * 桌面端（Electron）的 `index.html` 是从安装包静态 dist 直出的，**永远不经过宿主的
 * `renderIndex()`** —— 所以 `tapIndex` 在桌面端不生效。桌面端唯一的注入通道是
 * `webserver/index-inject` 推的结构化行（宿主启动时 `collectIndexInjections()` 一次收集，
 * 经 IPC 交给页面侧逐行应用）。小鲸鱼（`dsh-whale-widget`）踩过这条路的两个坑，这里照抄它的结论：
 *
 *   1. **行必须尽早注册**：那张表是**一次性收集**的，订阅晚于那次收集就永远进不了表。
 *      所以注册动作放在 `apply()` 的第一件事，不放在 `inject([...])` 回调里。
 *   2. **必须用内联 `kind:'script'` 行，不能用 `kind:'script-src'`**：页面侧解释器对
 *      `script-src` 是"加载失败即 reject"，会连 `__DSH_BOOT_READY__` 一起弄挂（应用起不来）；
 *      而内联行由我们自己 `createElement` 并**吞掉 onerror** —— 路由在就加载，不在就静默失败，
 *      宿主永远不会因为面板起不来。
 *
 * 接口一律走**相对路径** `/libmem/*`（与页面同源）：面板不碰跨域，桥本身的 CORS 一个字都不用改。
 *
 * ★ 2026-12-10（1.5 二级页面）：多三组**只读**接口 —— `/libmem/flags`（开关最终值 +
 *   loaded/missing）、`/libmem/index-status`（facts 覆盖 / 状态行边 / FTS 孤儿）、
 *   `/libmem/entry`（单条/批量 facts·status·原文指针）；外加一个维护动作
 *   `rebuild_fts`（默认 dry-run 报数，显式 `dry_run:false` 才写库），以及
 *   设置页的 `set_feature`（白名单 5 键、写 config 前备份、返回 restartRequired）。
 *
 * 安全：这些接口只读状态 + 触发几个既有的运维动作（温提炼 / 重建知识库索引 /
 * 切换自动回忆档位 / 开关记忆纪律 / ★ 卸载与拉起本地模型 / 重建 FTS），不碰密钥。
 * ★ 2026-10-16 起 `/libmem/action` 多了两个**有副作用**的动作：`unload` 会结束
 *   bge 那两个 llama-server 进程、`load` 会把它们拉起来。它们和其余接口同源同栅栏
 *   （回环 Host + 非跨站 + Origin 校验），但因为动了进程，这里的栅栏不是可选项。
 * 仍然加一道轻栅栏：**Host 必须是回环**、
 * `Sec-Fetch-Site: cross-site` 一律拒、带 `Origin` 时必须与 Host 同源或是 `dsh-app://`
 * （桌面壳）。跨站页面既读不到状态，也触发不了动作。
 *
 * @module dsh-libmem/panel
 */
import fs from 'node:fs'
import path from 'node:path'
import { RECALL_MODES } from './recall.js'
import { readExtractConfig, writeExtractConfig, testExtractEndpoint } from './extract-config.js'

/**
 * 面板脚本的路径（随包分发）。
 *
 * 发布包把浏览器端脚本放在 `lib/panel-asset.js`（npm 的 `files` 只列 lib/），
 * 老布局放在包根的 `assets/panel.js`。两个位置都认，优先新位置。
 */
const PANEL_ASSET = (() => {
  const inLib = path.join(import.meta.dirname, 'panel-asset.js')
  return fs.existsSync(inLib) ? inLib : path.join(import.meta.dirname, '..', 'assets', 'panel.js')
})()
/** 注入行里那段内联脚本的指纹，用来去重（宿主可能收集多次）。 */
const FINGERPRINT = '/libmem/panel.js'

/**
 * 插件版本（`package.json` 的 `version`，**单一真源**）。
 *
 * 1.4.x 时页头写死 1.4.1、桥自报 1.4.3、包是 1.4.6，用户看到的数取决于打开哪个面。
 * 现在页头/设置页都读这里；桥版本仍由 `/health` 自报（Python 侧读同一份 package.json）。
 */
const PLUGIN_VERSION = (() => {
  try {
    const pkg = JSON.parse(fs.readFileSync(path.join(import.meta.dirname, '..', 'package.json'), 'utf8'))
    return String(pkg?.version || '')
  } catch {
    return ''
  }
})()

/**
 * 1.5 的五个安全开关。`/libmem/flags` 用它把「开关关着」与「进程是旧代码」分开：
 * 旧进程的 `features_status` 只返回它认识的键，缺哪个 = 那个开关没加载。
 * ⚠️ 与 `v2/services/shared/features.py` 的 `DEFAULTS` 和
 *    `v2/services/C2_mcp_server/libmem_tools.py` 的 `V15_FLAGS` 保持同步。
 *
 * ★ 2026-12-10 用户拍板：`conflict_delivery`（G2 冲突交付）实验失败，已移出
 *   1.5 功能面 —— 键仍在 features.DEFAULTS 里（默认 false，保留回滚/测试），
 *   但**不在本名单、不在设置页「实验项」、不在 set_feature 白名单**。
 */
const V15_FLAGS = [
  ['warm_facts', '事实提炼'],
  ['write_side_status', '新旧版本标注'],
  ['delivery_k10', '多给几条'],
  ['subject_gate', '按人过滤'],
  ['rerank_facts_gate', '值查询精排'],
]

/** set_feature 只允许这五个键（白名单，单一真源）。 */
const V15_FEATURE_KEYS = V15_FLAGS.map(([key]) => key)

/**
 * 注册"把面板脚本挂进页面"的注入行。**必须在 apply() 开头调用**（见文件头第 1 条）。
 *
 * @param {object} ctx - 插件上下文。
 * @returns {() => void} 注销函数（幂等）。
 */
export function registerInjectionRow (ctx) {
  // 内联脚本：自己建 <script src>，**吞掉 onerror**（理由见文件头第 2 条）。
  const inlineText =
    '(function(){try{var d=document.body||document.head||document.documentElement;if(!d)return;' +
    'var s=document.createElement("script");s.src="' + FINGERPRINT + '";' +
    's.onerror=function(){};d.appendChild(s)}catch(e){}})()'

  return ctx.on('webserver/index-inject', (table) => {
    try {
      if (!Array.isArray(table)) return
      for (const row of table) {
        if (!row) continue
        if (row.kind === 'script-src' && row.src === FINGERPRINT) return   // 别的版本推过
        if (row.kind === 'script' && typeof row.text === 'string' &&
            row.text.indexOf(FINGERPRINT) >= 0) return
      }
      table.push({ kind: 'script', placement: 'body', text: inlineText })
    } catch {
      /* 注入失败不该影响宿主启动 */
    }
  })
}

/** 请求是不是可信的第一方（见文件头「安全」）。 */
function trusted (req) {
  try {
    const host = String(req.headers.host || '').toLowerCase()
    const hostname = host.replace(/:\d+$/, '').replace(/^\[/, '').replace(/\]$/, '')
    const loopback = hostname === 'localhost' || hostname.endsWith('.localhost') ||
      hostname === '::1' || /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(hostname)
    if (!loopback) return false
    if (String(req.headers['sec-fetch-site'] || '').toLowerCase() === 'cross-site') return false
    const origin = req.headers.origin
    if (!origin) return true                                  // 同源导航 / 本地脚本
    if (String(origin).startsWith('dsh-app://')) return true   // 桌面壳
    try {
      const o = new URL(String(origin))
      return o.host.toLowerCase() === host                     // 与 Host 同源
    } catch {
      return false
    }
  } catch {
    return false
  }
}

/** 统一的 JSON 响应。 */
function sendJson (res, status, payload) {
  const body = Buffer.from(JSON.stringify(payload), 'utf8')
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': body.length,
    'Cache-Control': 'no-store',
  })
  res.end(body)
}

/** 读请求体（限长，别让面板接口变成"谁都能塞 100MB"的洞）。 */
function readBody (req, limit = 64 * 1024) {
  return new Promise((resolve) => {
    let size = 0
    const chunks = []
    req.on('data', (chunk) => {
      size += chunk.length
      if (size > limit) {
        resolve('')
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')))
    req.on('error', () => resolve(''))
  })
}

/**
 * 写 `config.yaml` 前先备份（**同目录**，文件名带时间戳，失败即中止，绝不先写后备份）。
 */
function backupConfig (configPath) {
  const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15)
  for (let i = 0; i < 100; i++) {
    const suffix = i ? `-${i}` : ''
    const target = `${configPath}.bak-set-feature-${stamp}${suffix}`
    try {
      fs.copyFileSync(configPath, target, fs.constants.COPYFILE_EXCL)
      return target
    } catch (error) {
      if (error && error.code === 'EEXIST') continue
      throw error
    }
  }
  throw new Error('备份文件名连续冲突（同一秒写太多次？）')
}


/** 解析 config.yaml 的真实路径（桥自报 paths.configPath，兜底 baseDir + config.yaml）。 */
async function resolveConfigPath (service) {
  let configPath = ''
  try {
    const health = await service.health(3000)
    configPath = (health && health.paths && health.paths.configPath) ||
      (health && health.paths && health.paths.baseDir ? path.join(health.paths.baseDir, 'config.yaml') : '')
  } catch {
    configPath = ''
  }
  return configPath && fs.existsSync(configPath) ? configPath : ''
}
/** 把一行拆成「正文 + 行内注释」，注释只在 `#` 前面是空白时才算。 */
function splitInlineComment (line) {
  const idx = line.indexOf('#')
  if (idx < 0) return [line, '']
  if (idx === 0 || /\s/.test(line[idx - 1])) return [line.slice(0, idx), line.slice(idx)]
  return [line, '']
}

/**
 * 只改 `features.<key>` 的布尔值，**其余内容（注释/顺序/其他键）原样保留**。
 *
 * 为什么不用 YAML 解析再整体写回：`config.yaml` 里有大量注释，整体 dump 会把它们
 * 全丢掉；面板写配置是个低频动作，最需要的是「看得见的改动只有一行」。
 *
 * @returns {{previous: boolean|null, changed: boolean, backupPath: string}}
 */
function writeFeatureFlag (configPath, key, enabled) {
  const raw = fs.readFileSync(configPath, 'utf8')
  const eol = raw.includes('\r\n') ? '\r\n' : '\n'
  const lines = raw.split(/\r?\n/)
  const value = enabled ? 'true' : 'false'
  let featureIdx = -1
  for (let i = 0; i < lines.length; i++) {
    if (/^features\s*:\s*(#.*)?$/.test(lines[i])) { featureIdx = i; break }
    // 兜底：`features: {}` 这种流式空段也当成空段处理，避免后面再追加一个同名键
    if (/^features\s*:\s*\{\s*\}\s*(#.*)?$/.test(lines[i])) {
      const [, comment] = splitInlineComment(lines[i])
      lines[i] = 'features:' + (comment ? ' ' + comment : '')
      featureIdx = i
      break
    }
  }

  let previous = null
  let changed = false

  if (featureIdx < 0) {
    // 连 features: 段都没有：文件末尾补一段（不加注释，保持最小改动）
    if (lines.length && lines[lines.length - 1] === '') lines.pop()
    lines.push('features:', `  ${key}: ${value}`, '')
    changed = true
  } else {
    let keyIdx = -1
    for (let i = featureIdx + 1; i < lines.length; i++) {
      const line = lines[i]
      if (/^\s*$/.test(line)) continue
      if (!/^\s/.test(line)) break                 // 到了下一个顶层键
      if (/^\s*#/.test(line)) continue             // 段内注释
      const m = line.match(/^(\s{1,8})([A-Za-z0-9_]+)\s*:\s*(.*)$/)
      if (m && m[2] === key) { keyIdx = i; break }
    }
    if (keyIdx >= 0) {
      const [body, comment] = splitInlineComment(lines[keyIdx])
      // 保留「值」和行内注释之间原来的空白（原文是几个空格就还几个）
      const gapMatch = body.match(/\s+$/)
      const gap = gapMatch ? gapMatch[0] : ''
      const m = body.trimEnd().match(/^(\s*[^:]+:\s*)(.*?)$/)
      if (m) {
        const oldValue = String(m[2] || '').trim().toLowerCase()
        previous = oldValue === 'true' ? true : oldValue === 'false' ? false : null
        const nextLine = m[1] + value + gap + comment
        if (nextLine !== lines[keyIdx]) { lines[keyIdx] = nextLine; changed = true }
      }
    } else {
      // 段在、键不在：紧跟段头插入一行（YAML 缩进 2 空格，与全文件一致）
      lines.splice(featureIdx + 1, 0, `  ${key}: ${value}`)
      changed = true
    }
  }

  const backupPath = backupConfig(configPath)
  if (changed) {
    const tmp = `${configPath}.tmp-set-feature-${process.pid}-${Date.now()}`
    try {
      fs.writeFileSync(tmp, lines.join(eol), 'utf8')
      fs.renameSync(tmp, configPath)
    } catch (error) {
      try { fs.unlinkSync(tmp) } catch { /* 临时文件删不掉不盖住真正的错 */ }
      throw error
    }
  }
  return { previous, changed, backupPath }
}

/**
 * 状态层四数（1.6「状态」页的 `status.state`）—— 只读快照，不碰工具面。
 *
 * 为什么单独一条路：工具面 38 是验收硬条件（`check.ps1` 数 `/tools`），
 * 所以统计面**另开** `GET /state`（桥里只读 `state2.db`，`mode=ro`），
 * 不注册成第 39 个工具。
 *
 * 失败一律返回「四数 null + error」的对象：页面拿到 `state` 但数字为 null →
 * 四个数字显示「—」，不会因为状态库读不动把整个 `/libmem/status` 弄成 500。
 * 10 秒 TTL：面板自己 15 秒轮询一次，别让每次刷新都去开 245MB 的库。
 */
const STATE_TTL_MS = 10_000
let stateCache = { at: 0, base: '', value: null }

async function probeStateStats (service) {
  const base = String(service?.base || '').replace(/\/+$/, '')
  if (!base) return null
  if (stateCache.value && stateCache.base === base && Date.now() - stateCache.at < STATE_TTL_MS) {
    return stateCache.value
  }
  const numOrNull = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null)
  try {
    const response = await fetch(`${base}/state`, { signal: AbortSignal.timeout(4000) })
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const raw = await response.json()
    const value = {
      claims: numOrNull(raw?.claims),
      verified: numOrNull(raw?.verified),
      conflict: numOrNull(raw?.conflict),
      stale: numOrNull(raw?.stale),
      enabled: raw?.enabled !== false,
      db: raw?.db ?? null,
      as_of: raw?.as_of ?? null,
      source: raw?.source ?? 'fact_state_v2',
      error: raw?.error ?? null,
    }
    stateCache = { at: Date.now(), base, value }
    return value
  } catch (error) {
    return {
      claims: null, verified: null, conflict: null, stale: null,
      enabled: false, db: null, as_of: null, source: 'fact_state_v2',
      error: String(error?.message ?? error),
    }
  }
}

/**
 * 组装状态报文（面板显示什么，这里就返回什么）。
 *
 * @param {object} deps
 * @returns {Promise<object>}
 */
async function buildStatus ({ service, gate, settings, toolCount, probeModels, writeStatusFile, modelControl, memorySwitch = null }) {
  const status = service.status
  const health = await service.health(4000).catch(() => null)
  const models = await probeModels(service.base).catch(() => null)
  // ★ 2026-10-16：本地模型（4B / bge-m3 / bge-reranker）此刻在不在显存里 ——
  //   面板的「卸载模型 / 拉起模型」按钮靠它决定显示哪个、以及要不要禁用。
  const modelsCtl = modelControl ? await modelControl.state().catch(() => null) : null

  let write = null
  try {
    write = JSON.parse(fs.readFileSync(writeStatusFile, 'utf8'))
  } catch {
    write = null
  }

  return {
    at: new Date().toISOString(),
    tools: toolCount,
    // ★ 2026-12-10：插件版本（页头徽章 / 设置页「只读信息」用）。桥版本仍在
    //   `service.version`（来自 /health），两个数分开显示，别再混成一个。
    pluginVersion: PLUGIN_VERSION || null,
    // ★ 2026-12-01：记忆总开关（顶栏那个按钮读这里）。
    //   `paused=true` = 不自动检索、不写入冷库；工具面仍可用（面板自己要读条目）。
    paused: memorySwitch ? memorySwitch.paused === true : false,
    switchFile: memorySwitch?.file ?? null,
    service: {
      up: Boolean(health),
      mode: status.mode,
      pid: status.pid,
      base: service.base,
      version: health?.version ?? null,
      calls: status.calls,
      failures: status.failures,
      restarts: status.restarts,
      lastError: status.lastError ?? null,
      baseDir: health?.paths?.baseDir ?? null,
      coldVault: health?.paths?.coldVault ?? null,
      poller: health?.poller ?? null,
    },
    models: models ?? null,
    // ★ 2026-12-14（1.6）：状态层四数（claims / verified / conflict / stale）。
    //   来源：桥的 GET /state（只读 state2.db 的 fact_state_v2 快照）。
    //   `enabled` 是 LIBMEM_STATE_LAYER 开关的生效值；**读数不依赖它**（快照只读）。
    state: await probeStateStats(service),
    // ★ 2026-10-16：本地模型控制面（卸载 / 需要时自动拉起）。
    modelsCtl,
    recall: {
      enabled: gate.status.enabled,
      mode: gate.settings.mode,
      // ★ 2026-10-12：档位说明 + 四个可选值 + 纪律开关，直接给界面用 ——
      //   文案只在 `recall.js` 里写一份，界面不再自己编（生图判断踩过"档位只写不读"）。
      modeLabel: RECALL_MODES[gate.settings.mode]?.label ?? gate.settings.mode,
      modeHint: RECALL_MODES[gate.settings.mode]?.hint ?? '',
      modes: Object.entries(RECALL_MODES).map(([key, m]) => ({ key, label: m.label, hint: m.hint })),
      // ★ 2026-12-01（V1.4 对齐）：`always_query=true` 时四档只管 off，界面必须说实话，
      //   否则「设置了 smart 却每条都翻」会被当成 bug。取值来自闸门的策略快照。
      alwaysQuery: gate.status.queryPolicy ? gate.status.queryPolicy.always_query : null,
      discipline: gate.status.discipline,
      decisions: gate.status.decisions,
      recalls: gate.status.recalls,
      explicit: gate.status.explicit,
      skipped: gate.status.skipped,
      injections: gate.status.injections,
      adopted: gate.status.adopted,
      failures: gate.status.failures,
      coldStarts: gate.status.coldStarts,
      last: gate.status.lastRecall,
      lastDecision: gate.status.lastDecision,
      lastFeedback: gate.status.lastFeedback,
    },
    write,
  }
}

/**
 * 注册面板要用的路由。**由调用方在 `ctx.inject(['webServer'], …)` 里调用**
 * —— 这样 webServer 缺席时只是没有面板，工具面照常。
 *
 * @param {object} ctx - 已注入 webServer 的上下文。
 * @param {object} deps - `{ service, gate, settings, toolCount, log }`。
 * @returns {() => void} 注销全部路由。
 */
export function registerRoutes (ctx, { service, gate, settings, toolCount, probeModels, writeStatusFile, modelControl = null, memorySwitch = null, log = () => {} }) {
  const disposers = []

  const register = (route) => {
    try {
      disposers.push(ctx.webServer.register(route))
    } catch (error) {
      // 路由重复（比如同 profile 里挂了两份插件）不该把插件拖垮
      log(`面板路由 ${route.path} 注册失败：${String(error)}`)
    }
  }

  // ---- 面板脚本本身 ----
  register({
    kind: 'exact',
    path: '/libmem/panel.js',
    handler: (req, res) => {
      let js = ''
      try {
        js = fs.readFileSync(PANEL_ASSET, 'utf8')
      } catch (error) {
        res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' })
        res.end(`panel.js 读不到：${String(error)}`)
        return
      }
      const body = Buffer.from(js, 'utf8')
      res.writeHead(200, {
        'Content-Type': 'application/javascript; charset=utf-8',
        'Content-Length': body.length,
        'Cache-Control': 'no-store',
      })
      res.end(body)
    },
  })

  // ---- 状态 ----
  register({
    kind: 'exact',
    path: '/libmem/status',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        sendJson(res, 200, await buildStatus({ service, gate, settings, toolCount, probeModels, writeStatusFile, modelControl, memorySwitch }))
      } catch (error) {
        sendJson(res, 500, { error: String(error?.message ?? error) })
      }
    },
  })

  // ---- 馆藏分布（二级页面「馆藏」用；2026-11-05 随五页界面补上）----
  register({
    kind: 'exact',
    path: '/libmem/facets',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        const r = await service.call('library', { action: 'facets', limit: 20 })
        sendJson(res, 200, r)
      } catch (error) {
        // 分布拿不到时给空结构：界面显示空态，而不是一个坏掉的接口
        sendJson(res, 200, {
          ok: false, items_total: 0, classes: [], subclasses: [], months: [], top_terms: [],
          message: String(error?.message ?? error),
        })
      }
    },
  })

  // ---- 试搜 ----
  register({
    kind: 'exact',
    path: '/libmem/search',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        const url = new URL(req.url, 'http://localhost')
        const q = (url.searchParams.get('q') || '').trim()
        if (!q) return sendJson(res, 200, { items: [] })
        const result = await service.call('memory_search', { query: q, top_k: 3, depth: 'L1' })
        let items = (result?.items ?? []).map((it) => ({
          memory_id: it.memory_id,
          summary: it.summary,
          task_type: it.header?.task_type ?? it.task_type ?? '',
          source_date: it.header?.source_date ?? it.source_date ?? '',
          // 命中卡上的相关度与出处（界面不再自己编分数）
          score: it.header?.score ?? it.confidence ?? null,
          ref: it.content_path ?? it.header?.content_path ?? '',
          // ★ 2026-12-10（P1-1）：`header` 不再整段剥掉 —— 至少把来源范围（三态）
          //   与原始 header 透传出去。桥返回的 header 里有 scope（B6 交付面已带）；
          //   顶层 scope 是 2026-12-10 抬上来的（memory_search 抬字段白名单也含它）。
          scope: it.header?.scope ?? it.scope ?? '',
          header: it.header ?? null,
        }))
        // ★ 2026-12-10（R4）：把索引层（G1 status / facts / 原文指针）合并进命中卡。
        //   `memory_search` 的条目不保证带这些字段，所以按 id 再读一次；`memory_index_entry`
        //   读的是 `fact_status` 原貌，**不依赖 G2 开关**（G2 只管交付排序与说明行）。
        //   旧进程（没有这个工具）时静默降级成 1.4 的字段，页面不报错、不阻塞检索。
        let indexReady = false
        try {
          const ids = items.map((it) => String(it.memory_id || '')).filter(Boolean)
          if (ids.length) {
            const extra = await service.call('memory_index_entry', { ids })
            const byId = new Map(((extra?.items ?? [])).map((e) => [String(e.memory_id || ''), e]))
            items = items.map((it) => {
              const e = byId.get(String(it.memory_id || ''))
              if (!e) return it
              return {
                ...it,
                scope: e.scope || it.scope || '',
                status: e.status || 'unknown',
                facts: Array.isArray(e.facts) ? e.facts : [],
                superseded_note: e.superseded_note || '',
                ref: e.ref || it.ref,
                char_start: e.char_start ?? null,
                has_raw: Boolean(e.has_raw),
              }
            })
            indexReady = true
          } else {
            indexReady = true
          }
        } catch {
          indexReady = false
        }
        sendJson(res, 200, { items, dimension: result?.dimension ?? null, indexReady })
      } catch (error) {
        sendJson(res, 200, { items: [], error: String(error?.message ?? error) })
      }
    },
  })

  // ---- 条目清单（二级页面「条目」用；2026-12-01 加）----
  //   日期区间 + 会话段 + 关键词 + 分页，一条一条列出来，每条带 memory_id 供删除。
  register({
    kind: 'exact',
    path: '/libmem/entries',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        const sp = new URL(req.url, 'http://localhost').searchParams
        const r = await service.call('memory_entries', {
          from_date: sp.get('from') || '',
          to_date: sp.get('to') || '',
          segment: sp.get('segment') || '',
          query: sp.get('q') || '',
          offset: Number(sp.get('offset') || 0),
          limit: Number(sp.get('limit') || 60),
        })
        sendJson(res, 200, r)
      } catch (error) {
        sendJson(res, 200, {
          ok: false, total: 0, returned: 0, items: [],
          message: String(error?.message ?? error),
        })
      }
    },
  })

  // ---- 会话段清单（「按会话查」的左栏）----
  register({
    kind: 'exact',
    path: '/libmem/sessions',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        const sp = new URL(req.url, 'http://localhost').searchParams
        const r = await service.call('memory_sessions', {
          from_date: sp.get('from') || '',
          to_date: sp.get('to') || '',
          limit: Number(sp.get('limit') || 40),
        })
        sendJson(res, 200, r)
      } catch (error) {
        sendJson(res, 200, { ok: false, total: 0, items: [], message: String(error?.message ?? error) })
      }
    },
  })

  // ---- 1.5 开关（只读）----
  //   为什么不是一个「开关控制面」：改配置走 `v2/config.yaml → features`，
  //   界面只负责把「最终值 + 来源」和「进程有没有加载这个开关」说清楚。
  //   后者靠「进程返回的键集 vs 1.5 五开关」求差 —— 这样「开关是关的」和
  //   「进程还是旧代码」在界面上是两件不同的事。
  register({
    kind: 'exact',
    path: '/libmem/flags',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      const shape = {}
      let raw = null
      let declaredMissing = null
      let error = ''
      try {
        const result = await service.call('features_status', {})
        raw = result?.flags ?? {}
        // 新进程会自带 missing（由 Python 的 V15_FLAGS 算，**单一真源**）；
        // 旧进程不返回这个字段，就用宿主这份名单求差兜底。
        if (Array.isArray(result?.missing)) declaredMissing = result.missing.map(String)
      } catch (err) {
        error = String(err?.message ?? err)
      }
      const localMissing = V15_FLAGS
        .map(([key]) => key)
        .filter((key) => !(raw && Object.hasOwn(raw, key)))
      const missing = (declaredMissing || localMissing)
        .filter((key) => V15_FLAGS.some(([k]) => k === key))
      for (const [key, name] of V15_FLAGS) {
        const got = raw && Object.hasOwn(raw, key) ? raw[key] : null
        if (!got) {
          shape[key] = { name, enabled: false, source: 'missing' }
        } else {
          shape[key] = {
            name,
            enabled: got.enabled === true,
            source: String(got.source || 'default'),
          }
        }
      }
      sendJson(res, 200, {
        ok: !error,
        flags: shape,
        loaded: !error && missing.length === 0,
        missing,
        expected: V15_FLAGS.map(([key]) => key),
        configPath: 'v2/config.yaml → features',
        pluginVersion: PLUGIN_VERSION || null,
        ...(error ? { error } : {}),
      })
    },
  })

  // ---- 1.5 索引层体检（只读）----
  //   工具不存在（旧进程）时回 `ok:false, mounted:false`，界面画「接口未挂载」，
  //   而不是把 500 抛给页面 —— 空态与故障必须是两种画法。
  register({
    kind: 'exact',
    path: '/libmem/index-status',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        const r = await service.call('memory_index_status', {})
        sendJson(res, 200, r && typeof r === 'object' ? r : { ok: false, mounted: true })
      } catch (error) {
        sendJson(res, 200, {
          ok: false,
          mounted: false,
          measuredAt: '',
          error: String(error?.message ?? error),
          facts: { total: 0, withFacts: 0, emptyArray: 0, nullRows: 0, invalid: 0 },
          scope: { current: 0, legacy: 0, unknown: 0 },
          cache: { enabled: true, entries: 0, size_mb: 0.0 },
          status: { table: false, rows: 0, current: 0, superseded: 0, edges: 0, edgesTable: false, conflicts: 0 },
          declarations: { table: false, rows: 0, edges: 0, note: '1.4 旧声明层，与 G1 不同源' },
          fts: {
            summary: { table: false, rows: 0, memories: 0, orphans: 0 },
            raw: { table: false, rows: 0, meta: 0, metaTable: false, orphans: 0 },
          },
        })
      }
    },
  })

  // ---- 1.5 单条 / 批量索引层数据（只读）----
  //   `id=` 单条，`ids=a,b,c` 批量；两段都走同一个工具，单条与批量的形状一致。
  register({
    kind: 'exact',
    path: '/libmem/entry',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        const sp = new URL(req.url, 'http://localhost').searchParams
        const id = (sp.get('id') || '').trim()
        const ids = String(sp.get('ids') || '').split(',')
          .map((s) => s.trim()).filter(Boolean)
        if (!id && ids.length === 0) return sendJson(res, 200, { ok: true, items: [] })
        const r = await service.call(
          'memory_index_entry',
          id ? { memory_id: id, ids } : { ids },
        )
        sendJson(res, 200, r ?? { ok: true, items: [] })
      } catch (error) {
        sendJson(res, 200, { ok: false, mounted: false, items: [], error: String(error?.message ?? error) })
      }
    },
  })

  // ---- 1.5.1 知识库（库层 / 检索 / 打开原文）：三条只读 ----
  //   四个新工具由 Python 侧提供（knowledge_docs / knowledge_retrieve /
  //   knowledge_import / knowledge_rebuild）。旧进程（没有这些工具）时回
  //   `ok:false, mounted:false`，页面画「接口未挂载」，与 1.5 索引层同一套降级口径。
  const KB_EMPTY_STATUS = {
    ok: false, mounted: false, docs: 0, docs_active: 0, chunks: 0, fts_rows: 0,
    embed_rows: 0, files_on_disk: 0, by_kind: {}, by_project: {}, by_mime: {},
    kind_label: { plan: 'AI 计划', spec: '设定', note: '笔记', doc: '文档' },
    pending: 0, message: '知识库接口未挂载（运行中的桥还是旧代码）',
  }

  register({
    kind: 'exact',
    path: '/libmem/kb/status',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      try {
        const r = await service.call('knowledge_docs', { action: 'stats' })
        sendJson(res, 200, r && typeof r === 'object' ? r : { ...KB_EMPTY_STATUS, mounted: true })
      } catch (error) {
        sendJson(res, 200, { ...KB_EMPTY_STATUS, error: String(error?.message ?? error) })
      }
    },
  })

  register({
    kind: 'exact',
    path: '/libmem/kb/docs',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      const sp = new URL(req.url, 'http://localhost').searchParams
      try {
        const r = await service.call('knowledge_docs', {
          action: 'list',
          limit: Number(sp.get('limit') || 60),
          offset: Number(sp.get('offset') || 0),
          project: sp.get('project') || '',
          kind: sp.get('kind') || '',
          q: sp.get('q') || '',
        })
        sendJson(res, 200, r && typeof r === 'object' ? r : { ok: false, items: [], total: 0 })
      } catch (error) {
        sendJson(res, 200, {
          ok: false, mounted: false, total: 0, items: [],
          error: String(error?.message ?? error),
        })
      }
    },
  })

  register({
    kind: 'exact',
    path: '/libmem/kb/search',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      const sp = new URL(req.url, 'http://localhost').searchParams
      const query = (sp.get('q') || '').trim()
      if (!query) return sendJson(res, 200, { ok: true, found: false, hits: [], message: '未找到：查询是空的' })
      try {
        const r = await service.call('knowledge_retrieve', {
          query,
          top_k: Number(sp.get('top') || 8),
          project: sp.get('project') || '',
          kind: sp.get('kind') || '',
          days: Number(sp.get('days') || 0),
          path_prefix: sp.get('prefix') || '',
        })
        sendJson(res, 200, r && typeof r === 'object' ? r : { ok: false, found: false, hits: [] })
      } catch (error) {
        sendJson(res, 200, {
          ok: false, mounted: false, found: false, hits: [],
          message: '知识库检索接口未挂载（运行中的桥还是旧代码）',
          error: String(error?.message ?? error),
        })
      }
    },
  })

  register({
    kind: 'exact',
    path: '/libmem/kb/doc',
    handler: async (req, res) => {
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      const sp = new URL(req.url, 'http://localhost').searchParams
      const docId = (sp.get('id') || '').trim()
      if (!docId) return sendJson(res, 200, { ok: false, found: false, message: '未找到：没有给 doc_id' })
      try {
        const r = await service.call('knowledge_docs', {
          action: 'get',
          doc_id: docId,
          seq: Number(sp.get('seq') || 0),
          count: Number(sp.get('count') || 3),
        })
        sendJson(res, 200, r && typeof r === 'object' ? r : { ok: false, found: false })
      } catch (error) {
        sendJson(res, 200, {
          ok: false, mounted: false, found: false,
          error: String(error?.message ?? error),
        })
      }
    },
  })

  // ---- 动作 ----
  register({
    kind: 'exact',
    path: '/libmem/action',
    handler: async (req, res) => {
      if (req.method !== 'POST') return sendJson(res, 405, { error: 'method not allowed' })
      if (!trusted(req)) return sendJson(res, 403, { error: 'forbidden' })
      let payload = {}
      try {
        payload = JSON.parse(await readBody(req) || '{}')
      } catch {
        return sendJson(res, 400, { error: 'bad json' })
      }
      const action = String(payload.action || '')
      try {
        if (action === 'extract') {
          const r = await service.call('memory_extract', {})
          return sendJson(res, 200, { ok: true, started: true, detail: r?.status ?? '' })
        }
        if (action === 'reindex') {
          // ★ 2026-12-11 知识库注册名三合一：重建索引并入 knowledge_rebuild(scope="index", dry_run=False)，
          //   返回报告与旧口径逐键相同；旧名已从 1.6 桥撤掉（41→38），直呼会 404。
          const r = await service.call('knowledge_rebuild', { scope: 'index', dry_run: false })
          return sendJson(res, 200, { ok: true, started: true, detail: r?.docs_in_index ?? '' })
        }
        if (action === 'recall') {
          // ★ 2026-10-12：档位从"只有 off/smart 两档"扩成四档（照生图判断）。
          //   合法值以 `RECALL_MODES` 为准；`enabled` 仍可单独传（兼容旧面板脚本）。
          let mode = gate.settings.mode
          if (payload.mode !== undefined) {
            if (!Object.hasOwn(RECALL_MODES, String(payload.mode))) {
              return sendJson(res, 400, {
                error: `unknown mode: ${payload.mode}`,
                allowed: Object.keys(RECALL_MODES),
              })
            }
            mode = gate.setMode(String(payload.mode))
          } else if (payload.enabled !== undefined) {
            mode = gate.setMode(payload.enabled ? 'smart' : 'off')
          }
          // ★ 2026-12-01：暂停期间手动切档位 = 明确要记忆干活 → 顺手把总开关打开。
          //   否则会出现"档位写着 smart、其实还在暂停"的自相矛盾状态。
          if (memorySwitch && memorySwitch.paused && mode !== 'off') {
            memorySwitch.paused = false
            memorySwitch.write()
            log('切档位时顺带打开了记忆总开关')
          }
          log(`面板把自动回忆切成 ${mode}（内存态，重启后回到配置值）`)
          return sendJson(res, 200, {
            ok: true, mode,
            label: RECALL_MODES[mode]?.label ?? mode,
            note: '内存态，重启后回到配置值；要持久就写 profile 的 recall.mode',
          })
        }
        if (action === 'discipline') {
          // 「记忆纪律」提示词段的开关：关掉就只剩贴块（v1 行为）。
          const on = gate.setDiscipline(payload.enabled !== false)
          log(`面板把记忆纪律切成 ${on ? '开' : '关'}（内存态）`)
          return sendJson(res, 200, { ok: true, discipline: on, note: '内存态，重启后回到配置值' })
        }
        // ★ 2026-12-01：**记忆总开关**（顶栏那个按钮）。
        //   `enabled=true` = 记忆开着；`false` = 暂停（不自动检索、不写入冷库）。
        //   只停"自动"，工具面照常 —— 否则面板的条目页与删除按钮会一起瘫。
        //   与档位切换不同：这个**持久**（写 memory-switch.json），重启后保持。
        if (action === 'memory_switch') {
          if (!memorySwitch) return sendJson(res, 400, { error: '总开关未挂载（插件版本过旧？）' })
          const paused = memorySwitch.set(payload.enabled === false)
          return sendJson(res, 200, {
            ok: true,
            paused,
            mode: gate.settings.mode,
            note: paused
              ? '记忆已关闭：不自动检索、不写入冷库；工具仍可手动调用（面板自己要读条目）'
              : '记忆已打开：自动回忆恢复到原档位',
          })
        }
        // ★ 2026-10-16：本地模型的两个控件（用户要求）。
        //   `unload` = 立刻把 4B + 两个 bge 的显存还回去；
        //   `load`   = 手动拉起（卸载按钮在"已经卸载"时变成它，保证总有回来的路，
        //              哪怕「需要时自动拉起」是关的）；
        //   `autoload` = 那个开关本身，**持久**（落 models.stateFile）。
        if (action === 'unload') {
          if (!modelControl) return sendJson(res, 400, { error: '模型控制未挂载（插件未启用 models 段）' })
          const report = await modelControl.unload()
          log(`面板卸载本地模型：残留=${report.residual.length ? report.residual.join('、') : '无'}`)
          return sendJson(res, 200, { ok: true, report })
        }
        if (action === 'load') {
          if (!modelControl) return sendJson(res, 400, { error: '模型控制未启用' })
          // force：手动点的，不受「需要时自动拉起」开关限制。
          const result = await modelControl.ensureReady({ force: true })
          log(`面板手动拉起本地模型：${JSON.stringify(result.started ?? result.reason ?? result.skipped)}`)
          return sendJson(res, 200, { ok: true, ...result })
        }
        if (action === 'autoload') {
          if (!modelControl) return sendJson(res, 400, { error: '模型控制未启用' })
          const on = modelControl.setAutoload(payload.enabled !== false)
          return sendJson(res, 200, {
            ok: true,
            autoload: on,
            note: '持久开关：关掉之后，被卸载的模型不会被任何工具调用自动拉回来',
          })
        }
        // ★ 2026-10-24：馆藏入口（P3）—— 面板能翻目录：分布 / 按一级类 / 按二级类。
        if (action === 'facets') {
          const r = await service.call('library', { action: 'facets', limit: 20 })
          return sendJson(res, 200, { ok: true, result: r })
        }
        if (action === 'browse') {
          const r = await service.call('library', {
            action: 'browse',
            class_name: String(payload.class_name || ''),
            sub_class: String(payload.sub_class || ''),
            term: String(payload.term || ''),
            limit: Number(payload.limit || 20),
          })
          return sendJson(res, 200, { ok: true, result: r })
        }
        if (action === 'guide') {
          const r = await service.call('library', { action: 'guide' })
          return sendJson(res, 200, { ok: true, result: r })
        }
        // ★ 2026-12-01：删一条记忆（跨五层：冷库原文 / 温层 / 索引 / 分段 / 向量缓存）。
        //   界面点「删除」走这里；`delete_source` 默认 true（用户选了"连原文一起删"），
        //   传 false 才是"只删记忆层、原文留着"。
        if (action === 'delete_entry') {
          const memoryId = String(payload.memory_id || '').trim()
          if (!memoryId) return sendJson(res, 400, { error: 'memory_id 必填' })
          const r = await service.call('memory_delete', {
            memory_id: memoryId,
            delete_source: payload.delete_source !== false,
          })
          log(`面板删除记忆 ${memoryId}：${JSON.stringify(r?.layers ?? r?.error ?? '')}`)
          return sendJson(res, 200, r)
        }
        // ★ 2026-12-10（R5）：重建 FTS（摘要 + 原文），顺带清孤儿。
        //   **默认 dry-run**：不传 `dry_run:false` 就只报数 —— 这个动作会重扫全库分词
        //   （约 3~5 秒），界面先拿预检数字给用户看，再明确点一次才真跑。
        if (action === 'rebuild_fts') {
          const dryRun = payload.dry_run !== false
          const r = await service.call('memory_fts_rebuild', { dry_run: dryRun })
          log(`面板重建 FTS（dry_run=${dryRun}）：` +
            JSON.stringify(dryRun ? (r?.summary ?? r?.error ?? '') : (r?.summary_rows ?? r?.error ?? '')))
          return sendJson(res, 200, r)
        }
        // ★ 2026-12-10（1.5 设置页）：改一个 features 开关。
        //   白名单只有 5 个安全键（G2 已弃用，不在名单）；写 config 前**先备份**；
        //   返回 `restartRequired:true` —— 进程启动时只读一次配置，界面必须说清楚。
        if (action === 'set_feature') {
          const key = String(payload.key || '')
          if (!V15_FEATURE_KEYS.includes(key)) {
            return sendJson(res, 400, {
              ok: false,
              error: `unknown feature: ${key}`,
              allowed: V15_FEATURE_KEYS,
            })
          }
          if (typeof payload.enabled !== 'boolean') {
            return sendJson(res, 400, { ok: false, error: 'enabled 必须是 true / false' })
          }
          let configPath = ''
          try {
            const health = await service.health(3000)
            configPath = health?.paths?.configPath ||
              (health?.paths?.baseDir ? path.join(health.paths.baseDir, 'config.yaml') : '')
          } catch {
            configPath = ''
          }
          if (!configPath || !fs.existsSync(configPath)) {
            return sendJson(res, 200, {
              ok: false,
              error: '找不到 config.yaml（桥没有自报 paths.configPath，或运行在只读环境）',
              restartRequired: false,
            })
          }
          try {
            const r = writeFeatureFlag(configPath, key, payload.enabled)
            const row = V15_FLAGS.find(([k]) => k === key)
            log(`面板写 features.${key}=${payload.enabled}（备份 ${path.basename(r.backupPath)}，需重启桥）`)
            return sendJson(res, 200, {
              ok: true,
              key,
              name: row ? row[1] : key,
              enabled: payload.enabled,
              previous: r.previous,
              changed: r.changed,
              configPath,
              backupPath: r.backupPath,
              restartRequired: true,
              note: '已写入配置；需重启桥（3–5 秒）才生效',
            })
          } catch (error) {
            log(`面板写 features.${key} 失败：${String(error)}`)
            return sendJson(res, 200, { ok: false, error: String(error?.message ?? error) })
          }
        }
        // ★ 2026-12-10（设置页「提炼引擎」）：读当前后端与云端配置（key 只回尾号）。
        if (action === 'extract_status') {
          const cfgPath = await resolveConfigPath(service)
          if (!cfgPath) return sendJson(res, 200, { ok: false, error: '找不到 config.yaml' })
          const cur = readExtractConfig(cfgPath)
          delete cur.key
          return sendJson(res, 200, Object.assign({ ok: true, configPath: cfgPath }, cur))
        }

        // ★ 2026-12-10：保存提炼后端（本地 / 云端）。写 config 前备份；改完需重启桥。
        //   key 留空 = 不覆盖已保存的 key（避免「只想改模型名」把 key 洗掉）。
        if (action === 'set_extract_backend') {
          const mode = payload.mode === 'cloud' ? 'cloud' : 'local'
          const cfgPath = await resolveConfigPath(service)
          if (!cfgPath) {
            return sendJson(res, 200, { ok: false, error: '找不到 config.yaml（桥没自报路径或只读环境）' })
          }
          try {
            const feat = writeFeatureFlag(cfgPath, 'cloud_extract', mode === 'cloud')
            const patch = {}
            if (mode === 'cloud') {
              const key = String(payload.api_key || '').trim()
              const baseUrl = String(payload.base_url || '').trim()
              const model = String(payload.model || '').trim()
              if (key) patch.api_key = JSON.stringify(key)
              if (baseUrl) patch.base_url = JSON.stringify(baseUrl)
              if (model) patch.model = JSON.stringify(model)
            }
            const llm = Object.keys(patch).length ? writeExtractConfig(cfgPath, patch) : { changed: [], backupPath: feat.backupPath }
            log('面板切换提炼后端 -> ' + mode + '（features.cloud_extract=' + (mode === 'cloud') + '，llm 改动 ' + llm.changed.join(',') + '）')
            return sendJson(res, 200, {
              ok: true,
              mode: mode,
              featureChanged: feat.changed,
              llmChanged: llm.changed,
              backupPath: llm.backupPath || feat.backupPath,
              configPath: cfgPath,
              restartRequired: true,
              note: '已写入配置；需重启桥（3–5 秒）才生效'
            })
          } catch (error) {
            log('面板写提炼后端失败：' + String(error))
            return sendJson(res, 200, { ok: false, error: String(error && error.message ? error.message : error) })
          }
        }

        // ★ 2026-12-10：测试云端连通性（8 秒超时）。用刚填的 key，没填就用已保存的。
        if (action === 'test_extract_backend') {
          const cfgPath = await resolveConfigPath(service)
          const saved = cfgPath ? readExtractConfig(cfgPath, { withSecret: true }) : { key: '' }
          const apiKey = String(payload.api_key || '').trim() || saved.key || ''
          const baseUrl = String(payload.base_url || '').trim() || (cfgPath ? readExtractConfig(cfgPath).baseUrl : '')
          const model = String(payload.model || '').trim() || (cfgPath ? readExtractConfig(cfgPath).model : '')
          if (!apiKey) return sendJson(res, 200, { ok: false, error: '还没有 API Key' })
          if (!baseUrl || !model) return sendJson(res, 200, { ok: false, error: '缺少 Base URL 或模型名' })
          const r = await testExtractEndpoint({ baseUrl: baseUrl, model: model, apiKey: apiKey, timeoutMs: 8000 })
          return sendJson(res, 200, Object.assign({ ok: r.ok }, r, { model: model, baseUrl: baseUrl }))
        }
        // ★ 2026-12-10（1.5.1 知识库）：增量入库 / 导入指定文件。
        //   **默认 dry-run 只报数**（与 rebuild_fts 同一口径）：入库会解析 docx/pdf
        //   并写正文与向量，界面先拿「会导入几份、多少块、谁被跳过」再让用户点第二次。
        if (action === 'kb_rebuild' || action === 'kb_import') {
          const dryRun = payload.dry_run !== false
          const r = action === 'kb_rebuild'
            ? await service.call('knowledge_rebuild', { dry_run: dryRun })
            : await service.call('knowledge_import', {
              paths: Array.isArray(payload.paths) ? payload.paths.map(String) : [],
              dry_run: dryRun,
              kind: payload.kind ? String(payload.kind) : '',
            })
          log(`面板知识库 ${action}（dry_run=${dryRun}）：导入 ${r?.imported?.length ?? 0} 份 / ` +
            `块 ${r?.chunks_added ?? 0} / 跳过 ${r?.skipped?.length ?? 0}`)
          return sendJson(res, 200, r)
        }
        return sendJson(res, 400, { error: `unknown action: ${action}` })
      } catch (error) {
        sendJson(res, 200, { ok: false, message: String(error?.message ?? error) })
      }
    },
  })

  // ---- 浏览器形态（非桌面端）也要能出现：tapIndex 那条路 ----
  try {
    disposers.push(ctx.webServer.tapIndex((html) => {
      if (html.indexOf(FINGERPRINT) !== -1) return html
      const tag = `<script defer src="${FINGERPRINT}"></script>`
      return html.indexOf('</body>') !== -1 ? html.replace('</body>', `${tag}</body>`) : html + tag
    }))
  } catch {
    /* 桌面端不生效，不影响 */
  }

  return () => {
    for (const dispose of disposers.reverse()) {
      try {
        dispose()
      } catch {
        /* 卸载期的失败不该盖住真正的错误 */
      }
    }
  }
}
