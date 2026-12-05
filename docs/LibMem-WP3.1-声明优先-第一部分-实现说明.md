# WP3.1 声明优先 · 第一部分实现说明（2026-12-04 晚）

> 依据：`docs/reports/WP3.1-外部问诊回复-声明优先-20261204.md`（千问 4 回复）+ 交付书 12-04 晚修订版。
> 一句话：**写入时抽状态声明（闭集 schema + 言语行为 + 原文接地），只从声明建边，无声明不出状态头。**
> 本文档只记录**第一部分（骨架 + 抽取器 + 机制断言 + 干跑校准）**；历史回灌与灰度不在本部分。

---

## 一、第一部分交付了什么

| 文件 | 内容 |
|---|---|
| `v2/services/B8_catalog/state_declarations.py` | 新表 `state_declarations` + `declaration_edges`；关闭集 schema、值域校验、言语行为枚举、原文接地守卫、机械建边、存量隔离 |
| `bin/libmem-decl-extract.py` | 对冷库**原始轮次**（user+assistant 全文，非摘要）调本地 4B 抽声明；默认干跑，`--apply` 才落表/建边；`--stats` 看现状 |
| `test/test-wp3-declarations.py` | **24/24** 机制断言（schema / 言语行为 / 接地 / 建边 / 隔离 / 干跑无副作用） |
| `v2/services/shared/features.py` | 新开关 `state_declarations`（默认 False；交付路径未接，先攒声明） |

### 1.1 表结构（只加，不改 memories）

`state_declarations`：`id / memory_id / object（受控词表规范名）/ object_key / attribute（闭集）/ value / value_type / speech_act / effective_time / content_path / char_start / char_end / source_turn / created_at`

`declaration_edges`：`id / old_decl_id / new_decl_id / object_key / attribute / old_value / new_value / basis(JSON) / created_at`

### 1.2 闭集 schema（照问诊回复 §三）

- **attribute**（10 个）：版本 / 数量 / 路径 / 开关 / 选型 / 阈值 / 调度 / 名称 / 状态 / 许可
- **value** 按属性值域校验：version（`v1.4.3`/`1.4`）、number_unit（`50 条`/`每 3 小时`→调度）、bool（开启/关闭）、path、selection、license、status_enum（启用/停用/进行中/已完成…）
- **object**：必须命中 `B8_catalog.authority.resolve`（受控词表）；不命中不落
- **speech_act**：declare / mutate / narrate / hypothesize / procedure；**只有 declare/mutate 落表**
- **原文接地守卫**（本部分新增）：source 原文里必须有一句同时出现「对象 + 值 + 状态标记（现在/当前/已/改为/推翻/启用…）」，否则不落。目的：挡掉「只是提到某个值」的误抽。

### 1.3 建边（机械，可复核）

同 object_key + 同 attribute、类型化值不同、时间先后、且**后条 speech_act=mutate** → 写一条 `declaration_edges`。
无声明即无边；不做语义判断、不事后改写句式。

### 1.4 存量隔离

`mark_legacy_unverified()`：给 `succession_v2` 加 `status` 列并全部标 `unverified`（只加不删，行数不变）。
交付侧 `state_header` 目前仍默认关，所以隔离不改变任何线上行为。

---

## 二、干跑校准结果（如实）

### 2.1 今天（12-04）10 轮开发对话

- 合格声明 **0 条**；被拒 18 条（主要是属性值域不符、对象不在词表、接地失败）。
- 结论：开发对话以叙述为主，抽不到状态声明**符合预期**（稀疏是真实基率），没有硬凑。

### 2.2 已知真换值日（11-06，43 轮）

模型**抽对了语义**：
- `重排模型.选型 = bge-reranker-v2-m3`（declare）
- `重排模型.选型 = Qwen3-Reranker-0.6B`（declare）

但全部被拒，原因两类（**都是下一部分要修的**）：
1. **受控词表缺词**：`重排模型`/`许可证`/`提示词策略`/`向量源` 等不在 vocab（当前 277 条，`authority.build_private` 干跑可新增 169 条）。
2. **言语行为分类不稳**：「上午定 Qwen3、下午推翻保留 bge」里的 bge 被标成 declare（应为 mutate）→ declare→declare 不建边。

### 2.3 结论

骨架与机械层成立；**抽取 precision 还没到可落表标准**。所以本部分**没有对生产写入任何声明**（全部干跑），开关保持关。

---

## 三、下一部分（按顺序）

1. **受控词表扩容**：跑 `authority.build_private`（169 条候选）——人工过一遍再落，之后 object 校验就能覆盖「重排模型/许可证」等真实对象。
2. **prompt v3**：把 11-06 的「推翻/不换/保留」样例加进去；要求 mutate 必须出现「从 A 改成 B / 推翻 / 换回 / 不再用」结构；declare 必须出现「现在/当前/已经」。
3. **正例校准**：在 11-06 这一天跑到「能抽出 2~3 条真声明且 speech_act 正确」为止；抽检单轮（n≥30 或全量）达标后才 `--apply`。
4. **新对话开始攒声明**：每天跑一次 `--apply`（回溯不许动），累积 2 周后看覆盖度 N。
5. 交付侧：`state_header` 只从 `state_declarations` 出（`succession_v2` 已隔离），无声明即无头；三臂/六红线照旧。

---

*本部分没改检索、没改写入链路、没动线上开关；全部新增文件 + 一个默认关开关。*


---

# 第二部分（2026-12-05）：词表扩容 + 接地迭代 + 种子声明落表

## 一、受控词表扩容（子代理完成，只加不删）

- `authority` 词表 **277 → 356 条**（private 241 → 320）；6 个领域词全部可 resolve：
  `重排模型 / 许可证 / 提示词策略 / 向量源 / 冷记忆策略 / 检索池`（别名 11/11 可回指）。
- 过程：`build_private` 候选 169 条 → 人工审保留 73、剔除 96（动宾/泛化/裸编号），手工补 6 条。
- 只加不删的机械证明：原 241 条逐条比对改动 0 条；`general.yaml` 哈希不变；备份在
  `backups/authority-20261205-145156/`。
- 端到端验证：`state_declarations.validate()` 对「重排模型.选型=bge」「许可证.许可=MIT」
  「提示词策略.版本=v6」等真实声明全部 PASS；「配置调整.状态」「不存在的对象」REJECT。

## 二、接地守卫迭代（v2 → v3.1）

- v2 要求「对象+值+标记」同句 → 11-06 真声明（Qwen3/bge）被漏（对象由上下文隐含）。
- v3：只要求「值+标记」同句，对象不强制。
- v3.1：值允许用核心 token（`bge-reranker-v2-m3` → `bge`、`Qwen3-Reranker-0.6B` → `Qwen3`），
  标记词扩充（选用/决定用/保留/改判/上调为…）。
- 结果：11-06 干跑从「0 条合格」到「3 条合格」（含 1 条噪声：`Qwen3-Reranker.选型=bge` 对象错位）。
- 结论：**4B 抽取可用但仍会串对象/属性，precision 不到落表标准**；自动抽取暂不落表。

## 三、种子声明（人工确认，已落生产新表）

自动抽取不稳，按外部问诊「已确认的 2~3 条转种子声明」，人工确认 5 条并落表：

| 声明 | 言语行为 | 依据 memory_id |
|---|---|---|
| 重排模型.选型 = Qwen3-Reranker-0.6B | declare | 195bedca6ede（11-06 上午） |
| 重排模型.选型 = bge-reranker-v2-m3 | mutate | 587a7caeda33（11-06 实测后保留 bge） |
| 提示词策略.版本 = v6 | mutate | a49d5c3b6068（10-01 v5→v6） |
| 许可证.许可 = MIT | mutate | 5701c44d2e25（10-24 PolyForm→MIT） |
| 向量源.选型 = 原文 | mutate | 4bb9a1bf3a7e（09-30 摘要→原文） |

- 工具：`bin/libmem-decl-seed.py`（证据指针自动定位；默认干跑）；落表后 **建边 1 条**：
  `重排模型.选型  Qwen3-Reranker-0.6B → bge-reranker-v2-m3`。
- 存量 `succession_v2` 的 1 条旧边已标 `unverified`（隔离、不删）。
- **依据可复核**：`bin/libmem-decl-verify.py` 逐条切片冷库原文 → `json.loads` → 反算 memory_id：
  **声明 5/5、边 basis 1/1 全部可复核**。
- 生产写入前已备份 `backups/libmem-before-decl-seeds-20261205-153516/`。

## 四、当前状态与下一步

- 现状：`state_declarations` 5 条（declare 1 / mutate 4）、`declaration_edges` 1 条；
  `state_declarations` 开关仍默认关，交付路径未接（无声明即无头尚未生效）。
- 自动抽取：仅干跑，**不落表**（precision 未达标）。
- 下一步：
  1. 补齐旧值声明（提示词 v5 / PolyForm / 摘要 三个旧值），让另外 3 个真换值也成边；
  2. 交付侧接声明（只对有声明依据的对象出状态头）+ 机械断言「无声明依据的状态头 = 0」；
  3. 单轮声明抽检（n≥30 或全量+区间）达标后，才把自动抽取接进日常写入。


---

# 第三部分（2026-12-05 下午）：标定集 + 4 轮机械迭代

## 一、建了标定集（子代理，零 LLM 判分）

- `bin/libmem-decl-calibrate.py`：4 正例（重排模型 Qwen3→bge、提炼模型 4B→9B、去重开关关闭）+ 4 负例
  （删 gguf、假设换 Kimi、回滚流程、V1.3/V1.4 测试），跑抽取器后按 schema/接地过滤，机械算 precision/recall。
- 基线（15:45 快照）：**precision 0%、recall 0%**（合格声明 1 条且是假的）；但原始层 recall 75%，
  说明 4B **语义抽得到**，卡在机械层（词表缺词、守卫太严、对象粒度）。

## 二、四轮迭代（每轮都跑标定）

| 版本 | 改动 | 标定结果 |
|---|---|---|
| v4 | 箭头值拒绝 / 历史转述守卫 / 对象后缀剥离 / 五类言语行为 prompt / 机械截断 3 条 | precision 50%、recall 25% |
| v5 | 选型/名称/许可值不许带空格句子；「推翻/不换/否决」机械升级为 mutate | precision 67%、recall 25% |
| v6 | 表格行守卫（`\| 1 \| 许可证从 PolyForm 改为 MIT \|` 不再算声明）；标记补「结论/选定」；许可证→许可属性归一 | 真实管线 11-06 只出 **1 条：重排模型.选型=bge [mutate]（对）**，假 MIT 消失 |

## 三、结论（诚实版）

- **自动抽取可以做到「不造假」，但召回很低**：11-06 已知 4 条真声明只抓到 1 条（bge 改判），
  Qwen3/提炼模型/去重开关都漏（词表缺词 `提炼模型`、对象粒度、4B 输出不稳定）。
- 按外部问诊「少而准」原则，自动抽取**继续只干跑、不落表**；生产仍用人工种子（5 条声明/1 条边）。
- 标定集与脚本留下，以后换 9B/云端做抽取时可直接复跑对比（命令见报告）。
- 剩余门槛：声明 precision ≥90% 且 n≥30（单轮抽检）才允许接入日常写入。

## 四、下一步

1. 补 3 个旧值声明（提示词 v5 / PolyForm / 摘要），让另外 3 条 mutate 也成边；
2. 交付侧接声明：只对有声明依据的对象出状态头 + 机械断言「无声明依据的状态头 = 0」；
3. 抽取换 9B 或云端离线批量再标定（4B 能力上限已探明）。


---

# 第四部分（2026-12-05 傍晚）：补旧值 + 交付接声明 + 云端历史声明（沙箱）

## 一、补旧值声明（生产新表，人工确认）

新增 1 条旧值：`许可证.许可 = PolyForm [declare]`（05-07 开源协议更新为 PolyForm）。
现在生产：**声明 6 条 / 边 2 条**（重排模型 Qwen3→bge、许可证 PolyForm→MIT），依据可复核 6/6。
（提示词 v5、向量源=摘要 找不到明确的旧值记忆，暂不补。）

## 二、交付接声明（开关默认关）

`state_header.py` 新增 `_declaration_candidates()`：命中条目是某条边的旧/新声明证据时，
状态头说清「现行值 + 起效时间 + 作废旧值 + 原文指针」；**没有声明依据 → 不出状态头**。
开关：`features.state_declarations`（默认 False）。开时优先走声明路径，不再走旧 work 键/v2 边。
测试 `test/test-wp3-decl-delivery.py` **13/13**：现行/作废/指针/无声明不出头/开关关不走新路径。
线上默认关 → 交付与现在逐字一致。

## 三、云端历史声明（沙箱，不进生产）

- 试点（子代理/云端，11-06 43 轮）：抽出 **20 条**（declare 7 + mutate 7 + narrate 4 + hypothesize 2），
  4 个已知事件抓到 3 个（第 4 个不在当天），证据引文逐字可校验。
- 校验合并工具 `bin/libmem-decl-cloud-merge.py`：evidence_quote 必须逐字命中冷库原文 + schema + 接地；
  结果写沙箱 `scratch/libmem-wp/decl-cloud/`（含 `cloud-declarations.db` 与 `sandbox-header.db`），**不碰生产**。
- 试点合并：通过 7/20，沙箱内 3 条边（重排模型 Qwen3→bge / Qwen3→bge-reranker / 默认条数 3→20）；
  拒绝主要是：云端把总结句标成 narrate、状态值太口语、对象不在词表。
- 云端批处理：近期 17 天已派 4 个云端子代理并行抽取（后台任务），完成后同样只进沙箱，人工复核后再谈入库。

## 四、下一部分

1. 云端批次完成后合并 + 人工抽检（单轮可判：看 evidence_quote 是否支持声明）；
2. 把高置信云端声明（含新对象：提炼模型/默认条数/去重开关/日期过滤）人工确认后转种子；
3. 交付开关灰度前：跑「无声明依据的状态头 = 0」全量断言 + 三臂/六红线。


---

# 第五部分（2026-12-05）：云端历史声明第一批（沙箱）

## 一、跑了什么

5 个云端子代理（1 试点 + 4 批并行）读冷库**原始轮次**，覆盖 **17 天**（11-06、11-15、11-16、11-21、11-22、
11-25~11-30、12-01、12-02、12-04、12-05），共产出 **178 条**原始声明条目（declare/mutate 为主，
另含 narrate/hypothesize 对照样本），每条带逐字 evidence_quote。

## 二、合并校验（零 LLM）

`bin/libmem-decl-cloud-merge.py`：evidence_quote 必须逐字命中冷库原文 + schema + 接地 + 去重。
结果：**通过 18 条、拒绝 160 条**；拒绝原因：对象不在词表 44、原文不接地 34、非声明（narrate/hypo）31、
状态值太口语 23、版本/数量/开关值域 20+。

沙箱产出（`scratch/libmem-wp/decl-cloud/`，**未进生产**）：
- `cloud-declarations.db`：178 条原始 + 18 条合格（带拒绝原因）
- `sandbox-header.db`：18 条声明 → **3 条边**：重排模型 Qwen3→bge / bge→bge-reranker-v2-m3 /
  默认条数 3→20（另有 4 条同值跳过）

## 三、又补了词表和值域

根据云端抽出的对象补了 16 个受控词（评测服务/扩窗开关/云端接口/判分器/倒排索引/本地模型/版本号/
沿革表/检索池大小/热层阈值/受控词表/角色版本/时间闸门/出处标记/编目卡/记忆开关）；
数量单位补 行/词/位/分/点；接地守卫做约数清洗（「约 250 条」→「250 条」）。

## 四、当前结论与下一步

- **云端能抽**：已知事件（Qwen3→bge、提炼模型 9B、默认条数 3→20、去重关闭）大多抽到，
  证据引文可逐字复核；质量明显高于 4B。
- **卡点仍是受控词表与口语值**：44 条未知对象、23 条口语状态值。下一步按出现频次继续扩词表
  （只加不删），再把高置信声明人工确认后转种子。
- **生产零污染**：生产声明 6 条/边 2 条不变；交付开关 `state_declarations` 默认关。
- 历史全量（55 天，1099 轮）还没跑完；本批是近期 17 天。下一步按同样流程跑剩余 38 天，仍只进沙箱。
