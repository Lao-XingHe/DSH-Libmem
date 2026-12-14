/**
 * 交付形态分类器（E / Q / C）—— 纯正则、无 IO、可单测。
 *
 * ★ 2026-11-29 V1.4 定位变更（规范 S4 已定案）：**本分类器只用来选交付形态，
 *   不再决定"查不查"**。检索默认全查（`always_query=true`），任何输入都先检索；
 *   分类结果只影响注入形态：
 *
 * | 档 | 含义 | V1.4 交付形态（见 recall-tier.js） |
 * |---|---|---|
 * | `E` 显式 | 用户明说「帮我回忆 / 查一下记录 / do you remember」 | 宽读整段会话（受每会话预算封顶；超限按 fallback_top15 / ask_user） |
 * | `Q` 问句 | 疑问句 / 索取事实（「在哪」「多少条」「有没有」） | top-15 检索注入（与全查下其余输入同一形态） |
 * | `C` 其他 | 陈述 / 闲聊 / 命令 / 创作 / 续写 / 翻译 / 格式化 | **也查**，top-15 检索注入（不再"不查"） |
 *
 * 旧口径（E 必查 / Q 默认查 / C 不查）随规范 S4「闸门先行于检索」一并证伪作废；
 * 保留本文件是为了**选形态**与 A/B 对比（`always_query=false` 时仍按旧三段式跑）。
 *
 * ★ 防自欺纪律（沿用）：
 *   · 词表初版**允许漏判**；漏判的归宿必须是 **Q**（V1.4 下 E/Q/C 都查，漏判只影响形态）；
 *   · C 档是**窄定义** —— 「拿不准的一律进 Q」。所以本文件除了「问号 / 疑问词」之外，
 *     还有第三条兜底：只要话里出现**回溯意图**（回忆 / 记得 / 查 / 翻 / 上次 / 之前…）
 *     却又不构成 E 的显式句式，也判 Q（宁可宽读判保守，不许把显式回忆降成 top-15）。
 *   · 只报**形态分布**，不报「分类准确率」—— 没有独立留出标注集之前，准确率这个数
 *     没有意义（D5a 的教训：自评 22.5% 检出还当成能上线）。
 *
 * @module lab-tier/classify
 */

/** 合法档位（顺序即优先级：E > Q > C）。 */
export const TIERS = Object.freeze(['E', 'Q', 'C'])

/**
 * E 档词表（规格书 §2，命中即 E，不再看后面规则）。
 *
 * 说明：规格书里「查一下（记忆/记录/笔记）」这类括号是有意的**限定词**——
 * 「查一下天气」不是回忆请求，不该进 E（否则会白读整段会话）。所以这几条要求
 * 后面跟着「记忆/记录/笔记/历史」这类宾语；「帮我回忆 / 回忆一下 / 你还记得」
 * 则本身就是明确的回忆请求，不需要宾语。
 */
const E_PATTERNS = [
  // ---- 中文（规格书逐条） ----
  ['帮我回忆', /帮我回忆/],
  ['回忆一下', /回忆一下/],
  ['查一下记忆/记录/笔记', /查一下[^。！？?!\n]{0,8}?(记忆|记录|笔记|历史)/],
  ['查查记录/历史', /查查[^。！？?!\n]{0,8}?(记录|历史)/],
  ['翻一下记录/笔记', /翻一下[^。！？?!\n]{0,8}?(记录|笔记)/],
  ['你还记得', /你还?记得/],
  ['记不记得', /记不记得/],
  ['以前我说过', /以前我说过/],
  ['我们之前说过', /我们之前说过/],
  ['上次说过', /上次说过/],
  // ---- 英文（规格书逐条，大小写不敏感） ----
  ['do you remember', /do you remember/i],
  ['can you recall', /can you recall/i],
  ['look up my/our notes/records/memory', /look\s+up\s+(my|our)\s+(notes?|records?|memory)/i],
  ['check my/your memory/notes', /check\s+(my|your)\s+(memory|notes?)/i],
]

/**
 * Q 档显式信号（规格书 §2）：
 *   · 句末问号（`？` / `?`，允许末尾再跟空白或标点/emoji）；
 *   · 中文疑问/索取结构词；
 *   · 英文疑问词（规格书写「who/when/where/what/how many/which/why 开头」，
 *     这里放宽成**整词出现**——理由同上：多判一次只是多查一次，不会更差）。
 */
const QUESTION_END_RE = /[?？][\s。.!！~～]*$/u

const Q_PATTERNS = [
  ['吗', /吗/],
  ['呢', /呢/],
  ['什么', /什么/],
  ['什么时候', /什么时候/],
  ['多少', /多少/],
  ['哪', /哪/],
  ['为什么', /为什么/],
  ['怎么', /怎么/],
  ['怎样', /怎样/],
  ['有没有', /有没有/],
  ['是不是', /是不是/],
  ['英文疑问词', /\b(who|whom|whose|when|where|what|which|why|how)\b/i],
]

/**
 * 回溯意图兜底（**不进 E，但也不许进 C**）：出现这些词说明用户在指过去，
 * 即使句法上不是问句（比如「上次那个方案」），也归 Q —— 宁可多查一次。
 */
const RECALL_INTENT_PATTERNS = [
  ['回忆', /回忆/],
  ['记得', /记得/],
  // 「翻」要排除「翻译」：译者不是回忆请求（单测抓到的误判）。
  ['查/翻/搜/找', /(查|翻(?!译)|搜|找)(一下|查|过|找)?/],
  ['上次/之前/以前/曾经', /(上次|上回|之前|以前|曾经|当初|当时)/],
  ['说过/提过/定过', /(说过|提过|定过|聊过|讨论过)/],
]

/**
 * 分类一条用户原话（★ 只决定**交付形态**，不决定查不查 —— 检索默认全查，见文件头）。
 *
 * 顺序即优先级：**E → Q（问号/疑问词）→ Q（回溯意图兜底）→ C**。
 *
 * @param {unknown} text 用户原话
 * @returns {{tier: 'E'|'Q'|'C', hits: string[]}} 形态 + 命中的规则名（可解释、便于回看）
 */
export function classify (text) {
  const raw = String(text ?? '').trim()
  if (raw === '') return { tier: 'C', hits: ['C:空文本'] }

  const eHits = []
  for (const [name, re] of E_PATTERNS) {
    if (re.test(raw)) eHits.push(`E:${name}`)
  }
  if (eHits.length > 0) return { tier: 'E', hits: eHits }

  const qHits = []
  if (QUESTION_END_RE.test(raw)) qHits.push('Q:句末问号')
  for (const [name, re] of Q_PATTERNS) {
    if (re.test(raw)) qHits.push(`Q:${name}`)
  }
  if (qHits.length > 0) return { tier: 'Q', hits: qHits }

  // 防漏兜底：不是显式回忆句式，但用户在指过去 → Q（不是 C）。
  const intent = []
  for (const [name, re] of RECALL_INTENT_PATTERNS) {
    if (re.test(raw)) intent.push(`Q:回溯意图(${name})`)
  }
  if (intent.length > 0) return { tier: 'Q', hits: intent }

  return { tier: 'C', hits: ['C:无疑问/无索取/无回溯意图'] }
}

/** 便于阅读的一行摘要（日志 / 自检用）。 */
export function classifyText (text) {
  const v = classify(text)
  return `${v.tier}（${v.hits.join(' + ')}）`
}
