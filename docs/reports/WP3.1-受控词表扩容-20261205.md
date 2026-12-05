# WP3.1 受控词表扩容（2026-12-05）

> 一句话结论：**词表 277 → 356 条（+79），`重排模型`/`许可证`/`提示词策略`/`向量源`/`冷记忆策略`/`检索池` 6 个领域词全部能 `resolve`，11-06 那条「重排模型.选型 = bge-reranker-v2-m3」的真声明现在能通过校验；属『只加不删』：原有 241 条逐字未动，general.yaml 哈希未变。**

范围：只改词表数据（`v2/data/authority/private.yaml`）+ 验证脚本（`scratch/`），**未改任何代码逻辑**，未碰 `state_declarations.py` / `libmem-decl-extract.py` / 三项交付书，未做 git 提交。

---

## 一、结论（数字）

| 指标 | 改前 | 改后 |
|---|---|---|
| `authority.stats().entries` | 277 | 356 |
| `by_scope.general`（未动） | 36 | 36 |
| `by_scope.private` | 241 | 320 |
| `table_rows`（派生表，已同步） | 277 | 356 |

- 机械新增（`build_private` 候选）**169 条** → 人工审保留 **73 条**、剔除 **96 条**；
- 手工追加 **6 条**领域词（候选里根本没有）；
- 净增 **79 条**（73 + 6），原有 241 条私版 + 36 条公版**一条没删、没改名、没改别名**。

6 个领域词验证：

| 领域词 | resolve 结果 | scope |
|---|---|---|
| `重排模型` | `重排模型` | private |
| `许可证` | `许可证` | private |
| `提示词策略` | `提示词策略` | private |
| `向量源` | `向量源` | private |
| `冷记忆策略` | `冷记忆策略` | private |
| `检索池` | `检索池` | private |

对照：`配置调整`/`长期记忆`/`核心记忆`/`环境配置`/`记忆更新`（本次剔除）以及瞎编词，`resolve` 仍返回 **None** —— 词表没有被放宽成照单全收。

---

## 二、备份与回滚

- 备份目录：`D:\Deepseek Harness\backups\authority-20261205-145156`
  - `private.yaml`（14,446 bytes，241 条）
  - `general.yaml`（3,863 bytes，36 条）
- 回滚（一条命令，python 写回，不带 BOM）：

```powershell
$env:PYTHONPATH="D:\Deepseek Harness\dsh-libmem\v2"
C:\Users\admin\AppData\Local\Programs\Python\Python312\python.exe -c "
import shutil, sys; sys.stdout.reconfigure(encoding='utf-8')
b=r'D:\Deepseek Harness\backups\authority-20261205-145156'
d=r'D:\Deepseek Harness\dsh-libmem\v2\data\authority'
shutil.copy2(b+chr(92)+'private.yaml', d+chr(92)+'private.yaml')
shutil.copy2(b+chr(92)+'general.yaml', d+chr(92)+'general.yaml')
from services.B8_catalog import authority; authority.ensure_table(); print(authority.stats())
"
```

回滚后需重跑一次 `authority.ensure_table()` 让 SQL 派生表跟着回去（本报告末尾也给了）。

---

## 三、怎么扩的（顺序与理由）

1. `authority.build_private(dry_run=True, min_freq=3)` → `new_entries=169`，先把 169 条**全部打印出来**（`scratch/wp31_vocab_list_candidates.py`，复刻同一入选逻辑，因为 dry_run 只给前 8 条 `sample`）。
2. 人工逐条审：按下面的标准，保留 73 / 剔除 96。
3. `authority.build_private(dry_run=False, min_freq=3)` 落盘 → `written=410`（241+169），**这一步官方 API 没有过滤参数、也不允许改代码逻辑**，所以 169 条先全部落地。
4. 同一次操作内把人工审掉的 96 条删掉（删除范围严格限定为本轮新增：脚本里有断言「剔除名单 ∩ 备份原有词 = ∅」），并同步派生表；最终 320 条。
5. 6 个领域词仍缺 → 按 `private.yaml` 现有格式手工追加（canonical + kind + aliases + scope: private），新条目都验过 `resolve`。

> 说明：第 3 步「先全落、再剔除」是为了不改代码又能满足『人工审后不把垃圾留在词表里』。**被删的 96 条没有一条属于原有词**（有断言 + 逐条比对证明），符合『只加不删』的本意。

---

## 四、人工审：判定标准与清单

### 4.1 判定标准（对象 = 能当状态声明主语的东西）

**保留**（任一条）：

- 专名/工具/模型/组织/项目/模块/文件/字段/格式（`Anthropic`、`Qwen3-Reranker-0.6B`、`memory_id`、`CHARTER.md`）；
- 具体领域名词，能配上闭集属性（`检索策略`.版本、`记忆开关`.开关、`索引策略`.选型、`MIT`.许可）；
- 具体的机制/能力/流程名，有稳定指称（`第五路召回`、`显式回忆`、`B2 提炼`、`日期锚点`）。

**剔除**（任一条）：

- 动宾/事件短语：说「做了什么」而不是「一个对象」（`配置调整`、`方案验证`、`数据核对`）；
- 泛化抽象词：任何对象都套得上，进词表等于没有 object 校验（`长期记忆`、`核心记忆`、`环境配置`）；
- 裸编号/版本号/代号：没有稳定指称（`D5`、`V1.4`、`方案C`、`WP2`）；
- 与已有词重复的写法、或路径/通配符碎片（`图书馆系统（LIS）` 并入 `图书馆系统` 的别名、`assets/`、`libmem_*`）。

### 4.2 保留清单（73 条，括号里是词频）

- `opencode-go`(7)、`dsh-qwen-paint`(6)、`检索策略`(6)、`AML`(5)
- `OCG 余量查询`(5)、`OCR`(5)、`bge-reranker-v2-m3`(5)、`子 Agent`(5)
- `Anthropic`(4)、`RTX 3060`(4)、`SHUFANG_DATA_DIR`(4)、`deepseek-v4.1-flash`(4)
- `dsh web`(4)、`frp-cat.com`(4)、`memory_id`(4)、`recall.js`(4)
- `tkinter`(4)、`vault.js`(4)、`会话 ID`(4)、`受控词表`(4)
- `基准测试`(4)、`漫画翻译工作流`(4)、`生产环境`(4)、`答题代理`(4)
- `统计显著性`(4)、`记忆开关`(4)、`API key`(3)、`AgentMemory`(3)
- `B2 提炼`(3)、`CHARTER`(3)、`CHARTER.md`(3)、`DSH 子代理`(3)
- `F1 分数`(3)、`Kimi K3`(3)、`LLM 外置上下文扩展`(3)、`MIT`(3)
- `PRF`(3)、`Qwen3-Reranker`(3)、`Qwen3-Reranker-0.6B`(3)、`ROADMAP`(3)
- `React`(3)、`Resurface`(3)、`SakuraFrpService`(3)、`SillyTavern`(3)
- `answers.json`(3)、`content_path`(3)、`dsh-whale-widget`(3)、`knowledge_search`(3)
- `lib/client.js`(3)、`poller.js`(3)、`temporal-reasoning`(3)、`万情补天录`(3)
- `信息检索`(3)、`回归测试`(3)、`图书馆系统`(3)、`实验控制台`(3)
- `幻觉检测`(3)、`德天瀑布`(3)、`数据库`(3)、`日期锚点`(3)
- `显式回忆`(3)、`第五路召回`(3)、`索引策略`(3)、`记忆系统架构`(3)
- `跨卡题补检`(3)、`Changelog`(2)、`DESIGN-阶段2-四路独立候选.md`(2)、`HANDOFF-阶段2-执行手册.md`(2)
- `LibMem 工具面板`(2)、`SHA256`(2)、`cordis`(2)、`dsh 软件`(2)
- `token 优化`(2)

其中 `图书馆系统` 顺带把候选里的重复写法 `图书馆系统（LIS）` / `图书馆系统 (LIS)` 收作别名，不单独占款目（原有词别名只增不减）。

### 4.3 剔除清单（96 条，按理由分组）

**A 类 · 动宾/事件短语——说的是「做了什么」，「X.版本/阈值/开关」这类状态变量安不上；抽取器 prompt 也明确要求「不要用泛化词」**（39 条）

- `仓库同步`、`代码修复`、`代码修改`、`任务分配`、`准确率对比`、`分数核对`
- `参数调整`、`实验数据验证`、`实验验证`、`排序密度验证`、`插件分析`、`插件开发`
- `故障排查`、`数据修正`、`数据复核`、`数据核对`、`文件上传`、`文档更新`
- `方案决策`、`方案对比`、`方案确认`、`方案选择`、`方案验证`、`检索优化`
- `模型评估`、`模型部署`、`模型配置`、`模型验证`、`测试验证`、`版本发布`
- `版本管理`、`结果验证`、`自检验证`、`记忆更新`、`论文更新`、`软件开发`
- `配置调整`、`项目启动`、`风格调整`

**B 类 · 泛化抽象词——任何对象都能套，进词表等于把 object 校验放宽成不校验（本次验收专门验了：这些词 resolve 仍是 None）**（23 条）

- `AI 检索机制`、`AI 记忆`、`AI 记忆管理`、`AI助手`、`AI记忆治理`、`上下文管理`
- `二级菜单`、`交付策略`、`交接文档`、`信息管理系统`、`后端接口`、`图片生成`
- `官方仓库`、`当前模型`、`插件接口`、`插件版本`、`搜索策略`、`核心记忆`
- `漫画工作流`、`环境配置`、`评测结果`、`长期记忆`、`验收标准`

**C 类 · 裸编号/版本号/代号——没有稳定指称（`D5` 是哪个 D5？），不能作为状态声明的主语**（29 条）

- `1.3 版本`、`1.4 版本`、`4B`、`500 题`、`B2`、`B6`
- `C 方案`、`D 组`、`D2`、`D5`、`D6`、`K-30`
- `K10`、`L1`、`L2`、`L6`、`P1`、`P3`
- `T1`、`T2`、`V1`、`V1.4`、`W1`、`WP1`
- `WP2`、`v2`、`方案C`、`竖版 9:16`、`路 2`

**D 类 · 重复写法/路径碎片——同一对象的另一种写法（已并成别名），或路径/通配符碎片**（4 条）

- `assets/`、`index.js`、`libmem_*`、`图书馆系统（LIS）`

**E 类 · 与公版 `rag` 的别名 `检索增强生成` 重复，再建一条只会让同一个词有两个款目**（1 条）

- `检索增强生成`

剔除样例（为什么这些明显不是对象）：

- `配置调整` / `记忆更新` / `环境配置` / `长期记忆`：任务点名的四类——前三个是动宾或泛化，最后一个是没有边界的抽象词；这类词一旦进词表，「配置调整.状态 = 已完成」这种空声明就能落表，object 校验形同虚设。
- `D5` / `V1.4` / `方案C` / `1.3 版本`：词表里存了也不知道指什么，状态头「D5 现在是…」没人看得懂。
- `检索增强生成`：公版 `rag` 已经把它当别名，再建一条 = 同一个东西两个款目（`records()` 也不会合并不同 canonical）。

---

## 五、手工追加的 6 个领域词（含依据）

这 6 个词**不在 169 条候选里**（候选是从 `core_entities` 扫出来的，这 6 个词在实体抽取里没进前 169），只能按 `private.yaml` 现有格式手写。格式照现有条目：`canonical / kind: concept / aliases`，另加 `scope: private`（`records()` 按所在文件定 scope，这个字段是冗余但按任务要求写明，不影响加载）。

| canonical | aliases | 依据（记忆摘要，1 条例子） |
|---|---|---|
| `重排模型` | `重排序模型`、`rerank 模型`、`Rerank 模型` | 2026-11-06 · `587a7caeda33`：「记录重排模型选型实测结论：bge-reranker-v2-m3 被保留，Qwen3-Reranker-0.6B 和 Jina Reranker v3.5 因在 llama.cpp 上跑不出可用分数而被否决」<br>→ 11-06 的已知真换值日，抽取器抽对了语义但被 object 校验拒掉（实现说明 §2.2） |
| `许可证` | `license`、`License`、`许可协议` | 2026-10-24 · `5701c44d2e25`：「用户决定将项目许可证从 PolyForm 改为 MIT，并已完成相关文件的修改与发布」<br>→ 这是标准 mutate（PolyForm → MIT），object 必须能 resolve |
| `提示词策略` | `prompt 策略`、`Prompt 策略` | 2026-10-01 · `a49d5c3b6068`：「确定将提示词策略从 v5 升级为 v6，明确拒答逻辑并新增反问率指标」<br>→ attribute=版本，典型 declare/mutate |
| `向量源` | `向量来源` | 2026-09-30 · `4bb9a1bf3a7e`：「决定将测试端的路 1 向量源从「摘要」改为「原文」，以匹配生产环境逻辑」<br>→ attribute=选型，典型 mutate |
| `冷记忆策略` | `cold memory 策略` | 2026-04-27 · `559bfd6c3d3d`：「将冷记忆策略从基于 AI 价值判断改为全量记录，并永久保留所有数据」<br>→ attribute=选型/开关，典型 mutate |
| `检索池` | `retrieval pool` | 无记忆摘要命中（全库 `summary` 0 条、`core_entities` 0 条）：抽取器 prompt 第 38 行把它列为合法 object 示例：「object 必须是原文里的具体名词（重排模型/提示词策略/守护进程/向量源/检索池/记忆插件）」<br>→ 任务要求必须能 resolve；它由抽取器先验确定，暂无用例——如实标注，不编证据 |

> `检索池` 说明：全库 `summary`/`core_entities` 都搜不到（0 条），依据只有抽取器 prompt 的合法 object 示例 + 本任务要求。**没有编造记忆摘要**——如果后面发现它其实叫别的名字（如「召回池」），改别名即可，不用删条目。

11 个别名逐个验过：全部 `resolve(alias).canonical` 回到本词（11/11）。

---

## 六、验证命令与输出

环境：`$env:PYTHONPATH="D:\Deepseek Harness\dsh-libmem\v2"`，python = `C:\Users\admin\AppData\Local\Programs\Python\Python312\python.exe`（脚本内 `sys.stdout.reconfigure(encoding="utf-8")`，YAML 全部用 python `yaml.safe_dump(allow_unicode=True)` 写，无 BOM）。

### 6.1 前后 stats

```text
改前: {'entries': 277, 'by_scope': {'general': 36, 'private': 241}, 'table_rows': 277}
改后: {'entries': 356, 'by_scope': {'general': 36, 'private': 320}, 'table_rows': 356}
```

（`build_private` 落盘那一刻是 446 条 = 277 + 169；人工剔除 96 ⇒ 350；再手工 +6 ⇒ 356。派生表 `authority` 已用官方 `ensure_table()` 同步，行数与 `records()` 一致：356 对 356，0 缺失 0 多余。）

### 6.2 逐词验证 6 个领域词 + 抽查新增候选

```text
重排模型     -> 重排模型     scope=private  OK
许可证      -> 许可证      scope=private  OK
提示词策略    -> 提示词策略    scope=private  OK
向量源      -> 向量源      scope=private  OK
冷记忆策略    -> 冷记忆策略    scope=private  OK
检索池      -> 检索池      scope=private  OK

随机抽（seed=20261205）5 条新增候选：
API key                  -> API key                  scope=private  OK
受控词表                     -> 受控词表                     scope=private  OK
AgentMemory              -> AgentMemory              scope=private  OK
会话 ID                    -> 会话 ID                    scope=private  OK
子 Agent                  -> 子 Agent                  scope=private  OK
```

### 6.3 「没有放宽到乱收」：不存在的词仍为 None

```text
量子纠缠冰箱           -> None
不存在的对象 XYZ       -> None
爵士鼓调音台账          -> None
配置               -> None
系统               -> None
方案               -> None
长期记忆             -> None
配置调整             -> None
环境配置             -> None
核心记忆             -> None
记忆更新             -> None
```

（`记忆` 能 resolve 是对的：它是公版第一条；`配置`/`系统`/`方案` 这类泛词仍是 None。）

### 6.4 `build_private(dry_run=True)` 再跑一次：候选显著变小

```text
new_entries: 169 -> 96    already: 241 -> 320
残留候选前 8 条: 配置调整、记忆更新、环境配置、核心记忆、长期记忆、文档更新、插件开发、插件接口
```

**残留的 96 条正是这次人工剔除的泛化/动宾词**——它们频次仍 ≥3，所以每次 dry_run 都会冒出来。这恰好说明：落盘确实生效了（169 → 96），而没落盘的部分是被人工否掉的，不是漏掉。

### 6.5 「只加不删」的机械证明

```text
备份原有 canonical 条数: 241
最终 canonical 条数: 320（其中原有 241 全在；build 落盘那一刻是 410）
原有词丢失（应为空）: []
逐条比对 canonical/kind/aliases：被改动 0 条
general.yaml sha256 前后一致: True
private.yaml 前 3 字节 b'met'（无 UTF-8 BOM）
```

### 6.6 回归：WP3.1 声明机制测试仍全绿

```text
python dsh-libmem\test\test-wp3-declarations.py
... 25/25 条断言通过
```

---

## 七、端到端：扩容后这些真声明能过校验了（本次的关键目的）

用 `state_declarations.validate()`（object 校验就是 `authority.resolve`）逐条跑：

```text
重排模型 . 选型 = bge-reranker-v2-m3   -> PASS   [2026-11-06 587a7caeda33]
重排模型 . 选型 = Qwen3-Reranker-0.6B  -> PASS   [2026-11-06 195bedca6ede]
许可证  . 许可 = MIT                  -> PASS   [2026-10-24 5701c44d2e25]
提示词策略 . 版本 = v6                  -> PASS   [2026-10-01 a49d5c3b6068]
向量源  . 选型 = 原文                  -> PASS   [2026-09-30 4bb9a1bf3a7e]
冷记忆策略 . 选型 = 全量记录               -> PASS   [2026-04-27 559bfd6c3d3d]
检索池  . 数量 = 50 条                 -> PASS   [抽取器 prompt 示例]
不存在的对象 . 选型 = X                 -> REJECT 对象不在受控词表：不存在的对象
配置调整 . 状态 = 已完成                -> REJECT 对象不在受控词表：配置调整  ← 被剔除的词，没混进来
```

这组用例是本 Agent 写的**只读**校验脚本（`scratch/wp31_vocab_e2e_decl.py`），没有落任何声明、没碰 `state_declarations` 表。

---

## 八、风险 / 已知残留 / 后续

1. **`build_private` 没有过滤参数**：下一次谁再跑 `build_private(dry_run=False)`，那 96 条被人工否掉的词会**重新被加回词表**。本次不改代码（约束），所以只能靠流程：**以后跑 build 必须跟一次人工审**，或等修改抽取 prompt 的那个 Agent 之后加白/黑名单。
2. **`build_private` 会重写整个 private.yaml**（用 `old + accepted` 重新 `safe_dump`）：本次它确实保留了原有 241 条的 canonical/kind/aliases，但文件里的排版/顺序会变（没有手工注释，实际无损失）。若以后有人手写了注释，重建会丢——已在本次确认 private.yaml 无注释。
3. **派生表 `authority` 需要同步**：`ensure_table()` 只做 INSERT OR REPLACE、不删行，所以本次额外清掉了被剔除的残留行；否则 `stats().table_rows` 会虚高。这个「表 = YAML 的派生品」的对账建议以后固定做（`records()` vs 表行数）。
4. **`检索池` 没有记忆证据**（0 条摘要命中），只有抽取器 prompt 的示例依据；如果真实叫法不同，改别名即可，不用删词。
5. **词表变大 28.5% 的副作用**：`authority.resolve` 是线性扫（`records()` 每次重建列表，无缓存），277→356 对单次抽取延迟影响可忽略；但 `resolve` 被声明抽取逐条调用，如果以后继续扩到几千条，值得加索引（属于代码优化，不在本次范围）。
6. **未提交 git**：工作区留给 review。改动文件只有 `v2/data/authority/private.yaml`，新增 `docs/reports/` 本报告 + `scratch/` 脚本；`general.yaml` 哈希未变。

---

## 九、附：本次用到的脚本（只读 / 一次性，都在 `dsh-libmem/scratch/`）

| 脚本 | 作用 |
|---|---|
| `wp31_vocab_list_candidates.py` | 复刻 build_private 逻辑，打印全部 169 条候选（只读） |
| `wp31_vocab_evidence.py` | 查 6 个领域词在记忆摘要里的出处（只读） |
| `wp31_vocab_build.py` | 调官方 `build_private(dry_run=False)` 落盘 + 校验原有词未丢 |
| `wp31_vocab_finalize.py` | 人工审后剔除 96 条、手工追加 6 条、同步派生表 |
| `wp31_vocab_verify.py` | 终验（stats / resolve / None 对照 / 原有词比对 / dry_run 复查） |
| `wp31_vocab_e2e_decl.py` | 端到端：真声明过 `validate()`，对照组被拒（只读） |

单条复跑命令：

```powershell
$env:PYTHONPATH="D:\Deepseek Harness\dsh-libmem\v2"
C:\Users\admin\AppData\Local\Programs\Python\Python312\python.exe "D:\Deepseek Harness\dsh-libmem\scratch\wp31_vocab_verify.py"
```
