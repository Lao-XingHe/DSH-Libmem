/**
 * 自动回忆闸门 —— 「这句话要不要翻记忆」由插件判断，不再每次等模型主动去查。
 *
 * 一次自动回忆分三步：
 *
 *   1. **判断**（`decide`）：纯正则规则，可解释、可关。四档见下。
 *   2. **搜索**：命中就用 `libmem_search` 后台搜一次（`apply_heat` 由服务决定）。
 *   3. **注入**：等模型准备回答、harness 组装输入时，把结果作为**运行时上下文**贴进去
 *      （`ctx.systemPrompt.context`，落盘形态就是模型看到的那句
 *      "Current runtime context. This snapshot supersedes earlier…"）。
 *
 * ★ 2026-10-12：档位改造（照 `dsh-qwen-paint` 的「生图判断」四档 `drawTrigger` 抄）。
 *
 * 为什么改：原先只有 `off` / `smart` 两档，**没有"只在点名时翻"这一档**，
 * 也没有"每条都翻"；更要紧的是 —— 判断只管"什么时候搜"，**没写"搜到了要怎么办"**，
 * 于是记忆块贴上来了、模型却可以当没看见。用户的原话是「不想它只是单纯地录入，
 * 想要有录入有检索有输出」「录入之后又没有回应，那这个记忆插件有点没用」。
 *
 * ⇒ 两处补：
 *   ① **四档判断**（`RECALL_MODES`，与生图判断同构）：
 *      `off` 不翻 / `strict` 只认点名与回溯词 / `smart`（默认）再加问句与长句 /
 *      `eager` 每条都翻（只排除寒暄与斜杠命令）。
 *      任何一档底下，"点名要记忆"（`EXPLICIT_RE`）**永远优先** —— 这是用户要的
 *      「明确要求或者点名要求」。
 *   ② **纪律提示词**（`buildRecallDiscipline()`）：与判断分开放进
 *      **稳定的 systemPrompt 段**（不随每轮记忆块变化，不破坏 KV 缓存前缀），
 *      把「调用了」升级成「算数了」——要求模型真去读块、真引用、用了就回报
 *      `libmem_feedback`（那是 count 唯一的来源），不够就自己再 `libmem_search`。
 *      「看门狗」提示（`context-guard`）就是同一手法的先例：光注入不够，要配一句
 *      "这是给你的、你要照做"。
 *
 * ⚠️ 两个必须记住的约束（都来自读 harness 源码，不是猜的）：
 *
 *   * **上下文提供者是同步的**（`dsh-system-prompt` 里 `entry.text(context)` 直接取值，
 *     不 await）。所以这里**不能**在提供者里现场搜索 —— 必须在收到消息时就搜好、放缓存，
 *     提供者只读缓存。代价是：**第一句话可能赶不上**（组装输入比搜索快），
 *     从下一次组装（同一轮的第 2 步，或下一轮）起稳定生效。`status()` 会记下每次判断，
 *     用来核对"到底赶上了没有"。
 *   * **文本里不能出现 `{{`**（组装输入时会当作变量引用去解析，解析失败会直接抛错、
 *     把这一轮的模型调用弄挂）。记忆内容是用户原文提炼来的，**必须消毒**。
 *
 * ★ 2026-11-29【V1.4】**检索默认全查 + 预算封顶**（相对 1.3.x 的实质改动）：
 *
 *   依据：`修改方案-检索全查与预算-20261129.md` 四条 + `LIBmem_LIS_AI_工作流规范_v2.md`
 *   S4（检索默认全查）/ S6（交付形态）/ S8（状态头）。旧三段式（E/Q/C 决定查不查）已被
 *   规范 S4 证伪作废：现在**任何输入都先检索**，`classify` 只用来**选交付形态**：
 *
 *   · **显式回忆（E 词表命中）** → 宽读整段会话（`memory_wide_read`，默认不截断）；
 *     **受每会话预算封顶**（`wide_budget_per_session`，默认 2 次）。预算用尽后按
 *     `wide_budget_exhausted_action`：`fallback_top15`（默认，静默降级为 top-15）或
 *     `ask_user`（不自动宽读，注入"是否允许"提示让模型先问用户）。
 *   · **其余输入（原 Q/C 档）** → top-15 检索注入（空文本/闲聊也查，不再判"该不该查"）。
 *   · **硬边界**：`enabled=false` / `mode=off` / 斜杠命令 / 用户明说"不要查记忆"仍跳过
 *     （用户显式指令优先，不属"按档位决定查不查"）。
 *   · **注入按 id 去重**（`dedupe_injected`，默认 **false**）——★ 2026-11-30 补前提：**去重有前提**，
 *     只有「上一轮注入的内容仍在上下文里」才允许跳过。调用方通过 `note()` 第三参或 session
 *     字段提供 `retained_context_ids`（仍在上下文里的 `memory_id` 集合）：**只有
 *     `memory_id ∈ retained_context_ids` 才去掉，集合外的照常注入**。安全默认
 *     `dedupe_requires_context=true` —— 拿不到上下文信息就**一条都不去重**；
 *     `false` 才回到旧的"全量按已注入表去重"（仅用于对照实验）。
 *     shadow 记两个数：`dedupe_dropped`（真的去掉的条数）、`dedupe_skipped_no_context`
 *     （因无上下文信息而**没去重**的条数）。
 *     依据（前提修正）：缺前提的同卷 240 题对照 48.01% vs 53.76%（Δ−5.75，CI[−11.99,−0.42]）
 *     是**错误口径**（离线题看不到上一轮上下文）；补前提后同卷 60 题重测 57.34% vs 53.86%
 *     （Δ **+3.48pp，CI [−1.82,+8.16] 含 0 = 中性**，加权 240 题 54.63）。⇒ 默认关；
 *     接线时必须传 `retained_context_ids`，拿不准传 null（= 一条都不去重）。
 *   · **全查与状态头绑定**（`require_status_header`，默认 true）：`always_query=true` 时
 *     若同时把 `require_status_header=false`，构造时**打印明确警告并强制回退
 *     always_query=false**（不抛错，避免把插件启动弄挂；见 README 开关表）。
 *     材料含 `[现行|CURRENT]` / `[已作废|SUPERSEDED]` 时原样保留，注入块头加
 *     "照念新旧值+时间"指令；疑似新旧值冲突但无状态头 → 打 `header_missing` 标记并记录。
 *   · **回退**：`always_query=false` → 恢复旧三段式（E 宽读 / Q 检索 / C 不查），
 *     供 A/B 对比；回滚方式见 README「1.4 更新了什么」。
 *
 *   顺序执行、同轮最多一次**有效检索**；每轮 shadow 至少含
 *   `{wide_used, wide_remaining, budget_exhausted, dedupe_dropped, dedupe_skipped_no_context}`。
 *
 *   ⚠️ 近重复去重（`dedupe_near`，生产阈值 0.9）按方案改动四**本批不改代码**：待同批 A/B
 *   复验（论文另一口径 −10.6 点），见 README「近重复去重待复核」。
 *
 * @module dsh-libmem/recall
 */
import { isHumanUserMessage, textOf } from './write/pairing.js'
import { classify } from './classify.js'
import fs from 'node:fs'

/** 默认设置（可被插件配置覆盖）。 */
export const DEFAULTS = {
  /** 总开关。 */
  enabled: true,
  /**
   * 判断档位（四档，见 `RECALL_MODES`）：
   * `off` / `strict` / `smart`（默认）/ `eager`。
   *
   * 兼容旧值：`always` ↔ `eager`（v1 只有 off/smart/always 三档，写法保留可用）。
   */
  mode: 'smart',
  /** 最多贴几条进输入。★ 2026-11-06：5 → 3（150 题实测：纯度 +63%、token −38%，
   *  进入率 −0.9 点、多证据题 −5 点）。回滚：改回 5。 */
  // ★ 2026-11-06 晚：3 → 5（k3→k5 只多 106 字符/3%，多证据题够数 .400→.500）
  maxItems: 5,
  /** 贴进去的正文上限（字符），超出就截断。 */
  maxChars: 500,
  /** 比这更短的话不值得翻（"好的""嗯"）。 */
  minChars: 6,
  /** 缓存多久算新鲜；过期不再注入（避免贴上一次对话的旧结果）。 */
  freshMs: 180000,
  /**
   * ★ 2026-10-12：是否注入「记忆纪律」提示词段。
   *
   * 关掉它就只剩"贴块"（v1 的行为）—— 模型仍可能无视记忆。
   * 只有在你确认噪音太大、想自己接管时才关。
   */
  discipline: true,
  /**
   * ★ 2026-10-10：**新会话开局**额外贴一段"最近在做的事"。
   *
   * 为什么：会话一长，每次调用都要背上几十万 token 的上下文（实测平均 42.9 万、
   * 峰值 67.6 万），真正新的内容不到 1%。省钱的正解是「短会话 + 按需检索」，
   * 但短会话开局是失忆的 —— 这一段就是补那个缺口：按时间从记忆库拉最近几条，
   * 替掉"把整段历史一直背在上下文里"。
   */
  coldStart: true,
  /** 开局贴几条。 */
  coldStartItems: 5,
  /** 只取最近多少天内的记忆。 */
  coldStartDays: 14,
  /**
   * ★ 2026-11-29：**三段式交付开关**（规格书 §3/§6.5）。
   *
   * 三个值都有安全默认，所以「不改配置」= 规格书的默认形态：
   *   · `explicit_wide: true`  —— E 档读整段会话；置 false 则 E 档**退化为 Q 档**
   *     （行为与改动前一致，一条配置回滚）。
   *   · `question_check: true` —— Q 档默认查；置 false 则 Q 档也不查（联调试错用；
   *     C 档本来就不查）。
   *   · `wide_max_chars` —— 传给 `memory_wide_read` 的 `max_chars`（工具默认 12 万字）。
   *     规格书要求「宽读原文不截断」：**默认不再按 3000 字二次截断**（
   *     3000 字预算只适用于兜底档，不适用于 E 档）。
   *   · `wide_hard_cap` —— 0 = 不截断（默认）。会话真的超过模型上下文时才设成某个字数，
   *     超过就按时间倒序保留**最近**部分，并在块头注明「已截断至最近 N 字」。
   */
  delivery: {
    explicit_wide: true,
    question_check: true,
    wide_max_chars: 120000,
    wide_hard_cap: 0,
  },
  /**
   * ★ 2026-11-29 V1.4：**检索默认全查**（规范 S4 已定案，旧闸门证伪作废）。
   *
   * true（默认）= 任何输入都先检索，`classify` 只定交付形态（显式回忆→宽读；其余→top-15）；
   * false = 退回旧三段式（E 宽读 / Q 检索 / C 不查），供 A/B 对比与回滚。
   */
  always_query: true,
  /**
   * V1.4：同会话已注入过的 `memory_id` 不再重复注入（只查表，不做语义判断）。
   *
   * ★ 默认 **false（关）**：去重必须满足前提「上一轮注入的内容仍在上下文里」
   * （`dedupe_requires_context=true`），由调用方每轮传 `retained_context_ids`；
   * 拿不到就不去重。补前提后同卷 60 题重测 Δ **+3.48pp，CI [−1.82,+8.16] 含 0（中性）**
   * （加权 240 题 54.63）；此前「Δ −5.75」是离线题缺上下文的错误口径。
   * 默认关是保守选择：接线层传入 `retained_context_ids` 后可开。
   */
  dedupe_injected: false,
  /**
   * ★ 2026-11-30：**去重的前提**。true（默认，安全默认）= 只有拿到
   * `retained_context_ids`（上一轮仍在上下文里的 id）才去重，拿不到就**一条都不去重**；
   * false = 旧行为（按"本会话已注入"表全量去重），**只用于对照实验**。
   */
  dedupe_requires_context: true,
  /**
   * ★ 2026-11-30：仍在上一轮上下文里的 `memory_id`（数组 / Set）。
   *
   * **运行期由调用方提供**：`note(session, event, { retained_context_ids })`，或挂在
   * `session.retained_context_ids` 上；写进配置只用于对照实验/回放。
   * 缺省 `null` / 缺省 = **不知道上下文** ⇒ 不去重（配合 `dedupe_requires_context=true`）。
   * 空数组/空 Set 是**明确的"一条都不在上下文"** ⇒ 上下文可知、但无可跳过，照常全注入。
   */
  retained_context_ids: null,
  /** V1.4：每会话宽读次数封顶（0 = 一律不宽读；可配更大）。 */
  wide_budget_per_session: 2,
  /** V1.4：宽读超限行为：`fallback_top15`（默认，静默降级）或 `ask_user`（提示用户显式触发）。 */
  wide_budget_exhausted_action: 'fallback_top15',
  /**
   * V1.4：全查必须与 D6 状态头同批启用（方案改动三）。
   * `always_query=true` 且本项为 false → 构造时**告警并强制回退 always_query=false**。
   */
  require_status_header: true,
}

/**
 * ★ 2026-10-12：**四档判断**（与 `dsh-qwen-paint` 的「生图判断」`drawTrigger` 同构）。
 *
 * | 档位 | 行为 | 适合谁 |
 * |---|---|---|
 * | `off` | 完全不自动翻（`libmem_search` 工具照常可用） | 只想要个安静的记忆库 |
 * | `strict` | **只认点名与回溯词**：「查一下记忆」「上次那个方案」 | 怕误触发、嫌噪音 |
 * | `smart` | 在 strict 基础上**再加问句与长消息**（原默认行为） | 默认 |
 * | `eager` | **每条真人消息都翻**，只排除寒暄与斜杠命令 | 记忆即上下文，不怕 token |
 *
 * `describe` 会原样出现在界面下拉与 `libmem_status` 里 —— 改档位时**连说明一起改**，
 * 否则用户看到的解释跟实际行为会对不上（生图判断那边踩过：档位只写不读）。
 */
export const RECALL_MODES = {
  off: {
    label: '不自动翻（只留工具）',
    hint: '不主动检索；要记忆时点名让我查，或我按需调 libmem_search。',
  },
  strict: {
    label: '只认点名与回溯词',
    hint: '你说「查记忆 / 还记得 / 上次」这类话才翻，其余一律不翻（最省 token）。',
  },
  smart: {
    label: '自动判断（默认）',
    hint: '点名与回溯词、问句、长消息都翻；寒暄与斜杠命令不翻。',
  },
  eager: {
    label: '每条都翻（最积极）',
    hint: '每条真人消息都先翻一次记忆，只跳过寒暄与斜杠命令。',
  },
}

/** 旧值 → 新档位。`always` 是 v1 的写法，语义等同 `eager`。 */
const MODE_ALIASES = { always: 'eager', on: 'smart', auto: 'smart', true: 'smart', false: 'off' }

/**
 * 把任意输入收敛成合法档位（未知值一律回落到 `smart` 并说明）。
 * @param {unknown} value
 * @returns {'off'|'strict'|'smart'|'eager'}
 */
export function normalizeMode (value) {
  if (typeof value === 'boolean') return value ? 'smart' : 'off'
  const key = String(value ?? '').trim().toLowerCase()
  if (Object.hasOwn(RECALL_MODES, key)) return /** @type {any} */ (key)
  if (Object.hasOwn(MODE_ALIASES, key)) return /** @type {any} */ (MODE_ALIASES[key])
  return 'smart'
}

/** 档位说明文本（`libmem_status` / 界面共用一份，避免两处漂移）。 */
export function describeModes () {
  return Object.entries(RECALL_MODES).map(([key, m]) => `    ${key.padEnd(7)} ${m.label} —— ${m.hint}`).join('\n')
}

/** 寒暄 / 确认 / 道谢：明确不翻。 */
const ACK_RE = /^(好|好的|好吧|行|可以|嗯|哦|噢|收到|明白|懂了|对|是的|没错|谢谢|多谢|感谢|继续|不用了?|停下?|先这样|ok|okay|yes|no|thanks|thank you)[。.!！?？~～]*$/i

/** 用户明确说别翻记忆。 */
const DONT_RE = /(不要|别|不用)(去)?(查|翻|搜|用)(一下)?(记忆|历史)/

/**
 * ★ 点名要记忆（四档里**优先级最高**的正面信号；`off` 档也一样不翻，见 `decide`）。
 *
 * 用户原话：「我想有自动判断啊，或者说有明确要求或者点名要求」——
 * 这一条就是"点名"：只要说了"查记忆 / 翻记忆 / 记不记得 / 看看记忆"，
 * 不管这话多短、不管哪一档（`off` 除外，那是"我不想要自动"），都要翻。
 */
const EXPLICIT_RE = /(查|翻|搜|找|看|调|读)(一下|一查|一翻|一遍)?(我的|你(的|们)?)?(记忆|历史|记忆库)|记忆(库|里)?(有|有没有|查|搜|翻)|(还)?记(得|不记得)|想起来|提醒我/

/** 回溯词：出现就值得翻。 */
const RECALL_RE = new RegExp([
  '之前', '上次', '上回', '以前', '原来', '当初', '当时', '后来', '早先',
  '还记得', '记不记得', '我说过', '我们(说|定|聊|讨论|决定)过', '历史',
  '那件事', '那个(项目|文件|方案|插件|服务|问题|功能)',
  '接着上次', '上面(说|提)的', '刚(才)?(说|提)的',
].join('|'))

/** 问句形态：出现就值得翻（`smart` 及以上）。 */
const QUESTION_RE = /[?？]|什么|怎么|为什么|为啥|哪个|哪些|哪一|谁|多少|几时|多久|是不是|有没有|能不能|要不要|如何|该不该/

/**
 * 判定：要不要翻记忆。返回 `why` 便于事后核对（写进状态文件）。
 *
 * ★ 顺序即优先级（2026-10-12 修正）：**关 → 斜杠命令 → 用户说别翻 → 点名 → 寒暄
 * → 长度门槛 → 档位规则**。
 *
 * 两个反直觉的顺序，都是实测出来的：
 *   · **点名排在长度门槛之前**：`minChars`（6）本来是为了滤掉"好的""嗯"这类低信号
 *     短句，但「查一下记忆」**正好 5 个字** —— 摆在门槛后面就会被当成"太短"，
 *     而这恰恰是用户最明确的"我要你用记忆"的信号。所以点名必须是第一道正面判断。
 *   · **点名排在寒暄之前**：ACK_RE 是整串精确匹配（`^…$`），正常不会和点名撞；
 *     但"记得"这种词出现在寒暄里的可能性存在，倾向正面信号优先。
 *
 * @param {string} text 用户原话
 * @param {object} [settings] 插件配置里的 `recall` 段
 * @returns {{recall: boolean, why: string, mode: string, explicit: boolean}}
 */
export function decide (text, settings = DEFAULTS) {
  const s = { ...DEFAULTS, ...settings }
  const mode = normalizeMode(s.mode)
  const raw = (text ?? '').trim()
  const no = (why) => ({ recall: false, why, mode, explicit: false })

  if (s.enabled === false || mode === 'off') return no('disabled')
  if (raw.startsWith('/')) return no('slash-command')
  if (DONT_RE.test(raw)) return no('user-said-dont')

  // ★ 点名：任何档位都翻（off 已在上面退出），且**不受长度门槛限制**。
  if (EXPLICIT_RE.test(raw)) return { recall: true, why: 'explicit', mode, explicit: true }

  if (raw.length < s.minChars) return no(`too-short(${raw.length})`)
  if (ACK_RE.test(raw)) return no('ack')

  // 回溯词：**`strict` 也认**（该档的定义就是"只认点名与回溯词"）。
  if (RECALL_RE.test(raw)) return { recall: true, why: 'lookback-word', mode, explicit: false }

  if (mode === 'strict') return no('strict-no-signal')
  if (mode === 'eager') return { recall: true, why: 'eager', mode, explicit: false }

  // smart（默认）：在 strict 之上再加问句与长消息。
  if (QUESTION_RE.test(raw)) return { recall: true, why: 'question', mode, explicit: false }
  if (raw.length >= 40) return { recall: true, why: 'long-message', mode, explicit: false }
  return no('no-signal')
}

/**
 * ★ 2026-10-12：**记忆纪律**提示词 —— 与判断档位同构，四档共用。
 *
 * 为什么必须有这一段（这是本轮改造的另一半，也是"注入没回应"的解药）：
 *   判断只解决"**搜不搜**"，贴块只解决"**看不看得见**"。模型完全可以看见块、
 *   然后当它不存在 —— 用户的原话就是「录入之后又没有回应」。
 *   `dsh-context-guard` 的【上下文提醒】也是同一手法：**光注入不够，要配一句
 *   "这是给你的、你要照做"**。
 *
 * 与 `format()` 注入的那个块**分开注册**（`lib/index.js` 里是另一条 context）：
 *   本段文本**只随档位变**，每轮都一样 ⇒ systemPrompt 前缀稳定、KV 缓存不破；
 *   而记忆块每轮都在变。两件事混在一段里会让每轮都重写前缀。
 *
 * ⚠ 措辞纪律（照生图判断的教训）：
 *   · **禁止 + 给理由**（"建议优先"这种软话没用，模型会自己判断"这次不参考也行"）；
 *   · **给出边界**：检索为空 / 不相关时怎么办 —— 否则模型会硬凑记忆编答案；
 *   · **不承诺"我记得"**：记忆里没有就得说没有，不许拿摘要脑补原文。
 *
 * @param {string} mode 档位（`RECALL_MODES` 的键）
 * @returns {string} 要注入 systemPrompt 的段落；档位非法返回 `smart` 的版本。
 */
export function buildRecallDiscipline (mode) {
  const key = normalizeMode(mode)
  const modeLine = {
    off: '★ 当前档位 `off`：插件**不自动检索**记忆。要历史信息时，你自己调 `libmem_search` / `libmem_drilldown` 去查 —— 不要凭印象说"我不记得"。',
    strict: '★ 当前档位 `strict`：只有你**点名**（「查一下记忆」「上次那个」）或说到回溯词时，插件才会自动翻。其余时候要历史信息，自己调 `libmem_search`。',
    smart: '★ 当前档位 `smart`（默认）：插件按规则自动翻 —— 回溯词 / 问句 / 长消息都会翻。块里已经给你的东西**先看块**，不够再自己调 `libmem_search`。',
    eager: '★ 当前档位 `eager`：每条消息插件都先翻一次，块里通常已经有相关资料 —— **默认先读块**，再决定要不要补一次 `libmem_search`。',
  }[key]

  return [
    '【记忆使用纪律】你有长期记忆库（`libmem_*` 工具），并且插件会把检索结果作为',
    '【最近在做什么】/【自动回忆】块贴进你的输入。★ **这些块是给你的资料，不是给你看的装饰** ——',
    '看见了就要用。具体三条：',
    '① **块里有相关内容 → 直接拿它回答**：把它当**事实依据**（用户的原话、决定、结论），',
    '不要重新猜一遍、不要只凭本轮对话推断。**出处写日期或一句话指代就够**（如「11-30 那条」），',
    '`memory_id` 只在真要取原文/回报时用，且**收在回答末尾单独一行 —— 正文中间不要夹 id**。',
    '② **块里没有、或明显不相关 → 先换一次问法或时间范围，再决定说"没有"**：',
    '★ 问的若是**时间范围**（"最近/这几天/这周/上个月"），**必须**改用 `libmem_recent`',
    '（或 `libmem_search(..., recent_days=N)`）走**时间**那条路 —— 按相关性搜会把几个月前的',
    '高热度老记忆翻上来（它们和问句同样相似）。那不是"记忆里没有"，是**走错了管道**：',
    '库里 800+ 条、最近几天的也在，只是相关性排序永远排不到它们。',
    '查**具体事实**时才用 `libmem_search` 换说法再搜一次，要细节用 `libmem_drilldown(depth=L2/L3)`。',
    '两轮都空、时间窗口也覆盖过了，才说"记忆里没有这条" —— 不许假装"我记得"，也不拿摘要脑补原文。',
    '③ **真的用上了就回报**：把被你**实际用进回答**的那几条 `memory_id` 交给 `libmem_feedback` ——',
    '那是 count（被采用次数）唯一的来源；没用上就别报（宁可少报，不要凑数）。',
    '★ 块里已有 5 条时，先直接答；只有缺关键证据、时间不对或块里没有时，才补一次检索。**不要每轮先翻记忆**。',
    '④ **问"我都记了些什么 / 按类别看看 / 上个月记过啥" → 用 `libmem_library`**：',
    'facets 看馆藏分布（分类/月份/高频主题词）、browse 按分类·年月·主题词翻目录、search 一次查记忆+知识库并标来源；',
    '它和 `libmem_search` 是同一个馆藏的两个入口 —— 目录浏览用 library，找具体某一条用 search。',
    modeLine,
  ].join('')
}

/**
 * 消毒：把 `{{` 拆开。
 *
 * 为什么必须有：harness 会把上下文文本当模板解析变量，遇到解析不了的 `{{` 直接抛错。
 * 记忆内容是用户原话来的（代码片段、JSON、模板里全是 `{{`），不消毒就等于埋雷。
 */
export function sanitize (text) {
  return String(text ?? '').replace(/\{\{/g, '{ {')
}

/** 把检索结果拼成给模型看的短块。 */
export function format (items, settings = DEFAULTS, query = '') {
  const s = { ...DEFAULTS, ...settings }
  const list = Array.isArray(items) ? items.slice(0, s.maxItems) : []
  if (list.length === 0) return ''
  // ★ v1.4.2（配置开关 `recall.provenance_header`，**默认 false**）：出处 + 须重判。
  //   开关关 → 下面每一行都与加开关前**逐字一致**（回归安全）。
  //   开关开 → ① 跨日条目在日期后加 `｜出自 MM-DD`；② 块尾加一句总纪律。
  //
  //   「跨日」怎么算：现在没有 case_id，先用最保守的近似 —— 条目的 `source_date`
  //   与**当前轮所属日期**不同即算跨日（标 `出自 MM-DD`）。**不编造案卷号**：
  //   MM-DD 就是那条记忆自己的日期，没有用它去反推任何"案卷"。
  //   `s.today` 可注入（只给测试用），缺省取本机当天。
  const prov = s.provenance_header === true
  const today = prov ? normalizeDay(s.today) : ''
  const lines = [`【自动回忆】按你刚说的话，从长期记忆里翻到 ${list.length} 条（按相关度排）：`]
  let used = lines[0].length
  for (const it of list) {
    const date = (it?.header?.source_date) || (it?.source_date) || '无日期'
    const type = (it?.header?.task_type) || (it?.task_type) || ''
    const id = it?.memory_id ?? ''
    const summary = String(it?.summary ?? '').replace(/\s+/g, ' ').trim()
    const provTag = prov ? provenanceTag(date, today) : ''
    const line = `- [${date}${type ? '·' + type : ''}${provTag ? '｜' + provTag : ''}] ${summary}${id ? `  (id=${id})` : ''}`
    if (used + line.length > s.maxChars) {
      lines.push(`…（还有 ${list.length - lines.length + 1} 条被字符上限截掉）`)
      break
    }
    lines.push(line)
    used += line.length
  }
  lines.push('（只给摘要：相关内容**直接拿去用**，出处用日期或一句话指代即可 —— 正文里别夹 `id`；' +
    '要片段/原文用 libmem_drilldown(memory_id, depth=L2/L3)；不够就换说法再 libmem_search；' +
    '真用上了用 libmem_feedback 回报 id）')
  if (prov) {
    // 总纪律（块尾，最后一句）：出处条目的"当时判断"不许直接沿用。
    lines.push('（提示：带「出自」的条目是**当时**的判断，可能已不适用；与本轮无关的，一律重新判断，不得直接沿用）')
  }
  return sanitize(lines.join('\n'))
}

/** `YYYY-MM-DD` 归一：只认前 10 位的合法日期；非法/缺失返回空串。 */
export function normalizeDay (value) {
  const raw = String(value ?? '').trim().slice(0, 10)
  if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) return ''
  const d = new Date(`${raw}T00:00:00`)
  return Number.isNaN(d.getTime()) ? '' : raw
}

/** 本机当天（`YYYY-MM-DD`，本地时区，不用 UTC —— 注入块的"今天"是用户日历上的今天）。 */
function todayISO () {
  const d = new Date()
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

/**
 * 出处标记：日期与"当前轮所属日期"不同（跨日）→ `出自 MM-DD`；同日 / 无日期 → 空串。
 *
 * ★ 只用条目自己的日期做标记，**不推导、不编造**任何案卷号/议题号。
 */
export function provenanceTag (dateStr, todayStr = '') {
  const day = normalizeDay(dateStr)
  if (!day) return ''
  const ref = normalizeDay(todayStr) || todayISO()
  if (day === ref) return ''
  return `出自 ${day.slice(5)}`
}

// ===== [CANARY-2026-11-08] 灰度试验：约束注入 =====
// 目的：把「用户定过的规矩」从 20 条内容摘要里**提出来、放最前**，只留 3 条。
// 实验室数据：遵守 3/4 → 4/4，材料 14.4KB → 0.7KB。回滚见 `scripts/canary-rollback.ps1`。

/** injectMode 归一：只认 'constraints3'，其余一律回落 'legacy20'（旧行为，零变化）。 */
export function normalizeInjectMode (v) {
  return v === 'constraints3' ? 'constraints3' : 'legacy20'
}

/**
 * 读约束清单（`整理管线 v2` 的 constraints.json），带 mtime 缓存。
 * **任何异常都返回 null** —— 加载失败必须安静回落到旧行为，不能让插件炸。
 */
const _constraintsCache = { path: '', mtime: 0, list: null }
export function loadConstraints (p) {
  if (!p) return null
  try {
    const st = fs.statSync(p)
    if (_constraintsCache.path === p && _constraintsCache.mtime === st.mtimeMs) {
      return _constraintsCache.list
    }
    const raw = JSON.parse(fs.readFileSync(p, 'utf8'))
    const list = Array.isArray(raw?.rules) ? raw.rules : []
    Object.assign(_constraintsCache, { path: p, mtime: st.mtimeMs, list })
    return list
  } catch {
    return null
  }
}

/** 把约束拼成注入块（只给规矩，不给内容）。空 → 返回空串（harness 会跳过）。 */
export function formatConstraints (constraints, settings = DEFAULTS) {
  const c = { ...DEFAULTS, ...settings }
  const list = (Array.isArray(constraints) ? constraints : []).slice(0, c.constraintsMaxItems ?? 3)
  const lines = ['【必须遵守】以下是你自己定过的规矩，每次回答都要照做：']
  for (let i = 0; i < list.length; i++) {
    const txt = String(list[i]?.text ?? '').replace(/\s+/g, ' ').trim()
    if (txt) lines.push(`${i + 1}. ${txt}`)
  }
  if (lines.length === 1) return ''
  return sanitize(lines.join('\n'))
}

/**
 * 开局块：新会话开始时按**时间**贴一段"最近在做的事"（不按相关性）。
 *
 * 与 `format()` 的分工：那个是"关于你刚说的话我记得什么"，这个是
 * "在你开口之前，我最近在忙什么" —— 短会话开局靠它接上。
 */export function formatRecent (items, settings = DEFAULTS) {
  const s = { ...DEFAULTS, ...settings }
  const list = Array.isArray(items) ? items.slice(0, s.coldStartItems) : []
  if (list.length === 0) return ''
  const lines = [`【最近在做什么】记忆库里最近 ${list.length} 条（按时间倒序，供你接上下文用）：`]
  let used = lines[0].length
  for (const it of list) {
    const line = `- [${it?.source_date || '无日期'}${it?.task_type ? '·' + it.task_type : ''}] ` +
      `${String(it?.summary ?? '').replace(/\s+/g, ' ').trim()}${it?.memory_id ? `  (id=${it.memory_id})` : ''}`
    if (used + line.length > s.maxChars) break
    lines.push(line)
    used += line.length
  }
  return sanitize(lines.join('\n'))
}

/** 子 Agent 会话不参与自动回忆（与写入侧同一条 MAP-D §7 规则）。 */
function isSubagentSession (session) {
  const header = session?.header
  if (!header || typeof header !== 'object') return false
  return header.origin === 'subagent' || header.parentSession != null
}

/**
 * ★ 2026-10-12：这句话是不是在问**最近一段时间**？是的话返回窗口天数。
 *
 * 为什么 JS 侧也要判一次（Python 侧 `retrieval.query_time_window()` 已经有一份）：
 * 这件事决定的是**走哪条管道** —— 时间问句必须走时间管道（memory_search 的 recent_days 分支，不看相关性），
 * 否则"最近做了什么"会被按相关性搜成几个月前的高热度老条目。JS 侧这一步发生在
 * **发请求之前**，所以只能在 JS 里再判一次。
 *
 * ⚠️ 两份正则必须**同步改**（Python 那份在 `retrieval._RE_CN_RECENT` 一带）：
 * 判错方向的代价不对称 —— JS 多判一次只是"多贴一块清单"，少判一次则是"又贴回老记忆"。
 * 所以这里**宁可多判**：只要带"最近/这几天/前天/上周/上个月/今年"这类词就算。
 *
 * @param {string} text
 * @returns {{days: number, raw: string}|null}
 */
export function recentWindowDays (text) {
  const t = String(text ?? '')
  if (!t) return null
  // 精确的"N 天/周/月"（含中文数字）
  const cn = { 一: 1, 两: 2, 二: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9, 十: 10 }
  const numbered = /(?:最近|近|前|这)\s*(\d+|[一二两三四五六七八九十])\s*(天|日|周|星期|个?月|年)/.exec(t)
  if (numbered) {
    const raw = numbered[1]
    const n = /^\d+$/.test(raw) ? Number(raw) : (cn[raw] ?? 0)
    if (n > 0) {
      const mult = { 天: 1, 日: 1, 周: 7, 星期: 7, 月: 30, 个月: 30, 年: 365 }[numbered[2]] ?? 1
      return { days: n * mult, raw: numbered[0] }
    }
  }
  // 明确数字的"这两天/这两天"（"几"是不定量，交给默认 7 天）
  const bare = /(?:最近|近|这)\s*(一|半|两)\s*(天|日|周|星期)/.exec(t)
  if (bare) {
    const n = { 一: 1, 半: 1, 两: 2 }[bare[1]]
    const mult = { 天: 1, 日: 1, 周: 7, 星期: 7 }[bare[2]] ?? 1
    return { days: n * mult, raw: bare[0] }
  }
  // 锚定式相对词（顺序：长的在前，避免"大前天"被"前天"截胡）
  const rel = [
    ['大前天', 3], ['前天', 2], ['昨天', 1], ['今天', 1], ['今日', 1],
    ['上上个月', 60], ['上个月', 30], ['上月', 30], ['这个月', 30], ['本月', 30],
    ['上上周', 14], ['上周', 7], ['这周', 7], ['本周', 7],
    ['去年', 365], ['今年', 365],
  ].find(([word]) => t.includes(word))
  if (rel) return { days: rel[1], raw: rel[0] }
  // 最宽一档：只说了"最近/近日/这几天"
  const loose = /(最近|近日|这几天|这几日|这两天|这两天|这些天|这段时间|近期|近来|最新)/.exec(t)
  if (loose) return { days: 7, raw: loose[0] }
  return null
}

// ===== [TIER-2026-11-29] 三段式触发（E / Q / C）=====
//
// 规格书 §2（分类规则，见 classify.js）与 §3（E 档宽读）的接线层。
// 这里只做**纯函数**：判定「这一轮该做什么动作」与「宽读结果怎么拼成注入块」；
// 真正的副作用（调工具、落缓存）在 `RecallGate.note()` / `wideSessionRead()`。

/** shadow 表的档位顺序（报表用；不含「未分类」这种悬念）。 */
export const TIER_ORDER = Object.freeze(['E', 'Q', 'C'])

/**
 * 把插件配置里的 `delivery` 段与默认值合并（深一层，避免调用方只写一个键时
 * 其余键被整个覆盖成 undefined）。
 *
 * @param {object} [settings] 插件配置（含 `delivery` 段）
 * @returns {{explicit_wide: boolean, question_check: boolean, wide_max_chars: number, wide_hard_cap: number}}
 */
export function resolveDelivery (settings = {}) {
  return { ...DEFAULTS.delivery, ...(settings?.delivery ?? {}) }
}

// ===== [V1.4-2026-11-29] 全查 / id 去重 / 宽读预算 / 状态头绑定 =====
//
// 方案：《修改方案-检索全查与预算-20261129.md》改动一~三；规范：S4（默认全查）、
// S6（交付形态）、S8（状态头）。下面全是**纯函数**，副作用（预算计数、已注入表）
// 在 `RecallGate` 里；这样每条规则都能单测，不依赖服务。

/** 宽读超限的两个合法行为（顺序即文档顺序）。 */
export const WIDE_BUDGET_ACTIONS = Object.freeze(['fallback_top15', 'ask_user'])

/** 宽松布尔归一：字符串 'false'/'0'/'off'/'no' 也当 false。 */
function asBool (value, fallback) {
  if (value === undefined || value === null || value === '') return fallback
  if (typeof value === 'string') {
    return !['false', '0', 'off', 'no', 'none'].includes(value.trim().toLowerCase())
  }
  return Boolean(value)
}

/** 非负整数归一（宽读预算）：非法值回落 fallback，小数向下取整。 */
export function normalizeWideBudget (value, fallback = DEFAULTS.wide_budget_per_session) {
  const n = Number(value)
  if (!Number.isFinite(n) || n < 0) return fallback
  return Math.floor(n)
}

/** 超限行为归一：只认两个合法值，其余一律 `fallback_top15`（默认、最不打扰）。 */
export function normalizeWideBudgetAction (value) {
  const key = String(value ?? '').trim().toLowerCase()
  if (WIDE_BUDGET_ACTIONS.includes(key)) return key
  return 'fallback_top15'
}

/**
 * 把 V1.4 六个开关收敛成一份策略（不做绑定校验，校验见 `resolveCompatibility`）。
 *
 * `retained_context_ids` **不进策略快照**：它是每轮运行期数据（`note()` 传入），
 * 不是配置；这里只收敛"去重是否需要上下文前提"这个开关。
 *
 * @param {object} [settings] 插件配置的 `recall` 段
 * @returns {{always_query: boolean, dedupe_injected: boolean, dedupe_requires_context: boolean, wide_budget_per_session: number, wide_budget_exhausted_action: 'fallback_top15'|'ask_user', require_status_header: boolean}}
 */
export function resolveQueryPolicy (settings = {}) {
  const s = settings ?? {}
  return {
    always_query: asBool(s.always_query, DEFAULTS.always_query),
    dedupe_injected: asBool(s.dedupe_injected, DEFAULTS.dedupe_injected),
    dedupe_requires_context: asBool(
      s.dedupe_requires_context, DEFAULTS.dedupe_requires_context),
    wide_budget_per_session: normalizeWideBudget(
      s.wide_budget_per_session, DEFAULTS.wide_budget_per_session),
    wide_budget_exhausted_action: normalizeWideBudgetAction(
      s.wide_budget_exhausted_action ?? DEFAULTS.wide_budget_exhausted_action),
    require_status_header: asBool(s.require_status_header, DEFAULTS.require_status_header),
  }
}

/**
 * **方案改动三的绑定校验**：全查必须与状态头同批启用。
 *
 * 选择「强制回退」而不是「抛错」：插件构造失败会把整条自动回忆弄挂，代价远大于
 * 这一轮行为退化成旧三段式。回退时留下 `warning`（构造器会打印并记进 status），
 * `forcedBack=true` 供验收断言「确实拒绝了该组合」。
 *
 * @param {object} [settings]
 * @returns {ReturnType<typeof resolveQueryPolicy> & {warning: string|null, forcedBack: boolean}}
 */
export function resolveCompatibility (settings = {}) {
  const p = resolveQueryPolicy(settings)
  if (p.always_query && !p.require_status_header) {
    return {
      ...p,
      always_query: false,
      forcedBack: true,
      warning: '[V1.4 装配拒绝] always_query=true 与 require_status_header=false 不能同时启用' +
        '（方案改动三：全查必须与 D6 旧值状态头同批上线，禁止单独上全查）。' +
        '已强制回退 always_query=false（旧三段式），请把 require_status_header 改回 true。',
    }
  }
  return { ...p, forcedBack: false, warning: null }
}

/** 会话键：优先调用参数里的 session/conv 标识，没有则用默认会话。 */
export const DEFAULT_SESSION_KEY = 'default-session'

/**
 * @param {object} session
 * @returns {string} 会话键（同一会话的预算/已注入表都挂在它上面）
 */
export function sessionKeyOf (session) {
  const id = session?.id
  if (typeof id === 'string' && id.trim() !== '') return id.trim()
  return convOfSession(session) || DEFAULT_SESSION_KEY
}

/**
 * 按 id 去重（**只查表，不做任何语义判断**）。
 *
 * 没有 `memory_id` 的条目**保留**（查不到表就没法判重，宁可多注入一条也不错丢）。
 *
 * @param {Array<{memory_id?: string}>} items 检索结果
 * @param {Set<string>|Iterable<string>} seen 本会话已注入过的 id
 * @returns {{kept: Array, ids: string[], dropped: number}} 保留条目、保留 id、去掉条数
 */
export function dedupeById (items, seen) {
  const list = Array.isArray(items) ? items : []
  const set = seen instanceof Set ? seen : new Set(Array.isArray(seen) ? seen : (seen ? [...seen] : []))
  const kept = []
  const ids = []
  let dropped = 0
  for (const it of list) {
    const raw = it?.memory_id
    if (raw === undefined || raw === null || String(raw).trim() === '') {
      kept.push(it)
      continue
    }
    const id = String(raw).trim()
    if (set.has(id)) { dropped += 1; continue }
    kept.push(it)
    ids.push(id)
  }
  return { kept, ids, dropped }
}

/**
 * 把"仍在上下文里的 id"收敛成 `Set<string>`；**区分"没提供"与"提供了但为空"**。
 *
 * `null` / `undefined` / 非法值 → `null`（= 拿不到上下文信息，调用方据此**不去重**）；
 * 数组 / Set / 其它可迭代对象（字符串除外）→ Set（空数组也是合法的"空集合"）。
 *
 * @param {unknown} value
 * @returns {Set<string>|null}
 */
export function normalizeRetainedIds (value) {
  if (value === undefined || value === null) return null
  if (typeof value === 'string') return null // 单个 id 字符串不当集合用，避免拆成字符
  if (value instanceof Set) {
    return new Set([...value].map((v) => String(v).trim()).filter((v) => v !== ''))
  }
  if (Array.isArray(value)) {
    return new Set(value.map((v) => String(v).trim()).filter((v) => v !== ''))
  }
  if (typeof value === 'object' && typeof value[Symbol.iterator] === 'function') {
    return new Set([...value].map((v) => String(v).trim()).filter((v) => v !== ''))
  }
  return null
}

/**
 * **按"仍在上下文里"去重**（修复后的唯一去重口径）：只去掉 `id ∈ retained` 的条目。
 *
 * 与 `dedupeById` 的区别是**判定依据不同**：那个查"本会话注入过没有"（无法证明内容还在），
 * 这个查"上一轮的内容现在还在不在上下文里"（可以跳过的唯一正当理由）。
 * 没有 `memory_id` 的条目照旧保留（查不到表就不判重，宁可多给一条）。
 *
 * @param {Array<{memory_id?: string}>} items 检索结果
 * @param {Set<string>|Iterable<string>|Array<string>} retained 仍在上下文里的 id
 * @returns {{kept: Array, ids: string[], dropped: number}}
 */
export function dedupeByRetained (items, retained) {
  const list = Array.isArray(items) ? items : []
  const set = normalizeRetainedIds(retained) ?? new Set()
  const kept = []
  const ids = []
  let dropped = 0
  for (const it of list) {
    const raw = it?.memory_id
    if (raw === undefined || raw === null || String(raw).trim() === '') {
      kept.push(it)
      continue
    }
    const id = String(raw).trim()
    if (set.has(id)) { dropped += 1; continue }
    kept.push(it)
    ids.push(id)
  }
  return { kept, ids, dropped }
}

/**
 * 解析本轮"仍在上下文里的 id"：`note()` 第三参 > session 字段 > 配置（回放/实验用）。
 *
 * 三处都没有（或给了非法值）→ `null`，表示**拿不到上下文信息**；调用方据此按
 * `dedupe_requires_context` 决定"不去重"（安全默认）。
 *
 * @param {{options?: object, session?: object, settings?: object}} [sources]
 * @returns {Set<string>|null}
 */
export function resolveRetainedContextIds ({ options, session, settings } = {}) {
  const candidates = [
    options?.retained_context_ids, options?.retainedContextIds,
    session?.retained_context_ids, session?.retainedContextIds,
    session?.header?.retained_context_ids, session?.header?.retainedContextIds,
    settings?.retained_context_ids,
  ]
  for (const candidate of candidates) {
    const normalized = normalizeRetainedIds(candidate)
    if (normalized !== null) return normalized
  }
  return null
}

/**
 * 状态头识别（S8 / D6）：`[现行|CURRENT]`、`[已作废|SUPERSEDED]`（兼容全角括号与逆序）。
 */
export const STATUS_HEADER_RE =
  /\[(?:现行\s*\|\s*CURRENT|已作废\s*\|\s*SUPERSEDED|CURRENT\s*\|\s*现行|SUPERSEDED\s*\|\s*已作废)\]|【(?:现行|CURRENT|已作废|SUPERSEDED)】/i

/**
 * "疑似新旧值冲突"的正则（**只用于打 header_missing 标记，不参与事实判断**）。
 *
 * 依据：没有状态头时，材料里出现"改成/取代/旧值/原来是"这类词，说明很可能存在
 * 沿革但没标注 —— 这时模型不该猜哪个是现值，应反问用户。宁可多报一次标记
 * （只是多一句提醒），不可漏报（漏报的代价是把旧值当现值答）。
 */
const CONFLICT_RE =
  /(改为|改成|调成|调整为|更新为|替换为|取代[了掉]?|覆盖为|旧值|原值|新值|现值|原本是|原来是|之前(?:的)?值|最初(?:的)?方案|从\s*[^\s，。；]{1,24}\s*(?:改|换|调))/

/** 这段文字里有没有状态头。 */
export function hasStatusHeader (text) {
  return STATUS_HEADER_RE.test(String(text ?? ''))
}

/**
 * 疑似"有新旧值冲突但没有状态头" → true（方案改动三的 `header_missing` 条件）。
 * @param {string} text
 */
export function headerMissingInText (text) {
  const t = String(text ?? '')
  return t !== '' && !hasStatusHeader(t) && CONFLICT_RE.test(t)
}

/**
 * 对一批材料判定状态头情况，并生成**注入块头**要加的那句指令。
 *
 * @param {Array<{summary?: string, snippet?: string}>} materials
 * @returns {{text: string, withHeader: boolean, missing: boolean}}
 */
export function statusHeaderGuard (materials) {
  const list = Array.isArray(materials) ? materials : []
  const bodies = list.map((it) => `${String(it?.summary ?? '')} ${String(it?.snippet ?? '')}`)
  const withHeader = bodies.some((b) => hasStatusHeader(b))
  const missing = !withHeader && bodies.some((b) => CONFLICT_RE.test(b))
  if (!withHeader && !missing) return { text: '', withHeader: false, missing: false }
  const lines = []
  if (withHeader) {
    lines.push('【状态头纪律·照念新旧值+时间】下面材料带 [现行|CURRENT]/[已作废|SUPERSEDED] 状态头：' +
      '回答必须照念新旧值与生效时间，旧值不得当现值，不许自行合并成"最终值"。')
  }
  if (missing) {
    lines.push('【状态头纪律·header_missing ⚠】材料疑似出现旧值/新值冲突，但没有 ' +
      '[现行|CURRENT]/[已作废|SUPERSEDED] 状态头：不要猜哪个是现值，先向用户确认。')
  }
  return { text: lines.join('\n'), withHeader, missing }
}

/**
 * 宽读预算用尽 + `ask_user` 时注入的提示块（**不自动调宽读**，让模型先问用户）。
 *
 * @param {number} budget 本会话宽读封顶值
 * @returns {string}
 */
export function formatWideBudgetAskBlock (budget = DEFAULTS.wide_budget_per_session) {
  const n = normalizeWideBudget(budget)
  return '【自动回忆·宽读预算用尽】本会话宽读预算（' + n + ' 次）已用完；' +
    '本次需要整段调阅（整段会话原文），是否允许？请先向用户确认，' +
    '得到同意前先用下面的检索材料作答，不要自行调用 memory_wide_read。'
}

/**
 * **动作层（V1.4）**：全查默认下这一轮走什么形态；`always_query=false` 时退回旧三段式。
 *
 * 返回字段：
 *   · `tier` 分类结果（E/Q/C，**只用于选交付形态**，不再决定查不查；跳过时为 null）；
 *   · `action`：`'wide'`（宽读）/ `'search'`（top-15）/ `'none'`（硬跳过）；
 *   · `form`：`'wide'` / `'top15'` / `'none'`（交付形态，便于 shadow 看口径）；
 *   · `alwaysQuery`：这一轮走的是全查还是旧三段式；
 *   · `budgetExhausted` / `askUser` / `wideRemaining`：宽读预算账；
 *   · `degraded`：降级原因（可审计，不静默）。
 *
 * @param {unknown} text 用户原话
 * @param {object} [settings] 插件配置的 `recall` 段
 * @param {{wideUsed?: number}} [state] 本会话已用宽读次数（只有 RecallGate 传，单测可省）
 * @returns {object}
 */
export function decideTurn (text, settings = DEFAULTS, state = {}) {
  const s = { ...DEFAULTS, ...(settings ?? {}) }
  const policy = resolveCompatibility(s)
  const raw = String(text ?? '').trim()
  const mode = normalizeMode(s.mode)
  const wideUsed = normalizeWideBudget(state?.wideUsed ?? 0, 0)
  const remaining = Math.max(0, policy.wide_budget_per_session - wideUsed)
  const base = {
    alwaysQuery: policy.always_query,
    tier: null,
    action: 'none',
    form: 'none',
    hits: [],
    effectiveTier: 'C',
    degraded: null,
    wideRemaining: remaining,
    budgetExhausted: false,
    askUser: false,
    warning: policy.warning,
  }
  const skip = (why) => ({ ...base, hits: [why], degraded: why })

  // 硬边界：总开关 / 档位 off / 斜杠命令 / 用户明说别查 —— 用户显式指令优先。
  if (s.enabled === false || mode === 'off') return skip('disabled')
  if (raw.startsWith('/')) return skip('slash-command')
  if (DONT_RE.test(raw)) return skip('user-said-dont')

  const c = classify(raw)

  // ---- 回退：旧三段式（A/B 对比与一条配置回滚用；行为与 V1.3 逐字一致）----
  if (!policy.always_query) {
    const legacy = decideTier(raw, s.delivery)
    return {
      ...base,
      tier: legacy.tier,
      action: legacy.action,
      form: legacy.action === 'wide' ? 'wide' : (legacy.action === 'search' ? 'top15' : 'none'),
      hits: legacy.hits,
      effectiveTier: legacy.effectiveTier,
      degraded: legacy.degraded,
    }
  }

  // ---- 全查默认：任何输入都先检索；classify 只定交付形态 ----
  const allowWide = (s.delivery?.explicit_wide ?? true) !== false
  if (c.tier === 'E' && allowWide) {
    if (remaining > 0) {
      return {
        ...base, tier: 'E', action: 'wide', form: 'wide', hits: c.hits, effectiveTier: 'E',
      }
    }
    const askUser = policy.wide_budget_exhausted_action === 'ask_user'
    return {
      ...base,
      tier: 'E',
      action: 'search',
      form: 'top15',
      hits: c.hits,
      effectiveTier: 'Q',
      budgetExhausted: true,
      askUser,
      degraded: askUser
        ? 'wide_budget_exhausted(ask_user)'
        : 'wide_budget_exhausted(fallback_top15)',
    }
  }

  // 其余（原 Q/C）一律 top-15；E 档若 explicit_wide=false 也退到这里（不耗预算）。
  const degraded = c.tier === 'E'
    ? 'explicit_wide=false(E→top15)'
    : (c.tier === 'C' ? 'always_query(C→top15)' : null)
  return {
    ...base, tier: c.tier, action: 'search', form: 'top15', hits: c.hits,
    effectiveTier: 'Q', degraded,
  }
}

/**
 * 三段判定的**动作层**：分类（classify.js）→ 叠加两个开关 → 这一轮到底做什么。
 *
 * 返回 `tier` 是**分类结果**（shadow/分布统计按它算），`effectiveTier` 是**开关生效后**
 * 实际走的档位，`action` 是要执行的动作：
 *   · `'wide'`   —— E 档宽读整段会话；
 *   · `'search'` —— Q 档（或 E 档退化的 Q）走原检索路径；
 *   · `'none'`   —— C 档（或 Q 档关掉检查）不检索、不注入。
 *
 * 规格书 §6.5：`explicit_wide=false` → E 退 Q；`question_check=false` → Q 不查。
 *
 * @param {unknown} text 用户原话
 * @param {object} [delivery] `delivery` 段（缺省用 DEFAULTS.delivery）
 * @returns {{tier: 'E'|'Q'|'C', effectiveTier: 'E'|'Q'|'C', action: 'wide'|'search'|'none', hits: string[], degraded: string|null}}
 */
export function decideTier (text, delivery = DEFAULTS.delivery) {
  const d = { ...DEFAULTS.delivery, ...(delivery ?? {}) }
  const c = classify(text)
  if (c.tier === 'E') {
    if (d.explicit_wide !== false) {
      return { tier: 'E', effectiveTier: 'E', action: 'wide', hits: c.hits, degraded: null }
    }
    return {
      tier: 'E', effectiveTier: 'Q', action: 'search', hits: c.hits,
      degraded: 'explicit_wide=false(E退Q)',
    }
  }
  if (c.tier === 'Q') {
    if (d.question_check !== false) {
      return { tier: 'Q', effectiveTier: 'Q', action: 'search', hits: c.hits, degraded: null }
    }
    return {
      tier: 'Q', effectiveTier: 'C', action: 'none', hits: c.hits,
      degraded: 'question_check=false(Q不查)',
    }
  }
  return { tier: 'C', effectiveTier: 'C', action: 'none', hits: c.hits, degraded: null }
}

/**
 * 把 `memory_wide_read` 的返回拼成 E 档注入块（**整段会话原文，默认不截断**）。
 *
 * 与 `formatWideReadBlock()`（兜底档，硬截 3000 字）是两回事：
 * 规格书 §3 明确「宽读原文不截断」，所以这里只在调用方**显式**设了
 * `delivery.wide_hard_cap > 0` 时才截，而且截的是**最近**部分（会话是时间序，尾部最新），
 * 并在块头注明「已截断至最近 N 字」。
 *
 * 文本必须消毒 `{{`（harness 组装输入会当模板变量解析，解析失败直接抛错，见 `sanitize`）。
 *
 * 状态头（规格书 §3 末条）：材料里若带 `[现行|CURRENT]` / `[已作废|SUPERSEDED]`，
 * 模型必须照念新旧值与生效时间、不许自行合并 —— 这条要求写进块尾，因为
 * **注入块是模型唯一一定看得到的地方**，放纪律段（另一个 context）容易被忽略。
 *
 * @param {object} wide `memory_wide_read` 的返回：`{ok, conv, chars, turns, truncated, text, triage}`
 * @param {object} [settings] 插件配置
 * @returns {string} 注入块；没有可用正文时返回空串（调用方据此回退）
 */
export function formatWideSessionBlock (wide, settings = DEFAULTS) {
  const d = resolveDelivery(settings)
  const conv = String(wide?.conv ?? '') || '?'
  const turns = wide?.turns ?? '?'
  const chars = wide?.chars ?? (typeof wide?.text === 'string' ? wide.text.length : 0)
  const cap = Number(d.wide_hard_cap ?? 0) || 0

  // 先消毒再截断：`{{` → `{ {` 是**变长**的，先截后消毒会超出上限。
  let body = sanitize(String(wide?.text ?? ''))
  let sizeNote = '未截断'
  if (cap > 0 && body.length > cap) {
    body = body.slice(body.length - cap)
    sizeNote = `已截断至最近 ${cap} 字`
  } else if (wide?.truncated === true) {
    // 工具侧按 max_chars 截的（会话比 wide_max_chars 还长）—— 如实转告，别装成完整。
    sizeNote = `工具侧已按 max_chars=${d.wide_max_chars} 截断`
  }
  if (body === '') return ''

  const head = '【自动回忆·整段会话（E 档）】用户明确要求回忆，已调阅整段会话（conv=' +
    conv + '，' + turns + ' 轮，' + chars + ' 字，' + sizeNote + '；wide_used: true）：\n'
  // ★ V1.4 / 方案改动三：状态头必须**原样保留**，并在**注入块头**给"照念新旧值+时间"指令
  //   （放块头不放块尾：块尾在长材料后容易被模型忽略；没有状态头但疑似新旧值冲突时打
  //   `header_missing`，要求先问用户而不是猜现值）。
  const guard = statusHeaderGuard([{ summary: body }])
  const guardText = guard.text ? guard.text + '\n' : ''
  const foot = '\n（上面是整段会话原文，可直接当事实依据引用。要更多用 memory_wide_read）'
  return head + guardText + body + foot
}

/**
 * shadow 档位分布 + V1.4 预算/去重汇总（规格书 §6.7：**只报分布，不报准确率**）。
 *
 * 每行保留原四列（count/ratio/wide/fallback/avgMs），顶层新增 V1.4 四个账：
 * `wide_used`（成功宽读轮数）、`budget_exhausted`（超预算轮数）、
 * `dedupe_dropped`（按 id 去掉的条数合计）、`header_missing`（无状态头冲突标记轮数）。
 * ★ 2026-11-30 新增 `dedupe_skipped_no_context`：因**拿不到上下文信息**而没去重的条数合计
 * （与 `dedupe_dropped` 配对看：两个都涨才说明"前提确实在挡住去重"）。
 * `skipped` 轮（斜杠命令/用户明说别查）记在 `tier='X'` 行，不冒充 E/Q/C。
 *
 * @param {Array<{tier?: string, wide_used?: boolean, fallback?: boolean, ms?: number, budget_exhausted?: boolean, dedupe_dropped?: number, dedupe_skipped_no_context?: number, header_missing?: boolean}>} records
 * @returns {{total: number, rows: Array<{tier: string, count: number, ratio: number, wide: number, fallback: number, avgMs: number}>, wide_used: number, budget_exhausted: number, dedupe_dropped: number, dedupe_skipped_no_context: number, header_missing: number, ask_user: number}}
 */
export function shadowSummary (records) {
  const list = Array.isArray(records) ? records : []
  const tierKeys = [...TIER_ORDER]
  if (list.some((r) => r?.tier === 'X' || r?.tier == null)) tierKeys.push('X')
  const rows = tierKeys.map((tier) => {
    const rs = list.filter((r) => (tier === 'X'
      ? (r?.tier === 'X' || r?.tier == null)
      : r?.tier === tier))
    const ms = rs.reduce((sum, r) => sum + (Number(r?.ms) || 0), 0)
    return {
      tier,
      count: rs.length,
      ratio: list.length === 0 ? 0 : rs.length / list.length,
      wide: rs.filter((r) => r?.wide_used === true).length,
      fallback: rs.filter((r) => r?.fallback === true).length,
      avgMs: rs.length === 0 ? 0 : Math.round(ms / rs.length),
    }
  })
  return {
    total: list.length,
    rows,
    wide_used: list.filter((r) => r?.wide_used === true).length,
    budget_exhausted: list.filter((r) => r?.budget_exhausted === true).length,
    dedupe_dropped: list.reduce((sum, r) => sum + (Number(r?.dedupe_dropped) || 0), 0),
    dedupe_skipped_no_context:
      list.reduce((sum, r) => sum + (Number(r?.dedupe_skipped_no_context) || 0), 0),
    header_missing: list.filter((r) => r?.header_missing === true).length,
    ask_user: list.filter((r) => r?.ask_user === true).length,
  }
}

// ===== [MVP-2026-11-27] 宽读兜底（可选，**默认关**） =====
//
// 做什么：普通 `memory_search` 结果不可靠时，改用 `memory_wide_read` 读**整段会话**兜底。
// 依据：B2 臂（分诊 + 宽读整段会话）240 题实测 +9.3pp；但 B2 的整卷 8~11 万字与 A 臂
//       3000 字**预算不同**，收益里混了预算差 —— 所以兜底材料必须截到与 A 同预算
//       （`wide_read_budget` = 3000），否则"虚高"。
// 状态：1.4.0 已随插件发布，开关默认关（features.wide_read_fallback）。
// 回滚：把 features.wide_read_fallback 设回 false（或删掉该键）即恢复原行为。

/**
 * V1.4 功能开关（默认值；由插件配置的 `features` 段覆盖）。
 */
export const FEATURES_V14 = {
  /**
   * 宽读兜底总开关。**默认关**（false）：不打开时行为与改动前逐字一致。
   * 打开方式：配置 `features.wide_read_fallback: true`，
   * 或 `new RecallGate({ settings: { features: { wide_read_fallback: true } } })`。
   */
  wide_read_fallback: false,
  /**
   * 宽读材料预算（字符）。**与 A 臂同一预算 3000** —— 防"整卷 8 万字 vs top15 3000 字"
   * 的预算差把收益算虚（见 `scratch/六维体检-20261127/16-范围评审…` 第 56 行）。
   */
  wide_read_budget: 3000,
  /** 材料平均覆盖率阈值：低于它视为"检索没找到对的材料"（Python 侧判否阈值同为 0.20）。 */
  wide_read_coverage: 0.2,
}

/** 覆盖率判定的中文停用字（照 Python `_NOANSWER_STOP` 抄；二字词里**整词都是停用字**才丢）。 */
const COVERAGE_STOP_CHARS = new Set('的了是吗呢吧啊就是在和与及哪些怎么多少什么一个这那个我你他她它们请问帮我看一下年月份号里')

/**
 * 把一句话切成判定覆盖率用的词：
 *   · 拉丁词/数字（≥2 字符，小写）；
 *   · 中文二字词（连续汉字滑动窗口，去掉"的了/什么"这类整词停用字）。
 *
 * 为什么自己切而不用嵌入：这一步只判"材料里到底有没有问题里的词"，要**零成本、可解释**，
 * 和 Python 侧 `_delivery_coverage` 同构（那边也是二字词重合）。判定错的方向不对称：
 * 多判一次只是多贴一块整卷，少判一次则是"检索没找到还硬答"。
 *
 * @param {string} text
 * @returns {string[]}
 */
export function queryTokens (text) {
  const t = String(text ?? '').toLowerCase()
  const tokens = new Set()
  for (const m of t.matchAll(/[a-z0-9][a-z0-9_-]*/g)) {
    if (m[0].length >= 2) tokens.add(m[0])
  }
  const cjk = t.replace(/[^\u4e00-\u9fff]/g, '')
  for (let i = 0; i + 1 < cjk.length; i++) {
    const bg = cjk.slice(i, i + 2)
    if (![...bg].every((ch) => COVERAGE_STOP_CHARS.has(ch))) tokens.add(bg)
  }
  return [...tokens]
}

/**
 * **材料平均覆盖率**：每条材料的摘要/片段里能对上多少问题词，按条平均。
 *
 * 0 = 材料完全不沾问题；1 = 每条都覆盖全部问题词。
 * 无问题词（比如纯符号）时不作判断，返回 1；**没有材料**返回 0（这本身就是不可靠信号）。
 *
 * @param {Array<{summary?: string, snippet?: string}>|undefined} items
 * @param {string} query
 * @returns {number} 0~1
 */
export function materialCoverage (items, query) {
  const tokens = queryTokens(query)
  if (tokens.length === 0) return 1
  const list = Array.isArray(items) ? items : []
  if (list.length === 0) return 0
  let sum = 0
  for (const it of list) {
    const body = `${String(it?.summary ?? '')} ${String(it?.snippet ?? '')}`.toLowerCase()
    let hit = 0
    for (const token of tokens) if (body.includes(token)) hit += 1
    sum += hit / tokens.length
  }
  return sum / list.length
}

/**
 * 判定这一轮**要不要**走宽读兜底（纯函数，便于单测）。
 *
 * 触发条件（任一成立即触发，**默认关**时整个函数不会被调用）：
 *   ① 普通检索返回 `triage.no_answer_hint` 为真 —— 服务端已判定"材料与问题对不上"；
 *   ② 材料平均覆盖率 < `features.wide_read_coverage`（默认 0.2）；
 *   ③ 本会话**首条**消息且含回溯词（"上次/之前/还记得"）—— 开局最缺上下文。
 *
 * @param {object} input
 * @param {object} [input.triage] `memory_search` 返回里的 triage 段
 * @param {Array} [input.items] 普通检索返回的材料
 * @param {string} [input.text] 用户原话
 * @param {boolean} [input.isFirstOfSession] 是否本会话首条真人消息
 * @param {object} [input.settings] 插件配置（可覆盖阈值：`features.wide_read_coverage`）
 * @returns {{trigger: boolean, reasons: string[], coverage: number}}
 */
export function decideWideFallback ({ triage, items, text, isFirstOfSession, settings = {} }) {
  const reasons = []
  const hint = triage?.no_answer_hint
  if (hint) {
    reasons.push(hint.coverage != null ? `no_answer_hint(coverage=${hint.coverage})` : 'no_answer_hint')
  }
  const coverage = materialCoverage(items, text)
  const threshold = Number(settings?.features?.wide_read_coverage ?? FEATURES_V14.wide_read_coverage)
  if (coverage < threshold) reasons.push(`低覆盖(${coverage.toFixed(2)}<${threshold})`)
  if (isFirstOfSession && RECALL_RE.test(String(text ?? ''))) reasons.push('session首条+回溯词')
  return { trigger: reasons.length > 0, reasons, coverage: Number(coverage.toFixed(3)) }
}

/**
 * 从会话对象上取"当前会话"的 conv 名（冷库里的 `conv-xx`）。
 *
 * ⚠️ DSH 的 `session.id` 是宿主 UUID，**不是**冷库会话名，直接传会被服务端拒；
 * 所以只认 `session.header.conv` 这类显式字段，取不到就返回空串 ——
 * `memory_wide_read` 支持 `conv='' + query` 由服务端用检索反查会话（见其 docstring）。
 *
 * @param {object} session
 * @returns {string} conv 名；取不到返回空串
 */
export function convOfSession (session) {
  const header = (session?.header && typeof session.header === 'object') ? session.header : {}
  for (const key of ['conv', 'conversation', 'conversationId', 'convId']) {
    const value = header[key] ?? session?.[key]
    if (typeof value === 'string' && value.trim() !== '') return value.trim()
  }
  return ''
}

/**
 * 把宽读结果拼成注入块：**截到预算 3000 字**，并标 `fallback_used: true`。
 *
 * 文本必须消毒（`{{` 拆开），否则 harness 组装输入时会当变量解析、直接抛错（见 `sanitize`）。
 * 返回空串 = 没有可用正文，调用方保持原检索块（回落）。
 *
 * @param {object} wide `memory_wide_read` 的返回
 * @param {{reasons: string[]}} verdict `decideWideFallback` 的返回
 * @param {object} [settings]
 * @returns {string}
 */
export function formatWideReadBlock (wide, verdict, settings = DEFAULTS) {
  const budget = Number(settings?.features?.wide_read_budget ?? FEATURES_V14.wide_read_budget)
  const conv = String(wide?.conv ?? '') || '?'
  const header = '【自动回忆·宽读兜底】普通检索结果不可靠（' +
    (Array.isArray(verdict?.reasons) && verdict.reasons.length ? verdict.reasons.join('；') : '触发') +
    '），已改用整段会话兜底（conv=' + conv + '，' + (wide?.turns ?? '?') + ' 轮，' +
    '截到 ' + budget + ' 字；fallback_used: true）：\n'
  const footer = '\n（这是整段会话原文的截断视图，可直接当事实依据引用；要更多用 memory_wide_read）'
  const room = Math.max(0, budget - header.length - footer.length)
  // 先消毒再截断：`{{` → `{ {` 是**变长**的，先截后消毒会让总长度超出预算。
  const body = sanitize(String(wide?.text ?? '')).slice(0, room)
  if (body === '') return ''
  return header + body + footer
}

/**
 * 自动回忆闸门：按会话缓存"搜好的记忆块"，供同步的上下文提供者读取。
 */
export class RecallGate {
  /**
   * @param {object} options
   * @param {import('./service.js').LibmemService} options.service - 用来调 memory_search。
   * @param {object} options.settings - 插件配置里的 `recall` 段。
   * @param {(message: string) => void} [options.log]
   */
  constructor ({ service, settings, log = () => {} }) {
    this.service = service
    this.settings = { ...DEFAULTS, ...(settings ?? {}), mode: normalizeMode((settings ?? {}).mode) }
    // ★ 2026-11-29：交付开关（深一层合并，避免只传一个键时其余键被覆盖成 undefined）。
    this.delivery = resolveDelivery(this.settings)
    this.settings.delivery = this.delivery
    // ★ V1.4：全查 / 去重 / 宽读预算 / 状态头绑定。绑定校验失败时强制回退旧三段式，
    //   并把警告写进 status（构造器同时打印，见 `resolveCompatibility` 的取舍说明）。
    this.policy = resolveCompatibility(this.settings)
    this.compat = {
      always_query: this.policy.always_query,
      dedupe_injected: this.policy.dedupe_injected,
      dedupe_requires_context: this.policy.dedupe_requires_context,
      wide_budget_per_session: this.policy.wide_budget_per_session,
      wide_budget_exhausted_action: this.policy.wide_budget_exhausted_action,
      require_status_header: this.policy.require_status_header,
      warning: this.policy.warning,
      forcedBack: this.policy.forcedBack,
    }
    Object.assign(this.settings, {
      always_query: this.compat.always_query,
      dedupe_injected: this.compat.dedupe_injected,
      dedupe_requires_context: this.compat.dedupe_requires_context,
      wide_budget_per_session: this.compat.wide_budget_per_session,
      wide_budget_exhausted_action: this.compat.wide_budget_exhausted_action,
      require_status_header: this.compat.require_status_header,
    })
    this.log = log
    if (this.compat.warning) {
      this.log(`[V1.4 启动警告] ${this.compat.warning}`)
      // 构造期必须让运维一眼看见（不只落在日志文件里）；不抛错，见 resolveCompatibility。
      console.warn(this.compat.warning)
    }
    /** @type {Map<string, {text: string, at: number, query: string, why: string, items: number, ids?: string[]}>} */
    this.cache = new Map()
    /** @type {Map<string, number>} 每个会话见过几条真人消息（用来识别"开局"）。 */
    this.seen = new Map()
    /**
     * @type {Map<string, number>} 每个会话的**代次**：每来一条真人消息 +1。
     * 用来丢掉"慢搜索回来时已经过期"的结果（见 `note()` 里的竞态注释）。
     */
    this.gen = new Map()
    /** ★ V1.4：每个会话**已注入过**的 memory_id（id 去重只查这张表，不做语义判断）。 */
    this.injected = new Map()
    /** ★ V1.4：每个会话**已成功宽读**次数（宽读预算按它扣）。 */
    this.wideUsed = new Map()
    /** 诊断：最近几次判断与注入情况。 */
    this.status = {
      enabled: this.settings.enabled !== false && this.settings.mode !== 'off',
      mode: this.settings.mode,
      discipline: this.settings.discipline !== false,
      decisions: 0,
      recalls: 0,
      /** 其中走"时间管道"（memory_search 的 recent_days 分支）的次数 —— 与按相关性的分开记，便于核对。 */
      recencyRecalls: 0,
      explicit: 0,
      coldStarts: 0,
      lastColdStart: null,
      skipped: 0,
      failures: 0,
      /** ★ MVP（可选）：宽读兜底生效次数（默认关，见 `FEATURES_V14`）。 */
      wideReadFallbacks: 0,
      /** 宽读兜底失败/不可用 → 已回退原检索的次数（"不能更差"的凭据）。 */
      wideReadFallbackFailures: 0,
      /** 最近一次宽读兜底：命中原因、会话、字符数；`fallback_used` 恒为 true。 */
      lastWideReadFallback: null,
      // ★ 2026-11-29（V1.4）：三段式触发诊断 —— 只报分布与行为回归，不报准确率。
      /** 分类档位累计次数（按 classify 的原始结果；V1.4 只用于选交付形态）。 */
      tiers: { E: 0, Q: 0, C: 0 },
      /** E 档宽读成功次数 / 失败回退 Q 的次数（"不能更差"的凭据）。 */
      wideSessions: 0,
      tierFallbacks: 0,
      /** 最近一次宽读：会话、轮数、字符数（是否截断）。 */
      lastWideSession: null,
      // ★ V1.4：全查/去重/预算/状态头诊断。
      /** 实际生效的全查策略快照（含绑定校验警告）。 */
      queryPolicy: { ...this.compat },
      /** 走全查的轮数（其余为旧三段式或跳过）。 */
      alwaysQueryTurns: 0,
      /** 宽读预算超限轮数 / ask_user 提示次数。 */
      wideBudgetExhausted: 0,
      askUserPrompts: 0,
      /** 按 id 去重去掉的条数合计。 */
      dedupeDropped: 0,
      /** ★ 2026-11-30：因**拿不到上下文信息**而未去重的条数合计（去重前提在挡）。 */
      dedupeSkippedNoContext: 0,
      /** 最近一轮去重的上下文前提：`{known, retained_size, requires_context}`（诊断用）。 */
      lastDedupe: null,
      /** 无状态头但疑似新旧值冲突 → header_missing 标记轮数。 */
      headerMissing: 0,
      /** shadow：最近 500 轮的 `{tier, wide_used, fallback, ms, ...}`，供回看真实分布。 */
      shadow: [],
      /** 最近一轮的动作/检索计数（acceptance 的"无并发 / 每轮 ≤1 次检索"用）。 */
      lastTurn: null,
      injections: 0,
      /** 因会话里来了更新的消息而被丢弃的过期结果（竞态保护，见 `note()`）。 */
      superseded: 0,
      /** 注入过记忆块、且模型确实回报过采用的轮数（插件侧唯一能看到的"算数了"凭据）。 */
      adopted: 0,
      lastDecision: null,
      lastRecall: null,
      lastInjection: null,
      lastFeedback: null,
    }
  }

  /**
   * 改档位（界面面板用）。**内存态**：重启回到配置值。
   *
   * 允许 `strict` / `smart` / `eager` / `off`；非法值回落 `smart`。
   * 面板只会传白名单里的值，这里再收一次是为了防手写 JSON 打进来。
   *
   * @param {unknown} mode
   * @returns {string} 实际生效的档位
   */
  setMode (mode) {
    const next = normalizeMode(mode)
    this.settings.mode = next
    this.status.mode = next
    this.status.enabled = this.settings.enabled !== false && next !== 'off'
    return next
  }

  /**
   * 开关「记忆纪律」提示词段（`lib/index.js` 的 `text()` 每次组装都会读它）。
   * @param {unknown} on
   * @returns {boolean}
   */
  setDiscipline (on) {
    const next = on !== false
    this.settings.discipline = next
    this.status.discipline = next
    return next
  }

  /** 当前该注入的纪律提示词（关掉时返回空串，harness 会跳过空上下文）。 */
  disciplineText () {
    if (this.settings.discipline === false) return ''
    if (this.settings.enabled === false) return ''
    // ★ 2026-12-01：档位 off（含面板「记忆总开关」关闭）时**不注入纪律段** ——
    //   不贴记忆块却还教模型"先读块、引用出处"，只会让模型去找一个不存在的块。
    if (normalizeMode(this.settings.mode) === 'off' || this.status.enabled !== true) return ''
    // [CANARY-2026-11-08] 约束模式下**不注入**这段纪律说明：
    // 它讲的是"记忆块怎么用"，而灰度模式根本不注入记忆块，留着会自相矛盾。
    if (this.settings.injectMode === 'constraints3') return ''
    return sanitize(buildRecallDiscipline(this.settings.mode))
  }

  /**
   * 收到会话事件：判断 + 搜索 + 落缓存。**永远不抛**（不能因为回忆失败影响对话）。
   *
   * ★ 2026-11-30：第三参 `options.retained_context_ids` 是本轮"上一轮注入的内容**是否仍在
   * 上下文里**"的证据（数组 / Set）。**只有拿到它才允许去重**（见 `dedupe_requires_context`）；
   * 拿不到就一条都不删（离线评测里删掉 1213 条导致信息拿不到，Δ−5.75 的根因）。
   *
   * @param {object} session
   * @param {object} event
   * @param {{retained_context_ids?: Iterable<string>|Array<string>|Set<string>, retainedContextIds?: Iterable<string>|Array<string>|Set<string>}} [options]
   */
  async note (session, event, options = {}) {
    // 档位可能在会话中途被面板改掉（off ↔ 其它）——每次事件都看当前值，不看构造时那个。
    if (this.settings.enabled === false || normalizeMode(this.settings.mode) === 'off') {
      this.status.enabled = false
      return
    }
    this.status.enabled = true
    try {
      if (!isHumanUserMessage(event)) return
      if (isSubagentSession(session)) return
      // ★ V1.4：会话键 = 调用参数里的 session/conv 标识，没有则默认会话。
      //   预算（wideUsed）与已注入表（injected）都挂在这个键上。
      const sessionId = sessionKeyOf(session)
      const text = textOf(event.data?.content).trim()

      // ★ 2026-10-12 修竞态：本会话的**代次**。`note()` 是 `ctx.on` 触发的，
      //   返回的 Promise 没人 await ⇒ 两条消息的搜索可以并发；而搜索慢的时候
      //   （实测 1.3s），**旧消息的结果会晚于新消息写进缓存**，
      //   于是"好的"之后那一轮反而贴上了「上一个问题」的记忆（自检抓到的原话：
      //   断言 len=0、日志却记着 `lookback-word → 5 条`）。
      //   做法：每条消息进来自增代次，慢搜索回来时对不上就**丢弃**，不写缓存。
      const gen = (this.gen.get(sessionId) ?? 0) + 1
      this.gen.set(sessionId, gen)

      // 这是本会话（本插件生命周期内）第一条真人消息吗？→ 开局要多带一段"最近在做的事"
      const isFirstOfSession = !this.seen.has(sessionId)
      this.seen.set(sessionId, (this.seen.get(sessionId) ?? 0) + 1)

      // ★ V1.4：**默认全查**（always_query=true）—— classify 只选交付形态（E→宽读，
      //   其余→top-15），不再决定"查不查"；always_query=false 时退回旧三段式（A/B 对比）。
      //   宽读次数按会话预算扣：这里把本会话已用次数交给动作层。
      const wideUsedBefore = this.wideUsed.get(sessionId) ?? 0
      const verdict = decideTurn(text, this.settings, { wideUsed: wideUsedBefore })
      this.status.decisions += 1
      if (verdict.tier) {
        this.status.explicit += verdict.tier === 'E' ? 1 : 0
        this.status.tiers[verdict.tier] = (this.status.tiers[verdict.tier] ?? 0) + 1
      }
      if (verdict.alwaysQuery) this.status.alwaysQueryTurns += 1
      if (verdict.action === 'none') this.status.skipped += 1
      if (verdict.budgetExhausted) this.status.wideBudgetExhausted += 1
      if (verdict.askUser) this.status.askUserPrompts += 1

      /**
       * 本轮的行为账本（shadow / acceptance 用）：
       *   · `attempts` 是**发出去的调用数**（含失败的那次宽读）；
       *   · `retrievals` 是**真正取到材料的检索数**（失败调用不算），「每轮最多一次检索」按它验；
       *   · V1.4 四个必记字段：`wide_used` / `wide_remaining` / `budget_exhausted` / `dedupe_dropped`；
       *     2026-11-30 起再加 `dedupe_skipped_no_context`（无上下文信息而没去重的条数）。
       */
      const turn = {
        tier: verdict.tier ?? 'X',
        effectiveTier: verdict.effectiveTier ?? 'X',
        action: verdict.action,
        form: verdict.form,
        alwaysQuery: verdict.alwaysQuery,
        hits: verdict.hits,
        degraded: verdict.degraded,
        wide_used: false,
        fallback: false,
        budget_exhausted: verdict.budgetExhausted === true,
        ask_user: verdict.askUser === true,
        wide_remaining: verdict.wideRemaining,
        dedupe_dropped: 0,
        /** ★ 2026-11-30：因无上下文信息而**没去重**的条数（本轮的"前提在挡"计数）。 */
        dedupe_skipped_no_context: 0,
        /** 本轮是否拿到了"仍在上下文里的 id"证据。 */
        retained_context_known: false,
        header_missing: false,
        attempts: { search: 0, wide: 0 },
        retrievals: 0,
        ms: 0,
      }
      this.status.lastDecision = {
        at: new Date().toISOString(),
        tier: verdict.tier, effectiveTier: verdict.effectiveTier,
        alwaysQuery: verdict.alwaysQuery,
        recall: verdict.action !== 'none', action: verdict.action, form: verdict.form,
        why: verdict.hits.join(' + '), degraded: verdict.degraded,
        mode: normalizeMode(this.settings.mode),
        chars: text.length, sessionId, coldStart: isFirstOfSession,
        wideRemaining: verdict.wideRemaining, budgetExhausted: verdict.budgetExhausted,
      }

      const blocks = []
      // 本会话已注入过的 id（只查表；没有就空表）。dedupe_injected=false 时不查。
      const seenIds = this.injected.get(sessionId) ?? new Set()
      const dedupeOn = this.compat.dedupe_injected === true
      const dedupeRequiresContext = this.compat.dedupe_requires_context === true
      /**
       * ★ 2026-11-30 修复：本轮"上一轮注入的内容是否仍在上下文里"的证据。
       * `null` = 拿不到（没有上下文信息）；`Set`（含空集）= 拿到了。
       * 三级来源：`note()` 第三参 > session 字段 > 配置（回放/对照实验）。
       */
      const retainedIds = resolveRetainedContextIds({
        options, session, settings: this.settings,
      })
      const contextKnown = retainedIds !== null
      turn.retained_context_known = contextKnown
      this.status.lastDedupe = {
        at: new Date().toISOString(), sessionId,
        known: contextKnown, retained_size: contextKnown ? retainedIds.size : null,
        requires_context: dedupeRequiresContext, dedupe_on: dedupeOn,
      }
      /**
       * 按 id 去掉的条数记到本轮 shadow（改动一：去掉多少条要看得见）。
       *
       * 三条分支（顺序即优先级）：
       *   ① `dedupe_injected=false` → 完全不去重（回退开关）；
       *   ② 拿到 `retained_context_ids` → **只删集合内的 id**（修复后的唯一正当口径）；
       *   ③ 没拿到 + `dedupe_requires_context=false` → 旧行为（按已注入表全量去重，对照实验）；
       *   ④ 没拿到 + 默认 `dedupe_requires_context=true` → **一条都不删**，只把"本来会删"
       *      的条数记进 `dedupe_skipped_no_context`（证明前提确实在挡去重）。
       */
      const dropById = (items) => {
        const list = Array.isArray(items) ? items : []
        if (!dedupeOn) return { kept: list, dropped: 0 }
        if (contextKnown) {
          const r = dedupeByRetained(list, retainedIds)
          if (r.dropped > 0) {
            turn.dedupe_dropped += r.dropped
            this.status.dedupeDropped += r.dropped
          }
          return r
        }
        if (dedupeRequiresContext) {
          // 安全默认：拿不到上下文信息 ⇒ 不去重。把"若无前提本会删掉"的条数如实记账。
          const wouldDrop = dedupeById(list, seenIds).dropped
          if (wouldDrop > 0) {
            turn.dedupe_skipped_no_context += wouldDrop
            this.status.dedupeSkippedNoContext += wouldDrop
          }
          return { kept: list, dropped: 0 }
        }
        // 旧行为（仅对照实验）：本会话注入过就删，不看上下文是否还在。
        const r = dedupeById(list, seenIds)
        if (r.dropped > 0) {
          turn.dedupe_dropped += r.dropped
          this.status.dedupeDropped += r.dropped
        }
        return r
      }
      /**
       * 状态头纪律（方案改动三）：只在「全查 + 要求状态头」时生效。
       * 有状态头 → 块头加"照念新旧值+时间"；无状态头但疑似新旧值冲突 → 打 header_missing。
       */
      const wantHeaderGuard = this.compat.always_query === true &&
        this.compat.require_status_header === true
      const headerGuardFor = (items) => {
        if (!wantHeaderGuard) return ''
        const guard = statusHeaderGuard(items)
        if (guard.missing) {
          turn.header_missing = true
          this.status.headerMissing += 1
        }
        if (guard.text) blocks.push(guard.text)
        return guard.text
      }

      // ① 开局块：即使这条消息"不值得翻记忆"，也贴（短会话靠它接上下文）
      if (isFirstOfSession && this.settings.coldStart !== false) {
        try {
          const recent = await this.service.call('memory_recent', {
            days: this.settings.coldStartDays, limit: this.settings.coldStartItems,
          })
          const list = Array.isArray(recent) ? recent : []
          const deduped = dropById(list)
          const recentBlock = formatRecent(deduped.kept, this.settings)
          if (recentBlock) {
            blocks.push(recentBlock)
            this.status.coldStarts += 1
            this.status.lastColdStart = {
              at: new Date().toISOString(), items: deduped.kept.length,
              chars: recentBlock.length, sessionId, dedupe_dropped: deduped.dropped ?? 0,
            }
            this.log(`开局回忆：最近 ${deduped.kept.length} 条（${recentBlock.length} 字符）` +
              (deduped.dropped ? `，按 id 去重 ${deduped.dropped} 条` : ''))
          }
        } catch (error) {
          this.log(`开局回忆失败（不影响对话）：${String(error)}`)
        }
      }

      // ② 按动作取材料 —— **顺序执行**：先取材料，再交给模型生成；同轮最多一次有效检索。
      let action = verdict.action
      const retrievalStart = Date.now()
      if (action === 'wide') {
        // ===== 显式回忆 + 本会话还有宽读预算：宽读整段会话 =====
        const wide = await this.wideSessionRead({ session, sessionId, text, tier: verdict.tier })
        turn.attempts.wide += 1
        if (wide.used) {
          turn.wide_used = true
          turn.retrievals += 1
          // 预算只在**成功**时扣（失败会回退检索，扣预算等于白扣一次机会）。
          const usedAfter = (this.wideUsed.get(sessionId) ?? 0) + 1
          this.wideUsed.set(sessionId, usedAfter)
          turn.wide_remaining = Math.max(0, this.compat.wide_budget_per_session - usedAfter)
          blocks.push(wide.block)
          this.status.recalls += 1
          this.status.lastRecall = {
            at: new Date().toISOString(),
            items: wide.turns ?? 0,
            why: `E宽读(${verdict.hits[0] ?? '显式'})`,
            chars: wide.chars, sessionId, query: text.slice(0, 60),
            tier: 'E', wide_used: true,
          }
          this.log(`自动回忆（宽读）：${wide.conv ?? '?'} ${wide.turns ?? '?'} 轮` +
            `（${wide.chars} 字符，${wide.truncated ? '工具侧已截断' : '未截断'}；` +
            `本会话宽读 ${usedAfter}/${this.compat.wide_budget_per_session}）`)
        } else {
          // **失败静默回退 top-15** —— 硬要求："不能更差"。
          turn.fallback = true
          turn.form = 'top15'
          action = 'search'
          this.status.tierFallbacks += 1
          this.log(`宽读不可用（${String(wide.error ?? wide.why ?? '未知原因')}），回退 top-15 检索（不影响对话）`)
        }
      }

      if (action === 'search') {
        // 宽读预算超限 + ask_user：不自动宽读，注入"是否允许"提示（模型先问用户）。
        if (verdict.askUser) {
          blocks.push(formatWideBudgetAskBlock(this.compat.wide_budget_per_session))
          this.log(`宽读预算用尽（${this.compat.wide_budget_per_session} 次），ask_user：只给提示与 top-15，不调宽读`)
        }

        // ★ 2026-10-12：**时间范围问句要走"时间管道"**。
        //
        // 事故（用户原话）：「我是问最近或者这几天的工作做了什么，而你排上来是几个月前
        // 的工作」。根因不是排序调不好 —— 是**这一句本来就不该按相关性搜**：
        // 库里几个月前有大量"做了什么"的记录，与问句**确实很像**，所以怎么调权重都会混进来。
        // ⇒ 问"最近/这几天/N 天"时改用时间管道 memory_search(recent_days>0)（窗口内 + 时间倒序，不看相关性），
        //   并且**只贴清单块**（不再叠一份相关性结果，否则老的又混回来了）。
        const win = recentWindowDays(text)
        if (win) {
          try {
            turn.attempts.search += 1
            // ★ 2026-12-11 工具面减法：时间管道的独立注册名已撤，等价入口是
            //   memory_search(recent_days>0) —— 内部原样转调同一实现，返回结构不变。
            const tl = await this.service.call('memory_search', {
              query: '', recent_days: win.days, top_k: Math.max(this.settings.maxItems, 12), depth: 'L1',
            })
            turn.retrievals += 1
            const items = tl?.items ?? []
            // ⚠️ 字段形状：`memory_search` 的条目把日期/类型放在 `header` 里，
            //    B4 时间管道直出的那一路把日期/类型放在**顶层** —— `formatRecent` 读顶层。
            //    不归一就会渲染成一排"无日期"（这类形状差异不报错，只是悄悄变丑）。
            const normalized = items.map((it) => ({
              memory_id: it?.memory_id,
              summary: it?.summary ?? '',
              source_date: it?.source_date ?? it?.header?.source_date ?? '',
              task_type: it?.task_type ?? it?.header?.task_type ?? '',
            }))
            const deduped = dropById(normalized)
            headerGuardFor(deduped.kept)
            const block = formatRecent(deduped.kept, {
              ...this.settings, coldStartItems: Math.max(this.settings.maxItems, 12),
            }).replace('【最近在做什么】记忆库里最近', '【最近在做什么·按时间清单】记忆库里最近')
            if (block) blocks.push(block)
            if (block) {
              this.status.recalls += 1
              this.status.recencyRecalls += 1
              this.status.lastRecall = {
                at: new Date().toISOString(), items: deduped.kept.length, why: `timeline(${win.raw})`,
                chars: block.length, sessionId, query: text.slice(0, 60),
                dedupe_dropped: deduped.dropped ?? 0,
              }
            }
            this.log(`自动回忆（时间管道 ${win.raw} → ${win.days} 天）：${deduped.kept.length} 条` +
              `（${block.length} 字符${deduped.dropped ? `，按 id 去重 ${deduped.dropped} 条` : ''}）`)
          } catch (error) {
            // 时间管道不可用（老内核没有 recent_days 分支）→ 退回相关性检索，绝不让回忆失败
            this.log(`时间管道不可用，退回相关性检索：${String(error)}`)
            turn.attempts.search += 1
            const result = await this.service.call('memory_search', {
              query: text, top_k: this.settings.maxItems, depth: 'L1',
            })
            turn.retrievals += 1
            const deduped = dropById(result?.items ?? [])
            headerGuardFor(deduped.kept)
            const block = format(deduped.kept, this.settings, text)
            if (block) {
              blocks.push(block)
              this.status.recalls += 1
            }
          }
        } else {
          turn.attempts.search += 1
          const result = await this.service.call('memory_search', {
            query: text, top_k: this.settings.maxItems, depth: 'L1',
          })
          turn.retrievals += 1
          // ★ V1.4：注入前先按 id 去重（只查表），再拼 top-15 块；状态头纪律放块头。
          const deduped = dropById(result?.items ?? [])
          headerGuardFor(deduped.kept)
          const block = format(deduped.kept, this.settings, text)
          if (block) {
            blocks.push(block)
            this.status.recalls += 1
            this.status.lastRecall = {
              at: new Date().toISOString(), items: deduped.kept.length,
              why: verdict.hits.join(' + ') || (verdict.tier ? `tier=${verdict.tier}` : 'always-query'),
              chars: block.length, sessionId, query: text.slice(0, 60),
              dedupe_dropped: deduped.dropped ?? 0,
            }
            this.log(`自动回忆（top-15）：${verdict.hits.join(' + ') || '全查'} → ` +
              `${deduped.kept.length} 条（${block.length} 字符` +
              `${deduped.dropped ? `，按 id 去重 ${deduped.dropped} 条` : ''}）`)
          } else if (deduped.dropped > 0) {
            this.log(`自动回忆（top-15）：${deduped.dropped} 条全部按 id 去重（本会话已注入过），本轮不重复注入`)
          }
        }
      } else if (action === 'none') {
        this.status.skipped += 1
      }

      // 前提缺失导致"本该去重却被放行"时留一句日志（行为账本不只落在 shadow 里）。
      if (turn.dedupe_skipped_no_context > 0) {
        this.log(`自动回忆：无 retained_context_ids（上一轮内容是否仍在上下文未知），` +
          `${turn.dedupe_skipped_no_context} 条照常注入、未去重`)
      }

      // shadow：每轮一条（规格书 §6.7，只报分布不报准确率）；V1.4 四个预算/去重字段必在。
      turn.action = action
      turn.ms = Date.now() - retrievalStart
      this.status.lastTurn = turn
      this.status.shadow.push({
        tier: turn.tier, wide_used: turn.wide_used, fallback: turn.fallback, ms: turn.ms,
        wide_remaining: turn.wide_remaining, budget_exhausted: turn.budget_exhausted,
        dedupe_dropped: turn.dedupe_dropped,
        dedupe_skipped_no_context: turn.dedupe_skipped_no_context,
        retained_context_known: turn.retained_context_known,
        header_missing: turn.header_missing,
        // 以下是给自检/回归用的附加字段（四个必需字段之外，不改变语义）。
        ask_user: turn.ask_user, alwaysQuery: turn.alwaysQuery, form: turn.form,
        effectiveTier: turn.effectiveTier, action: turn.action,
        retrievals: turn.retrievals, attempts: { ...turn.attempts },
        at: new Date().toISOString(),
      })
      if (this.status.shadow.length > 500) this.status.shadow.shift()

      // 明确不翻时也落一条记录：否则上一轮的旧回忆会在这一轮继续被贴进去。
      // ★ 代次对不上 = 这条消息之后又来了新消息（它的缓存才是"当前"的）⇒ 丢弃，
      //   既不写缓存也不记 recalls（否则计数会虚高，掩盖了真正生效的那次）。
      if (this.gen.get(sessionId) !== gen) {
        this.status.superseded += 1
        this.log(`自动回忆：这条结果已过期（会话里来了更新的消息），丢弃（${verdict.hits.join(' + ') || '全查'}）`)
        return
      }
      const merged = blocks.filter(Boolean).join('\n\n')
      // 只把**真的渲染进块里**的 id 记成"已注入"（被 maxChars 截掉的条目不算，
      // 否则会把没给模型看过的条目也去重掉，反而少给材料）。
      const renderedIds = [...merged.matchAll(/\(id=([^)\s]+)\)/g)].map((m) => m[1])
      this.cache.set(sessionId, {
        text: merged, at: Date.now(), query: text, why: verdict.hits.join(' + '), gen,
        items: merged ? undefined : 0, ids: renderedIds,
      })
    } catch (error) {
      this.status.failures += 1
      this.log(`自动回忆失败（不影响对话）：${String(error)}`)
    }
  }

  /**
   * ★ 2026-11-29（V1.4）：**E 档宽读** —— 用户明说「帮我回忆/查一下记录」时，
   * 用 `memory_wide_read` 读当前会话的**整段原文**作为材料（规格书 §3）。
   *
   * 与下面 `wideReadFallback()`（可选兜底档）的三点不同：
   *   1. **触发条件**：E 档由分类器命中显式请求词决定，不看检索质量；
   *   2. **预算**：默认**不截断**（实验证明截到 3000 字会损失收益）；只有显式设了
   *      `delivery.wide_hard_cap > 0` 才按最近部分截；
   *   3. **失败**：不"更差"—— 返回 `{used:false}`，调用方回退到 Q 档检索路径。
   *
   * `conv` 取 `session.header.conv` 等显式字段；取不到时传 `conv:'' + query`，
   * 由服务端用检索反查会话（`memory_wide_read` 工具原生支持这个用法）。
   *
   * @param {object} p
   * @param {object} p.session
   * @param {string} p.sessionId
   * @param {string} p.text 用户原话
   * @param {'E'} p.tier
   * @returns {Promise<{used: boolean, block?: string, chars?: number, turns?: number, conv?: string, truncated?: boolean, error?: string}>}
   */
  async wideSessionRead ({ session, sessionId, text, tier }) {
    const d = this.delivery
    const conv = convOfSession(session)
    try {
      const wide = await this.service.call('memory_wide_read', {
        conv,
        query: text,
        max_chars: Number(d.wide_max_chars) || DEFAULTS.delivery.wide_max_chars,
      })
      if (!wide || wide.ok !== true || typeof wide.text !== 'string' || wide.text === '') {
        throw new Error(wide?.error ? String(wide.error) : '宽读返回为空')
      }
      const block = formatWideSessionBlock(wide, this.settings)
      if (block === '') throw new Error('宽读块为空（正文消毒后为空）')
      const cap = Number(d.wide_hard_cap ?? 0) || 0
      const truncated = wide.truncated === true || (cap > 0 && wide.text.length > cap)
      this.status.wideSessions += 1
      this.status.lastWideSession = {
        at: new Date().toISOString(), sessionId, tier,
        conv: wide.conv ?? conv, turns: wide.turns ?? null,
        chars: block.length, raw_chars: wide.chars ?? wide.text.length,
        text_chars: wide.text.length,
        truncated,
      }
      return {
        used: true, block, chars: block.length,
        turns: wide.turns ?? 0, conv: wide.conv ?? conv, truncated,
      }
    } catch (error) {
      // 失败只记日志、不加 failures —— 调用方会回退 Q 档，这一轮的记忆不能因此变没。
      this.log(`E 档宽读失败（回退 Q 档，不影响对话）：${String(error)}`)
      return { used: false, error: String(error) }
    }
  }

  /**
   * ★ MVP（2026-11-27，可选）：**宽读兜底** —— 普通检索不可靠时，改读整段会话。
   *
   * ⚠️ 2026-11-29（V1.4）：**Q 档不再调用这个方法**（规格书 §6.2 要求 Q 档
   * 注入与改动前逐字一致）。保留它是为了对照历史兜底实验与便于回滚；
   * E 档的宽读请走 `wideSessionRead()`。
   *
   * 触发（任一，判定见 `decideWideFallback`）：
   *   ① `memory_search` 返回 `triage.no_answer_hint` 为真；
   *   ② 材料平均覆盖率 < 0.2；
   *   ③ 本会话首条消息且含回溯词。
   *
   * 动作：`memory_wide_read({conv: 当前会话, query})`，截到与 A 臂同预算 3000 字，
   * 注入块里标 `fallback_used: true`；命中/失败都记进 `status`。
   *
   * 三条硬约束：
   *   · **默认关**：`features.wide_read_fallback` 不为 true 时**直接返回**，旧行为零变化；
   *   · **失败静默回退**：工具不存在（生产 8768 还没接 `memory_wide_read`）/超时/空文本
   *     → 返回 `{used:false}`，调用方继续用原检索块，绝不比原来更差；
   *   · **不超预算**：正文按 3000 字截断并消毒 `{{`（否则组装输入会抛错）。
   *
   * @param {object} p
   * @param {object} p.session
   * @param {string} p.sessionId
   * @param {string} p.text - 用户原话
   * @param {Array} p.items - 普通检索材料
   * @param {object} p.result - 普通检索原始返回（读 `triage`）
   * @param {boolean} p.isFirstOfSession
   * @returns {Promise<{used: boolean, block?: string, chars?: number, turns?: number, conv?: string, why?: string, error?: string}>}
   */
  async wideReadFallback ({ session, sessionId, text, items, result, isFirstOfSession }) {
    const on = this.settings?.features?.wide_read_fallback ?? FEATURES_V14.wide_read_fallback
    if (on !== true) return { used: false, why: 'disabled' }
    const verdict = decideWideFallback({
      triage: result?.triage, items, text, isFirstOfSession, settings: this.settings,
    })
    if (!verdict.trigger) return { used: false, why: 'no-trigger' }
    const conv = convOfSession(session)
    try {
      const wide = await this.service.call('memory_wide_read', {
        conv, query: text, max_chars: FEATURES_V14.wide_read_budget,
      })
      if (!wide || wide.ok !== true || typeof wide.text !== 'string' || wide.text === '') {
        throw new Error(wide?.error ? String(wide.error) : '宽读返回为空')
      }
      const block = formatWideReadBlock(wide, verdict, this.settings)
      if (block === '') throw new Error('宽读块为空')
      this.status.wideReadFallbacks += 1
      this.status.lastWideReadFallback = {
        at: new Date().toISOString(),
        sessionId, conv: wide.conv ?? conv,
        reasons: verdict.reasons, coverage: verdict.coverage,
        chars: block.length, turns: wide.turns ?? null,
        /** ★ 实验口径：这条注入来自宽读兜底，不是普通检索。 */
        fallback_used: true,
      }
      this.log(`宽读兜底：${verdict.reasons.join(' / ')} → ` +
        `${wide.conv ?? (conv || '?')} ${wide.turns ?? '?'} 轮（${block.length} 字符）`)
      return {
        used: true, block, chars: block.length,
        turns: wide.turns ?? 0, conv: wide.conv ?? conv,
      }
    } catch (error) {
      // 失败静默回退：兜底自己坏了，不能把这一轮的记忆一起弄没（"不能更差"）。
      this.status.wideReadFallbackFailures += 1
      this.log(`宽读兜底失败（回退原检索，不影响对话）：${String(error)}`)
      return { used: false, why: 'failed', error: String(error) }
    }
  }

  /**
   * 组装输入时同步取缓存（**不能 await**，见文件头）。
   *
   * @param {unknown} scope - `AssembleContext.scope`，即当前 Agent（其 `id` 是会话 id）。
   * @returns {string} 要注入的文本；不需要注入时返回空串（harness 会跳过空上下文）。
   */
  textFor (scope) {
    if (this.status.enabled !== true) return ''
    // ---- [CANARY-2026-11-08] 灰度分支：只注入「3 条约束」，不注入记忆摘要 ----
    // 加载不到约束文件 / 文件空 → **向下回落**到原来的记忆块逻辑。
    // （试验可以失败，注入不能因此变没：这是这条分支唯一的硬约束。）
    if (this.settings.injectMode === 'constraints3') {
      const list = loadConstraints(this.settings.constraintsPath)
      if (list) {
        const t = formatConstraints(list, this.settings)
        if (t === '') return ''
        this.status.injections += 1
        this.status.lastInjection = {
          at: new Date().toISOString(), sessionId: scope?.id,
          chars: t.length, items: list.length, mode: 'constraints3',
        }
        return t
      }
    }
    const sessionId = scope?.id
    // 认不出是哪个会话时**宁可不注入** —— 贴错会话等于把别人的记忆灌进来。
    if (typeof sessionId !== 'string' || sessionId === '') return ''
    // ★ V1.4：note() 时若会话对象没有 id/conv，会落到默认会话键；这里补一次回落。
    const entry = this.cache.get(sessionId) ?? this.cache.get(DEFAULT_SESSION_KEY)
    if (!entry || entry.text === '') return ''
    if (Date.now() - entry.at > this.settings.freshMs) return ''
    // 代次是防御性的第二道：写缓存时已经过滤过一次，这里再挡一次"条目比当前会话旧"。
    const entryKey = this.cache.has(sessionId) ? sessionId : DEFAULT_SESSION_KEY
    if (entry.gen != null && entry.gen !== this.gen.get(entryKey)) return ''
    // ★ V1.4：**到真正注入的这一刻才把 id 记成"已注入"**（此后本会话不再重复注入）。
    if (Array.isArray(entry.ids) && entry.ids.length > 0) {
      let set = this.injected.get(entryKey)
      if (!set) { set = new Set(); this.injected.set(entryKey, set) }
      for (const id of entry.ids) set.add(String(id))
    }
    this.status.injections += 1
    this.status.lastInjection = {
      at: new Date().toISOString(), sessionId: entryKey, chars: entry.text.length, items: entry.items,
      ids: Array.isArray(entry.ids) ? entry.ids.length : 0,
    }
    return entry.text
  }

  /**
   * ★ 2026-10-12：**模型真的把记忆用上了**的信号 —— 由工具侧在每次
   * `libmem_feedback` 成功后调一次。
   *
   * 为什么插件里还要记一笔：`injections` 只说明"贴进去了"，
   * `count`（Python 侧）说明"被采用过"。两者都涨才叫"有录入有检索有**输出**"，
   * 而用户抱怨的正是看不到输出。这里把"最近一次回报"和累计次数留在状态里，
   * 面板和 `libmem_status` 就能直接回答"记忆到底算不算数"。
   *
   * @param {{ids?: string[], sessionId?: string, query?: string}} info
   */
  noteFeedback (info = {}) {
    const ids = Array.isArray(info.ids) ? info.ids.filter(Boolean) : []
    this.status.adopted += 1
    this.status.lastFeedback = {
      at: new Date().toISOString(), ids, count: ids.length,
      sessionId: info.sessionId ?? null,
    }
  }

  /** shadow 档位分布（规格书 §6.7：**只报分布，不报准确率**）。 */
  shadowSummary () {
    return shadowSummary(this.status.shadow)
  }

  /** 诊断文本（`libmem_status` 用）。 */
  describe () {
    const s = this.status
    const d = s.lastDecision
    const r = s.lastRecall
    const i = s.lastInjection
    const f = s.lastFeedback
    const lines = [
      `  自动回忆  ${s.enabled ? `开（mode=${s.mode}）` : '关'}` +
      `   判断 ${s.decisions} 次 · 翻 ${s.recalls}（时间管道 ${s.recencyRecalls}） · 点名 ${s.explicit} · 开局 ${s.coldStarts}` +
      ` · 跳过 ${s.skipped} · 注入 ${s.injections} · 采用 ${s.adopted} · 过期丢弃 ${s.superseded} · 失败 ${s.failures}`,
      `          交付形态  E ×${s.tiers.E} / Q ×${s.tiers.Q} / C ×${s.tiers.C}` +
        `（宽读成功 ${s.wideSessions} · 失败回退 ${s.tierFallbacks}；` +
        `显式宽读 ${this.delivery.explicit_wide !== false ? '开' : '关(E→top15)'}）`,
      `          V1.4 全查 ${this.compat.always_query ? '开（任何输入先检索；classify 只定形态）' : '关（旧三段式 E/Q/C 决定查不查）'}` +
        ` · 注入去重 ${this.compat.dedupe_injected ? '开' : '关'}` +
        `（已去 ${s.dedupeDropped} 条 · 无上下文未去重 ${s.dedupeSkippedNoContext} 条；` +
        `前提 ${this.compat.dedupe_requires_context ? '需 retained_context_ids' : '旧行为-不看上下文'}）` +
        ` · 状态头 ${this.compat.require_status_header ? '开' : '关'}` +
        `（header_missing ${s.headerMissing} 轮）`,
      `          宽读预算  每会话 ${this.compat.wide_budget_per_session} 次 · 超限 ${this.compat.wide_budget_exhausted_action}` +
        `（超限 ${s.wideBudgetExhausted} 轮 · ask_user 提示 ${s.askUserPrompts} 次）`,
      ...(this.compat.warning ? [`          ⚠ 装配警告  ${this.compat.warning}`] : []),
      `          档位      ${s.mode} —— ${RECALL_MODES[s.mode]?.hint ?? ''}`,
      `          记忆纪律  ${s.discipline ? '开（要求模型先读块、引用出处、用了就 libmem_feedback）' : '关（只贴块，不约束模型）'}`,
    ]
    if (d) {
      lines.push(`          最近判断：${d.tier ?? '跳过'} → ${d.action}（${d.why || '全查'}` +
        `${d.degraded ? '·' + d.degraded : ''}，${d.chars} 字；` +
        `剩余宽读预算 ${d.wideRemaining}${d.budgetExhausted ? '·已用尽' : ''}）` +
        `${d.coldStart ? ' · 会话开局' : ''}`)
    }
    if (s.lastColdStart) lines.push(`          最近开局：最近 ${s.lastColdStart.items} 条（${s.lastColdStart.chars} 字符）`)
    if (r) lines.push(`          最近翻到：${r.items} 条（${r.why}）「${r.query}…」`)
    if (s.lastWideSession) {
      const w = s.lastWideSession
      lines.push(`          最近宽读：${w.conv} ${w.turns ?? '?'} 轮（${w.chars} 字符，` +
        `${w.truncated ? '已截断' : '未截断'}）@ ${w.at}`)
    }
    if (i) lines.push(`          最近注入：${i.chars} 字符 @ ${i.at}`)
    if (f) lines.push(`          最近采用：${f.count} 条（${f.ids.join(', ') || '—'}）@ ${f.at}`)
    // ★ V1.4：shadow 分布（只报分布，不报准确率 —— 规格书 §2 防自欺要求）。
    if (s.shadow.length > 0) {
      const sum = shadowSummary(s.shadow)
      lines.push('          shadow    ' + sum.rows.map((row) => `${row.tier} ${row.count}`).join(' / ') +
        `（共 ${sum.total} 轮；只报分布，不报准确率）`)
    }
    // ★ MVP（可选）：只有打开时才出现在状态里，默认关不打扰原有输出。
    if (this.settings?.features?.wide_read_fallback === true || FEATURES_V14.wide_read_fallback) {
      const w = s.lastWideReadFallback
      lines.push(`          宽读兜底  开（命中 ${s.wideReadFallbacks} · 失败回退 ${s.wideReadFallbackFailures}` +
        `，预算 ${FEATURES_V14.wide_read_budget} 字）` +
        (w ? `；最近 ${w.reasons.join(' / ')} → ${w.conv}（${w.chars} 字符）@ ${w.at}` : ''))
    }
    lines.push('          四档      ' + Object.keys(RECALL_MODES).join(' / ') +
      '（改 `recall.mode`，或在右下角「记忆」面板里切）')
    return lines.join('\n')
  }
}
