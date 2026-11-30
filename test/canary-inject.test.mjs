// [CANARY-2026-11-08] 灰度开关单元测试：三点必须成立
//  1. 默认（不配）= legacy20，行为与加开关前一致
//  2. constraints3 + 有效文件 → 输出 3 条约束块
//  3. constraints3 + 文件缺失/损坏 → 回落（返回空 list，textFor 会走旧逻辑）
import { normalizeInjectMode, formatConstraints, loadConstraints } from '../lib/recall.js'
import { DEFAULTS } from '../lib/config.js'

let pass = 0
let fail = 0
function ok (name, cond, extra = '') {
  if (cond) { pass++; console.log('  ✓', name) } else { fail++; console.log('  ✗', name, extra) }
}

console.log('== 1. 默认行为 ==')
ok('DEFAULTS.recall.injectMode === legacy20', DEFAULTS.recall.injectMode === 'legacy20', DEFAULTS.recall.injectMode)
ok('normalizeInjectMode(undefined) → legacy20', normalizeInjectMode(undefined) === 'legacy20')
ok('normalizeInjectMode("乱写") → legacy20', normalizeInjectMode('乱写') === 'legacy20')
ok('normalizeInjectMode("constraints3") → constraints3', normalizeInjectMode('constraints3') === 'constraints3')

console.log('== 2. 约束块 ==')
const list = [
  { text: '汇报用四段式大白话，表格只作附件' },
  { text: '下结论前先查源码和接口，别靠推断' },
  { text: '没跑完、没验证就直说，不报假成功' },
  { text: '第四条不该出现' },
]
const block = formatConstraints(list, { constraintsMaxItems: 3 })
ok('块里有「必须遵守」标题', block.includes('【必须遵守】'))
ok('只输出 3 条（第 4 条被截）', block.includes('3. ') && !block.includes('第四条不该出现'))
ok('内容是规矩原文', block.includes('四段式大白话'))
ok('无 {{（注入安全）', !block.includes('{{'))

console.log('== 3. 回落 ==')
ok('文件不存在 → null', loadConstraints('D:/不存在的路径.json') === null)
ok('空路径 → null', loadConstraints('') === null)
ok('空清单 → 空串', formatConstraints([], {}) === '')
ok('真实 constraints.json 能读', (() => {
  const real = loadConstraints('D:/Deepseek Harness/eval/20261106-lis-fix/work/lead/v2/constraints.json')
  return Array.isArray(real) && real.length >= 20
})())

console.log(`\n结果：${pass} 过 / ${fail} 失败`)
process.exit(fail === 0 ? 0 : 1)
