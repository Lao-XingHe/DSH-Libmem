/**
 * V1.5 二级页面接线 · 宿主侧路由回归测试（2026-12-10）。
 *
 * 为什么用假 service 而不是真起桥：
 *   这一层要验的是**路由契约**（字段形状 / 旧进程降级 / 空表不崩），不是检索质量。
 *   真桥由 `test/test-v15-index-tools.py` 从工具侧覆盖，两边合起来才是完整链路。
 *
 * 覆盖：
 *   1. /libmem/flags 新进程（五开关齐全）vs 旧进程（缺 4 个）vs 接口失败；
 *   2. /libmem/index-status 透传 + 旧进程回 `mounted:false`（页面不崩）；
 *   3. /libmem/entry 单条 / 批量 / 空参数；
 *   4. /libmem/search 合并 status/facts/ref，旧进程静默降级；
 *   5. /libmem/action rebuild_fts 默认 dry-run，显式才真跑；
 *   6. /libmem/status 带 pluginVersion；新路由同样有回环 Host 栅栏。
 *
 * 跑法：`node test/test-v15-panel-routes.mjs`
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

const ROOT = path.resolve(import.meta.dirname, '..')
const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, 'package.json'), 'utf8'))

const results = []
function check (name, fn) {
  try {
    const detail = fn()
    results.push({ name, ok: true, detail: String(detail ?? '') })
  } catch (error) {
    results.push({ name, ok: false, detail: String(error && error.message ? error.message : error) })
  }
}

/* ------------------------------------------------------------------ 假宿主 */
function makeHost () {
  const routes = new Map()
  const webServer = {
    register (route) {
      const key = `${route.kind} ${route.path}`
      if (routes.has(key)) throw new Error(`重复注册 ${key}`)
      routes.set(key, route)
      return () => routes.delete(key)
    },
    tapIndex () { return () => {} },
  }
  return { routes, webServer }
}

function makeReq ({ url = '/', method = 'GET', headers = {}, body = '' } = {}) {
  const listeners = { data: [], end: [], error: [] }
  const req = {
    url,
    method,
    headers: {
      host: '127.0.0.1:51233',
      'sec-fetch-site': 'same-origin',
      origin: 'http://127.0.0.1:51233',
      ...headers,
    },
    on (event, cb) { (listeners[event] || []).push(cb); return req },
    destroy () {},
  }
  setImmediate(() => {
    if (body) for (const cb of listeners.data) cb(Buffer.from(body, 'utf8'))
    for (const cb of listeners.end) cb()
  })
  return req
}

function makeRes () {
  const res = {
    statusCode: 0,
    headers: {},
    body: '',
    writeHead (status, headers) { res.statusCode = status; res.headers = headers || {} },
    end (chunk) { res.body = chunk ? String(chunk) : '' },
  }
  return res
}

async function callRoute (routes, key, opts = {}) {
  // key 允许带查询串（如 `exact /libmem/entry?id=m2`），注册表的键只有路径。
  const routeKey = key.split('?')[0]
  const route = routes.get(routeKey)
  assert.ok(route, `路由 ${routeKey} 没注册`)
  const pathPart = key.includes(' ') ? key.slice(key.indexOf(' ') + 1) : '/'
  const req = makeReq({ ...opts, url: opts.url || pathPart })
  const res = makeRes()
  await route.handler(req, res)
  let json = null
  try { json = JSON.parse(res.body) } catch { /* 非 JSON 保持 null */ }
  return { status: res.statusCode, json, req, res }
}

/* ------------------------------------------------------------------ 假 service */
function makeService (mode = {}) {
  const calls = []
  const flagsFull = {
    warm_facts: { enabled: true, source: 'default' },
    write_side_status: { enabled: true, source: 'default' },
    delivery_k10: { enabled: true, source: 'default' },
    subject_gate: { enabled: true, source: 'default' },
    rerank_facts_gate: { enabled: true, source: 'default' },
    citations: { enabled: true, source: 'default' },
  }
  const flagsOld = {
    warm_facts: { enabled: false, source: 'default' },
    citations: { enabled: true, source: 'default' },
  }
  const entryItem = {
    memory_id: 'm2',
    summary: '用户改用极空间 Z4。',
    scope: 'current',
    source_date: '2026-01-02',
    task_type: '决策',
    layer: 'cold',
    facts: [{ subject: '我', attribute: '存储方案', value: '极空间 Z4', date: '2026-01-02', source_quote: '换成了极空间 Z4。' }],
    status: 'current',
    superseded_note: '另有旧值：群晖 NAS（2025-08-14 已作废）',
    ref: 'D:/vault/2025-08-14.jsonl',
    char_start: 4120,
    has_raw: true,
    raw_excerpt: '换成了极空间 Z4。',
  }
  const service = {
    calls,
    base: 'http://127.0.0.1:8768',
    configPath: '',
    status: { mode: 'reused', pid: 1234, calls: 0, failures: 0, restarts: 0, lastError: null, lastCall: null },
    async health () {
      return {
        version: `LibMem/${pkg.version}（书房 OS 内核）`,
        paths: {
          baseDir: 'D:/data',
          coldVault: 'D:/vault',
          ...(this.configPath ? { configPath: this.configPath } : {}),
        },
        poller: { state: 'idle', detail: '' },
      }
    },
    async call (name, args = {}) {
      calls.push({ name, args })
      if (mode.throwAll) throw new Error('服务不可用（假）')
      switch (name) {
        case 'memory_search':
          return {
            items: [{
              memory_id: 'm2',
              summary: '用户改用极空间 Z4。',
              header: { task_type: '决策', source_date: '2026-01-02', score: 0.82, scope: 'legacy' },
            }],
            dimension: { child: 'A1' },
          }
        case 'memory_index_entry':
          if (mode.oldBridge) throw new Error('memory_index_entry 失败：未知工具')
          return { ok: true, items: mode.noEntry ? [] : [entryItem] }
        case 'features_status':
          return { ok: true, flags: mode.oldBridge ? flagsOld : flagsFull }
        case 'memory_index_status':
          if (mode.oldBridge) throw new Error('memory_index_status 失败：未知工具')
          return {
            ok: true,
            measuredAt: '2026-12-09T19:10:00+08:00',
            facts: { total: 1569, withFacts: 0, emptyArray: 10, nullRows: 1559, invalid: 0 },
            scope: { current: 1177, legacy: 392, unknown: 0 },
            status: { table: false, rows: 0, current: 0, superseded: 0, edges: 0, edgesTable: false, conflicts: 0 },
            declarations: { table: true, rows: 6, edges: 2, note: '1.4 旧声明层' },
            fts: {
              summary: { table: true, rows: 1620, memories: 1569, orphans: 51 },
              raw: { table: true, rows: 1686, meta: 1615, metaTable: true, orphans: 46 },
            },
          }
        case 'memory_fts_rebuild':
          return args.dry_run === false
            ? { ok: true, dryRun: false, summary_rows: 1569, raw_rows: 1569, orphans_removed: 97, ms: 4200 }
            : { ok: true, dryRun: true, summary: { table: true, rows: 1620, memories: 1569, orphans: 51 }, raw: { table: true, rows: 1686, meta: 1615, metaTable: true, orphans: 46 }, orphansRemoved: 97, ms: 2 }
        case 'library':
          return { ok: true, items_total: 0, classes: [] }
        default:
          throw new Error(`未知工具（假）${name}`)
      }
    },
  }
  return service
}

/* ------------------------------------------------------------------ 跑 */
const panel = await import(pathToFileURL(path.join(ROOT, 'lib', 'panel.js')).href)

const service = makeService({})
const { routes, webServer } = makeHost()
panel.registerRoutes({ webServer }, {
  service,
  gate: { status: { enabled: true, discipline: true, decisions: 0, recalls: 0 }, settings: { mode: 'smart' } },
  settings: {},
  toolCount: 37,
  probeModels: async () => ({ embed: { ok: true, ms: 20 } }),
  writeStatusFile: path.join(ROOT, 'no-such-write-status.json'),
  log: () => {},
})

check('注册了 1.5 的三条只读路由', () => {
  for (const p of ['/libmem/flags', '/libmem/index-status', '/libmem/entry']) {
    assert.ok(routes.has(`exact ${p}`), `缺 ${p}`)
  }
  return `共 ${routes.size} 条`
})

/* ---- status / pluginVersion ---- */
{
  const r = await callRoute(routes, 'exact /libmem/status')
  check('status 200 且带 pluginVersion', () => {
    assert.equal(r.status, 200)
    assert.equal(r.json.pluginVersion, pkg.version)
    return `pluginVersion=${r.json.pluginVersion} tools=${r.json.tools}`
  })
}

/* ---- flags：新进程 ---- */
{
  const r = await callRoute(routes, 'exact /libmem/flags')
  check('flags 新进程：loaded=true / missing=[]', () => {
    assert.equal(r.status, 200)
    assert.equal(r.json.ok, true)
    assert.equal(r.json.loaded, true)
    assert.deepEqual(r.json.missing, [])
    assert.equal(r.json.flags.warm_facts.name, '事实提炼')
    assert.equal(r.json.flags.warm_facts.enabled, true)
    assert.equal(r.json.flags.rerank_facts_gate.name, '值查询精排')
    assert.equal(r.json.flags.conflict_delivery, undefined, 'G2 不应出现在 1.5 功能面')
    return `5 个开关，source=${r.json.flags.warm_facts.source}`
  })
}

/* ---- flags：旧进程（缺 4 个）---- */
{
  const old = makeService({ oldBridge: true })
  const host = makeHost()
  panel.registerRoutes({ webServer: host.webServer }, {
    service: old, gate: { status: { enabled: true, discipline: true }, settings: { mode: 'smart' } },
    settings: {}, toolCount: 34, probeModels: async () => ({}),
    writeStatusFile: path.join(ROOT, 'no-such-write-status.json'), log: () => {},
  })
  const r = await callRoute(host.routes, 'exact /libmem/flags')
  check('flags 旧进程：loaded=false 且 missing 正好 4 个', () => {
    assert.equal(r.json.loaded, false)
    assert.deepEqual(r.json.missing, ['write_side_status', 'delivery_k10', 'subject_gate', 'rerank_facts_gate'])
    assert.equal(r.json.flags.write_side_status.source, 'missing')
    return `missing=${r.json.missing.join(',')}`
  })

  const s = await callRoute(host.routes, 'exact /libmem/index-status')
  check('index-status 旧进程：ok=false + mounted=false（不抛 500）', () => {
    assert.equal(s.status, 200)
    assert.equal(s.json.ok, false)
    assert.equal(s.json.mounted, false)
    assert.equal(s.json.facts.total, 0)
    assert.equal(s.json.status.table, false)
    // 旧进程降级结构也要字段齐全（P1-1：scope 三态不能因为接口不可用就缺键）
    assert.deepEqual(s.json.scope, { current: 0, legacy: 0, unknown: 0 })
    return String(s.json.error).slice(0, 40)
  })

  const e = await callRoute(host.routes, 'exact /libmem/entry?id=m2')
  check('entry 旧进程：ok=false + items=[]（页面画空态）', () => {
    assert.equal(e.status, 200)
    assert.equal(e.json.ok, false)
    assert.deepEqual(e.json.items, [])
    return String(e.json.error).slice(0, 40)
  })

  const se = await callRoute(host.routes, 'exact /libmem/search?q=LibMem')
  check('search 旧进程：保留 1.4 字段 + indexReady=false', () => {
    assert.equal(se.status, 200)
    assert.equal(se.json.items.length, 1)
    assert.equal(se.json.items[0].memory_id, 'm2')
    assert.equal(se.json.indexReady, false)
    assert.equal(se.json.items[0].facts, undefined)
    assert.equal(se.json.items[0].ref, '')
    // 旧桥缺 memory_index_entry：降级成 1.4 字段，但 header（含 scope）仍是检索层给的
    assert.equal(se.json.items[0].scope, 'legacy')
    assert.equal(se.json.items[0].header.scope, 'legacy')
    return `items=${se.json.items.length} indexReady=${se.json.indexReady}`
  })
}

/* ---- index-status：新进程透传 ---- */
{
  const r = await callRoute(routes, 'exact /libmem/index-status')
  check('index-status 新进程：facts/status/fts 全在', () => {
    assert.equal(r.status, 200)
    assert.equal(r.json.ok, true)
    assert.equal(r.json.facts.total, 1569)
    assert.equal(r.json.status.table, false)
    assert.equal(r.json.fts.summary.orphans, 51)
    assert.equal(r.json.fts.raw.orphans, 46)
    // P1-1：三态分布原样透传（不是页面自己编的）
    assert.deepEqual(r.json.scope, { current: 1177, legacy: 392, unknown: 0 })
    return `facts 0/1569 · 孤儿 ${r.json.fts.summary.orphans + r.json.fts.raw.orphans}`
  })
}

/* ---- entry ---- */
{
  const one = await callRoute(routes, 'exact /libmem/entry?id=m2')
  check('entry?id= 单条：status/facts/ref 都在', () => {
    assert.equal(one.status, 200)
    assert.equal(one.json.items.length, 1)
    assert.equal(one.json.items[0].status, 'current')
    assert.equal(one.json.items[0].facts.length, 1)
    assert.equal(one.json.items[0].char_start, 4120)
    assert.equal(one.json.items[0].scope, 'current')
    return `${one.json.items[0].status} · ${one.json.items[0].ref}`
  })

  const many = await callRoute(routes, 'exact /libmem/entry?ids=m1,m2')
  check('entry?ids= 批量：把数组传给工具', () => {
    const last = service.calls.filter((c) => c.name === 'memory_index_entry').pop()
    assert.deepEqual(last.args.ids, ['m1', 'm2'])
    return JSON.stringify(last.args)
  })

  const before = service.calls.length
  const empty = await callRoute(routes, 'exact /libmem/entry')
  check('entry 空参数：直接回 []，不调工具', () => {
    assert.deepEqual(empty.json, { ok: true, items: [] })
    assert.equal(service.calls.length, before)
    return '未调用 service'
  })
}

/* ---- search 合并 ---- */
{
  const r = await callRoute(routes, 'exact /libmem/search?q=LibMem')
  check('search 新进程：合并 status/facts/ref/char_start', () => {
    const it = r.json.items[0]
    assert.equal(r.json.indexReady, true)
    assert.equal(it.status, 'current')
    assert.equal(it.facts.length, 1)
    assert.equal(it.ref, 'D:/vault/2025-08-14.jsonl')
    assert.equal(it.char_start, 4120)
    assert.equal(it.superseded_note, '另有旧值：群晖 NAS（2025-08-14 已作废）')
    // P1-1：scope 来自索引层（entry 的 current），同时 header 整段不再被剥掉
    assert.equal(it.scope, 'current')
    assert.equal(it.header && it.header.scope, 'legacy')
    assert.equal(it.header.task_type, '决策')
    return `status=${it.status} facts=${it.facts.length} scope=${it.scope}`
  })

  const call = service.calls.filter((c) => c.name === 'memory_index_entry').pop()
  check('search 只按命中 id 批量补数据', () => {
    assert.deepEqual(call.args.ids, ['m2'])
    return JSON.stringify(call.args)
  })

  const none = await callRoute(routes, 'exact /libmem/search?q=')
  check('search 空查询：不检索、items=[]', () => {
    assert.deepEqual(none.json.items, [])
    return 'ok'
  })
}

/* ---- action: rebuild_fts ---- */
{
  const dry = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST',
    url: '/libmem/action',
    body: JSON.stringify({ action: 'rebuild_fts' }),
  })
  check('rebuild_fts 默认 dry-run', () => {
    assert.equal(dry.status, 200)
    assert.equal(dry.json.dryRun, true)
    const last = service.calls.filter((c) => c.name === 'memory_fts_rebuild').pop()
    assert.deepEqual(last.args, { dry_run: true })
    return `orphansRemoved=${dry.json.orphansRemoved}`
  })

  const real = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST',
    url: '/libmem/action',
    body: JSON.stringify({ action: 'rebuild_fts', dry_run: false }),
  })
  check('rebuild_fts 显式 dry_run:false 才真跑', () => {
    assert.equal(real.json.dryRun, false)
    assert.equal(real.json.summary_rows, 1569)
    const last = service.calls.filter((c) => c.name === 'memory_fts_rebuild').pop()
    assert.deepEqual(last.args, { dry_run: false })
    return `summary=${real.json.summary_rows} raw=${real.json.raw_rows}`
  })

  const bad = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST', url: '/libmem/action', body: JSON.stringify({ action: 'nope' }),
  })
  check('未知动作仍然 400', () => {
    assert.equal(bad.status, 400)
    return bad.json.error
  })
}

/* ---- action: set_feature（1.5 设置页）---- */
{
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'libmem-set-feature-'))
  const cfg = path.join(dir, 'config.yaml')
  const original = [
    '# 顶层注释：不要丢',
    'server:',
    '  api_port: 8766',
    '',
    'features:',
    '  # 跨卡题补检的注释也要留着',
    '  cross_card: true',
    '  warm_facts: false  # 旧的显式值',
    '',
    'other:',
    '  keep: 1',
    '',
  ].join('\n')
  fs.writeFileSync(cfg, original, 'utf8')
  service.configPath = cfg

  const r = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST', url: '/libmem/action',
    body: JSON.stringify({ action: 'set_feature', key: 'warm_facts', enabled: true }),
  })
  check('set_feature：写 config、返回 restartRequired、先备份', () => {
    assert.equal(r.status, 200)
    assert.equal(r.json.ok, true)
    assert.equal(r.json.key, 'warm_facts')
    assert.equal(r.json.enabled, true)
    assert.equal(r.json.previous, false)
    assert.equal(r.json.restartRequired, true)
    assert.ok(r.json.backupPath && fs.existsSync(r.json.backupPath), '没有生成备份')
    assert.equal(fs.readFileSync(r.json.backupPath, 'utf8'), original, '备份不是原文')
    const now = fs.readFileSync(cfg, 'utf8')
    assert.ok(now.includes('warm_facts: true  # 旧的显式值'), '值没改或行内注释丢了')
    assert.ok(now.includes('# 跨卡题补检的注释也要留着'), '段内注释丢了')
    assert.ok(now.includes('# 顶层注释：不要丢') && now.includes('other:'), '段外内容丢了')
    assert.ok(now.includes('cross_card: true'), '别的键被改了')
    return `backup=${path.basename(r.json.backupPath)}`
  })

  const add = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST', url: '/libmem/action',
    body: JSON.stringify({ action: 'set_feature', key: 'subject_gate', enabled: true }),
  })
  check('set_feature：键不存在时插进 features 段，不新建第二个 features', () => {
    assert.equal(add.json.ok, true)
    const now = fs.readFileSync(cfg, 'utf8')
    assert.equal((now.match(/^features:/gm) || []).length, 1, '出现了两个 features:')
    assert.ok(now.includes('  subject_gate: true'), '没插入')
    return 'insert ok'
  })

  const badKey = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST', url: '/libmem/action',
    body: JSON.stringify({ action: 'set_feature', key: 'conflict_delivery', enabled: true }),
  })
  check('set_feature 白名单：G2 conflict_delivery 被拒（400 + allowed 5 键）', () => {
    assert.equal(badKey.status, 400)
    assert.equal(badKey.json.ok, false)
    assert.deepEqual(badKey.json.allowed, ['warm_facts', 'write_side_status', 'delivery_k10', 'subject_gate', 'rerank_facts_gate'])
    assert.ok(!fs.readFileSync(cfg, 'utf8').includes('conflict_delivery'), '被拒的键不该写进配置')
    return 'whitelist ok'
  })

  const badType = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST', url: '/libmem/action',
    body: JSON.stringify({ action: 'set_feature', key: 'warm_facts', enabled: 'yes' }),
  })
  check('set_feature：enabled 不是布尔 → 400', () => {
    assert.equal(badType.status, 400)
    return badType.json.error
  })

  const backupsBefore = fs.readdirSync(dir).filter((n) => n.includes('.bak-set-feature-')).length
  const noCfg = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST', url: '/libmem/action',
    body: JSON.stringify({ action: 'set_feature', key: 'delivery_k10', enabled: true }),
  })
  check('set_feature：所有键走白名单（delivery_k10 可写）', () => {
    assert.equal(noCfg.json.ok, true)
    assert.equal(noCfg.json.restartRequired, true)
    return noCfg.json.key
  })
  check('每次写配置都多一份备份（不是只在第一次）', () => {
    const backupsAfter = fs.readdirSync(dir).filter((n) => n.includes('.bak-set-feature-')).length
    assert.ok(backupsAfter > backupsBefore, `备份没有增加：${backupsBefore} → ${backupsAfter}`)
    return `${backupsBefore} → ${backupsAfter}`
  })

  // 桥没自报 configPath 且 baseDir 下没有 config.yaml → 明确失败，不猜路径乱写
  service.configPath = ''
  const missing = await callRoute(routes, 'exact /libmem/action', {
    method: 'POST', url: '/libmem/action',
    body: JSON.stringify({ action: 'set_feature', key: 'warm_facts', enabled: true }),
  })
  check('set_feature：找不到 config.yaml 时 ok=false（不乱写）', () => {
    assert.equal(missing.status, 200)
    assert.equal(missing.json.ok, false)
    assert.equal(missing.json.restartRequired, false)
    assert.ok(String(missing.json.error).includes('config.yaml'))
    return String(missing.json.error).slice(0, 40)
  })
}

/* ---- 栅栏 ---- */
{
  const r = await callRoute(routes, 'exact /libmem/flags', {
    headers: { 'sec-fetch-site': 'cross-site' },
  })
  check('新路由同样拒绝跨站请求', () => {
    assert.equal(r.status, 403)
    return '403'
  })
}

/* ------------------------------------------------------------------ 汇总 */
const failed = results.filter((x) => !x.ok)
for (const x of results) {
  console.log(`${x.ok ? 'OK' : 'FAIL'} ${x.name}${x.detail ? ' — ' + x.detail : ''}`)
}
console.log(`\n${results.length - failed.length}/${results.length} 通过`)
if (failed.length) process.exitCode = 1
