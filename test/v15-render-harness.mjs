/**
 * 迷你渲染器：不装 React、不启宿主，把真实的 `lib/client.js` 跑一遍（2026-12-10）。
 *
 * 为什么值得写这 300 行：
 *   二级页面是「宿主注入的浏览器脚本」，平时只有装进 DSH 才能验证。可这次改的是
 *   空态与降级路径（旧进程 / 表不存在 / 开关关着）—— 这些路径**最容易在装上去之后
 *   才崩**，而它们恰好不需要真宿主：给一个假 `window.__ModuleLoader__`、一个只实现
 *   useState/useEffect/useRef/useCallback 的 mini React、一份假接口报文就够了。
 *
 * 它**不是**通用 React 实现：没有 diff、没有并发、没有事件系统；点击 = 直接调
 * 元素的 onClick，只够验证「渲染不崩 + 文案/字段在不在」。
 *
 * 用法：
 *   const app = await createApp(readyPayloads())
 *   await app.mount(); await app.click('检索'); await app.click('LibMem 记忆')
 *   console.log(app.text())
 */
import fs from 'node:fs'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

const ROOT = path.resolve(import.meta.dirname, '..')
const CLIENT = path.join(ROOT, 'lib', 'client.js')

/**
 * 插件版本（**从 package.json 读，不写死**）。
 *
 * 1.5 端到端验收把版本从 1.4.6 升到 1.5.0-alpha —— 如果测试里写死 1.4.6，
 * 每次升号都要改测试，反而会把「版本没同步」的真问题掩盖掉。
 */
export const PKG_VERSION = JSON.parse(
  fs.readFileSync(path.join(ROOT, 'package.json'), 'utf8'),
).version

/* ------------------------------------------------------------------ 工具 */
export function extractCss () {
  const source = fs.readFileSync(CLIENT, 'utf8')
  const match = source.match(/var CSS = `([\s\S]*?)`\s*\n/)
  if (!match) throw new Error('client.js 里找不到 CSS 字符串')
  return match[1]
}

export function textOf (node) {
  if (node == null || node === false || node === true) return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  return (node.children || []).map(textOf).join('')
}

const VOID_TAGS = new Set(['input', 'br', 'img', 'hr', 'meta', 'link'])

function esc (s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]))
}

function attrs (props) {
  const out = []
  for (const [key, value] of Object.entries(props || {})) {
    if (key === 'children' || value == null || value === false) continue
    if (key === 'className') { out.push(`class="${esc(value)}"`); continue }
    if (key === 'style' && typeof value === 'object') {
      const css = Object.entries(value)
        .filter(([, v]) => v != null && v !== '')
        .map(([k, v]) => `${k.replace(/[A-Z]/g, (m) => '-' + m.toLowerCase())}:${String(v)}`)
        .join(';')
      if (css) out.push(`style="${esc(css)}"`)
      continue
    }
    if (/^on[A-Z]/.test(key)) continue
    if (value === true) { out.push(key); continue }
    out.push(`${key}="${esc(value)}"`)
  }
  return out.length ? ' ' + out.join(' ') : ''
}

export function toHtml (node) {
  if (node == null || node === false || node === true) return ''
  if (typeof node === 'string' || typeof node === 'number') return esc(node)
  if (Array.isArray(node)) return node.map(toHtml).join('')
  const { tag, props, children } = node
  const html = (children || []).map(toHtml).join('')
  return `<${tag}${attrs(props)}>${VOID_TAGS.has(tag) ? '' : html}</${tag}>`
}

function findClickable (node, label) {
  if (node == null || typeof node !== 'object') return null
  if (Array.isArray(node)) {
    for (const child of node) {
      const got = findClickable(child, label)
      if (got) return got
    }
    return null
  }
  if (node.tag === 'button' && typeof node.props?.onClick === 'function') {
    const text = textOf(node).trim()
    if (text === label || text.startsWith(label)) return node
  }
  return findClickable(node.children || [], label)
}

function sameDeps (a, b) {
  if (!a || !b || a.length !== b.length) return false
  return a.every((x, i) => Object.is(x, b[i]))
}

/* ------------------------------------------------------------------ mini React */
function makeReact () {
  const state = new Map()
  const refs = new Map()
  const callbacks = new Map()
  const effectState = new Map()
  let ctx = null
  let effectQueue = []
  let dirty = false

  function slot (kind) {
    const key = `${ctx.path}#${ctx.i++}`
    return key
  }

  function useState (initial) {
    const key = slot('state')
    if (!state.has(key)) state.set(key, typeof initial === 'function' ? initial() : initial)
    const set = (value) => {
      const prev = state.get(key)
      const next = typeof value === 'function' ? value(prev) : value
      if (!Object.is(prev, next)) {
        state.set(key, next)
        dirty = true
      }
    }
    return [state.get(key), set]
  }

  function useRef (initial) {
    const key = slot('ref')
    if (!refs.has(key)) refs.set(key, { current: initial })
    return refs.get(key)
  }

  function useCallback (fn, deps) {
    const key = slot('cb')
    const prev = callbacks.get(key)
    if (!prev || !sameDeps(prev.deps, deps)) callbacks.set(key, { fn, deps })
    return callbacks.get(key).fn
  }

  function useEffect (fn, deps) {
    const key = slot('effect')
    effectQueue.push({ key, fn, deps })
  }

  const React = {
    createElement (type, props, ...children) {
      const p = { ...(props || {}) }
      if (children.length === 1) p.children = children[0]
      else if (children.length > 1) p.children = children
      return { type, props: p }
    },
    useState,
    useRef,
    useCallback,
    useEffect,
  }

  function renderNode (node, pathName) {
    if (node == null || node === false || node === true) return null
    if (typeof node === 'string' || typeof node === 'number') return String(node)
    if (Array.isArray(node)) {
      return node.map((child, i) => renderNode(child, `${pathName}/${i}`)).filter((x) => x != null)
    }
    if (typeof node.type === 'function') {
      const previous = ctx
      ctx = { path: pathName, i: 0 }
      let out
      try {
        out = node.type(node.props || {})
      } finally {
        ctx = previous
      }
      return renderNode(out, `${pathName}/c`)
    }
    const props = node.props || {}
    const rendered = renderNode(props.children, `${pathName}/c`)
    return {
      tag: node.type,
      props,
      children: rendered == null ? [] : (Array.isArray(rendered) ? rendered : [rendered]),
    }
  }

  function runEffects () {
    for (const item of effectQueue) {
      const prev = effectState.get(item.key)
      if (prev && item.deps && sameDeps(prev.deps, item.deps)) continue
      if (prev && typeof prev.cleanup === 'function') prev.cleanup()
      const cleanup = item.fn()
      effectState.set(item.key, { deps: item.deps, cleanup })
    }
    effectQueue = []
  }

  return {
    React,
    renderNode,
    runEffects,
    isDirty: () => dirty,
    clearDirty: () => { dirty = false },
    reset () {
      for (const entry of effectState.values()) {
        if (typeof entry.cleanup === 'function') entry.cleanup()
      }
      state.clear()
      refs.clear()
      callbacks.clear()
      effectState.clear()
      effectQueue = []
      dirty = false
    },
  }
}

/* ------------------------------------------------------------------ 假宿主 */
async function loadClientFactory (runId) {
  let definition = null
  globalThis.window = {
    __ModuleLoader__: {
      load (def) { definition = def },
    },
  }
  const documentStub = {
    getElementById: () => null,
    createElement: () => ({ id: '', textContent: '', style: {}, appendChild () {} }),
    head: { appendChild () {} },
    body: { appendChild () {} },
    addEventListener () {},
    removeEventListener () {},
  }
  globalThis.document = documentStub
  // Node 24 的 globalThis.navigator 是只读 getter；用 defineProperty 覆盖。
  Object.defineProperty(globalThis, 'navigator', {
    value: { clipboard: null }, configurable: true, writable: true,
  })
  const url = pathToFileURL(CLIENT).href + `?run=${runId}`
  await import(url)
  if (!definition || typeof definition.factory !== 'function') {
    throw new Error('client.js 没有通过 __ModuleLoader__ 注册 factory')
  }
  return definition
}

export function readyPayloads () {
  return {
    status: {
      at: '2026-12-09T19:10:00+08:00',
      tools: 37,
      pluginVersion: PKG_VERSION,
      paused: false,
      service: {
        up: true, mode: 'reused', pid: 17124, base: 'http://127.0.0.1:8768',
        version: `LibMem/${PKG_VERSION}（书房 OS 内核）`, calls: 120, failures: 0, restarts: 0,
        baseDir: 'D:/Deepseek Harness/dsh-libmem/v2/data',
        coldVault: 'D:/Deepseek Harness/dsh-libmem/v2/data/cold_vault',
        poller: { state: 'idle', detail: '' },
      },
      models: { embed: { ok: true, ms: 21 }, rerank: { ok: true, ms: 11 } },
      modelsCtl: {
        router: { ok: true, value: 'loaded' }, embed: { up: true }, rerank: { up: true },
        holds: true, autoload: true,
      },
      recall: {
        enabled: true, mode: 'smart', modeLabel: '自动判断', modeHint: '按输入判断要不要翻',
        modes: [
          { key: 'off', label: '关', hint: '不自动翻' },
          { key: 'smart', label: '自动判断', hint: '按输入判断' },
        ],
        discipline: true, decisions: 12, recalls: 7, explicit: 2, skipped: 5,
        injections: 9, adopted: 3, failures: 0, coldStarts: 1,
        lastDecision: { recall: true, why: '点名', chars: 42 }, last: null, lastFeedback: null,
      },
      write: {
        pairsWritten: 5, pairsSkipped: 1, pairsFailed: 0, pollFiles: 3,
        sessionsSeen: 2, lastWrite: { ref: 'D:/vault/2026-12-09.jsonl' },
      },
    },
    facets: {
      ok: true, items_total: 3,
      classes: [{ class: '软件与代码', count: 3 }],
      subclasses: [], months: [], top_terms: [],
    },
    indexStatus: {
      ok: true,
      measuredAt: '2026-12-09T19:10:00+08:00',
      facts: { total: 1569, withFacts: 0, emptyArray: 10, nullRows: 1559, invalid: 0 },
      scope: { current: 1177, legacy: 392, unknown: 0 },
      cache: { enabled: true, entries: 4520, size_mb: 19.9 },
      status: { table: false, rows: 0, current: 0, superseded: 0, edges: 0, edgesTable: false, conflicts: 0 },
      declarations: { table: true, rows: 6, edges: 2, note: '1.4 旧声明层' },
      fts: {
        summary: { table: true, rows: 1620, memories: 1569, orphans: 51 },
        raw: { table: true, rows: 1686, meta: 1615, metaTable: true, orphans: 46 },
      },
    },
    flags: {
      ok: true, loaded: true, missing: [],
      pluginVersion: PKG_VERSION,
      flags: {
        warm_facts: { name: '事实提炼', enabled: true, source: 'default' },
        write_side_status: { name: '新旧版本标注', enabled: true, source: 'default' },
        delivery_k10: { name: '多给几条', enabled: true, source: 'default' },
        subject_gate: { name: '按人过滤', enabled: true, source: 'default' },
        rerank_facts_gate: { name: '值查询精排', enabled: true, source: 'default' },
      },
    },
    search: {
      indexReady: true,
      items: [
        {
          memory_id: 'm2', summary: '用户改用极空间 Z4。', task_type: '决策',
          source_date: '2026-01-02', score: 0.82, status: 'current',
          facts: [{ subject: '我', attribute: '存储方案', value: '极空间 Z4', date: '2026-01-02', source_quote: '换成了极空间 Z4。' }],
          superseded_note: '另有旧值：群晖 NAS（2025-08-14 已作废）',
          ref: 'D:/vault/2025-08-14.jsonl', char_start: 4120,
        },
        {
          memory_id: 'm1', summary: '用户把存储方案定成群晖 NAS。', task_type: '决策',
          source_date: '2025-08-14', score: 0.61, status: 'superseded',
          facts: [{ subject: '我', attribute: '存储方案', value: '群晖 NAS', date: '2025-08-14', source_quote: '最后选了群晖 NAS。' }],
          superseded_note: '', ref: 'D:/vault/2025-08-14.jsonl', char_start: 800,
        },
      ],
    },
  }
}

/** 空态：接口都在（新进程），但 fact_status 没建、facts 全空、五开关全关。 */
export function emptyPayloads () {
  const base = readyPayloads()
  base.search = {
    indexReady: true,
    items: [{
      memory_id: 'm9', summary: '这条没有 facts。', task_type: '其他',
      source_date: '2026-01-05', score: 0.4, status: 'unknown', facts: [],
      superseded_note: '', ref: '', char_start: null,
    }],
  }
  base.flags = {
    ok: true, loaded: true, missing: [], pluginVersion: PKG_VERSION,
    flags: {
      warm_facts: { name: '事实提炼', enabled: false, source: 'config' },
      write_side_status: { name: '新旧版本标注', enabled: false, source: 'config' },
      delivery_k10: { name: '多给几条', enabled: false, source: 'config' },
      subject_gate: { name: '按人过滤', enabled: false, source: 'config' },
      rerank_facts_gate: { name: '值查询精排', enabled: false, source: 'config' },
    },
  }
  return base
}

/** 旧进程：三个新接口都没挂载，search 只回 1.4 字段。 */export function oldProcessPayloads () {
  const base = readyPayloads()
  base.indexStatus = { ok: false, mounted: false, error: 'memory_index_status 失败：未知工具' }
  base.flags = { ok: false, missing: [], error: 'features_status 失败：连不上' }
  // 真实场景是「新插件 + 旧桥进程」：插件版本跟仓库走，桥自报还是旧的 1.4.3。
  base.status.service.version = 'LibMem/1.4.3（书房 OS 内核）'
  base.search = {
    indexReady: false,
    items: [{
      memory_id: 'm2', summary: '用户改用极空间 Z4。', task_type: '决策',
      source_date: '2026-01-02', score: 0.82, ref: '',
    }],
  }
  return base
}

/* ------------------------------------------------------------------ 知识库（1.5.1）假报文 */
/**
 * 知识库页的三份报文。**数字取自沙箱实测**（158 个文件 → 152 条款目 / 1273 块，
 * 6 份文件内容重复被 hash 合并），不是编的：
 * 重建记录见 `scratch/kb151/rebuild2.json`。
 */
export function kbPayloads () {
  const doc = {
    doc_id: 'a2478bc9422f1faf',
    title: '受控语言与知识组织',
    genre: '方法论文',
    project: '图书馆学导论',
    kind: 'doc',
    kind_label: '文档',
    subjects: ['受控语言', '主题标目'],
    path: '图书馆学导论/受控语言与知识组织.md',
    source: 'D:/Deepseek Harness/dsh-libmem/v2/data/knowledge/图书馆学导论/受控语言与知识组织.md',
    mime: 'text/markdown',
    size: 20480,
    created_at: '2026-12-10T11:52:03',
    scope: 'library',
    status: 'active',
    replaced_by: null,
    chunks: 3,
  }
  return {
    kbStatus: {
      ok: true, mounted: true,
      kb_dir: 'D:/Deepseek Harness/dsh-libmem/v2/data/knowledge',
      files_on_disk: 158, docs: 152, docs_active: 152,
      chunks: 1273, fts_rows: 1273, embed_rows: 1273, embed_models: ['bge-m3'],
      by_kind: { plan: 27, spec: 51, note: 6, doc: 68 },
      by_project: { 图书馆学导论: 8, 小说: 60, AI讨论文件: 90 },
      by_mime: { 'text/markdown': 26, 'application/pdf': 7 },
      kind_label: { plan: 'AI 计划', spec: '设定', note: '笔记', doc: '文档' },
      pending: 6,
    },
    kbDocs: {
      ok: true, total: 152, count: 2, offset: 0,
      filters: { project: '', kind: '', q: '', status: 'active' },
      items: [
        doc,
        {
          ...doc,
          doc_id: 'b1632405a7c70a42',
          title: '1.5.1 知识库实施计划书',
          kind: 'plan', kind_label: 'AI 计划', genre: '大纲',
          project: 'AI讨论文件',
          path: 'AI讨论文件/1.5.1 知识库实施计划书.docx',
          source: 'D:/Deepseek Harness/dsh-libmem/v2/data/knowledge/AI讨论文件/1.5.1 知识库实施计划书.docx',
          mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
          size: 51200, chunks: 5,
        },
      ],
    },
    kbSearch: {
      ok: true, found: true, query: '受控词表',
      hits: [{
        ...doc,
        chunk: 1, page: null, char_start: 1523, char_end: 2871,
        score: 3.4821, matched_by: '双路', ranks: { fts: 1, vec: 2 },
        sim: 0.7134, rerank: 3.4821,
        snippet: '主题标目把同义词收束到一个词上；检索时不管用户写哪一种说法，都落到同一个标目。',
      }],
      applied: { project: '', kind: '', scope: '', days: 0, path_prefix: '' },
      counts: { docs: 152, chunks: 1273, fts_matches: 3, vec_matches: 8 },
      route: {
        mode: 'hybrid', why: '普通查询：语义 + 关键词双路，RRF 融合',
        fts_how: 'fts', vec_how: 'vector', rerank: '已重排前 8 条',
      },
      elapsed_ms: 42,
    },
    kbDoc: {
      ok: true, found: true, ...doc, chunks_total: 3, exists_on_disk: true,
      chunks: [
        { seq: 0, text: '受控语言的规范化包括三方面：词表、标点符号、句法结构。', page: null, char_start: 0, char_end: 30, token_count: 16 },
        { seq: 1, text: '主题标目把同义词收束到一个词上。', page: null, char_start: 31, char_end: 48, token_count: 10 },
      ],
    },
  }
}

/** 空库：接口在，一行数据都没有（还没导入）。 */
export function kbEmptyPayloads () {
  const base = kbPayloads()
  base.kbStatus = {
    ...base.kbStatus,
    files_on_disk: 158, docs: 0, docs_active: 0, chunks: 0, fts_rows: 0,
    embed_rows: 0, by_kind: {}, by_project: {}, by_mime: {}, pending: 158,
  }
  base.kbDocs = { ok: true, total: 0, count: 0, offset: 0, filters: {}, items: [] }
  base.kbSearch = {
    ok: true, found: false, query: '受控词表', hits: [],
    message: '未找到：在知识库里共 0 块正文里没有匹配。（关键词命中 0 块，语义命中 0 块）',
    counts: { docs: 0, chunks: 0, fts_matches: 0, vec_matches: 0 },
    route: { mode: 'hybrid', why: '普通查询：语义 + 关键词双路，RRF 融合' },
  }
  base.kbDoc = { ok: false, found: false, message: '未找到：库里没有 doc_id=x' }
  return base
}

/** 旧进程：知识库接口没挂载（运行中的桥还是旧代码）。 */
export function kbOldPayloads () {
  const base = kbPayloads()
  base.kbStatus = {
    ok: false, mounted: false, docs: 0, docs_active: 0, chunks: 0, fts_rows: 0,
    embed_rows: 0, files_on_disk: 0, by_kind: {}, by_project: {}, by_mime: {},
    kind_label: { plan: 'AI 计划', spec: '设定', note: '笔记', doc: '文档' },
    pending: 0, message: '知识库接口未挂载（运行中的桥还是旧代码）',
  }
  base.kbDocs = { ok: false, mounted: false, total: 0, items: [] }
  base.kbSearch = {
    ok: false, mounted: false, found: false, hits: [],
    message: '知识库检索接口未挂载（运行中的桥还是旧代码）',
  }
  base.kbDoc = { ok: false, mounted: false, found: false, error: '未知工具' }
  return base
}

/* ------------------------------------------------------------------ app */
let runCounter = 0

export async function createApp (payloads, options = {}) {
  const mini = makeReact()
  const definition = await loadClientFactory(++runCounter)
  const module = definition.factory((name) => {
    if (name === 'react') return mini.React
    throw new Error(`未知 require：${name}`)
  })

  const actions = []

  globalThis.fetch = async (input, init) => {
    const raw = String(input).replace(/^\//, '')
    const pathname = raw.split('?')[0]
    let body
    if (pathname === 'libmem/status') body = payloads.status
    else if (pathname === 'libmem/facets') body = payloads.facets
    else if (pathname === 'libmem/index-status') body = payloads.indexStatus
    else if (pathname === 'libmem/flags') body = payloads.flags
    else if (pathname === 'libmem/search') body = payloads.search
    else if (pathname === 'libmem/kb/status') body = payloads.kbStatus
    else if (pathname === 'libmem/kb/docs') body = payloads.kbDocs
    else if (pathname === 'libmem/kb/search') body = payloads.kbSearch
    else if (pathname === 'libmem/kb/doc') body = payloads.kbDoc
    else if (pathname === 'libmem/action') {
      let payload = {}
      try { payload = JSON.parse(init?.body || '{}') } catch { payload = {} }
      actions.push(payload)
      body = options.onAction ? options.onAction(payload, payloads) : { ok: true }
    } else body = null
    return {
      ok: true,
      json: async () => body,
    }
  }

  const components = {}
  module.apply({
    slots: {
      inject: (slot, callback) => callback(),
      register: (spec, component) => {
        components[spec.name] = component
        return component
      },
    },
  })
  if (!components.main) throw new Error('client.js 没有注册 main 插槽')

  const h = mini.React.createElement
  const root = h(components.main, {})
  let tree = null
  let flushing = false

  function renderNow () {
    mini.clearDirty()
    tree = mini.renderNode(root, 'root')
    mini.runEffects()
  }

  async function tick () {
    await Promise.resolve()
    await new Promise((resolve) => setTimeout(resolve, 0))
    await new Promise((resolve) => setTimeout(resolve, 0))
  }

  async function flush (rounds = 12) {
    if (flushing) return
    flushing = true
    try {
      for (let i = 0; i < rounds; i++) {
        await tick()
        if (!mini.isDirty()) {
          await tick()
          if (!mini.isDirty()) break
        }
        renderNow()
      }
    } finally {
      flushing = false
    }
  }

  return {
    React: mini.React,
    actions,
    get tree () { return tree },
    async mount () {
      renderNow()
      await flush()
      return this
    },
    async click (label) {
      const button = findClickable(tree, label)
      if (!button) {
        const text = textOf(tree).replace(/\s+/g, ' ').slice(0, 600)
        throw new Error(`找不到可点击的「${label}」；当前文案：${text}`)
      }
      button.props.onClick({ preventDefault () {}, stopPropagation () {} })
      await flush()
      return this
    },
    text () { return textOf(tree).replace(/\s+/g, ' ').trim() },
    html () { return toHtml(tree) },
    unmount () {
      mini.reset()
      tree = null
    },
  }
}

export { CLIENT, ROOT, extractCss as cssOfClient }
