# dsh-libmem

> 基于图书馆情报学（LIS）方法做的**本地长期记忆系统**，以 DSH 插件形态运行：自动回忆、语义检索、对话落盘、知识库入库。
> 数据不出本机；仓库里不含任何个人记忆数据。

**当前版本：v1.5.1（2026-12-10）** · [更新日志](./CHANGELOG.md) · [1.5.1 发布说明](./RELEASE-1.5.1.md) · [旧版 README（1.4）](./README-1.4.md)

一句话：**冷库存原文、索引层存"能查到的条目"、热层放手边几条**；检索走关键词 + 语义双路，答不出来就明说"没找到"。

---

## 1.5.1 更新了什么

- **知识库层（新增）**：原文入库存 `knowledge_docs` / `knowledge_chunks`，再建 `knowledge_fts`（FTS5 trigram）与 `knowledge_embeddings`（bge-m3）。原文件一个字节不动，仍在 `v2/data/knowledge/`。
  - 本机实测：158 个文件 → 152 条款目（6 份同内容副本按 hash 合并）→ 1273 段正文，FTS 1273、向量 1273。
  - 检索带出处（文件、块号、字符区间、页码），**没匹配就返回"未找到" + 最接近的一块**，不硬凑。
- **知识库页面（第 5 页）**：KPI、分类筛选、文件卡、打开原文（正文取自库内）、预检 + 入库；写动作默认 dry-run。
- **4 个新工具**：`knowledge_docs` / `knowledge_retrieve` / `knowledge_import` / `knowledge_rebuild`（工具面 37 → 41）。
- **多词检索修复**：以前要求所有词同时出现（AND），合理查询会误报"未找到"；现在先 AND、0 命中再 OR 兜底，返回里标 `route.fts_how = "fts-or"`，页面/调用方可说明"这次放宽了"。
- **1.5 底座**（1.5.0-alpha 起）：`scope`（current/legacy/unknown）进检索与接口；facts 层（warm_facts 默认开）；状态头；页面简化为"运行 / 设置 / 知识库"等二级页。
- **facts 属性护栏（默认关）**：过滤"已完成 / 约 1.5 秒/次 / 方案C"这类形态不对的值，减少假沿革；开法见 `config.yaml` 的 `features.facts_attr_guard`，**改开关必须重启桥**。

## 它是什么，不是什么

- **是**：一个 DSH bundle（`package.json` 里 `dsh.bundle.patch` → 本目录 `cordis.patch.yml`），自己托管 Python 内核（桥默认 `127.0.0.1:8768`），注册 `libmem_*` 原生工具，并承担冷库写入侧。
- **不是**：云端服务、知识图谱、在线文档编辑器。不做同步、不做删除、不做在线编辑；图谱原型已证伪，不立项。
- 方法来自图书馆：**编目**（条目 + 表头 + 主题标目）、**检索**（多路召回 + 重排 + 阈值）、**参考咨询**（拒答话术）、**剔旧与热度**。方法是借来的，产品定义是"AI 信息管理"。

## 架构

```text
对话 / 文件
  ├─ 写入侧：B1 冷库（原文 jsonl）→ B2 提炼 → B3 索引层（SQLite + FTS5）→ B4 检索 → B5 热度
  ├─ 编目层：B8 目录（分类号 / 主题词 / 引文 / 沿革 / 著录）
  └─ 知识库：C1 原文入库（docs / chunks / FTS / 向量）
交互：DSH 插件（lib/）→ 工具 41 个 + 页面 7 个二级页；复核：B7 审计
```

## 安装

**前提**：Node ≥ 22.15（DSH 本体）、Python 3.12（`fastapi` `mcp` `pyyaml` `jieba` `whoosh` `requests`；PDF 需 `PyMuPDF`，docx 需 `python-docx`）。嵌入与重排模型服务可选（`bge-m3 @127.0.0.1:18099`、`bge-reranker-v2-m3 @127.0.0.1:18098`）；没起也能用，检索会降级但不会返回空。

```powershell
# 1)（推荐）链上两个共享依赖，离线、不联网、不改 profile
node bin/setup-links.mjs

# 2) 装进 profile（desktop 换成你实际用的名字）
dsh plugin --profile desktop add link:<插件目录>

# 3) 重启 DSH
```

**装完必做**：在 `<DSH_HOME>\profiles\<profile>\cordis.patch.yml` 里按 id 补两个路径（不改则服务起不来，`libmem_status` 会明说）：

```yaml
- id: libmem
  disabled: false
  config:
    python: 'C:\...\Python312\python.exe'
    projectRoot: '<插件目录>\v2'      # 必须含 config.yaml
    write:
      enabled: true
      projectRoot: '<插件目录>\v2'
```

## 数据与隐私

- `v2/data/`、`data/`、`backups/`、`*.db`、`*.jsonl`、`authority/private.yaml`、`scratch/`、日志与运行状态**全部在 `.gitignore` 里**：**推上来的仓库不含任何记忆/原文数据**（`git ls-files` 里这些路径为 0 条）。
- `v2/config.yaml` 里的 `api_key` 是占位符 `sk-xxx-ROTATE_ME_IMMEDIATELY`，不是真实 Key；**不要**把你的 Key 提交进来。
- 所有检索、写入、嵌入都在本机完成；模型服务也只监听回环地址。

## 自检

```powershell
# 桥与工具面（复用已起的桥；不加 --reuse 会自己起一个临时端口）
node bin/verify-libmem.mjs --port 8768 --reuse

# 知识库库层（自己造临时库，不碰生产）
python -X utf8 test/test-kb151-store.py

# 页面渲染 / 路由（不联网）
node test/test-kb151-client-render.mjs
node test/test-kb151-panel-routes.mjs
```

## 目录

```text
lib/            DSH 插件（Node）：服务托管、工具注册、回忆注入、面板、7 页界面
v2/             Python 内核：services/（B1~B8、C1~C3）、config.yaml、data/（不入库）
bin/            运维与自检脚本（verify-libmem.mjs / kb151.py / setup-links.mjs）
test/           回归与自检（Python + Node）
docs/           设计、交接、实验报告（docs/reports/）
assets/         图标等静态资源
```

## 文档

- [CHANGELOG.md](./CHANGELOG.md) —— 版本变更
- [RELEASE-1.5.1.md](./RELEASE-1.5.1.md) —— 本次发布说明（新增 / 修复 / 已知限制 / 升级注意）
- [docs/1.5-交接-20261210.md](./docs/1.5-交接-20261210.md) —— 1.5 生产现状与进行中的线
- [docs/reports/](./docs/reports/) —— 实验与验收报告（检索、facts、知识库、页面）
- [CHARTER.md](./CHARTER.md) —— 项目定位与边界（改东西前先读）

## 已知限制

- 知识库页面与四条 `/libmem/kb/*` 路由是**启动期加载**的：装完必须重启 DSH 才出现。
- 知识库不做删除/同步/在线编辑；重复入库按内容 hash 去重，旧版标 `superseded` 不删。
- 扫描版 PDF 无文本层时进 `skipped` 并说明原因（不做 OCR）。
- facts 属性护栏默认关；页面/检索的"沿革链"只在白名单属性上建，样本仍少。
- 桥的开关（`features`）是进程启动时读一次：**改配置必须重启桥**。

## License

MIT（见 [LICENSE](./LICENSE)）。
