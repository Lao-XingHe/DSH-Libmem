/**
 * V1.5 二级页面 · 真实 client.js 渲染冒烟（2026-12-10）。
 *
 * 验三件事（对应任务书第 3 条）：
 *   1. **有数据时**：检索页状态筛选 / 冲突 banner / HitCard 的 status·facts·原文指针，
 *      运行页「索引层 1.5」卡，设置页「1.5 开关（只读）」都真的画出来；
 *   2. **空表时**：fact_status 未建、facts 全空 —— 页面显示「就绪但未启用」而不是报错；
 *   3. **旧进程时**：三个新接口全 404 —— 页面降级成 1.4 的样子，不崩、不假装有索引层。
 *
 * 另外钉死两个容易回归的点：版本号不再出现 1.4.1；任何场景都不输出 undefined / NaN。
 *
 * 跑法：`node test/test-v15-client-render.mjs`
 */
import assert from 'node:assert/strict'
import {
  createApp, readyPayloads, emptyPayloads, oldProcessPayloads, PKG_VERSION,
} from './v15-render-harness.mjs'

// 页面里的 15 秒轮询会让 Node 挂住；只验证渲染，不验证定时器。
globalThis.setInterval = () => 0
globalThis.clearInterval = () => {}

const results = []
function check (name, fn) {
  try {
    const detail = fn()
    results.push({ name, ok: true, detail: String(detail ?? '') })
  } catch (error) {
    results.push({ name, ok: false, detail: String(error && error.message ? error.message : error) })
  }
}

function clean (app) {
  return app.text()
}

function assertNoBugs (app, label) {
  const text = clean(app)
  assert.ok(!/undefined/.test(text), `${label} 出现 undefined`)
  assert.ok(!/NaN/.test(text), `${label} 出现 NaN`)
  assert.ok(!/\[object Object\]/.test(text), `${label} 出现 [object Object]`)
  return text.length + ' 字'
}

/* ================================================================== 有数据 */
const ready = await (await createApp(readyPayloads())).mount()

check('总览正常渲染 + 页头版本来自 status.pluginVersion', () => {
  const text = clean(ready)
  assert.ok(text.includes('自动回忆 · 决策漏斗'), '缺决策漏斗')
  assert.ok(text.includes('服务状态'), '缺服务状态')
  assert.ok(text.includes(`LibMem v${PKG_VERSION}`), `页头版本不是 ${PKG_VERSION}`)
  assert.ok(!text.includes('v1.4.1'), '仍在硬编码 1.4.1')
  return 'overview ok'
})

await ready.click('检索')
check('检索页未搜索时只显示输入提示', () => {
  const text = clean(ready)
  assert.ok(text.includes('试搜一句'))
  assert.ok(text.includes('输入关键词后检索'))
  assert.ok(text.includes('Ctrl K'))
  return 'search idle ok'
})

await ready.click('LibMem 记忆')
check('检索结果：状态徽章 / facts / 原文指针 / 冲突 banner', () => {
  const text = clean(ready)
  assert.ok(text.includes('用户改用极空间 Z4'), '缺命中摘要')
  assert.ok(text.includes('现行'), '缺「现行」徽章')
  assert.ok(text.includes('已作废'), '缺「已作废」徽章')
  assert.ok(text.includes('我存储方案'), 'facts 表没画')
  assert.ok(text.includes('极空间 Z4'), 'facts 值没画')
  assert.ok(text.includes('换成了极空间 Z4。'), '逐字引文没画')
  assert.ok(text.includes('另有旧值：群晖 NAS（2025-08-14 已作废）'), 'superseded_note 没画')
  assert.ok(text.includes('原文 D:/vault/2025-08-14.jsonl · @4120'), '原文指针没画')
  assert.ok(text.includes('1 处冲突'), '冲突 banner 没画（应按槽数而不是条数）')
  assert.ok(text.includes('G2 只把现行值提上来并加说明，不删旧值'), '缺 G2 边界说明')
  assert.ok(text.includes('索引层 1.5 · 只读'), '缺索引层 chip')
  return 'search result ok'
})

check('状态筛选 chips 带计数（全部2 / 现行1 / 已作废1 / 未知0）', () => {
  const text = clean(ready)
  for (const s of ['全部2', '现行1', '已作废1', '未知0']) {
    assert.ok(text.includes(s), `缺 chip ${s}`)
  }
  return 'chips ok'
})

await ready.click('已作废')
check('点「已作废」只做本地过滤，不重新检索', () => {
  const text = clean(ready)
  assert.ok(text.includes('筛选后 1 / 2 条'), '计数不对')
  assert.ok(text.includes('用户把存储方案定成群晖 NAS'), '旧值条目没留下')
  // 冲突 banner 不受筛选影响、且会列两条摘要，所以数「原文指针」出现次数：
  // 两张卡都带 ref，过滤后应只剩 1 处。
  const refs = text.split('原文 D:/vault/2025-08-14.jsonl').length - 1
  assert.equal(refs, 1, `过滤后仍有 ${refs} 张命中卡`)
  return 'filter ok'
})

await ready.click('运行')
check('运行页「索引层 1.5」卡：4 KPI + 明细 + 重建按钮', () => {
  const text = clean(ready)
  assert.ok(text.includes('索引层 1.5'), '缺卡片标题')
  assert.ok(text.includes('facts 覆盖'), '缺 facts KPI')
  assert.ok(text.includes('0.0'), '缺覆盖率')
  assert.ok(text.includes('未建表'), '空表没写「未建表」')
  assert.ok(text.includes('G1 没在真实库跑过'), '缺空态原因')
  assert.ok(text.includes('FTS 孤儿行'), '缺 FTS KPI')
  assert.ok(text.includes('97'), '孤儿合计不对')
  assert.ok(text.includes('facts 空值'), '三类空值没分开')
  assert.ok(text.includes('空数组 10 · NULL 1,559 · 坏 JSON 0'), '空值计数不对')
  assert.ok(text.includes('1.4 旧声明层'), '旧声明层没单列')
  assert.ok(text.includes('重建 FTS（先预检）'), '缺重建按钮')
  assert.ok(text.includes('重建 = 摘要索引 + 原文索引一起重扫分词'), '缺动作说明')
  assert.ok(text.includes('就绪但未启用'), '缺「空态不是故障」说明')
  return 'runtime ok'
})

await ready.click('设置')
check('设置页「1.5 开关（只读）」：5 行 + 来源 + 只读说明', () => {
  const text = clean(ready)
  assert.ok(text.includes('1.5 开关（只读）'), '缺卡片')
  for (const name of ['facts 抽取', 'G1 写入侧打标', 'G2 冲突交付', 'k10 交付', '检索侧主体过滤']) {
    assert.ok(text.includes(name), `缺开关 ${name}`)
  }
  assert.ok(text.includes('warm_facts · 来源 default'), '缺来源')
  assert.ok(text.includes('只读：改配置走 v2/config.yaml'), '缺只读说明')
  assert.ok(text.includes('插件版本') && text.includes('桥版本'), '版本没分两行')
  assert.ok(text.includes(`v${PKG_VERSION}`), '插件版本不对')
  assert.ok(text.includes(`LibMem/${PKG_VERSION}`), `桥版本没自报 ${PKG_VERSION}`)
  assert.ok(text.includes('flags · index-status · entry'), '接口前缀没补新路由')
  return 'settings ok'
})

check('有数据场景无 undefined / NaN', () => assertNoBugs(ready, 'ready'))

/* ================================================================== 空表 */
const empty = await (await createApp(emptyPayloads())).mount()
await empty.click('检索')
await empty.click('LibMem 记忆')
check('空表：检索页画「未知 + 无 facts」，不崩', () => {
  const text = clean(empty)
  assert.ok(text.includes('未知'), '缺「未知」徽章')
  assert.ok(text.includes('无 facts：warm_facts 关着时为正常'), '缺 facts 空态原因')
  return 'search empty ok'
})
await empty.click('运行')
check('空表：运行页仍显示卡片与「未建表」', () => {
  const text = clean(empty)
  assert.ok(text.includes('索引层 1.5'))
  assert.ok(text.includes('未建表'))
  return 'runtime empty ok'
})
await empty.click('设置')
check('空表：开关全关 + loaded，无「进程未加载」告警', () => {
  const text = clean(empty)
  assert.ok(text.includes('G1 写入侧打标'))
  assert.ok(!text.includes('进程未加载'), '不该出现进程未加载告警')
  return 'settings empty ok'
})
check('空表场景无 undefined / NaN', () => assertNoBugs(empty, 'empty'))

/* ================================================================== 旧进程 */
const old = await (await createApp(oldProcessPayloads())).mount()
check(`旧桥 + 新插件：页头显示插件版本 ${PKG_VERSION}（桥版本单列）`, () => {
  const text = clean(old)
  assert.ok(text.includes(`LibMem v${PKG_VERSION}`), '缺页头插件版本')
  return 'header ok'
})
await old.click('检索')
await old.click('LibMem 记忆')
check('旧进程：检索页降级成 1.4（无 status/facts/原文）', () => {
  const text = clean(old)
  assert.ok(text.includes('索引层未挂载'), '缺降级 chip')
  assert.ok(text.includes('索引层接口未挂载（运行中的桥还是旧代码）'), '缺降级说明')
  assert.ok(!text.includes('另有旧值'), '不该出现索引层字段')
  assert.ok(!text.includes('无 facts'), '旧进程不该画 facts 空态')
  assert.ok(!text.includes('全部1'), '旧进程不该画状态筛选 chips')
  return 'search old ok'
})
await old.click('运行')
check('旧进程：运行页画「接口未挂载」，其余区块照常', () => {
  const text = clean(old)
  assert.ok(text.includes('索引层接口未挂载（运行中的桥还是旧代码）'))
  assert.ok(text.includes('写入侧 · 冷库'), '旧区块不该消失')
  return 'runtime old ok'
})
await old.click('设置')
check('旧进程：设置页画「开关接口不可用」', () => {
  const text = clean(old)
  assert.ok(text.includes('开关接口不可用'), '缺开关降级')
  assert.ok(text.includes('运行期开关'), '旧区块不该消失')
  assert.ok(text.includes(`v${PKG_VERSION}`) && text.includes('1.4.3'), '插件/桥版本没分开显示')
  return 'settings old ok'
})
check('旧进程场景无 undefined / NaN', () => assertNoBugs(old, 'old'))

/* ================================================================== 汇总 */
const failed = results.filter((x) => !x.ok)
for (const x of results) {
  console.log(`${x.ok ? 'OK' : 'FAIL'} ${x.name}${x.detail ? ' — ' + x.detail : ''}`)
}
console.log(`\n${results.length - failed.length}/${results.length} 通过`)
if (failed.length) process.exitCode = 1

ready.unmount()
empty.unmount()
old.unmount()
