/**
 * LibMem 插件配置 schema。
 *
 * 必须是**真的 schema 对象**（schemastery），不能是普通对象：Cordis 通过
 * `runtime.Config['~standard'].validate(config)` 解析插件配置，普通对象会让
 * 整棵插件树挂掉，报 `Cannot read properties of undefined (reading 'validate')`。
 * （这条踩坑记录来自 `dsh-cold-memory-watcher`，这里照抄它的做法。）
 *
 * @module dsh-libmem/config
 */
import path from 'node:path'
import z from '@deepseek-ai/schemastery'
import { Config as WriteConfig } from './write/index.js'

/** 包根目录（`<pkg>/lib/config.js` → `<pkg>`）。 */
export const PACKAGE_ROOT = path.join(import.meta.dirname, '..')

/**
 * 默认值。导出给校验脚本与 `apply()` 用，避免 schema 与运行期兜底漂移。
 */
export const DEFAULTS = {
  enabled: true,

  // ---- Python 服务托管 ----
  /**
   * 解释器绝对路径。
   *
   * ⚠️ 不要写裸 `python`：PATH 里任何一个别的解释器排到前面（WorkBuddy、
   * 商店版 Python），服务就会以 `No module named 'fastapi'` 起不来 —— 旧 MCP
   * 配置里为这条打过一次补丁，不再犯第二次。
   */
  python: '',
  /** 服务工作目录，必须含 `config.yaml`（路径解析的根）。 */
  projectRoot: '',
  host: '127.0.0.1',
  port: 8768,
  /** false = 只连已有的服务，绝不自己起进程。 */
  manageProcess: true,
  /** 端口上已经有一个健康的 LibMem 服务时复用它，不重复起。 */
  reuseExisting: true,
  /** 等服务就绪的上限（首次要建 schema + 起轮询）。 */
  startTimeoutMs: 90000,
  /** 单次工具调用上限（检索冷启动含 jieba/bge 首次加载）。 */
  toolCallTimeoutMs: 120000,
  /** 桥是否起冷库轮询（B1 → B2 温提炼）。并行验证期可临时关掉。 */
  bridgePoller: true,
  /** 服务日志（stdout+stderr 都进这里）。 */
  logFile: path.join(PACKAGE_ROOT, 'libmem-bridge.log'),
  /** 插件状态心跳文件。 */
  statusFile: path.join(PACKAGE_ROOT, 'status.json'),
  maxRestarts: 5,
  restartDelayMs: 3000,

  // ---- 工具面 ----
  registerTools: true,
  /** 工具名前缀：`libmem` → `libmem_search` 等。 */
  toolPrefix: 'libmem',
  /**
   * ★ 2026-11-09：工具面子集开关（《LibMem-工具面板-结论.md》A 档）。
   *
   * 解决的问题：**「能力存在」和「模型看得见」是两件事**。写进 `deny` 的工具
   * 不再注册 → 它的描述不进 system prompt（省 token），但 Python 侧 bridge
   * 方法一个都不删，内部逻辑（自动回忆、catalog 合成等）照常能用。
   *
   * 为什么不用「懒加载」：DSH 支持运行时改工具表（`system-prompt/assemble` 瀑布），
   * 但工具表一变就作废请求前缀缓存（`dsh-agent-loop` 的 `toolsChanged`），
   * 按轮抖省下的描述 token 可能赔进缓存重建。静态子集没有这个代价。
   *
   * 取值写后缀（`catalog`）或全名（`libmem_catalog`）都行，前缀自动剥掉。
   * 回滚：把数组清空（`deny: []`）即恢复全部工具，**不需要改代码**。
   */
  tools: {
    /** 只注册这些（空 = 全部注册）。写错一个名字 = 少一个工具，不会报错。 */
    only: [],
    /** 不注册这些（优先级高于 `only`）。 */
    deny: [],
  },
  /** 是否在界面右下角挂「记忆」面板（`/libmem/*` 同源接口）。 */
  // 2026-11-05：原生 sidebar.panellist + main 已接管界面，旧的 DOM 注入停用。
  // 它会在侧栏多出一个重复的「记忆」，还会盖住会话。需要回滚改回 true。
  panel: false,

  // ---- 自动回忆（插件自己判断"这句话要不要翻记忆"）----
  recall: {
    enabled: true,
    /**
     * 判断档位（★ 2026-10-12 四档，照千问绘图的「生图判断」`drawTrigger` 做的）：
     *   off    完全不自动翻（`libmem_search` 工具照常可用）
     *   strict 只认**点名**（「查一下记忆」）与回溯词（「上次…」「还记得」）
     *   smart  在 strict 基础上再加问句与长消息（默认，也是 v1 的行为）
     *   eager  每条真人消息都翻，只排除寒暄与斜杠命令
     * 旧值 `always` 仍接受，等同于 `eager`。
     */
    mode: 'smart',
    maxItems: 20,   // ★ 2026-11-06 晚：3 → 5。交付加原文片段后成本结构变了：k3→k5 只多 106 字符（3%），
                 //   换多证据题够数 .400→.500；用户明确准确率优先于省 token。回滚：改回 3。
    maxChars: 1200,
    minChars: 6,
    freshMs: 180000,
    /**
     * ★ v1.4.2（默认 **false**）：注入块「出处 + 须重判」。
     *
     * 开：跨日条目在日期后加 `｜出自 MM-DD`，并在块尾加一句总纪律
     *    （带出处的条目是**当时**的判断，与本轮无关的一律重新判断）。
     * 关：与加开关前**逐字一致**（回归安全）。
     * 跨日 = 条目 `source_date` ≠ 当前轮所属日期；没有 case_id，**不推导案卷号**。
     */
    provenance_header: false,
    /**
     * ★ 2026-10-12：是否注入「记忆使用纪律」提示词段。
     *
     * 为什么需要它：判断只管"搜不搜"、贴块只管"看不看得见"，模型仍可以**当没看见**。
     * 这一段写死三条要求（块里有就直接当依据用 / 没有就别硬凑也别装记得 /
     * 真用上了就 `libmem_feedback` 回报 id），并随档位调整措辞。
     * 它注册成**独立的 systemPrompt 段**，只随档位变 —— 不破坏 KV 缓存前缀。
     */
    discipline: true,
    /**
     * 新会话开局额外贴一段"最近在做的事"（按时间取，不按相关性）。
     * ★ 这是"短会话省钱"方案的另一半：会话不再背几十万 token 的历史，
     *   但要靠它把上下文接上。
     */
    coldStart: true,
    coldStartItems: 6,
    coldStartDays: 14,

    // ===== [CANARY-2026-11-08] 灰度试验：约束注入 =====
    // 背景：实测「规矩明明在记忆里、也命中了，但模型还是不照做」——20 条内容摘要里
    //   规矩只排第 8/14 位，没有分量。试验：只注入 3 条「约束」（用户的规矩/纠正/偏好），
    //   不注入内容摘要。实验室结果：遵守 3/4 → 4/4，材料 14.4KB → 0.7KB（1/20）。
    //
    //   'legacy20'     —— 旧行为（注入 maxItems 条记忆摘要）。**默认值 = 与加开关前完全一致**
    //   'constraints3' —— 灰度：只注入 constraintsPath 指的文件里的前 constraintsMaxItems 条
    //
    // 回滚：把 injectMode 改回 'legacy20'（或删掉这三个键）即可，**不需要改其它任何代码**。
    //   一键回滚脚本：dsh-libmem\scripts\canary-rollback.ps1
    // 稳定后：删除 `[CANARY-2026-11-08]` 标记的相关代码块，把约束注入并入正式交付层。
    injectMode: 'legacy20',
    /** 约束清单 JSON 路径（`整理管线 v2` 的 constraints.json）。空 = 不加载，回落 legacy。 */
    constraintsPath: '',
    /** 灰度时最多注入几条约束（Anthropic：指令越长遵从越低，故意压到 3 条）。 */
    constraintsMaxItems: 3,

    // ---- V1.4（2026-11-30）：检索默认全查 + 三段式交付 + 宽读预算 + 状态头绑定 ----
    // 注入去重随本版提供，但**默认关**：补前提后同卷重测为中性（见 dedupe_injected 注释）。
    // 全部有安全默认：**不加配置就得到 1.4 的默认形态**；旧配置缺这些键时由 schema 补默认、
    // `lib/recall.js` 的 `resolveQueryPolicy()` 再兜一层，所以误删键不会让插件起不来。
    /** true = 任何输入都先检索，classify 只定交付形态；false = 回退 1.3.x 旧三段式（A/B 用）。 */
    always_query: true,
    /**
     * true = 同一会话已注入过的 memory_id 不再重复注入（只查表，不做语义判断）。
     *
     * ★ 默认 **false（关）**。去重有前提：只有「上一轮注入的内容仍在上下文里」才允许跳过，
     * 前提由运行期的 `retained_context_ids` 提供（不在配置里，见下）。
     * 2026-11-30 重测：缺前提的同卷 240 题对照 48.01% vs 53.76%（Δ −5.75）是**错误口径**
     * （离线题看不到上一轮上下文）；补前提后同卷 60 题 57.34% vs 53.86%，
     * **Δ +3.48pp，CI [−1.82, +8.16] 含 0 = 中性**（加权 240 题 54.63）。
     * 默认关是保守选择；接线层每轮传 `retained_context_ids` 后可打开。
     */
    dedupe_injected: false,
    /**
     * 去重前提开关（默认 **true**）：true = 只有拿到 `retained_context_ids` 才去重，
     * 拿不到**一条都不删**（安全默认）；false = 旧行为（按"本会话已注入"全量去重，
     * 即 2026-11-30 之前那个 −5.75pp 的错误口径），**只用于对照实验**。
     *
     * ⚠️ `retained_context_ids` 是**每轮运行期数据**，不是配置项：由注入层在
     * `note(session, event, { retained_context_ids })` 传入，或挂 `session.retained_context_ids`；
     * 拿不准/拿不到就传 null 或不传 = 不去重。
     */
    dedupe_requires_context: true,
    /** 每会话宽读次数封顶（0 = 一律不宽读）。 */
    wide_budget_per_session: 2,
    /** 宽读超限行为：'fallback_top15'（默认，静默降级）或 'ask_user'（提示用户显式触发）。 */
    wide_budget_exhausted_action: 'fallback_top15',
    /** true = 全查必须与状态头同批启用；与 always_query=true 组合不合法时构造期强制回退并告警。 */
    require_status_header: true,
    /** 三段式交付形态（`lib/recall.js` 的 `resolveDelivery()`）。 */
    delivery: {
      explicit_wide: true,
      question_check: true,
      wide_max_chars: 120000,
      wide_hard_cap: 0,
    },
    /** 实验台开关（原文索引/断崖兜底）：默认全关，打开才生效。 */
    features: {
      wide_read_fallback: false,
      wide_read_budget: 3000,
      wide_read_coverage: 0.2,
    },
  },

  // ---- 本地模型（卸载 / 按需拉起）----
  //  ★ 2026-10-16：用户要求「加一个卸载模型按钮 + 一个需要时自动拉起的开关」。
  //  三个模型都在吃显存（4B ~1.9-4.0G / bge-m3 ~730M / bge-reranker ~460M），
  //  控制逻辑在 `./models.js`，面板控件在 `assets/panel.js`。
  models: {
    /** 「需要时自动拉起」的**初始**值；面板上的开关会覆盖它（落 stateFile，重启仍生效）。 */
    autoload: true,
    /** 开关的持久化文件。 */
    stateFile: path.join(PACKAGE_ROOT, 'model-autoload.json'),
    /** llama.cpp 路由：4B 在里面，按需加载、靠 sleep-idle-seconds 自己睡。 */
    routerUrl: 'http://127.0.0.1:8089',
    routerModel: 'Qwen3.5-4B-Q4_K_M',
    /** 嵌入服务：**独立进程**，卸载 = 结束进程（llama.cpp 单实例没有卸载 API）。 */
    embedBase: 'http://127.0.0.1:18099',
    embedPort: 18099,
    embedStartScript: 'D:\\Deepseek Harness\\dsh-cold-memory-watcher\\bin\\start-bge-embed.ps1',
    /** 重排服务：同上。 */
    rerankBase: 'http://127.0.0.1:18098',
    rerankPort: 18098,
    rerankStartScript: 'D:\\Deepseek Harness\\dsh-cold-memory-watcher\\bin\\start-bge-rerank.ps1',
    /** 等一个服务被拉起来的上限（脚本自己还要等就绪）。 */
    startTimeoutMs: 60000,
    /** 单次状态探测的超时 —— 面板每次刷新都会探，不能拖。 */
    probeTimeoutMs: 2000,
  },

  // ---- 写入侧（B1 冷库）----
  write: {
    enabled: true,
    vault: '',
    // 会话 cwd 是 `D:\Deepseek Harness`，那里没有 config.yaml —— 只能显式给根。
    projectRoot: '',
    maxAssistantChars: 8000,
    statusFile: path.join(PACKAGE_ROOT, 'watch-status.json'),
    poll: true,
    pollIntervalMs: 15000,
    pollStateFile: path.join(PACKAGE_ROOT, 'poll-state.json'),
  },
}

/** 插件配置 schema。 */
export const Config = z.object({
  enabled: z.boolean().default(DEFAULTS.enabled),

  python: z.string().default(DEFAULTS.python),
  projectRoot: z.string().default(DEFAULTS.projectRoot),
  host: z.string().default(DEFAULTS.host),
  port: z.number().step(1).min(1).max(65535).default(DEFAULTS.port),
  manageProcess: z.boolean().default(DEFAULTS.manageProcess),
  reuseExisting: z.boolean().default(DEFAULTS.reuseExisting),
  startTimeoutMs: z.number().step(1).min(1000).default(DEFAULTS.startTimeoutMs),
  toolCallTimeoutMs: z.number().step(1).min(1000).default(DEFAULTS.toolCallTimeoutMs),
  bridgePoller: z.boolean().default(DEFAULTS.bridgePoller),
  logFile: z.string().default(DEFAULTS.logFile),
  statusFile: z.string().default(DEFAULTS.statusFile),
  maxRestarts: z.number().step(1).min(0).default(DEFAULTS.maxRestarts),
  restartDelayMs: z.number().step(1).min(0).default(DEFAULTS.restartDelayMs),

  registerTools: z.boolean().default(DEFAULTS.registerTools),
  toolPrefix: z.string().default(DEFAULTS.toolPrefix),
  // 工具面子集（2026-11-09）：嵌套 schema 的默认值会被填成自己的默认值，
  // 所以 `lib/index.js` 里对 `settings.tools` 仍做 `?? []` 兜底。
  tools: z.object({
    only: z.array(z.string()).default(DEFAULTS.tools.only),
    deny: z.array(z.string()).default(DEFAULTS.tools.deny),
  }),
  panel: z.boolean().default(DEFAULTS.panel),

  // 自动回忆：嵌套 schema 的默认值同样会被**填成自己的默认值**，所以
  // `lib/index.js` 里对 mode 做了显式兜底（照 §4 那条踩坑注释处理）。
  recall: z.object({
    enabled: z.boolean().default(DEFAULTS.recall.enabled),
    // 四档：off / strict / smart / eager（旧值 always → eager）。
    // 这里**故意不收窄成 enum**：`lib/recall.js` 的 `normalizeMode()` 是唯一真源，
    // 未知值一律回落 `smart` 并留痕 —— 收窄成 enum 会让写错一个字母的人**整个插件起不来**
    // （schema 校验失败 = 插件树挂掉），代价远大于收益。
    mode: z.string().default(DEFAULTS.recall.mode),
    maxItems: z.number().step(1).min(1).max(30).default(DEFAULTS.recall.maxItems),
    maxChars: z.number().step(1).min(200).default(DEFAULTS.recall.maxChars),
    minChars: z.number().step(1).min(1).default(DEFAULTS.recall.minChars),
    freshMs: z.number().step(1).min(1000).default(DEFAULTS.recall.freshMs),
    // ★ v1.4.2：注入块「出处 + 须重判」开关（`lib/recall.js` 的 format()）。默认关。
    provenance_header: z.boolean().default(DEFAULTS.recall.provenance_header),
    // ★ 2026-10-12：纪律提示词段的开关（`lib/recall.js` 的 buildRecallDiscipline）。
    discipline: z.boolean().default(DEFAULTS.recall.discipline),
    coldStart: z.boolean().default(DEFAULTS.recall.coldStart),
    coldStartItems: z.number().step(1).min(0).max(30).default(DEFAULTS.recall.coldStartItems),
    coldStartDays: z.number().step(1).min(0).default(DEFAULTS.recall.coldStartDays),
    // [CANARY-2026-11-08] 灰度开关：'legacy20'（默认，旧行为）/ 'constraints3'（只注入约束）。
    // 同 mode 的处理理由：**故意不收窄成 enum** —— 这里写错一个字母会让整个插件树起不来，
    // 代价远大于收益；未知值在 `lib/recall.js` 的 `normalizeInjectMode()` 里回落 legacy 并留痕。
    injectMode: z.string().default(DEFAULTS.recall.injectMode),
    constraintsPath: z.string().default(DEFAULTS.recall.constraintsPath),
    constraintsMaxItems: z.number().step(1).min(1).max(10).default(DEFAULTS.recall.constraintsMaxItems),

    // ---- V1.4（2026-11-30）----
    // 全查 / 去重 / 预算 / 状态头绑定。这些键都给了默认，旧配置缺键时自动补齐。
    // ⚠️ 去重的运行期前提 `retained_context_ids` 不是配置项，由注入层每轮传入（见下）。
    always_query: z.boolean().default(DEFAULTS.recall.always_query),
    dedupe_injected: z.boolean().default(DEFAULTS.recall.dedupe_injected),
    dedupe_requires_context: z.boolean().default(DEFAULTS.recall.dedupe_requires_context),
    // 同 mode 的理由：故意不收窄成 enum —— 写错一个值不该让整个插件树起不来，
    // 非法值在 `lib/recall.js` 的 `normalizeWideBudget()` 里回落默认值，超限行为回落 fallback_top15。
    wide_budget_per_session: z.number().step(1).min(0).max(100).default(DEFAULTS.recall.wide_budget_per_session),
    wide_budget_exhausted_action: z.string().default(DEFAULTS.recall.wide_budget_exhausted_action),
    require_status_header: z.boolean().default(DEFAULTS.recall.require_status_header),
    // 交付形态（深一层合并，见 `resolveDelivery()`）。
    delivery: z.object({
      explicit_wide: z.boolean().default(DEFAULTS.recall.delivery.explicit_wide),
      question_check: z.boolean().default(DEFAULTS.recall.delivery.question_check),
      wide_max_chars: z.number().step(1).min(0).default(DEFAULTS.recall.delivery.wide_max_chars),
      wide_hard_cap: z.number().step(1).min(0).default(DEFAULTS.recall.delivery.wide_hard_cap),
    }),
    // 实验台：默认关，打开才生效（见 `FEATURES_V14`）。
    features: z.object({
      wide_read_fallback: z.boolean().default(DEFAULTS.recall.features.wide_read_fallback),
      wide_read_budget: z.number().step(1).min(0).default(DEFAULTS.recall.features.wide_read_budget),
      wide_read_coverage: z.number().min(0).max(1).default(DEFAULTS.recall.features.wide_read_coverage),
    }),
  }),

  // 本地模型（卸载 / 按需拉起）：嵌套 schema 的默认值会被填成自己的默认值，
  // 所以 `lib/index.js` 里同样做了一次显式兜底（照 `write` 那条踩坑注释）。
  models: z.object({
    autoload: z.boolean().default(DEFAULTS.models.autoload),
    stateFile: z.string().default(DEFAULTS.models.stateFile),
    routerUrl: z.string().default(DEFAULTS.models.routerUrl),
    routerModel: z.string().default(DEFAULTS.models.routerModel),
    embedBase: z.string().default(DEFAULTS.models.embedBase),
    embedPort: z.number().step(1).min(1).max(65535).default(DEFAULTS.models.embedPort),
    embedStartScript: z.string().default(DEFAULTS.models.embedStartScript),
    rerankBase: z.string().default(DEFAULTS.models.rerankBase),
    rerankPort: z.number().step(1).min(1).max(65535).default(DEFAULTS.models.rerankPort),
    rerankStartScript: z.string().default(DEFAULTS.models.rerankStartScript),
    startTimeoutMs: z.number().step(1).min(1000).default(DEFAULTS.models.startTimeoutMs),
    probeTimeoutMs: z.number().step(1).min(200).default(DEFAULTS.models.probeTimeoutMs),
  }),

  write: WriteConfig,
})
