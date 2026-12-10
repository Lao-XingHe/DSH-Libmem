/**
 * 1.5.1 知识库 · 宿主侧路由回归（2026-12-10）。
 *
 * 为什么用假 service：这一层只验**路由契约**（参数映射 / 形状 / 旧进程降级 / 默认 dry-run），
 * 不验检索质量。真库与真检索由 `test/test-kb151-store.py` 覆盖，两边合起来才是完整链路。
 *
 * 覆盖：
 *   1. 四条新路由都注册了（status / docs / search / doc）；
 *   2. status、docs 透传（含查询参数映射）；
 *   3. search 空 q 直接回「未找到」，不打桥；
 *   4. 旧进程（工具不存在）：三条路由回 `mounted:false`，页面不崩；
 *   5. `/libmem/action` 的 kb_rebuild / kb_import **默认 dry-run**，显式 false 才真跑；
 *   6. 新路由同样有回环 Host / Origin 栅栏（跨站 403）。
 *
 * 跑法：`node test/test-kb151-panel-routes.mjs`
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

const ROOT = path.resolve(import.meta.dirname, '..')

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
const DOC = {
  doc_id: 'a2478bc9422f1faf',
  title: '受控语言',
  genre: '方法论文',
  project: '测试',
  kind: 'doc',
  kind_label: '文档',
  subjects: ['受控语言'],
  path: '测试/受控语言.md',
  source: 'D:/kb/测试/受控语言.md',
  mime: 'text/markdown',
  size: 2048,
  created_at: '2026-12-10T11:52:00',
  scope: 'library',
  status: 'active',
  chunks: 3,
}

function makeService (mode = {}) {
  const calls = []
  const notMounted = (name) => {
    const error = new Error(`${name} 失败：未知工具`)
    error.code = 'UNKNOWN_TOOL'
    return error
  }
  const service = {
    calls,
    base: 'http://127.0.0.1:8768',
    status: { mode: 'reused', pid: 1, calls: 0, failures: 0, restarts: 0 },
    async health () {
      return { version: 'LibMem/1.5.0-alpha', paths: { baseDir: 'D:/data' }, poller: { state: 'idle', detail: '' } }
    },
    async call (name, args = {}) {
      calls.push({ name, args })
      if (mode.throwAll) throw new Error('服务不可用（假）')
      switch (name) {
        case 'knowledge_docs':
          if (mode.oldBridge) throw notMounted('knowledge_docs')
          if (args.action === 'get') {
            return {
              ok: true, found: true, ...DOC, chunks_total: 3,
              chunks: [
                { seq: 0, text: '受控语言的规范化包括三方面。', page: null, char_start: 0, char_end: 16, token_count: 9 },
                { seq: 1, text: '主题标目把同义词收束到一个词上。', page: null, char_start: 17, char_end: 34, token_count: 10 },
              ],
              exists_on_disk: true,
            }
          }
          if (args.action === 'list') {
            return { ok: true, total: 152, count: 1, offset: 0, items: [DOC], filters: {} }
          }
          return {
            ok: true, kb_dir: 'D:/kb', files_on_disk: 158, docs: 152, docs_active: 152,
            chunks: 1273, fts_rows: 1273, embed_rows: 1273, embed_models: ['bge-m3'],
            by_kind: { plan: 27, spec: 51, note: 6, doc: 68 },
            by_project: { 测试: 152 }, by_mime: { 'text/markdown': 152 },
            kind_label: { plan: 'AI 计划', spec: '设定', note: '笔记', doc: '文档' },
            pending: 6,
          }
        case 'knowledge_retrieve':
          if (mode.oldBridge) throw notMounted('knowledge_retrieve')
          return {
            ok: true, found: true, query: args.query,
            hits: [{ ...DOC, chunk: 1, page: null, char_start: 17, char_end: 34, score: 0.032, matched_by: '双路', snippet: '主题标目…' }],
            applied: { project: args.project || '', kind: args.kind || '', scope: '', days: args.days || 0, path_prefix: '' },
            counts: { docs: 152, chunks: 1273, fts_matches: 3, vec_matches: 8 },
            route: { mode: 'hybrid', why: '普通查询：语义 + 关键词双路，RRF 融合', fts_how: 'fts', vec_how: 'vector' },
            elapsed_ms: 42,
          }
        case 'knowledge_import':
        case 'knowledge_rebuild':
          if (mode.oldBridge) throw notMounted(name)
          return {
            ok: true, dry_run: args.dry_run !== false,
            scanned: 3, imported: [{ doc_id: 'x', name: 'a.md', kind: 'doc', chunks: 2 }],
            duplicates: [], skipped: [], chunks_added: 2,
            tables: { knowledge_docs: 153, knowledge_chunks: 1275, knowledge_fts: 1275, knowledge_embeddings: 1275 },
          }
        default:
          throw new Error(`未知工具（假）${name}`)
      }
    },
  }
  return service
}

/* ------------------------------------------------------------------ 跑 */
const panel = await import(pathToFileURL(path.join(ROOT, 'lib', 'panel.js')).href)

const baseDeps = {
  gate: { status: { enabled: true, discipline: true }, settings: { mode: 'smart' } },
  settings: {},
  toolCount: 41,
  probeModels: async () => ({ embed: { ok: true, ms: 20 } }),
  writeStatusFile: path.join(ROOT, 'no-such-write-status.json'),
  log: () => {},
}

const service = makeService({})
const host = makeHost()
panel.registerRoutes({ webServer: host.webServer }, { ...baseDeps, service })

check('注册了知识库四条路由', () => {
  for (const p of ['/libmem/kb/status', '/libmem/kb/docs', '/libmem/kb/search', '/libmem/kb/doc']) {
    assert.ok(host.routes.has(`exact ${p}`), `缺 ${p}`)
  }
  return `共 ${host.routes.size} 条路由`
})

/* ---- status ---- */
{
  const r = await callRoute(host.routes, 'exact /libmem/kb/status')
  check('kb/status 透传 stats（盘上 158 / 款目 152 / 块 1273）', () => {
    assert.equal(r.status, 200)
    assert.equal(r.json.ok, true)
    assert.equal(r.json.files_on_disk, 158)
    assert.equal(r.json.docs, 152)
    assert.equal(r.json.chunks, 1273)
    assert.equal(r.json.by_kind.plan, 27)
    assert.equal(service.calls.at(-1).name, 'knowledge_docs')
    assert.equal(service.calls.at(-1).args.action, 'stats')
    return `docs=${r.json.docs} chunks=${r.json.chunks}`
  })
}

/* ---- docs list（查询参数映射）---- */
{
  const r = await callRoute(host.routes, 'exact /libmem/kb/docs?limit=20&kind=plan&project=小说')
  check('kb/docs 把查询参数映射到 knowledge_docs(action=list)', () => {
    assert.equal(r.json.total, 152)
    assert.equal(r.json.items[0].title, '受控语言')
    const call = service.calls.at(-1)
    assert.equal(call.args.action, 'list')
    assert.equal(call.args.limit, 20)
    assert.equal(call.args.kind, 'plan')
    assert.equal(call.args.project, '小说')
    return JSON.stringify(call.args)
  })
}

/* ---- search ---- */
{
  const r = await callRoute(host.routes, 'exact /libmem/kb/search?q=受控词表&top=5')
  check('kb/search 透传命中与出处字段', () => {
    assert.equal(r.json.found, true)
    assert.equal(r.json.hits[0].doc_id, DOC.doc_id)
    assert.equal(r.json.hits[0].chunk, 1)
    assert.equal(r.json.hits[0].char_start, 17)
    assert.ok(r.json.hits[0].source.endsWith('受控语言.md'))
    assert.equal(service.calls.at(-1).args.top_k, 5)
    return `1 条命中，score=${r.json.hits[0].score}`
  })
}

{
  const before = service.calls.length
  const r = await callRoute(host.routes, 'exact /libmem/kb/search?q=')
  check('kb/search 空 q：不打桥，直接回「未找到」', () => {
    assert.equal(r.json.found, false)
    assert.ok(r.json.message.includes('未找到'))
    assert.equal(service.calls.length, before, '空查询不该调桥')
    return r.json.message
  })
}

/* ---- doc ---- */
{
  const r = await callRoute(host.routes, `exact /libmem/kb/doc?id=${DOC.doc_id}&count=2`)
  check('kb/doc 打开原文：正文来自库内（含字符区间）', () => {
    assert.equal(r.json.found, true)
    assert.equal(r.json.chunks.length, 2)
    assert.equal(r.json.chunks[0].char_start, 0)
    assert.equal(r.json.chunks_total, 3)
    const call = service.calls.at(-1)
    assert.equal(call.args.action, 'get')
    assert.equal(call.args.doc_id, DOC.doc_id)
    assert.equal(call.args.count, 2)
    return `${r.json.title} · ${r.json.chunks.length} 块`
  })
}

{
  const r = await callRoute(host.routes, 'exact /libmem/kb/doc')
  check('kb/doc 无 id → 未找到（不猜、不返回全库）', () => {
    assert.equal(r.json.found, false)
    assert.ok(r.json.message.includes('未找到'))
    return r.json.message
  })
}

/* ---- 动作：默认 dry-run ---- */
{
  const r = await callRoute(host.routes, 'exact /libmem/action', {
    method: 'POST',
    body: JSON.stringify({ action: 'kb_rebuild' }),
  })
  check('kb_rebuild 不传 dry_run 时默认只预检', () => {
    assert.equal(r.json.dry_run, true)
    const call = service.calls.at(-1)
    assert.equal(call.name, 'knowledge_rebuild')
    assert.equal(call.args.dry_run, true)
    return `dry_run=${call.args.dry_run}`
  })
}

{
  const r = await callRoute(host.routes, 'exact /libmem/action', {
    method: 'POST',
    body: JSON.stringify({ action: 'kb_rebuild', dry_run: false }),
  })
  check('kb_rebuild 显式 dry_run:false 才真跑', () => {
    assert.equal(r.json.dry_run, false)
    assert.equal(service.calls.at(-1).args.dry_run, false)
    return '已按显式参数执行'
  })
}

{
  const r = await callRoute(host.routes, 'exact /libmem/action', {
    method: 'POST',
    body: JSON.stringify({ action: 'kb_import', paths: ['D:/kb/a.md', 'D:/kb/b.pdf'], dry_run: true, kind: 'plan' }),
  })
  check('kb_import 把路径与 kind 透传（默认 dry-run）', () => {
    assert.equal(r.json.dry_run, true)
    const call = service.calls.at(-1)
    assert.equal(call.name, 'knowledge_import')
    assert.deepEqual(call.args.paths, ['D:/kb/a.md', 'D:/kb/b.pdf'])
    assert.equal(call.args.kind, 'plan')
    return JSON.stringify(call.args)
  })
}

/* ---- 旧进程降级 ---- */
{
  const old = makeService({ oldBridge: true })
  const h2 = makeHost()
  panel.registerRoutes({ webServer: h2.webServer }, { ...baseDeps, service: old })
  const a = await callRoute(h2.routes, 'exact /libmem/kb/status')
  const b = await callRoute(h2.routes, 'exact /libmem/kb/docs')
  const c = await callRoute(h2.routes, 'exact /libmem/kb/search?q=受控词表')
  const d = await callRoute(h2.routes, 'exact /libmem/kb/doc?id=x')
  check('旧进程：三条只读路由回 mounted:false（不抛 500）', () => {
    assert.equal(a.json.ok, false)
    assert.equal(a.json.mounted, false)
    assert.equal(b.json.ok, false)
    assert.equal(b.json.mounted, false)
    assert.deepEqual(b.json.items, [])
    assert.equal(c.json.found, false)
    assert.equal(c.json.mounted, false)
    assert.deepEqual(c.json.hits, [])
    assert.equal(d.json.found, false)
    assert.equal(d.json.mounted, false)
    return `status/docs/search/doc 全部画「接口未挂载」`
  })
}

/* ---- 栅栏 ---- */
{
  const r = await callRoute(host.routes, 'exact /libmem/kb/status', {
    headers: { host: 'evil.example', origin: 'http://evil.example', 'sec-fetch-site': 'cross-site' },
  })
  check('跨站请求被拒（403）', () => {
    assert.equal(r.status, 403)
    return '403'
  })
}

/* ------------------------------------------------------------------ 汇总 */
const ok = results.filter((r) => r.ok).length
console.log(`\n===== 1.5.1 知识库 · 面板路由自检：${ok}/${results.length} =====`)
for (const r of results) {
  console.log((r.ok ? '  ✓ ' : '  ✗ ') + r.name)
  if (r.detail) console.log('      ' + r.detail)
}
process.exit(ok === results.length ? 0 : 1)
