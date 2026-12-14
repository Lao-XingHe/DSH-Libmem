# LibMem 1.6 使用与安装（中文）

> **一句话**：1.6 = 1.5.1 的检索 + 一层「说得清现在」的状态层实验版。检索代码一行没改，所以它**不比 1.5.1 更快，也不比 1.5.1 更准**；状态层到底有没有用，**目前还没有证据**。

| 项 | 值 |
|---|---|
| 版本 | 1.6.0-rc.2（2026-12-14） |
| 形态 | DSH bundle（`dsh-libmem`），自带 Python 内核，桥默认 `127.0.0.1:8768` |
| 定位 | 只读灰度实验台，**未过生产验收** |
| 相对 1.5.1 | 检索同源同分；内核工具 41 → 38（知识库三合一，6 个旧名在 HTTP 边界兼容）；新增状态层骨架 |

**怎么读**：第 1~3 节安装，第 4 节验收，第 5 节使用，第 6~7 节数据与限制。想省事就直接跳到第 3 节，把那个代码块整个复制给你的 AI Agent。

## 0. 这版有什么、没什么

**有**（都是真的，但多数默认关）：

- 状态层 P0 四件：合账本、时间语义、as_of 闸门、actor。`fact_state_v2` **2546** 行；`valid_from == observed_at` **2546 → 0**；5 条历史查询 0 泄漏；actor 可区分 human / agent / eval。
- 「现在是什么」的出口 `memory_now`：**注册了，默认关**。
- 工程收敛：数据根自持（**1697 记忆 / 6139 facts**）、后端补齐 8192 与 400 重试、迁移与自检可复现。
- 可复现的负结果：facts 全送重排能把 Bench 拉到 75/85，但延迟 **+147 ms（+70%）**、真实留出集 hit@10 **−1**，已按纪律回退。

**没有**：

- **没有更快**：单臂跑分中位 1.5.1 **316.9 ms** / 1.6 **328.9 ms**，在同一抖动带里。
- **没有更准**：Bench 同分 **70/85**；44 题真实留出集逐题 **0/44 差异**，MRR 0.7523 到小数第 4 位一致。
- **没有可切生产**：状态层收益 p=0.0703 未过显著、核心记忆 0 生效、图谱未接线、前端只到桩、回滚未演练。

## 1. 前置条件

| 需要 | 要求 |
|---|---|
| DSH | **0.2.2-rc.5**（当前安装版；桌面端 exe 的 FileVersion 实测就是它） |
| Node | ≥ 22.15 |
| Python | 3.12，且装了 `fastapi` `mcp` `pyyaml` `jieba` `whoosh` `requests`（PDF 另需 `PyMuPDF`，docx 另需 `python-docx`） |
| profile | 一个 DSH profile 名（下文写作 `<profile>`，例如 desktop 或 web） |
| 模型服务（可选） | 嵌入 bge-m3 `127.0.0.1:18099`、重排 bge-reranker-v2-m3 `127.0.0.1:18098`；不起也能用，检索降级但不返回空 |
| 磁盘 | 数据目录 GB 级（本机现库 **3.5 GB**，其中 `index/` 占 3.4 GB） |

两条**必须说清楚**的：

- **DSH 0.3.0 未验证**。本版没在 0.3 上跑过，别写"兼容 0.3"，也别在 0.3 上直接装。
- **CLI 与桌面端可能版本错配**（本机实测）：`dsh` 命令行若是旧的全局安装（如 0.1.5-rc.x），`dsh plugin --profile desktop ...` 会直接报 `profile "desktop" is managed exclusively by the Electron application`。处理顺序：① 完全退出桌面端再试；② 仍报错就改用桌面端「插件管理」页装卸；③ 或改在 `web` profile 上用 CLI（实测 `dsh plugin --profile web list` 正常）。

下文占位符：`<插件目录>` = 解压后的插件根（含 `package.json`、`lib/`、`v2/`）；`<DSH_HOME>` 默认是用户目录下的 `.dsh`；`<python 绝对路径>` 用 `python -c "import sys;print(sys.executable)"` 查出来的那个。

## 2. 安装（四步）

**第 0 步：先备份**（装坏了要能退回去）

```powershell
Copy-Item "<DSH_HOME>\profiles\<profile>\cordis.patch.yml" "<备份目录>\cordis.patch.yml.bak-<日期>"
```

**第 1 步：补两个共享依赖的链接**（离线、不联网、不改 profile）

```powershell
cd <插件目录>
node bin/setup-links.mjs
```

它给插件目录下的 `node_modules` 建两个 junction，指向 `<DSH_HOME>\profiles\node_modules` 里的 `@deepseek-ai/schemastery` 与 `@deepseek-ai/dsh-tools`。**不做这步插件 import 会失败**。支持 `--dsh-home "<路径>"` 指定非默认位置。

**第 2 步：装进 profile**

```powershell
dsh plugin --profile <profile> add link:<插件目录>
```

`link:` 是软链安装：源目录改了立即生效，但**装完不能移动/改名该目录**（移动后要重新 add）。

**第 3 步：填两个路径**（不填服务起不来，`libmem_status` 会明确报错）

在 `<DSH_HOME>\profiles\<profile>\cordis.patch.yml` 里**按 id 覆盖**：

```yaml
- id: libmem
  disabled: false
  config:
    python: '<python 绝对路径>'
    projectRoot: '<插件目录>\v2'        # 必须含 config.yaml
    port: 8768
    bridgePoller: true                 # 关掉的话新记忆永远搜不到（不报错，只是搜不到）
    write:
      enabled: true
      projectRoot: '<插件目录>\v2'
```

两个坑：

- **不要再写 `insert: - id: libmem`**：row 由插件自带的 `cordis.patch.yml` 提供，profile 里重复同一个 id 会让 loader 抛 `duplicate loader entry id`，整棵插件树加载失败。profile 只负责**覆盖配置**。
- `python` 写绝对路径，**不要写裸 `python`**：PATH 里排前面的别的解释器会让服务起不来。

**第 4 步：重启 DSH**：退干净桌面端再打开（不是刷新页面）。面板、`/libmem/*` 路由、知识库页都是**启动期加载**的，不重启看不到。

## 3. 一键配置给 AI Agent

把下面**整块**复制，贴给一个能执行命令、能读写文件的 AI Agent（Claude Code / Codex / DSH 本身都行），它会自己查环境、装、配、验、失败回滚。

```text
你是我的运维助手，帮我在这台机器上安装并验收 LibMem 1.6.0-rc.2（DSH 插件形态的本地长期记忆系统）。

【已知信息（我来填）】
- 插件目录：<插件目录>            # 已解压，含 package.json / lib/ / v2/
- 目标 profile：<profile>          # 例如 desktop 或 web
- DSH_HOME：<DSH_HOME>             # 不确定就取 %USERPROFILE%\.dsh

【铁律】
1. 只装插件、只改 profile 的 cordis.patch.yml，不碰任何记忆数据：不得删除/移动/覆盖 v2/data 下任何文件。
2. 不联网下载、不执行 git push/commit、不上传任何东西、不读也不写任何密钥/凭据。
3. 做任何会覆盖的操作前先备份；每一步把命令和输出贴进报告。
4. 遇到我上面没给的信息（路径/版本/端口），自己去查，不要猜着写死。

【第 1 步：环境体检（全部通过才继续）】
- node -v                    要求 >= 22.15
- 查 Python 3.12 的绝对路径：python -c "import sys;print(sys.executable)"
  再验证依赖是否齐：<该解释器> -c "import fastapi, mcp, yaml, jieba, whoosh, requests; print('deps-ok')"
- 确认 DSH 版本是 0.2.2-rc.5（桌面端 exe 的 FileVersion 或 dsh --version 都行）。
  若查到的不是 0.2.2-rc.5：停手，不要装，把版本报给我（0.3.0 未验证，严禁在 0.3 上装）。
- 确认 <插件目录>/package.json 里 version 是 1.6.0-rc.2，且存在 dsh.bundle.patch 字段。
- 确认 <DSH_HOME>/profiles/<profile>/ 存在；列一下已装的插件，看有没有旧的 dsh-libmem。
- 确认端口 8768 上现在没有别的 LibMem 服务：curl http://127.0.0.1:8768/health
  有响应的话记录它的 version；若是 1.5.1 在跑，先告诉我，别直接顶掉。

【第 2 步：备份（不可跳过）】
- 备份 <DSH_HOME>/profiles/<profile>/cordis.patch.yml 为同目录 cordis.patch.yml.bak-<时间戳>，并回报备份文件名。

【第 3 步：装】
- cd 到 <插件目录>，执行 node bin/setup-links.mjs
- 执行 dsh plugin --profile <profile> add link:<插件目录>
- 若报 "profile <profile> is managed exclusively by the Electron application"：
  先让我完全退出 DSH 桌面端再重试；仍失败就改用桌面端「插件管理」页以本地路径安装，并告诉我你选了哪条路。

【第 4 步：填配置（合并，不要整文件重写）】
在 <DSH_HOME>/profiles/<profile>/cordis.patch.yml 里按 id 覆盖成下面这样（保留文件里其它条目）：
- id: libmem
  disabled: false
  config:
    python: '<上一步查到的 python 绝对路径>'
    projectRoot: '<插件目录>/v2'
    port: 8768
    bridgePoller: true
    write:
      enabled: true
      projectRoot: '<插件目录>/v2'
注意：profile 里只能写 `- id: libmem` 这种覆盖形式，绝对不能再写 `insert:`，否则 loader 会报 duplicate loader entry id、整棵插件树起不来。

【第 5 步：重启 DSH】
完全退干净再启动（不是刷新页面）。等我确认桌面端已经起来后再做第 6 步。

【第 6 步：验收（三条全过才算装好，逐条贴输出）】
1) 内核工具数：curl http://127.0.0.1:8768/health
   期望 status=ok、service=libmem、version 含 1.6、toolCount=38。若 toolCount=41，说明还连着 1.5.1 的旧桥。
2) 插件路由：curl -s http://127.0.0.1:<DSH 网页端口>/libmem/status
   期望返回 JSON（含服务模式/生效路径），不是 403/404、不是「接口未挂载」。
   这个响应里没有 state 字段是正常的（状态页只到桩验证），不要据此判定安装失败。
3) 检索一次（只读）：POST http://127.0.0.1:8768/tool，body:
   {"name":"memory_search","args":{"query":"测试","top_k":1}}
   期望 {"ok":true,...} 且能返回条目或明确说没找到；报 404 说明工具名/兼容层不对。

【第 7 步：失败回滚（任何一步失败都执行，然后停手报告）】
1. 移除插件：dsh plugin --profile <profile> remove dsh-libmem
2. 恢复配置：把 cordis.patch.yml.bak-<时间戳> 覆盖回 cordis.patch.yml
3. 重启 DSH，再次 curl /health 确认 8768 回到安装前状态（或没有响应）
4. 报告：哪一步失败、原始报错、已经回滚到什么程度、还残留什么。别自己加装别的补丁。

【交付】
最后给我一份 6~10 行报告：DSH 版本 / Node 版本 / Python 绝对路径 / profile / 桥端口 / 三条验收结果 / 是否回滚 / 你看不出来的风险。
```

> 这份 prompt 里没有任何密钥，也没有写死本机绝对路径（一律 `<...>` 占位）；记忆数据只读不写。

## 4. 装完之后怎么自查

不交给 Agent 就手动跑这几条：

```powershell
# 1) 桥 + 内核工具数（期望 status=ok、service=libmem、version 含 1.6、toolCount=38；41 就是还连着 1.5.1 旧桥）
Invoke-RestMethod http://127.0.0.1:8768/health | Select-Object status,service,version,toolCount

# 2) 插件自己的状态路由（端口换成你 DSH 网页的实际端口；1.6 这里没有 state 字段是预期）
Invoke-RestMethod http://127.0.0.1:<DSH 网页端口>/libmem/status

# 3) 完整自检：会真起一个临时桥、逐个调工具再卸载
node <插件目录>\bin\verify-libmem.mjs --port 8768 --reuse
node <插件目录>\bin\verify-libmem.mjs --check-copy
```

排障顺序：① 先 `libmem_status`（服务模式 / pid / 生效路径 / 写入侧）→ ② 服务没起来看 `<插件目录>\libmem-bridge.log` 尾部 → ③ 服务在但搜不到看 `libmem_stats` 的 `sqlite_total`（新记忆要等温提炼，先确认 `bridgePoller: true`）→ ④ 写入侧没记看 `watch-status.json` 的 `rootSource` / `projectRoot`。

## 5. 怎么用（四个典型问法）

DSH 工具面是 `libmem_*` 这一套（21 个）；HTTP/内核侧同名工具是 `memory_*`。选错入口比少给几条更糟，四选一：

| 你要问的 | 用哪个 | 说明 |
|---|---|---|
| **现在值**（"现在是多少 / 后来改成什么了"） | `libmem_state`（HTTP 侧 `memory_state`）；状态层开着还有 `memory_now` | 答「现行值 + 沿革 + 证据」，不是"最像那句话的一条" |
| **最近**（"最近 / 这几天 / 上周干了什么"） | `libmem_recent`（`days` / `limit`） | 按**时间**列清单，不看相关性；这类问题用 `libmem_search` 会翻出几个月前的老记忆 |
| **知识库**（"那份文档 / 那个大纲"） | `libmem_knowledge_search` → `libmem_knowledge_read` | 文档全文索引，跟记忆是两套索引；先看 `libmem_knowledge_stats` 的 `docs_in_index` 是否非 0 |
| **记忆写入** | `libmem_write`（`user_message` / `assistant_message`） | 正常对话由插件自动落盘，**只在自动路径没覆盖时补记** |

```text
# 现在值
"这个项目的模型端口现在是多少？后来改过吗"   → libmem_state(work="模型端口")
# 最近（枚举，不看相关性）
"最近 7 天我都做了什么"                      → libmem_recent(days=7, limit=20)
# 知识库（文件 ≠ 记忆）
"那个记忆规范的大纲叫什么"                   → libmem_knowledge_search(query="记忆规范 大纲") → libmem_knowledge_read(path=...)
# 补记一条
→ libmem_write(user_message="…原话…", assistant_message="…回答…")
```

**状态层默认关**，这点最容易误会：

- 开关是**进程环境变量 `LIBMEM_STATE_LAYER`**，`1/true/on/yes` 为开，其它或未设置为关。**桥只在启动时读一次**，改了必须重启 DSH。
- 关的时候 `memory_now` **第一行就回 `{"mode":"disabled"}`**，根本不碰 `state2.db`；这不是故障。
- `libmem_state` 读同一套状态表，**不受这个开关限制**（它 1.5.1 就有）。
- 数据现状：`fact_state_v2` 2546 行、verified 只有 **4** 条、unknown **1191**（46.8%）、`is_stale` 801。**覆盖率不是准确率**，别把"有条目"读成"答得对"。

自动回忆（不用点名就贴一段记忆）默认 `smart` 档；想完全安静就改 `off`（工具照常可用）。键是 `recall.mode`，也能在右下角「记忆」面板里切。

## 6. 数据与隐私

- **数据全在本机**：`<插件目录>\v2\data\`（冷库 `cold_vault/`、温层 `warm/`、索引 `index/`、知识库原文 `knowledge/`）。检索、写入、嵌入、重排都在本机完成，模型服务只监听回环地址。
- **发布包不含记忆**：`v2/data`、`*.db`、`*.jsonl`、`backups/`、日志与运行状态都在 `.gitignore` 里，`git ls-files` 对这些路径是 0 条；rc 包只有代码、配置样例与脱敏文档。
- **配置里的 Key 字段是占位符**（一串 `xxx` 加一句"请立刻更换"的提示），不是真 Key；把你的真 Key 写进配置后**不要提交**。
- **升级前必须备份**：`v2\data` 是 GB 级（本机 3.5 GB），建议先停桥再整目录复制；至少备份 `cold_vault`、`warm`、`knowledge` 与 `index` 下的 `.db`。**冷库不可重建**，索引层可以重建。

停桥后备份：`Copy-Item "<插件目录>\v2\data" "<备份目录>\v2-data-<日期>" -Recurse`，配置同样 `Copy-Item` 一份 `cordis.patch.yml.bak-<日期>`。

回滚：`dsh plugin --profile <profile> remove dsh-libmem` + 恢复 `cordis.patch.yml` 备份 + 重启。1.6 对老数据是**增表不改表**（`memories` / `facts` 不动），所以数据不用回滚。

## 7. 已知限制（挑最要紧的说）

1. **1.6 未过生产验收**，只可做只读灰度实验台。切生产前必须过四关：外部路径归零、状态/分段随 header 重建、前端正式部署、**回滚演练一次**（现在三档备份在，但一次都没真跑过）。
2. **DSH 0.3 未测**：只保证 0.2.2-rc.5（当前安装版）上的行为。
3. **状态层收益未证明**：44 题多事实 11/15 vs 5/15、**McNemar p=0.0703 未过 0.05**；单事实 p=1.0。扩到 52 组才显著（37/51 vs 17/51），但那不是 44 题口径，不能当结论。
4. **工具面 38**（内核侧；1.5.1 是 41）。变少是知识库三合一的结果，6 个旧名只在 HTTP 边界兼容、**不进注册表**；DSH 工具面仍是 21 个 `libmem_*`。看到 41 就是还连着旧桥。
5. **版本链 vc1 默认关**：+3/−0（70→73/85）但 **p=0.25**、真实留出集 0 触发，而且**没登记进 `features.DEFAULTS`** —— 配置文件改不开，只能走环境变量。别把它当今天的分数。
6. **核心记忆不生效**：14 行只在沙箱库，运行时 `header.db` 没这张表，开关打开也是空段；上限 10 还会静默截掉 4 条 preference。
7. **前端只到桩**：DSH 仍加载生产 `lib` + 8768，真状态页显示"接口未挂载"；`/libmem/status` 里没有 `state` 字段是预期。
8. **采纳率不可对外报**：采集默认关，`adoption_events` 41,984 条是回填的，90 条人工金标没做，现有 κ 来自合成标签。
9. **状态层与分段可能落后 header**：`state2.db` 快照日期仍是 2026-12-10，之后新增的 claim 建了但 `as_of` 看不到；按会话查可能"段看得见、条目空"。
10. **写入侧是副本、桥是串行**：`lib/write/` 与上游 `dsh-cold-memory-watcher` 有 4 处文档化差异，上游改了不会自动同步（`--check-copy` 会吵）；桥里一把锁，换来"不会分叉写入"，代价是并发调用排队（检索 ~500 ms 量级）。

一句话收尾：**把它当"1.5.1 的检索 + 一个只读的『说得清现在』实验台"来用；不要当跨级超越，也不要指望它改善命中率。**

_2026-12-14 ｜ 文档版，只写文档：未改代码、未写库、未碰 8768。_


## 上下文预算（小模型友好）

- 自动回忆默认只注入 **5 条**，单条摘要上限 **500 字符**；可在 `config.yaml` 里调 `recall.maxItems` / `recall.maxChars`。
- 工具描述已压到 240 字符以内；参数细节看 schema，不靠长篇说明。
- 记忆纪律：块里已有 5 条时先直接答；只有缺关键证据或时间不对时才补一次 `libmem_search`，不要每轮先翻记忆。
- 如果本地小模型仍然觉得吵，把 `recall.mode` 设为 `strict`（只认点名/回溯词），或 `off`（只留工具）。
