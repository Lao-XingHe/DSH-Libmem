# LibMem 工具面板 · 清点结论

> 2026-11-09（v2，含一次自我纠错）· 对 `LibMem-工具面板.md` 的执行结果。
> 口径先说清：**查的是「模型真的调了哪个工具」**，不是 bridge 日志里的方法计数——那份日志无时间戳，且混着自动回忆与评测流量。

---

## 一句话结论

面板说 13 个工具，实际 **22 个**，吃掉 prompt 里 **32.8%** 的工具描述预算（5977 / 18203 token）。
但**真正够格移出默认集的只有 1 个**（`libmem_search_simple`）；`catalog` / `citations` / `collocate`
是 **11-03 才上线的新工具（只有 7 天数据）**，按面板自己的红线第 5 条「f=0 不等于可删」**不能删**。
所以最终只做到 **−16.5%**（5977 → 4992），**没达到面板要求的 ≥30%**——要达标得等观察期或换懒加载。

---

## 〇、先认一个错（这次最重要的部分）

**我第一版把可用天数算错了，差点误删 3 个新工具。**

- **错在哪**：我用「会话创建时间」当工具的可用起点。但老会话会被续用——一个 09-29 建的会话，11-08 还在跑，
  它的工具表是**今天**的，日期却记成 09-29。于是 11-03 才上线的工具被记成「早就存在、30 天没人用」。
- **正确口径**：用 `request/header` 事件**自己的时间戳**。修完后时间线如下：

| 工具 | 第一次进模型视野 | 到今天几天 | 装配次数 |
|---|---|---|---|
| `search` / `drilldown` / `feedback` / `status` / `write` / `stats` / `knowledge_*` / `audit_*` | 2026-10-10 | 23 天 | 360 |
| `recent` | 2026-10-12 | 21 天 | 334 |
| `chain` | 2026-10-13 | 20 天 | 333 |
| `export` / `library` | 2026-10-24 | 12 天 | 306 |
| **`catalog` / `citations` / `collocate`** | **2026-11-03** | **7 天** | **290** |
| **`state`** | **2026-11-05** | **5 天** | **265** |

- **后果**：`catalog` / `citations` / `collocate` 三个「0 调用」是**新工具还没被发现**，不是「旧工具没人要」。
  **已全部撤回默认集**（2026-11-09 17:34 生效，面板报 `tools=21`）。
- **顺带修正**：`state`（11-05 上线）按可用天数算其实是 **0.8 次/天**，`library`（10-24 上线）是 **1.0 次/天**——
  按 30 天摊薄会被误判成低频。**新工具必须按「可用天数」算 f，不能按自然天数。**

> 教训一句话：**分母算错，结论会反。** 删工具前先问「它在这段时间里真的存在过吗」。

---

## 一、面板本身有 3 处过期

| # | 面板写的 | 实际 | 影响 |
|---|---|---|---|
| 1 | A 层 **13 个** | **22 个**（`lib/tools.js`：21 条 TOOL_SPECS + 1 个本地 status） | 漏了 10 个：write / extract / chain / stats / knowledge_reindex / knowledge_read / audit_recent / audit_verify / library / export |
| 2 | 第 13 行 `libmem_tools`（元工具） | **不存在** | 幻觉行，该删的是行不是工具 |
| 3 | B 层「~18 个不占上下文」 | **10 个**（bridge 共 31 方法，暴露 21 远端 + 1 本地） | B 层确实不占 prompt，但只剩 10 个 |

**还有一处口径错误：面板给的 e 算法会把最好的工具判死。**

面板规定 `e = feedback 回报的 memory_id 数 ÷ 该工具返回条目数`。按它算 `libmem_search` = 65/995 = **6.5%**，
触发「高频但 e<10% → 必须降级」，**会把唯一的全协议检索工具降成懒加载**。
原因不是 search 没用，是账记错了：同窗口内插件自己的自动回忆跑了 **6724 次检索**，模型显式调 search 只有 **121 次**；
反馈回报的 id 绝大多数来自自动回忆注入的内容，按公式却只算到显式调用头上。

改用统一口径（调用后 3 轮内正文是否引用返回内容的显著片段）后：`search` **44.8%**、`drilldown` 45.2%、
`recent` 47.4%、`feedback` 74%。**e 只能同口径横向比，不能当绝对阈值卡工具。**

---

## 二、口径（可复现，脚本在 `scratch/libmem-audit/`）

| 项 | 怎么取的 |
|---|---|
| 数据源 | DSH session 转录 `~/.dsh/sessions/*/*/session.v4.jsonl.zstd`，共 **1411 个会话**（多帧 zstd，逐帧解压） |
| 窗口 | 2026-10-10 → 2026-11-09 |
| f | 该工具的显式 `tool/call` 次数 ÷ 30 天；**括号口径**：÷ 它实际可用的天数（见第〇节） |
| e | 调用后 3 条 assistant 正文引用了返回结果显著片段的比例（22 个工具同一把尺子） |
| token | 从真实 `request/header` 载荷量：`{name+description+parameters}`，CJK≈1 token、其余≈1/3.5（估算） |
| 样本量 | 窗口内 libmem 显式调用 **369 次**；工具调用总量 9589 次 → libmem 占 3.8% |
| 复现 | `node scratch/libmem-audit/{scan,scan2,scan3,tool-timeline,table-corrected}.mjs` |

**已知局限**：e 是启发式代理（不是人工抽样）；token 是估算（相对降幅不受影响）；`f=0` 的工具只在「可用天数够长」时才能判死。

---

## 三、主表（22 行，按「可用天数口径」的 f 排序）

| 工具 | 总调用 | 可用天数 | 首次上线 | f(÷30天) | **f(÷可用天数)** | e | token | 判定 |
|---|---|---|---|---|---|---|---|---|
| libmem_search | 125 | 23 | 10-10 | 4.17 | **5.43** | .448 | 956 | **常用** |
| libmem_drilldown | 62 | 23 | 10-10 | 2.07 | **2.70** | .452 | 174 | **常用** |
| libmem_feedback | 50 | 23 | 10-10 | 1.67 | **2.17** | .740 | 252 | **常用**（count 唯一来源） |
| libmem_status | 40 | 23 | 10-10 | 1.33 | **1.74** | .525 | 118 | **常用**（安全类） |
| libmem_library | 12 | 12 | 10-24 | 0.40 | **1.00** | .667 | 633 | 按需（偏常用，新工具观察中） |
| libmem_recent | 19 | 21 | 10-12 | 0.63 | **0.90** | .474 | 379 | 按需 |
| libmem_state | 4 | 5 | 11-05 | 0.13 | **0.80** | .000 | 310 | 按需（新工具，5 天） |
| libmem_knowledge_search | 18 | 23 | 10-10 | 0.60 | **0.78** | .611 | 233 | 按需 |
| libmem_write | 14 | 23 | 10-10 | 0.47 | **0.61** | .500 | 166 | 按需 |
| libmem_stats | 12 | 23 | 10-10 | 0.40 | **0.52** | .500 | 85 | 按需 |
| libmem_knowledge_stats | 10 | 23 | 10-10 | 0.33 | **0.43** | .300 | 100 | 按需 |
| libmem_audit_recent | 6 | 23 | 10-10 | 0.20 | **0.26** | .500 | 71 | 按需 |
| libmem_extract | 5 | 23 | 10-10 | 0.17 | **0.22** | .000 | 90 | 按需（运维） |
| libmem_knowledge_reindex | 5 | 23 | 10-10 | 0.17 | **0.22** | .400 | 88 | 按需（运维） |
| libmem_export | 2 | 12 | 10-24 | 0.07 | **0.17** | .000 | 306 | 按需（**安全类，永不删**） |
| libmem_chain | 3 | 20 | 10-13 | 0.10 | **0.15** | .667 | 215 | 按需（**安全类，永不删**） |
| libmem_knowledge_read | 2 | 23 | 10-10 | 0.07 | **0.09** | .000 | 113 | 按需（与 knowledge_search 配套） |
| libmem_search_simple | 1 | 23 | 10-10 | 0.03 | **0.04** | .000 | 265 | **可删候选**（23 天 1 次；自己的描述就写「日常不要主动选这个」） |
| libmem_audit_verify | 0 | 23 | 10-10 | 0 | **0** | — | 81 | 按需（**安全类，永不删**） |
| libmem_catalog | 0 | **7** | **11-03** | 0 | **0** | — | 459 | **观察期**（新工具，数据不足） |
| libmem_citations | 0 | **7** | **11-03** | 0 | **0** | — | 383 | **观察期** |
| libmem_collocate | 0 | **7** | **11-03** | 0 | **0** | — | 500 | **观察期** |

> 唯一那次 `libmem_catalog` 调用（11-09 17:22）是我自己为了验证删除效果打的测试，返回 `unknown tool`，不算真实使用。

---

## 四、三组名单（修正版）

### 常用（4 个，默认加载，1500 token）
`libmem_search`、`libmem_drilldown`、`libmem_feedback`、`libmem_status`

### 按需（17 个，保留默认集，2870 token 量级）
`library`、`recent`、`state`、`knowledge_search`、`write`、`stats`、`knowledge_stats`、
`audit_recent`、`extract`、`knowledge_reindex`、`export`、`chain`、`knowledge_read`、`audit_verify`、
`catalog`、`citations`、`collocate`

> 安全类 4 个（`status` / `chain` / `export` / `audit_verify`）**永不进可删**。

### 可删候选（1 个，占 265 token）
`libmem_search_simple`

### 观察期（3 个，2026-11-17 复审）
`libmem_catalog`、`libmem_citations`、`libmem_collocate`
—— 若到 11-17 仍是 0 调用，再移出默认集（届时它们有 14 天数据、约 600 次装配）。

---

## 五、token 账（实测，不是推算）

| 阶段 | 工具数 | libmem 描述 token | 占全部工具 | 降幅 |
|---|---|---|---|---|
| 改前（16:40 实测） | 22 | 5977 | 32.8% | — |
| 第一版（误删 4 个，17:15） | 18 | 3650 | 23.0% | −38.9% |
| **修正版（现在，17:34）** | **21** | **4992** | **29.0%** | **−16.5%** |

省下的 985 token 来自两部分：`search_simple` 移出（约 255）+ **8 条描述瘦身**（约 730）。
描述瘦身清单：`search` 1187→746 字、`library` 308→216、`recent` 244→220、`feedback` 250→172、
`chain` 241→183、`state` 284→约 200、`export` 168→155、`write` 92→88。

---

## 六、验收：**第 1 条没达标，如实报**

| 面板要求 | 结果 | 说明 |
|---|---|---|
| 工具描述 token 下降 **≥30%** | ❌ **−16.5%** | 只有删掉那 3 个新工具才能到 −38.9%，但那违反「f=0≠可删」 |
| 30 题答对率下降 ≤2 点 | ⬜ 未测 | 本机没有这套题；建议改成 30 条**工具选择场景** |
| 平均调用轮数不增加 | ⬜ 待复算 | 基线已量：窗口内 648 轮 / 9589 次工具调用 = 14.8 次/轮 |

**要真正到 ≥30%，只有三条路：**

1. **等观察期（推荐）**：11-17 复审那 3 个新工具，若仍 0 调用 → 移出，降到 −38.9%；
2. **压缩它们的描述但不删**：这 3 个 0 调用的工具占了 1342 token 描述，压到各 ~150 token 可省约 700，
   总量约 4290 → **−28%**，仍差一点；再压 `search`/`library` 才够 30%；
3. **C 档懒加载**：不删任何工具，按触发词动态注入。省得最多（可到 −60%），
   但工具表一变就作废请求前缀缓存（`dsh-agent-loop` 的 `toolsChanged`），省下的可能赔进缓存重建。

---

## 七、已实施（2026-11-09）

| 改了什么 | 文件 | 回滚方式 |
|---|---|---|
| 加 `config.tools.{only,deny}` 开关 | `lib/config.js` | 数组清空即恢复 |
| 注册时按开关过滤（含本地 status） | `lib/tools.js:resolveToolSpecs` / `registerLibmemTools` | 同上 |
| 注册日志报**实际**个数（原来写死「14 个」） | `lib/index.js` | — |
| 面板 `toolCount` 用实际个数 | `lib/index.js` | — |
| `search_simple` 写进 `deny`（**仅此一个**） | `~/.dsh/profiles/desktop/cordis.patch.yml` | 把 `deny` 清成 `[]` |
| 8 条工具描述瘦身 | `lib/tools.js` | `git checkout lib/tools.js` |
| 自检不再写死工具名单 + 加开关断言 | `bin/verify-libmem.mjs` | — |

**生效方式**：插件随 profile patch 热重载自动重启（17:34，面板 `/libmem/status` 报 `tools=21`），不需要手动重启 DSH。
**能力一个没删**：Python 侧 31 个 bridge 方法全在（`/health` 仍报 `toolCount: 31`）。

**自检**：`node dsh-libmem/bin/verify-libmem.mjs --port 8768 --reuse` —— 6 项失败，但**没有一条落在本次改动的路径上**：
2 条断言过期（bridge 现在返回 `{ok,result,elapsedMs}` 信封，断言还要求裸数组）、1 条开局回忆注入、
3 条桌面端 `webserver/index-inject`（profile 已改用原生侧栏）。工具名单、开关、注销、面板计数全过。

---

## 八、下一步

1. **11-17 复审** `catalog` / `citations` / `collocate`：看这 10 天有没有被调用，再决定移出与否；
2. 建 **30 条工具选择场景**（给一句话术，看模型调没调对入口），补上验收第 2 条；
3. 跑一段新会话后用 `measure-live-prompt.mjs` + 转录复算平均调用轮数；
4. 结论并入 `LibMem-决定表.md` 后，本文件与 `LibMem-工具面板.md` 归档。

---

*产物脚本：`scratch/libmem-audit/{scan,scan2,scan3,tool-timeline,table-corrected,compare-tokens,measure-live-prompt}.mjs`；
原始数据：`scratch/libmem-audit/out/{summary,matrix,avail,nonentry,final3,table-corrected}.json|md`。*
