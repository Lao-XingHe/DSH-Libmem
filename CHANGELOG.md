# CHANGELOG

本文件记录 dsh-libmem 的版本变更。格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循[语义化版本](https://semver.org/lang/zh-CN/)。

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
