/**
 * 「开关记忆」的回归测试（2026-12-01）。
 *
 * 面板顶栏那个「记忆 开 / 关」按下去之后，**两条自动链路都得停**：
 *   ① 检索侧（`recall.js`）：不判定、不检索、不注入、连记忆纪律段也不注入；
 *   ② 写入侧（`write/index.js`）：这一轮直接丢弃，冷库一个字节都不多。
 *
 * 为什么单独有这个文件：这条路径界面只能看出一个红点，出了偏差不会报错 ——
 * 只会安静地继续记 / 继续搜。用假 service + 临时 vault 把它钉死。
 *
 * 跑法：`node test/memory-switch.test.mjs`
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

const ROOT = path.resolve(import.meta.dirname, '..')
const load = (rel) => import(pathToFileURL(path.join(ROOT, rel)).href)

const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'libmem-switch-'))
const VAULT = path.join(TMP, 'cold_vault')
fs.mkdirSync(VAULT, { recursive: true })

const out = []
const check = (name, fn) => {
  try {
    const detail = fn()
    out.push({ name, ok: true, detail: String(detail ?? '') })
  } catch (error) {
    out.push({ name, ok: false, detail: String(error && error.message ? error.message : error) })
  }
}

/* ============ ① 检索侧 ============ */
const { RecallGate } = await load('lib/recall.js')
const calls = []
const gate = new RecallGate({
  service: {
    async call (name) {
      calls.push(name)
      if (name === 'memory_recent' || name === 'memory_timeline') return []
      return { items: [] }
    },
  },
  settings: { enabled: true, mode: 'smart', discipline: true },
  log: () => {},
})
const session = { id: 'session-switch-test' }
const human = (text) => ({
  type: 'user/message', seq: 1, time: new Date().toISOString(),
  data: { source: { kind: 'user' }, content: [{ type: 'text', text }] },
})

await gate.note(session, human('帮我查一下最近的进展'))
const openedDecisions = gate.status.decisions
check('开着时正常判定', () => {
  assert.ok(openedDecisions >= 1, `decisions=${openedDecisions}`)
  return `decisions=${openedDecisions}，工具调用 ${calls.length} 次`
})

gate.setMode('off')
const before = { decisions: gate.status.decisions, calls: calls.length }
await gate.note(session, human('再查一次试试'))
check('关掉后不再判定', () => {
  assert.equal(gate.status.decisions, before.decisions)
  return `decisions 停在 ${gate.status.decisions}`
})
check('关掉后不再检索', () => {
  assert.equal(calls.length, before.calls)
  return `工具调用停在 ${calls.length} 次`
})
check('关掉后不注入记忆块', () => {
  assert.equal(gate.textFor({ id: session.id }), '')
  return 'textFor 返回空串'
})
check('关掉后不注入纪律段', () => {
  assert.equal(gate.disciplineText(), '')
  return '纪律段为空'
})

gate.setMode('smart')
const backDecisions = gate.status.decisions
await gate.note(session, human('恢复之后再查一次'))
check('打开后判定恢复', () => {
  assert.ok(gate.status.decisions > backDecisions)
  return `decisions=${gate.status.decisions}`
})
check('打开后纪律段恢复', () => {
  assert.ok(gate.disciplineText().length > 0)
  return `${gate.disciplineText().length} 字符`
})

/* ============ ② 写入侧 ============ */
const writeMod = await load('lib/write/index.js')
let paused = true
const handlers = []
const ctx = { on: (evt, fn) => { handlers.push({ evt, fn }) }, effect: (fn) => { try { fn() } catch {} } }
const STATUS = path.join(TMP, 'watch-status.json')
writeMod.apply(ctx, {
  projectRoot: path.join(ROOT, 'v2'),
  vault: VAULT,
  poll: false,
  statusFile: STATUS,
  pollStateFile: path.join(TMP, 'poll-state.json'),
}, { isPaused: () => paused })

const onEvent = handlers.find((h) => h.evt === 'session/event')?.fn
assert.ok(onEvent, '写入侧没有注册 session/event')
const ws = { id: 'session-switch-write', header: { cwd: ROOT } }
const ev = (type, data = {}) => ({ type, seq: Math.random(), time: new Date().toISOString(), data })
const turn = (tag) => {
  onEvent(ws, ev('user/message', {
    source: { kind: 'user' }, content: [{ type: 'text', text: `用户说 ${tag}` }],
  }))
  onEvent(ws, ev('assistant/message', {
    message: { content: [{ type: 'text', text: `助手答 ${tag}` }] },
  }))
  onEvent(ws, ev('turn/end', { reason: { kind: 'done' } }))
}
const rows = () => (fs.existsSync(VAULT)
  ? fs.readdirSync(VAULT).filter((f) => f.endsWith('.jsonl'))
      .reduce((n, f) => n + fs.readFileSync(path.join(VAULT, f), 'utf8').split('\n').filter(Boolean).length, 0)
  : 0)
const wstatus = () => JSON.parse(fs.readFileSync(STATUS, 'utf8'))

check('暂停时这一轮被丢弃', () => {
  turn('A')
  onEvent(ws, ev('turn/start', {}))     // 释放第一轮
  assert.equal(rows(), 0, '暂停期间居然写了冷库')
  assert.ok((wstatus().pausedSkips ?? 0) >= 1, 'pausedSkips 没涨')
  return `pausedSkips=${wstatus().pausedSkips}，冷库 0 行`
})

check('恢复后照常写入', () => {
  paused = false
  onEvent(ws, ev('turn/start', {}))
  turn('B')
  onEvent(ws, ev('turn/start', {}))
  assert.ok(rows() >= 1, '恢复后一行都没写')
  return `冷库 ${rows()} 行`
})

check('再暂停后不再增长', () => {
  paused = true
  const beforeRows = rows()
  turn('C')
  onEvent(ws, ev('turn/start', {}))
  assert.equal(rows(), beforeRows)
  return `仍为 ${rows()} 行，pausedSkips=${wstatus().pausedSkips}`
})

fs.rmSync(TMP, { recursive: true, force: true })

const failed = out.filter((r) => !r.ok)
console.log(out.map((r) => `${r.ok ? '✅' : '❌'} ${r.name} — ${r.detail}`).join('\n'))
console.log(failed.length ? `\n${failed.length} 项失败` : '\n全部通过')
process.exit(failed.length ? 1 : 0)
