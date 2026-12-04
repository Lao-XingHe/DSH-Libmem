# LibMem WP3.2 · 读路径「状态头 + 依据指针」实现说明（2026-12-04，1.5.0）

> 对照：`docs/LibMem-三项交付书-20261204.md` §3.2 第 2/3/4 条、§3.3 验收 #5#7。
> 结论先行：**代码已落地，默认关；开关关时交付与 1.4.x 逐字一致**（已与 HEAD 版逐字比对）。
> work 键未修（WP3.1）前状态可能错，所以**本版不许开**——见 §五。

## 一、做了什么

`memory_search` / `memory_state` 交付结果上**只加一个 `state_header` 段**：
对命中条目涉及的 work 键，给出「现行是哪条 / 哪些已作废 / 从哪天生效 / 依据指针」。
不改 items、不增删条数、不动排序、不动 `tokens_used`（状态段不算正文预算）。

| 文件 | 动作 |
|---|---|
| `v2/services/B6_map_protocol/state_header.py` | **新增**：`attach(resp)`（检索）、`attach_state(state_resp)`（状态入口） |
| `v2/services/C2_mcp_server/libmem_tools.py` | `memory_search` 返回前调 `attach`（try/except 旁路）；`memory_state` 加 `include_header=True` |
| `test/test-wp3-state-header.py` | **新增**：6 组机制断言（tempfile + `SHUFANG_DATA_DIR` 隔离，不碰真库） |
| `docs/LibMem-WP3.2-状态头-实现说明.md` | 本文件 |

**为什么放 B6 不放 B8**：B6 是 MAP 交付协议层，`protocol.py` 本来就 import B3/B8，
状态头属于「交付时附信息」；B8 的 `succession.py` 另一 Agent 正在用，不碰。状态判定
直接调 `B8_catalog.succession.state()`（接已有出口，不新建层）。

## 二、开关

- `features.enabled("state_header")`（`v2/services/shared/features.py`，**默认 False**，本版未改该文件）。
  关 → `attach()` 原样返回，结果里没有 `state_header` 键。
- 调参（沙箱用，生产走默认）：`LIBMEM_STATE_HEADER_BUDGET=0.20`、
  `LIBMEM_STATE_HEADER_SNIPPET=600`（硬上限 700）、`LIBMEM_STATE_HEADER_MAX_WORKS=3`、
  `LIBMEM_STATE_HEADER_DEBUG=1`（只在排查时把 `cost` 诊断带进交付）。
- **命名对照**：交付书 §3.2/§3.4 写的是 `delivery.state_header`（分层命名），
  Python 实现的真实开关是 `features.state_header`（`features:` 配置段 / `LIBMEM_DISABLE`）。
  回滚请用**真实键名**；`delivery.state_header` 目前不是生效键（避免两套开关各说各话）。

## 三、依据指针（每条状态断言**必须**齐全，缺一条就丢掉该断言）

| 字段 | 含义 / 来源 |
|---|---|
| `memory_id` | 断言指向的记忆（`memories.memory_id`） |
| `content_path` | 冷库原文文件（`memories.content_path`） |
| `char_start` / `char_end` | 该条在冷库文件**解码后文本**里的字符区间；`text[start:end]` 是那一行原始 JSON，可 `json.loads` 复核。优先用 `items.char_start/char_end`（切出来能反算回同一条才认），否则由冷库行推导 |
| `snippet` | 原文片段（`user + assistant`，默认 600 字、上限 700；`snippet_src`/`snippet_truncated` 如实标来源与是否截断） |

状态结构：`works[i] = {work, current:{memory_id,summary,valid_from}, expired:[最多3],
as_of, evidence:[...]}`；`evidence` 与 `current+expired` **一一对应**（脚本断言）。

**触发口径**：只对「同一 work 出现第二个值」的 work 打标（与写侧 §三#4 同口径）；
同一 work 里 `is_current=0` 但**没有** `superseded_by/valid_to` 的「未定段」不进 expired
（决定表 #19：沿革段给、未定段不给）。没有命中多值 work / 空结果 → 不出状态段。

**T ≤ +20%**：状态段按「原交付 JSON 字符 × 20%」动态裁剪——先保现行断言，再按时间倒序
补已作废，装不下的断言宁可不给。`tokens_used` 不变（状态段不算正文预算）。
`memory_state` 是状态专用入口，**默认不套该预算**（T 判据针对检索交付的 top-15 材料；
实测它 3.1k 基线的 20% 装不下 1 条 600 字片段，套了等于不出段）。要同口径卡就设
`LIBMEM_STATE_HEADER_STATE_BUDGET=0.20`（已是代码里的开关，无需改代码）。

## 四、回滚

`features.state_header=false`（或 `LIBMEM_DISABLE=state_header`，或 `all`）→ 交付逐字回到 1.4.x；
新增文件可整体删除（`libmem_tools.py` 的两处调用在 try/except 里，留着也不影响）。
**回滚演练**：已用 HEAD 版 `libmem_tools.py` 在同一临时库上对比 `memory_search`（大/小/空
三种结果）与 `memory_state`，JSON 逐字一致 ✅。

## 五、已知局限（为什么默认关、为什么必须先修 work 键）

1. **work 键是错的**：沿革表 work = `terms[0]`（主主题词），不是「同对象+同属性」。
   存量 40 条边初判真换值仅 2 条（5%）、假链 81~91%。键错 → 状态头会把不相干的两条
   说成「已作废/现行」；11-06 A/B 实测「字段错时交付状态字段是负收益（18 题翻 1 题）」。
   所以 WP3.1 修键 + 人工确认之前，**本开关不许开**。
2. 冷库 `content_path` 指向旧机路径/文件缺失时，该条断言直接丢掉（宁可不给，不做假指针）。
   完整口径：**文件在、但行已不在**（冷库被压缩/轮转、DB 与实际行不同步）也一样丢；
   指针只在交付时点成立，冷库文件变形后旧指针会失效（存量实测 565 条里 42 条属这种情况）。
3. 只处理 `memories` 层（当前索引口径）；`items.char_start/char_end` 存量几乎全为 NULL
   （1457 行仅 10 行非空、且都 join 不到 `memories`），故实际指针 100% 由冷库行推导；
   `items` 区间只在「切出来能反算回同一 memory_id」时采用。该分支目前只在测试造数里覆盖过。
4. **成本**（沙箱实测，复核后修正）：每次检索新增 **7~13 条 DB 连接**（`_hit_works` 1 条 +
   `_pointers` 若干 + 每个候选 work 1 条 `succession.state()`；后者原先未计入 `cost`，
   已按复核意见修正口径）+ 4~8 次冷库文件读 + attach 本身 **10~19ms**。
   **候选 work 已按 `max_works` 截断**（复核 P1-1 修复）：修复前 50 条各属不同多值 work 时
   实测 117ms / 101 条连接，修复后 **8.7ms / 7 条连接**。
5. **T 实测**（同一份检索结果上 attach，6 查询）：状态段字符/原交付字符 =
   +15.0% / +19.1% / +17.4% / +17.4% / +17.0% / +17.4%，**合计 +17.10%**（≤+20%）；
   复核方独立实测 **+16.98%**（同向同量级）。**T≤+20% 只约束检索 top-15 交付**；
   `memory_state` 是状态专用入口，默认不套该预算（`dsh-libmem` 3112→8044（+158.5%）、
   `自动记录` 1508→4728（+213.5%）、`书房 os` 5616→9949（+77.2%））——
   这是设计选择，见 §三；要同口径卡设 `LIBMEM_STATE_HEADER_STATE_BUDGET=0.20`。
6. 灰度前置未做：§3.3 #3 三臂、#6 误采旧值率都要等键修完后在沙箱量；本版只交代码与机制断言。

## 六、独立复核结果（reviewer-wp3，2026-12-04）

复核结论：**P0 = 0（开关关逐字不变、指针 18/18 + 全量 523/523 可复核、不编造/零写库都实测通过）；
P1 = 2，均已处理；P2 = 9，随版修/记档。**

| 级别 | 问题 | 处理 |
|---|---|---|
| P1-1 | 候选 work 计算不受 `max_works` 约束：50 条各属不同 work 时 117ms / 101 连接 | **已修**：按命中顺序先截到 `max_works`，最坏 3 次 `state()`；实测降到 8.7ms / 7 连接 |
| P1-2 | 说明里连接数成本与实测不符（漏计 `succession.state()` 的连接） | **已修**：说明改成 7~13 条实测口径 |
| P2-1 | 「切片里找 snippet 前 20 字」在 JSON 转义下会假阴性 | 验收口径改为「切片 `json.loads` 后比对原文前缀」；18/18 通过 |
| P2-2 | 「文件在、行不在」的指针缺口没写清 | 说明 §五.2 补齐（565 里 42 条） |
| P2-3 | `cost` 带 `elapsed_ms` 进交付，破坏逐字复现、白占预算 | **已修**：默认不带，`LIBMEM_STATE_HEADER_DEBUG=1` 才给 |
| P2-4 | 异常日志写 stdout（stdio MCP 下会污染 JSON-RPC 通道） | **已修**：改 stderr |
| P2-5 | 回滚演练脚本用 `HEAD:`，提交后会自证 | 演练脚本在 scratch，不入库；入库口径改成钉 commit / `HEAD~1` |
| P2-6 | 开关名与交付书 `delivery.state_header` 不一致 | 说明 §二 加命名对照；生效键是 `features.state_header` |
| P2-7 | `memory_state` 默认不套 T≤20% | 说明 §五.5 明确「T 只约束检索 top-15 交付」 |
| P2-8 | `items` 区间分支生产未生效 | 说明 §五.3 如实写（items 存量区间几乎全 NULL） |
| P2-9 | 测试的指针检查与实现同源（自证） | 复核方用外部脚本独立反算，结论一致；外部脚本留在 `scratch/libmem-wp/review-wp32/` |

**复核方没验到的**（如实）：HTTP 桥/MCP 端到端（8768 未起）、三臂/误采旧值率（等键修完）、
并发安全、42 条缺指针未逐条手工确认、真删文件回滚演练（只做了静态确认）。
