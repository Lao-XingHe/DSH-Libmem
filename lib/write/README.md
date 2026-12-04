# lib/write —— B1 冷库写入侧（dsh-cold-memory-watcher 的副本）

## 这是什么

`dsh-libmem` 的**写入侧子模块**：监听 DSH 会话事件 + 轮询磁盘会话日志，把
每一轮真人↔助手对话落进书房 OS 的 B1 冷库（`data/cold_vault/YYYY-MM-DD.jsonl`）。

## 它是副本，不是新代码

6 个文件全部来自 `D:\Deepseek Harness\dsh-cold-memory-watcher\lib\`（2026-09-30 版，
当时的 `verify` 套件四支全绿）。**除下面 4 处字面量外，代码逐字节相同**：

| 文件 | 行 | 改动 | 原因 |
|---|---|---|---|
| `index.js` | 文件头 | 补了一段说明 + `@module dsh-libmem/write` | 说明这是副本 |
| `index.js` | `export const name` | `cold-memory-watcher` → `libmem-write` | 状态文件里的 `plugin` 字段 |
| `index.js` | `DEFAULT_STATUS` / `DEFAULT_POLL_STATE` | `'..'` → `'..', '..'` | 文件现在在 `lib/write/`，状态文件要落在包根 |
| `index.js` | `log()` 前缀 | `[cold-memory-watcher]` → `[libmem]` | 日志前缀统一 |

> ★ **2026-10-12：`vault.js` 也改了**（不再是"完全未改"）—— 补**第二道跨进程去重**。
> 两处副本（本目录与 `dsh-cold-memory-watcher/lib/vault.js`）**同步改、保持逐字节一致**，
> 因为漏洞在两边都存在：进程内 `known` 集合挡不住"另一个实例在它建立之前就读过了"。
> 实测证据：同一对 `user+assistant` **逐字节相同**、`id` 不同、**时间差 8 小时**
> （`123242750001` / `204308779002`）。判据与实测见 `dsh-libmem/README.md` §8 第三批的 P0。

`pairing.js` / `session-log.js` / `zstd-frames.js` 原本**完全未改**。

> ★ **2026-11-25：`pairing.js` 也不再是"完全未改"** —— 加了口令词（口水词）去噪：
> `isFillerUserText()` + `SessionPairing` 的 `fillerPolicy`（`keep` / `skip-short` / `skip`，
> **默认 `keep` = 行为与改动前逐字一致**）。这处改动当时只写在代码注释里、没登记到自检，
> 导致 `verify-libmem --check-copy` 从 12-01 起一直红。
> 2026-12-04（1.4.4）把它与 index.js 的 12-01/12-02 改动一起**冻结成行级补丁**
> `bin/write-copy-patch-1.4.4.json`：判据仍是"上游原文 + 补丁 == 本地"，未登记的漂移照样会红。

> ★ **2026-12-02（v1.4.3）：`vault.js` / `poller.js` / `index.js` 又各有一处改动**，
> 目的是把 `session_id` 从"事后回填"改成"**写入即带**"（回填只能补历史，
> 而 B3 的 UPSERT 会用温层的空值把库里的值冲掉，见 v1.4.3 报告）：
>
> | 文件 | 改动 | 说明 |
> |---|---|---|
> | `vault.js` | 新增 `normalizeSessionId()`；`write()` 增加 `sessionId` 入参；行里多一个 `session_id` 键 | 取不到写 `null`，不编造（`'unknown'` 是回填时的标签，不是 id） |
> | `poller.js` | `emit()` 里 `pair.meta.sessionId = sessionKeyOf(entry.file)` | 用 artifact 目录名当物理身份，口径与回填工具一致 |
> | `index.js` | `record()` 把 `pair.meta.sessionId` 透传给 `vault.write()`；`status.lastWrite` 记下 `sessionId` | 事件总线与轮询两条路共用 |
>
> 这三处差异在 `bin/verify-libmem.mjs` 的 `checkCopy()` 里以**显式补丁**的形式
> 被承认（`v143PatchVault` / `v143PatchPoller` / `v143PatchIndex`）：
> 自检仍然会抓"未文档化的漂移"，但不会因为这次已声明的改动而失败。

```powershell
# 看差异
fc.exe /L "D:\Deepseek Harness\dsh-cold-memory-watcher\lib\poller.js" "D:\Deepseek Harness\dsh-libmem\lib\write\poller.js"

## 为什么不直接 `import` 原包

`dsh-libmem` 的定位是「读写一体的那一个记忆插件」。如果靠绝对路径去 import
另一个插件目录里的内部文件，那么「哪天把旧目录删了/挪了」就变成一次**静默**
故障 —— 正好是这个仓反复踩的那类坑（路径解析错了不报错，只是什么都记不下）。
副本 + 上面这张对照表 + `bin/verify-libmem.mjs` 的字节比对，是更笨但可验证的做法。

## 上游更新了怎么办

```powershell
# 看差异
fc.exe /L "D:\Deepseek Harness\dsh-cold-memory-watcher\lib\poller.js" "D:\Deepseek Harness\dsh-libmem\lib\write\poller.js"

# 确认上游改动是有意为之之后：重新复制 5 个未改动文件 + 按上表重做 index.js 的 4 处改动
```

`bin/verify-libmem.mjs --check-copy` 会逐字节比对这 6 个文件与上游，
并列出上面这 4 处预期差异之外的一切偏差 —— 上游漂了会当场失败。

> 1.4.4 起多一个补丁文件 `bin/write-copy-patch-1.4.4.json`（pairing.js 的 11-25 口水词策略、
> index.js 的 12-01 总开关与 12-02 session_id 透传）。比对前会统一行尾（CRLF→LF）再比，
> 所以 Windows 上的行尾差异不会被误报成"未登记漂移"；**行内容改一个字仍然会红**。
