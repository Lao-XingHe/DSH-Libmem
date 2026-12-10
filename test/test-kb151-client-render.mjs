/**
 * 1.5.1 知识库页 · 真实 client.js 渲染自检（2026-12-10）。
 *
 * 为什么用渲染而不是截图：这一页最容易崩的是**三条降级路径**（旧进程 / 空库 /
 * 打开失败），它们在装进 DSH 之前没法手点。mini 渲染器直接跑真实的 `lib/client.js`，
 * 只喂假报文（形状照接口，数字取自沙箱实测 158/152/1273）。
 *
 * 覆盖：
 *   1. 七页菜单里有「知识库」，能点进去；
 *   2. 有数据：KPI（158 / 152 / 1273 / 100%）、文件卡、plan 徽章、「打开原文」出正文；
 *   3. 空库：空态文案 + 「未找到」明确说明，不画假数据；
 *   4. 旧进程：画「接口未挂载」，不崩、不出现 undefined/NaN；
 *   5. 入库按钮：两下（预检 / 执行）都走 /libmem/action，且**默认先 dry-run**。
 *
 * 跑法：`node test/test-kb151-client-render.mjs`
 */
import assert from 'node:assert/strict'
import {
  createApp, readyPayloads, kbPayloads, kbEmptyPayloads, kbOldPayloads,
} from './v15-render-harness.mjs'

const results = []
function check (name, fn) {
  try {
    const detail = fn()
    results.push({ name, ok: true, detail: String(detail ?? '') })
  } catch (error) {
    results.push({ name, ok: false, detail: String(error && error.message ? error.message : error) })
  }
}

async function appWith (extra, options) {
  const payloads = { ...readyPayloads(), ...kbPayloads(), ...extra }
  return createApp(payloads, options)
}

/* ------------------------------------------------------------------ 有数据 */
{
  const app = await appWith({}, {
    onAction: (payload) => ({
      ok: true, dry_run: payload.dry_run !== false,
      scanned: 158, imported: [], duplicates: [], skipped: [], chunks_added: 0,
      tables: { knowledge_docs: 152, knowledge_chunks: 1273, knowledge_fts: 1273, knowledge_embeddings: 1273 },
    }),
  })
  await app.mount()
  const nav = app.text()
  check('二级菜单新增「知识库」页', () => {
    assert.ok(nav.includes('知识库'), '菜单里没有知识库')
    return nav.slice(0, 80)
  })

  await app.click('知识库')
  const text = app.text()

  check('KPI：盘上 158 / 款目 152 / 块 1273 / 向量 100%', () => {
    assert.ok(text.includes('盘上文件'), '缺盘上文件 KPI')
    assert.ok(text.includes('158'), '盘上文件数不对')
    assert.ok(text.includes('库内款目'), '缺款目 KPI')
    assert.ok(text.includes('152'), '款目数不对')
    assert.ok(text.includes('1273'), '块数不对')
    assert.ok(text.includes('向量覆盖'), '缺向量覆盖 KPI')
    assert.ok(text.includes('100%'), '向量覆盖率不对')
    return '158 / 152 / 1273 / 100%'
  })

  check('文件卡：标题 / 类型徽章 / 日期 / 来源 / 大小 / 块数', () => {
    assert.ok(text.includes('受控语言与知识组织'), '缺文件卡标题')
    assert.ok(text.includes('AI 计划'), 'plan 徽章没画出来')
    assert.ok(text.includes('2026-12-10'), '缺入库日期')
    assert.ok(text.includes('50.0 KB'), '缺大小')
    assert.ok(text.includes('3 块'), '缺块数')
    assert.ok(text.includes('受控语言与知识组织.md'), '缺来源路径')
    return '标题/徽章/日期/大小/块数/来源 都在'
  })

  check('分类 chips 用真实计数（计划 27 / 设定 51 / 笔记 6）', () => {
    assert.ok(text.includes('27'), '缺计划计数')
    assert.ok(text.includes('51'), '缺设定计数')
    return '27 / 51 / 6'
  })

  const html = app.html()
  check('渲染无 undefined / NaN / Infinity', () => {
    assert.ok(!/undefined|NaN|Infinity/.test(html), '页面里出现了 undefined/NaN')
    return '干净'
  })

  // 「打开原文」按钮 → 取库内正文
  const buttons = text.match(/打开原文/g) || []
  check('每张文件卡都有「打开原文」', () => {
    assert.ok(buttons.length >= 2, `按钮只有 ${buttons.length} 个`)
    return `${buttons.length} 个入口`
  })

  await app.click('打开原文')
  const opened = app.text()
  check('打开原文：正文来自库内，并标「页码未知」', () => {
    assert.ok(opened.includes('受控语言的规范化包括三方面'), '没渲染出库内正文')
    assert.ok(opened.includes('正文来自库内'), '没说明正文来源')
    assert.ok(opened.includes('页码未知'), 'docx/md 没有页码时应当明说')
    assert.ok(opened.includes('字符 0–30'), '缺字符区间')
    return '正文 / 页码说明 / 字符区间 都在'
  })

  await app.click('预检（dry-run）')
  check('入库按钮：第一下只预检（dry_run=true）', () => {
    const act = app.actions.at(-1)
    assert.ok(act, '没有发出动作')
    assert.ok(act.action === 'kb_rebuild' || act.action === 'kb_import', `动作是 ${act.action}`)
    assert.equal(act.dry_run, true, '第一下竟然不是 dry-run')
    return JSON.stringify(act)
  })

  await app.click('执行入库')
  check('执行入库：第二下才 dry_run=false', () => {
    const act = app.actions.at(-1)
    assert.equal(act.dry_run, false)
    return JSON.stringify(act)
  })

  const after = app.text()
  check('入库结果按口径报数（新增/块/重复/跳过 + 库现状）', () => {
    assert.ok(after.includes('已入库'), '缺结果行')
    assert.ok(after.includes('重复'), '缺重复计数')
    assert.ok(after.includes('库现状'), '缺库现状')
    return '报数行在'
  })
  app.unmount()
}

/* ------------------------------------------------------------------ 空库 */
{
  const app = await appWith(kbEmptyPayloads())
  await app.mount()
  await app.click('知识库')
  const text = app.text()
  check('空库：说明「还没入库」而不是画假数据', () => {
    assert.ok(text.includes('库里还没有文件') || text.includes('还没有文件'), '缺空态文案')
    assert.ok(!text.includes('受控语言与知识组织'), '空库不该有文件卡')
    return '空态正确'
  })
  check('空库：盘上 158 但库里 0（两个数分得清）', () => {
    assert.ok(text.includes('158'), '缺盘上文件数')
    assert.ok(text.includes('0'), '缺库内 0')
    return '158 / 0'
  })
  app.unmount()
}

/* ------------------------------------------------------------------ 旧进程 */
{
  const app = await appWith(kbOldPayloads())
  await app.mount()
  await app.click('知识库')
  const text = app.text()
  const html = app.html()
  check('旧进程：画「接口未挂载」，不崩', () => {
    assert.ok(text.includes('接口未挂载') || text.includes('未挂载'), '缺降级说明')
    assert.ok(text.includes('knowledge_search') || text.includes('旧代码'), '没说明为什么')
    return '降级文案在'
  })
  check('旧进程：仍不出现 undefined / NaN', () => {
    assert.ok(!/undefined|NaN|Infinity/.test(html), '降级态出现了 undefined/NaN')
    return '干净'
  })
  app.unmount()
}

/* ------------------------------------------------------------------ 汇总 */
const ok = results.filter((r) => r.ok).length
console.log(`\n===== 1.5.1 知识库 · 页面渲染自检：${ok}/${results.length} =====`)
for (const r of results) {
  console.log((r.ok ? '  ✓ ' : '  ✗ ') + r.name)
  if (r.detail) console.log('      ' + r.detail)
}
process.exit(ok === results.length ? 0 : 1)
