# CHANGELOG

本文件记录 dsh-libmem 的版本变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

## [1.5.1] - 2026-12-10

### 新增

- **知识库层**：原文进库存 `knowledge_docs` / `knowledge_chunks`，再建 `knowledge_fts`（FTS5 trigram）与
  `knowledge_embeddings`（bge-m3）。原文件一个字节不动，仍在 `v2/data/knowledge/`。
  本机实测：158 个文件 → **152 条款目**（6 份同内容副本按 hash 合并）→ **1273 段正文**，FTS 1273、向量 1273。
- **知识库页面（第 5 页）**：KPI / 分类筛选 / 文件卡 / 打开原文（正文取自库内）/ 预检 + 入库；
  写动作默认 dry-run，旧进程画"接口未挂载"空态。
- **4 个新工具**：`knowledge_docs` / `knowledge_retrieve` / `knowledge_import` / `knowledge_rebuild`（工具面 37 → **41**）。
- **facts 属性护栏**（`features.facts_attr_guard`，**默认关**）：过滤「已完成 / 约 1.5 秒/次 / 方案C」这类形态不对的值，
  减少假沿革；单测 96 项；开启需改配置并**重启桥**。

### 修复

- **知识库多词检索**：原来要求所有词同时出现（AND），合理查询会误报"未找到"；现在先 AND、0 命中再 OR 兜底，
  返回里标 `route.fts_how = "fts-or"`；真没匹配时仍明确返回"未找到"（自检 23/23）。
- 版本号统一到 `1.5.1`（`package.json` / `VERSION` / 桥自报，三处同源）。

### 文档

- README 重写为 1.5.1 版本（旧版保留为 [README-1.4.md](./README-1.4.md)）；新增 [RELEASE-1.5.1.md](./RELEASE-1.5.1.md)。
- 知识库报告补生产安装结果（备份路径、库体积、检索实测、回滚步骤）。

### 发布说明

- 脱敏发布：仓库不含 `v2/data/`、备份、日志、私版词表；`v2/config.yaml` 的 `api_key` 是占位符，不是真实 Key。

## [1.5.0-alpha] - 2026-12-10

### 修复（1.5 实验台端到端验收的阻断项）
- **`scope` 在接口面缺失**：`memory_index_status` 新增 `scope:{current,legacy,unknown}`
  三态分布；`memory_index_entry` 每条返回 `scope`；页面 `/libmem/search` 不再把
  `header` 整段剥掉（透传 `scope` 与 `header`），顶层 `scope` 也随 `memory_search`
  一起抬出来。数据层本来就有 scope，缺的是交付层。
- **scope 兜底与部署路径耦合**：`scope_for_path()` 从「不含 `dsh-libmem` 就返回空串」
  改成显式三态（含 `shufang-os` → `legacy`；含 `dsh-libmem` → `current`；其他 →
  `unknown`）。新写入写 `unknown` 而不是 NULL/空串；UPSERT 时 `unknown` 不覆盖
  已知的 current/legacy。
- **`chain_check` 读错库**：三层路径改为跟随 `SHUFANG_DATA_DIR` / `config.yaml`，
  不再硬编码 `<repo>/v2/data`；返回值新增 `paths` 段（读数对不上先看它），
  索引库不存在时明确报错而不是静默建空库。
- **版本号统一**：`package.json` / `VERSION` / `SERVICE_VERSION` / 页头 / 桥
  统一到 `1.5.0-alpha`（仍只改仓库，生产未覆盖）。

### 文档
- **删掉「5 秒热加载」说法**：`features:` 开关读的是**进程启动时的配置快照**，
  改 `config.yaml` 必须重启桥才生效（实测：同一份配置，重启前新写入 0 条 facts，
  重启后 5 条）。README 与代码注释统一改为「改开关必须重启桥」。

## [1.4.6] - 2026-12-04

### 修复
- **插件在 DSH 里整个不挂载（根因）**：1.4.5 改版本号时 `package.json` 被写成
  UTF-8 with BOM，Node `JSON.parse` 不认 BOM → 宿主读不到 bundle 清单，插件与桥
  （8768）都不起。已去 BOM（功能代码零改动），并加自检：`verify-libmem` 现在检查
  「无 BOM / 合法 JSON / dsh.bundle.patch 文件存在」三项，防复发。
- **停摆期记忆补漏**：12-02 15:55 → 12-04 17:19 停摆期间逐轮比对，补写 4 轮
  （会话结束最后一轮没释放配对）；其余轮次经内容去重确认早已在冷库。补漏后
  memories 1473→1477（补漏 4 + 提炼并发），孤儿索引 46 / 重复摘要 5 均为补漏前既有、未变化。

### 新增（默认关，等灰度）
- **WP3.2 读路径状态头 + 依据指针**：`memory_search` / `memory_state` 可附
  「现行/已作废 + 生效日期 + 依据指针（memory_id/content_path/char_start/char_end/600 字片段）」。
  开关 `features.state_header` 默认 False；关时交付与 1.4.5 逐字一致；T +17%（≤20%）。
  工作键未修（WP3.1）前不许开。
- **WP3.1 工具（只读）**：`bin/libmem-workkey-review.py`（沿革边人工复核表）、
  `bin/libmem-workkey-extract.py`（本地模型辅助抽三元组）、
  `bin/libmem-workkey-edges.py`（四条规则合成候选边）。
- **WP2 人工抽检工具**：`bin/libmem-repeat-review.py`（重复交代误报率抽检 + 复算）。
- **WP3.1 写表**：`succession_v2` 表 + `bin/libmem-workkey-apply.py`（四条判据校验、幂等、
  不碰旧 `succession`）；已写入 1 条真换值边（用户授权按模型初判执行、未逐条复核；13/13 机制断言）。
- **WP3.3 读路径接 v2**：`features.workkey_v2` 开时 `state_header` 直接读 `succession_v2`
  （命中才出段、不退回旧假沿革），默认关；`memory_state` 同口径接入；16/16 机制断言。
- **WP3.3 沙箱三臂（复核修正版）**：12 题×3 轮；A 控制组假状态 9/9→0/9、真换值题 A=O=3/3；
  **复核 P0**：Electron 唯一一条 v2 边是假换值，已撤回（`succession_v2` 剩 1 条）；
  报告 `docs/reports/WP3.3-三臂-20261204.md`；**未过六红线，不灰度**。
- **遗留清理（数据）**：删 46 条孤儿索引 + 5 条重复摘要（删前有备份），`chain_check` 归零。

### 文档
- `docs/LibMem-三项交付书-进度-20261204.md`（WP1/WP2/WP3 逐条状态）
- `docs/LibMem-WP3.2-状态头-实现说明.md`（含独立复核 P0=0 / P1×2 已修）
- `docs/reports/补漏记录-20261204.md`

## [1.4.5] · 2026-12-04

> **主题：产品健康层度量 —— 把 CHARTER 的三个真指标变成每周可复跑的数。**
> 只采集、不干预；与尺子 v2 主成绩并列报、不相加；只读库、零 LLM。

### 新增

- **`bin/libmem-metrics.py`**：三数（重复交代率 / 矛盾率双口径 / 找回成本）+ 分子分母 +
  Wilson 区间 + 口径注脚；`--days/--json/--out`；连接级 `PRAGMA query_only=ON`，永不写库。
- **`bin/libmem-weekly-report.py`**：调 metrics 产 markdown 周报到 `docs/reports/`，
  含与上一份周报的对比、样本量、「只采集不干预」说明；报告脱敏（只有数字与口径）。
- **`docs/LibMem-产品度量-口径.md`**：单一口径唯一出处（定义 / 分子 / 分母 / 数据来源 /
  频率 / 样本规则 / 已知局限），脚本输出键与文档标题一一对应。
- **`docs/LibMem-WP2-验收-20261204.md`** + 首份周报 `docs/reports/LibMem-周报-20261204.md`。
- **`test/test-wp2-metrics.py`**：6 组机制断言（空库/极小样本/找回成本/审计动作/只读/口径一致）。

### 修改（只加不改）

- `v2/services/B7_audit/audit.py`：`ACTIONS` 加入 `repeat_tell`（重复交代检测事件），
  原有 5 个动作、`log()`、hash 语义逐字未动。

### 基线（30 天，生产库只读实测）

- 重复交代率 **5.9%**（27/461，区间 [4.1%, 8.4%]）
- 矛盾率 · 原始 **94.1%**（8892/9448）｜假链 **85.0%**（34/40）——**双口径，不报单一数**
- 找回成本 **3.94 轮 / 0.45 秒**（工具链口径，真人/评测流量暂时分不开）

### 已知缺口

- repeat 检测误报率需人工抽检 ≥30 条（未做）；
- `repeat_tell` 只进审计白名单，检测尚未接线（当前重复率用 memories 规则回算）；
- 周报未做定时；找回终点只有 drilldown L3（`feedback(adopted)` 未接线）。

---

## [1.4.4] · 2026-12-04

> **主题：写入侧完整性 —— `header.db` 定位为「可重建的派生缓存」，提炼批次不再可能半批覆盖。**
> 12-02 事故：回填 995 条，一次自动提炼用温层空值冲掉 950 条（→45）。1.4.3 只保护了
> `session_id` 一列；本版把「空值不覆盖」扩到全部内容列，并把提炼批次变成 staging 整批提交。
> **检索/交付路径未改**，读行为与 1.4.3 逐字一致（卷 A 同数据 A/B Δ 0.0pp）。

### 新增

- **`features.empty_guard`（默认开）**：`_MEMORY_UPSERT_SQL` 由单一常量改为按开关生成的两种形态。
  文本列 `COALESCE(NULLIF(TRIM(excluded.x),''), memories.x)`；JSON 列把 `''/[]/null` 视为空；
  数值列把 `NULL/<=0` 视为空。**只保护"不丢"一侧**：库里空、新值非空照常写入。
- **`features.extract_staging`（默认开）+ `extract_staging` 表**：提炼批次先落 staging →
  按 `extract_protocol.yaml` 校验 → 单事务整批 commit；中途失败整批 ROLLBACK，标 `failed` 留证据。
  FTS / 原文索引在 commit **之后**补，失败只记账、不回滚已提交记忆。
- **`bin/libmem-rebuild.py`**：一条命令重建派生层（`raw_rebuild` + `warm_indexer.index_warm`），
  默认 dry-run；重建后逐项比对行数与三个非空率，下降即报红。
- **`bin/w1-sample.py`**：W1 抓取率抽样标注表生成 + 复算（含 Wilson 区间），供人工过一遍。
  2026-12-04 同日加 **`--html` 网页标注页**（逐题流程）：先看判据 → 一题一条 →
  ① 选「这条对话里有什么」（寒暄/纯指令/事实/决定/偏好/拿不准，**具体类别，不用抽象说该抓不该抓**）
  → ② 只有事实/决定/偏好这三类才点「摘要对得上吗」（对得上/缺关键/对不上）→ 自动跳下一题。
  **原文全文展示、全文导出**（CSV 追加 `用户原文(全文)` / `助手原文(全文)` 两列，不再截 500 字）；
  「保存到文件夹」由浏览器建 `W1-标注-<时间>/`，写 `answers.json` + 已填 CSV + 说明；
  `--score` 直接支持读那个文件夹（也兼容 CSV / JSON），并输出类别分布。
- **`bin/write-copy-patch-1.4.4.json`**：把 11-25 口水词策略（pairing.js）与 12-01/12-02
  总开关、session_id 透传（index.js）三处**此前未登记**的写侧改动冻结成行级补丁。

### 修复

- **`time_bucket` 不再缺省猜成"当前月"**：原 `m.get("time_bucket") or 当前月` 会让缺字段的
  提炼把历史分桶（如 2026-04）改成 2026-12；现在按 `source_date` 推，推不出就给 NULL，
  由 empty_guard 对已存在行保留旧值。
- **`verify-libmem.mjs --check-copy` 恢复全绿**：pairing.js / index.js 走行级补丁比对
  （行尾统一后再比，避免 CRLF 噪声淹掉真漂移）。自 12-01 起的长期红是**登记缺失**，不是代码问题。

### 验证（沙箱副本，不碰生产库）

- 空值批次注入 50 条真实记忆 × 8 字段 → 非空保持率 **100%（347/347）**。
- staging 中途失败 → 半批残留 **0 条**，批次标 `failed=3`。
- 全量重建 1450→1450 行，session_id/source_date/summary 非空率不降，耗时 **25.8s**。
- W2 **99.66%** / W3 **98.34%**；检索 P95 **300ms**；卷 A 同数据 A/B **74.2% vs 74.2%（Δ0）**。
- **W1 抓取率（12-04 人工标 50 条）= 35/35 = 100%，Wilson 区间 [90.1%, 100%]，过闸门（≥90%）**；
  该抓 35 / 不该抓 15；该抓的 35 条全部「对得上」（抓到 35、部分 0、没抓到 0）。
- **漏抓补测**（同日）：从 51 条「无温层条目」里抽 20 条，AI 初判 7 条该抓未抓（35%，区间 [18%,57%]）→
  合并估算 **W1 ≈ 98.9%（97.2%~99.6%）**，仍过闸门；3 条漏抓明细见 `docs/LibMem-WP1-验收-20261204.md` §9.1。
- 单测：`test/test-wp1-empty-guard.py`、`test/test-wp1-staging.py` 各 4 条断言全过；
  既有 `memory-switch` / `canary-inject` / `test-cross-card` 全过。

### 未完成 / 待用户

- **7 天生产观察**需桥上线后开始，口径见交付书 WP1 §1.3 #7。
- W1 补充轮（可选）：专门抽「没有温层条目」的历史记录标注，直接测漏抓率（本次随机样本没抽到漏抓案例）。

---

## [1.4.3] · 2026-12-02

> **主题：`session_id` 从「事后回填」变成「写入即带」，并且不会被覆盖。**
> 1.4.2 的坑：冷库/库里的 session_id 是回填工具补上的，但 ① 新写入的行不带；
> ② B3 的 UPSERT 会用温层的空值把它冲掉 —— 实测一次 `memory_extract`
> （生产自身冷库轮询也会触发）就能清空上千条。本版两头都堵住，并让"漏了"可见。

### 新增

- **`/health` 增加 `sessionIdCoverage`**：`{total, empty, recent7, recent7Empty, ratio}` ——
  全库缺 `session_id` 的条数 + 最近 7 天新增里缺多少（30s 缓存，不拖慢就绪探针）。
- **启动自检（极轻）**：桥启动时只数"近 24h 新增且缺 `session_id`"的行，有就
  **打一条告警日志**；不做全量扫描、**不自动改库**（不新增任何定时任务）。

### 修复

- **写入即带 `session_id`**：`vault.write()` 新增 `sessionId` 入参，行里写 `session_id`
  键；`index.record()` 透传 `pair.meta.sessionId`；`poller.emit()` 用
  `sessionKeyOf(artifact)`（artifact 目录名，与回填工具同口径）覆盖进去。
  取不到写 `null`，**不编造**（`'unknown'` 是回填标签，不是 id）。
- **温层透传**：`warm_extractor` 把冷库行的 `session_id` 写进温层 jsonl；
  `warm_indexer`/`bulk_insert` 原样落库。
- **重提炼不再冲掉库里已有值**：`_MEMORY_UPSERT_SQL` 的 `session_id` 改为
  `COALESCE(NULLIF(excluded.session_id,''), memories.session_id)` ——
  温层有值才覆盖，温层空/NULL 保留库里值。
- **`bin/verify-libmem.mjs` 的副本比对**：`vault.js`/`poller.js` 不再要求与上游
  逐字节一致，而是"上游 + `bin/v143-copy-patch.json` 这份**已声明**的行级补丁"；
  多改一行仍会失败（抓的是"未文档化的漂移"，不是"禁止改动"）。

### 工具（lab 一次性，不随包发布）

- `tools/warm-sessionid-backfill.py`：按 `ref` 从冷库把 `session_id` 补进历史温层行
  （1000/1000，不调模型、幂等）。
- `tools/verify-warm-sessionid.py` / `tools/verify-warm-to-db.py` / `tools/test-write-sessionid.mjs`：
  验收②③①的可复跑脚本。

## [1.4.1] · 2026-12-01

> **主题：记忆条目台账化。** 二级菜单新增第 6 页「条目」：按日期分组、可按会话段翻、
> 每条一个删除按钮。删除是**跨五层真删**（冷库原文 / 温层 / 索引 / 分段 / 向量缓存）——
> 只删索引不删源，下一次提炼会把它原样建回来。

### 新增

- **记忆总开关**（顶栏「记忆 开 / 关」，设置页也有一个开关）：关掉之后
  **不自动检索、不写入冷库** —— 这一轮对话不会被记住。状态**持久**（根目录
  `memory-switch.json`），重启后仍是关闭；原来的档位记在 `savedMode`，打开时回到它。
  - 只停"**自动**"。工具（`libmem_search` / `memory_entries` / `memory_delete` …）
    照常可用 —— 否则面板自己的「条目」页和删除按钮当场瘫掉；"手动查一次"也不是
    用户说的"不检索"。
  - 关掉时**连记忆纪律提示词段一起停**（不贴块却教模型"先读块"是自相矛盾）。
  - 暂停期间手动切档位 = 明确要记忆干活 → 顺带把总开关打开（避免"档位写着 smart、
    实际还在暂停"）。
  - 写入侧：暂停时 `record()` 直接丢弃这一轮并返回成功（不让 poller 攒着回放 ——
    用户要的是"别记"，不是"先存着"），丢弃次数落在写入状态 `pausedSkips`。
- **「条目」页**（第 6 页）：日期区间（近 7 天 / 近 30 天 / 全部）+ 摘要关键词过滤；
  每条显示创建时间（本地 HH:MM）、任务类型、类目、所属会话段、memory_id。
- **「按会话」视图**：用 `segments.db` 的 `semantic_v4` 分段（788 段，覆盖 9-21 之后），
  点一段列出该段全部条目。⚠️ **不是** DSH 会话 ID —— `memories.session_id` 至今全空，
  要真会话得先在写入侧加字段并从会话日志回填。
- **跨层删除** `memory_delete`：冷库原文行 → 温层行（`file_lock` + 原子写）→ header.db
  （memories / 两张 FTS / 原文 meta / items / descriptions / mem_terms / citations /
  succession）→ segments.db（分段成员 + 段内向量）→ embed_cache。返回每层删了几行，
  并写一条 B7 `delete` 审计。
- 新接口：`GET /libmem/entries`、`GET /libmem/sessions`；`POST /libmem/action` 新增
  `delete_entry`（`delete_source` 默认 `true`）。

### 说明

- 4~8 月那批是 v1 迁来的行，冷库里没有对应原文 —— 删除只删记忆层，返回的 `warnings`
  里会写明，不会谎报"原文已删"。
- 界面确认框会写明"不可恢复"；确认在界面做（`window.confirm`），工具层直调**不再**二次确认。
- 冒烟：`scratch/ui_smoke.mjs`（最小 React 替身渲染真数据）+ 删除链路在 `data` 副本里
  验过 6 层全清（`scratch/delete_probe.py`）。

## [1.4.0] · 2026-11-30

> **主题：检索默认全查。** 旧的「先判这句话该不该查」闸门按规范 S4 作废，改成
> **任何输入都先检索，`classify` 只决定交付形态**；同批交付宽读预算封顶与状态头绑定。
> **注入去重随本版提供，但默认关**：2026-11-30 补上「上下文前提」后同卷重测为
> **中性**（Δ +3.48pp，CI 含 0）；接线时必须传 `retained_context_ids`（见「前提修正记录」）。

### 新增

- **默认全查**（`recall.always_query`，默认 `true`）：任何输入都先检索；`classify` 只选交付形态 ——
  显式回忆（E 词表命中）→ 宽读整段会话；其余（原 Q/C 档）→ top-15 检索注入（空文本 / 闲聊也查）。
  硬边界保留：`enabled=false` / `mode=off` / 斜杠命令 / 用户明说「不要查记忆」仍跳过。
- **三段式交付**（`recall.delivery`）：`explicit_wide`（E 档宽读，默认 `true`）、
  `question_check`（Q 档检索，默认 `true`）、`wide_max_chars`（宽读工具 `max_chars`，默认 12 万）、
  `wide_hard_cap`（`0` = 不截断；`>0` 按时间倒序保留最近 N 字并在块头注明）。
- **宽读预算**（`recall.wide_budget_per_session`，默认 `2`）：同一会话宽读最多 2 次；
  超限行为由 `recall.wide_budget_exhausted_action` 决定 —— `fallback_top15`（默认，静默降级为 top-15，
  材料照给、「不能更差」）或 `ask_user`（不自动宽读，注入「是否允许」提示让模型先问用户）。
  预算只在宽读**成功**时扣，失败回退不扣。
- **注入去重（默认关，带上下文前提）**：`recall.dedupe_injected` 默认 **`false`**；
  配套新增 `recall.dedupe_requires_context` 默认 **`true`**（安全默认）。
  去重只在「上一轮注入的内容**仍在上下文里**」时才允许跳过 —— 调用方每轮通过
  `note(session, event, { retained_context_ids })`（或 `session.retained_context_ids`）给出仍在上下文里的
  `memory_id` 集合，**只有 `id ∈ 集合` 才去掉，集合外照常注入**；拿不到集合就**一条都不删**。
  shadow 记两个数：`dedupe_dropped`（真去掉的）与 `dedupe_skipped_no_context`（因无上下文而没去重的）。
  旧的「本会话注入过就删」退到 `dedupe_requires_context=false`，**仅用于对照实验**。
- **状态头绑定**（`recall.require_status_header`，默认 `true`）：`always_query=true` 与
  `require_status_header=false` 属非法组合 —— 构造时**打印明确警告并强制回退 `always_query=false`**
  （选回退不选抛错：插件构造失败会把整条自动回忆弄挂）。材料含 `[现行|CURRENT]` / `[已作废|SUPERSEDED]`
  时原样保留，注入块头加「照念新旧值+时间」指令；疑似新旧值冲突但无状态头 → 打 `header_missing`
  标记并记录（要求先问用户、不猜现值）。
- **shadow 诊断**：每轮至少记录 `{wide_used, wide_remaining, budget_exhausted, dedupe_dropped}`，
  **只报分布、不报准确率**（防自欺）；同轮最多一次有效检索。
- **`lib/classify.js`**：E / Q / C 分类规则（纯函数，无外部依赖），`lib/recall.js` 通过相对路径引用。

### 前提修正记录（为什么「注入去重」默认关）

**① 旧口径（缺前提，结论错误）**：2026-11-30 同卷 240 题，「1.4 真管线（去重开）」vs「1.3 式 top-15」：

| 臂 | 配置 | 得分 |
|---|---|---|
| A（1.3 式） | `always_query=false`，旧三段式 top-15 | **53.76%** |
| B（1.4 真管线） | `always_query=true` + `dedupe_injected=true`（旧「注入过就删」） | **48.01%** |

Δ −5.75pp，CI [−11.99, −0.42]。**但这是错误口径**：去重共删 1213 条、材料 2267→1423 字，
而离线题只看到本题材料、看不到上一轮注入的上下文 —— 删掉的正是独立题需要的信息。
「注入过」不等于「内容还在上下文里」，所以这个负结果**不是去重本身的**。

**② 补前提后重测（正确口径，中性）**：新增 `dedupe_requires_context`（默认 true）+ 运行期
`retained_context_ids`，只有 `id ∈ retained_context_ids` 才允许跳过，拿不到就一条不删。
同卷 60 题重测：

| 臂 | 配置 | 得分 |
|---|---|---|
| A（1.3 式） | 旧三段式 top-15 | **53.86%** |
| B（去重 + 上下文前提） | `dedupe_injected=true` + `dedupe_requires_context=true` | **57.34%** |

**Δ +3.48pp，CI [−1.82, +8.16]（含 0，属中性）**；加权到 240 题 = **54.63**（原 53.76）。

**③ 结论**：`dedupe_injected` **默认 `false`** 是保守选择（去重省材料、非必要不默认改行为）；
接线层每轮必须传 `retained_context_ids` 才能打开去重，**拿不准就传 null / 不传 = 一条都不去重**。
旧的全量去重（`dedupe_requires_context=false`）只留给对照实验，**不要上生产**。

### 实验台（默认关，随本版进仓但不参与默认路径）

- **原文索引 / 断崖兜底**（`recall.features.wide_read_fallback=false`）：普通检索不可靠时改读整段会话；
  预算 3000 字、覆盖率阈值 0.2 可配。默认关，打开才生效，行为与打开前逐字一致。
- 近重复去重（`dedupe_near`，生产阈值 0.9）**本批不改代码**，待同批 A/B 复验（论文另一口径 −10.6 点）。

### 兼容与回滚

- **旧配置缺键 = 1.4 默认形态**：schema 补默认值，`lib/recall.js` 的 `resolveQueryPolicy()` 再兜一层；
  不用改配置就有新行为，误删键也不会让插件起不来。
- **一条配置回退**：`recall.always_query: false` → 恢复 1.3.x 旧三段式（E 宽读 / Q 检索 / C 不查），
  注入与 1.3 逐字一致，可直接做 A/B。
- **只想去掉宽读、保留全查**：`recall.delivery.explicit_wide: false` → E 档退化为 top-15。
- **想开注入去重**：`recall.dedupe_injected: true`，且**必须**在注入层每轮传
  `retained_context_ids`（拿不到/拿不准传 `null` → 一条都不去重）；`dedupe_requires_context`
  保持默认 `true`（安全前提）。只做离线对照时才可设 `false` 回到旧全量去重。
- **代码级回退**：备份目录 `backups/v14-release-<时间戳>/`（含 `lib/`、`package.json`、`README.md`、
  `CHANGELOG.md`）或 `git revert` 本次提交。
- ⚠️ 行为提示：`always_query=true` 时 `recall.mode` 的 `strict` / `smart` / `eager` 三档**不再影响
  是否自动检索**（全查对所有输入生效），只剩 `off` 与硬边界生效；保留字段仅为兼容旧配置。

### 实测与验收

- 九条验收 **9/9 PASS**、单测 **52/52**（实验台 `scratch/v1.4-test/lab-tier/`；全程 mock，
  不连生产服务、不启停生产桥）：全查 / 宽读预算 / 超限行为 / 状态头绑定 / 无并发 /
  开关回退（Q 档 20/20 与生产 1.3 逐字一致，diff=0）/ 单测 / shadow 分布。
- 去重前提（2026-11-30）：`dedupe_requires_context` 的 4 条分支（拿到集合只删集合内 / 空集合一条不删 /
  拿不到 + 需上下文 → 一条不删并记 `dedupe_skipped_no_context` / `false` → 旧全量去重）由
  `scratch/v1.4-test/lab-tier` 验收脚本覆盖；发布版另跑本地冒烟（见发布记录 40）。
- 1.3.x 期间遗留的未提交改动（工具面减重、交付分诊、知识库索引、发布文档等）随本版一并入库；
  生产桥与 `v2/data/` 未动。

## [1.3.2-preview] · 2026-11-09

> **主题：工具面减重 —— 22 个工具的描述占掉 prompt 里 32.8% 的工具预算（5977 / 18203 token）。
> 本版只做「移出默认集 + 描述瘦身」，**不删能力、不动 bridge**。**

### 新增

- **工具子集开关** `config.tools.{only,deny}`（`lib/config.js` + `lib/tools.js:resolveToolSpecs`）。
  写进 `deny` 的工具**不再注册** → 描述不进 system prompt；Python 侧 31 个 bridge 方法一个不动，
  内部逻辑（自动回忆、catalog 合成）照常可用。取值写后缀（`catalog`）或全名（`libmem_catalog`）都认。
  **回滚 = 把 `deny` 清空**，不用改代码。
- **注册日志带实际数量**：`工具面已注册：前缀 libmem_（21 个；按 config.tools 裁掉 1 个：…）`
  —— 原先写死「14 个」，与实际 22 个不符，少工具时不吭声最难查。
- **自检不再写死工具名单**：`bin/verify-libmem.mjs` 的 `expectedNames` 改为从 `TOOL_SPECS` 推导，
  并新增 `only` / `deny` 两个纯函数断言（原来写死的 16 个名字早已过期，那条断言等于关掉了自检）。

### 变更（默认 profile 已启用）

- 移出默认集 **1 个**：`libmem_search_simple`（23 天 / 356 次装配 / 1 次调用，是 `search` 的裸壳，
  它自己的描述就写「日常不要主动选这个」）。
  > ⚠️ **修正记录**：本版初稿曾同时移出 `catalog` / `citations` / `collocate`，**已撤回**。
  > 原因：第一版把「可用天数」按会话创建时间算，老会话续用会把新工具记成「早就存在」。
  > 改用 `request/header` 自身时间后可见，这三个工具 **2026-11-03 才上线（7 天、290 次装配）**，
  > 0 调用不足以判死 —— 面板红线第 5 条「f=0 不等于可删」。观察期到 2026-11-17 再复审。
- 瘦身 8 条工具描述（信息量不降，只压措辞）：`search` 1187→746 字、`library` 308→216、
  `recent` 244→220、`feedback` 250→172、`chain` 241→183、`state` 284→约 200、
  `export` 168→155、`write` 92→88，以及 `knowledge_search` 的参数说明。
- 合计：**真实 prompt 实测 5977 → 4992 token（−16.5%）**，占全部工具描述比例 32.8% → 29.0%；
  工具数 22 → 21。**没达到面板要求的 ≥30%**——只有删掉那 3 个新工具才能到 −38.9%，
  而那正是本节要避免的事。要达标请等 11-17 复审或改做懒加载。
- 生效方式：随 profile patch 热重载自动重启（面板 `/libmem/status` 报 `tools=21`），**不需要手动重启 DSH**。

### 依据与实测

- 清点结论：`docs/LibMem-工具面板-结论.md`（数据源 = 1411 个会话转录里的 `tool/call` 事件，
  不是 bridge 日志 —— 后者无时间戳且混着自动回忆与评测流量）。
- 复现：`node scratch/libmem-audit/tool-timeline.mjs`（工具上线时间线）、
  `table-corrected.mjs`（修正版主表）、`measure-live-prompt.mjs <session-id>`（真实 prompt 实测）、
  `verify-tool-subset.mjs`（开关逻辑）。

### 已知限制

- **面板里的 e（生效率）公式有坑**：`feedback 回报数 ÷ 返回条目数` 会把 `search` 算成 6.5%
  （因为反馈回报的 id 大多来自自动回忆，不来自显式调用），照它判定会把核心工具降级。
  统一口径（调用后 3 轮内是否被引用）下 `search` 是 44.8%。
- 工具表一变会作废请求前缀缓存，所以**不做逐轮懒加载**；本版是静态子集，一次性代价。
- `catalog` / `collocate` / `citations` 的描述里仍互相引用，将来单独启用其中一个时要同步改文案。
- **新工具的 f 必须按「可用天数」算**，按自然天数摊薄会把 11-03/11-05 上线的工具误判成低频。

## [1.3.1-preview] · 2026-11-09

> **主题：交付层补强 —— 跨卡题分诊 + 补检。不动检索内核、不动数据结构（只加旁路字段）。**
> 预览版：默认开启，但一次配置/环境变量即可回滚到 1.3.0 行为。

### 新增

- **规则分诊**：`memory_search` 结果多一个 `triage` 字段
  （`type` = 单题/多题/聚合/时间/沿革/判否，`cross` = 是否跨卡题）。只作提示，**不改变排序**。
- **跨卡题补检**：问题里出现「分别 / 各是多少 / 哪几 / 几张 / 串成 / 合起来 / 区别 / 以及」
  或多疑问词时，**保底结果一条不丢**，再按子问题各补最多 3 条、合计最多 **+4** 条，
  按 `memory_id` 去重；补检**不升温**（主结果已升过，补充条不该放大热度）。
- **开关**：`features.cross_card` / `features.triage`（默认 `true`）；
  `LIBMEM_DISABLE=cross_card,triage` 可立刻止血，行为回到 1.3.0。
- **测试**：`test/test-cross-card.py` —— 只加不换 / 去重 / 上限 / 不升温 四条断言。

### 实测（30 题一周考卷 · 实验室 · 给分点核心数字口径）

| 指标 | 1.3.0 行为（top-3） | 1.3.1-preview（跨卡补检） |
|---|---|---|
| 核心事实覆盖 | 86.7% | **90.0%** |
| 平均材料 token | 1,176 | 1,367（+16%） |

反例记录：实验室 v1「合并替换」会把主卡挤掉（Q09 覆盖 1.00→0.00），
所以本版定为**只加不换**。

### 变更

- `SERVICE_VERSION` → `LibMem/1.3.1-preview`（桥的 `/health`、面板「运行」页可见）。
- `package.json` → `1.3.1-preview.0`；`VERSION` → `1.3.1-preview`。

### 已知限制

- 分诊是**规则版**，不是模型版。4B/9B 分诊实验室实测「省 25% token、覆盖 -2.4 点」，
  没进生产（自动回忆本来只注入几百 token，省不出对应价值 + 每轮多 0.4~0.9s）。
- 只处理「跨卡」形态。跨卡题仍缺的数字属于**检索召回**问题（实验里 Q21/Q23/Q30），
  不在本版范围。
- 30 题实验室数据，生产效果需灰度观察；建议先看面板/日志里的 `triage.cross_added` 频率。

## [1.3.0] · 2026-11-05

> **主题：「记忆」二级界面按设计稿重做，五页纵向结构。**

### 界面

- `lib/client.js` 从「三个小标签 + label:value」重写为 **五页**：总览 / 检索 / 馆藏 / 运行 / 设置；
  二级菜单纵向排列，内容区独立滚动，页头固定（对应 `_design-preview/HANDOFF.md` 的 [C4]~[C6]）。
- 设计令牌落在 `.lm-root`（深色默认 + 浅色覆盖），组件类名统一 `lm-` 前缀，样式用一段 `<style>` 注入，
  不污染宿主。
- 总览：4 个 KPI → 自动回忆决策漏斗 → 最近判断 / 链路健康 → 数据路径条。
- 检索：试搜框（Ctrl K）+ 命中卡（日期 / 类型 / 摘要 / 出处 / 相关度）。
- 馆藏：总条数 / 一级类目 / 未细分比例 → 分类分布条 → 二级类 chips + 条目列表 → 目录健康。
- 运行：服务 / 模型（含卸载、拉起、自动拉起开关）/ 写入侧统计 / 运维操作（带二次确认）。
- 设置：四档自动回忆卡（文案取自 `RECALL_MODES`）+ 运行期开关 + 只读信息。

### 接口

- 新增 `GET /libmem/facets`（馆藏分布）。旧的 `lib/client.js` 一直在拉这个不存在的路由，所以编目页始终为空。
- `/libmem/search` 的命中项补 `score` / `ref`（相关度与出处）。

### 自检

- `bin/verify-libmem.mjs` 不再把面板路由数钉死为 4 条，改为断言必需路由都在；新增 facets 路由检查。

## [1.1.0] · 2026-11-01

> **主题：从「检索插件」到「馆藏系统」。**
> 检索内核一行没动（想改它的 L5 被实测证伪），变的是围绕它的**四种操作**和**一层知识组织**。

### 为什么是 1.1 而不是 2.0

按语义化版本三条判据：

| 判据 | 事实 | 结论 |
|---|---|---|
| 有新能力 | 4 种操作（检索 / 聚合 / 追踪 / 编纂），工具 18 → 29 | ✅ |
| 向后兼容 | 默认行为一个字节没变；所有新功能带开关 | ✅ |
| 核心路径变了性质吗 | **没有**。仍是「query → 相似度 → 重排 → top-k」，`retrieval.py` 未改 | ❌ |

第二版要等**沿革/有效期**（`valid_from/valid_to/superseded_by`）落地 ——
到那时默认问题的答案才会从「最像的 8 条」变成「关于这个对象，现在的状态是什么」。

### 新增 · 六大能力（L1~L6，对应《图书馆学导论》第 2 章）

| 项 | 做了什么 | 实测 | 默认 |
|---|---|---|---|
| **L1 引文边** | `citations` 表：谁引用了谁（`explicit`/`successor`/`same_thread`） | 478 条边，覆盖 49.7% | 开 |
| **L2 聚合清单** | `collocate`：给**全集**而不是 top-k | 「书房OS」42 条（检索 top-8 只覆盖 17%） | 开 |
| **L3 著录导出** | `catalog_export`：款目头 + 逐条 DC 著录（带谱系） | 42 条 / 23 KB / 44 ms | 开 |
| **L4 参见** | `term_edges`：PMI 共现 → 相关词；别名 → 同义词 | 1387 条边 / 409 个词 | 开 |
| **L5 规范控制** | 两层款目表：公版 36 条 + **私版 241 条**（AI 从记忆里建） | 查询改写实测**无收益**（top-8 重合 100%） | 改写**关**、款目开 |
| **L6 排架** | `data/shelf/general.yaml` 类目次序；私版二级类目从数据长 | 默认行为零变化 | **关** |

对应书里的两把尺子：

- **组织整理四法**（p.32）：1.5/4 → **3/4**（引文法从 0 到有）
- **目录五功能**（p.46）：2/5 → **3.5/5**（补上聚合与导航）

### 新增 · 检索接线（让新能力自己出现，而不是靠人记得调）

`memory_search` 的返回里多一个 `enrichment` 字段：

```json
{ "topic": {"entity": "书房 OS", "total": 42, "shown": 8, "hidden": 34},
  "citations": {"<memory_id>": {"cites": [...], "cited_by": [...]}} }
```

成本 **1.1 ms**（端到端在噪声内）。看到的不是"还有 34 条"这个数字，
而是**"你看到的只是冰山一角"这件事本身**。

### 新增 · 可回滚（三层优先级）

| 优先级 | 手段 |
|---|---|
| 1 | 环境变量 `LIBMEM_DISABLE=all`（立刻止血，不碰配置） |
| 2 | `config.yaml` 的 `features:` 段（持久） |
| 3 | 代码 `DEFAULTS`（兜底） |

**关掉功能不会删数据**（表还在、边还在），只停用行为。诊断用 `features_status`。

### 新增 · 两层款目表（公版 + 私版）

```
data/authority/general.yaml   36 条   随插件分发：跨用户成立的写法差异
data/authority/private.yaml   241 条  本机生成：这个用户的项目名/自造词
```

- 公版**只收**工具名/格式名/通用概念 + 写法差异，**绝不收**任何人的项目名；
- 私版由 AI 从**本机记忆**里建，**增量**、**提醒式**（`authority_status` 只数数不花 token，
  用户点头后 `authority_build` 才跑）。

### 新增 · 性能（v1.0 期间完成，本版一并发布）

- 交付去重 8.77 → **0.31 ms**（bigram 只建一次 + 长度比预筛）
- 升温 + 审计 61.0 → **7.18 ms**（一次批量读 + 单事务写 + 共用连接）
- 热态检索端到端约 **185 ms**（重排占 63~75%，GPU 算力，改代码降不下来）

### 新增文件

```
v2/services/B8_catalog/collocate.py      聚合清单
v2/services/B8_catalog/citations.py      引文边
v2/services/B8_catalog/catalog.py        著录导出
v2/services/B8_catalog/see_also.py       参见边
v2/services/B8_catalog/authority.py      两层款目表
v2/services/B8_catalog/shelf.py          排架
v2/services/shared/features.py           功能开关
v2/data/authority/general.yaml           公版款目（36 条）
v2/data/shelf/general.yaml               公版排架
```

### 变更

- `memory_search` 返回新增 `enrichment` 字段（可关）
- `library(action="browse")` 新增 `order_by="class"`（默认 `time`，行为不变）
- 工具数 18 → **29**

### 破坏性变更

**无。** 所有新字段都是追加，所有新行为都默认关闭或默认等价。

### 已知问题

- `authority_rewrite`（查询改写）**实现了但默认关**：实测两种写法 top-8 重合 100%，
  收益被证伪。款目表的真正价值在**数据归一**，不在检索召回。
- `subject_shelf`（主题排架）默认关：未经真实使用验证。
- 私版二级类目尚未接入排架序（`shelf.rank()` 只认一级类目）。
- **沿革/有效期未实现**：问「记忆库现在多少条」仍会返回多个历史数字。
- DSH 工具面需重启一次才会出现新工具（桥里已注册）。

---

## [1.0.0] · 更早

B1~B7（冷库 / 提炼 / 表头引擎 / 双门检索 / 热度 / 协议 / 审计）+ C1~C3，
馆藏三层对象（assets / items / descriptions）与受控词表（terms / mem_terms）。

