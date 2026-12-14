import os, json, re, hashlib, sys, threading
from datetime import datetime

from services.shared.atomic_io import atomic_write_text, file_lock


def _eprint(*args, **kwargs):
    """后台日志一律走 stderr（stdio MCP 的 stdout 是 JSON-RPC 通道）。

    提炼现在由 MCP 进程内的冷库轮询自动触发，被 `extract_warm_from_date` 与
    `filter_warm_by_relevance` 调到的模型日志都会经过这里。
    """
    kwargs.setdefault("file", sys.stderr)
    print(*args, **kwargs)


# ---------------------------------------------------------------- 写入去重（2026-09-23）
#
# 为什么需要：`extract_warm_from_date` 是「先把文件里已有的 id 读进 existing_ids，
# 再逐条提炼并追加」。如果两个线程同时跑同一天（冷库轮询与手动 `memory_extract`
# 是会并发的），两边都在**对方写盘之前**读完了 existing_ids，于是同一个 ref 被写两遍。
# 实测：2026-09-23 的 `ref=2026-09-23#125917342003` 写了两条，createdAt 只差 131ms，
# 两条摘要还不一样 —— 温层就此多出一条重复行（白烧一次小模型调用，
# 而且哪条摘要最终生效变成了「谁后写谁赢」）。
#
# 修法：模块级锁 + 每个日期一份「已写 id」集合。锁只圈住
# 「查重 → 追加 → 记账」这一小段，不圈住慢吞吞的模型调用（那是 6s/条）。
_WRITE_LOCK = threading.Lock()
_WRITTEN_UIDS: dict[str, set] = {}

# 助手回复中的错误模式——这些回复不应该被提炼为记忆
_ERROR_PATTERNS = [
    "抱歉", "请检查", "空回复", "API 配置", "API Key", "模型返回空",
    "backend.exe", "无法连接", "连接失败", "超时", "错误",
    "请确认后端", "未初始化", "请先配置",
]

# ★ 2026-12-08：写入侧门槛改为环境变量可调，默认值与改前**逐字相同**（10/400/15）。
#   为什么：自造冲突 bench（17 段）被这两条规则吃掉 14 段 —— 9 段压根没有助手、
#   8 段只有 12~20 字的「记下了：X」回声，于是全被判成寒暄/错误回复，后面检索再准
#   也看不到这些事实（见 docs/reports/自造冲突bench-交付层-20261208.md）。
#   不直接改默认值的原因：放宽会放进更多寒暄/错误回复，得先能量化噪声；所以做成
#   「生产默认不动、bench/回填用 env 放宽」，噪声抽查也在同一套口径下跑。
_DEFAULT_MIN_USER = 10
_DEFAULT_MIN_ASSIST = 400
_DEFAULT_MIN_ASSIST_ERROR = 15

#: 喂给抽取模型的原文窗口（user / assistant **各**截这么多字）。
#:
#: ★ 2026-12-10（G1 真实库断点）：原值 500。真实库盲测 P9 的旧值「每 30 分钟」
#:   在 user+assistant 去空白后的第 597 字，而 500/500 窗口只有 476 字
#:   （user 31 + assistant 前 500 去掉空白），整个旧值被挡在窗外 → facts 为空
#:   → G1 判不出「已作废」。提到 800 后窗口长 643 字，旧值进窗。
#:   代价：单条 prompt 多约 600 字，小模型输入变长——只影响抽取耗时，不影响落库结构。
#:   回退：`LIBMEM_WARM_PROMPT_WINDOW=500`（不写生产 config）。
_DEFAULT_PROMPT_WINDOW = 800


def _prompt_window() -> int:
    """当前抽取窗口；env 可覆盖（沙箱/回退用），非法值回默认 800。"""
    return _int_env("LIBMEM_WARM_PROMPT_WINDOW", _DEFAULT_PROMPT_WINDOW)


def _int_env(name: str, default: int) -> int:
    """读一个整数环境变量；缺失或非法一律回默认值（绝不因坏配置中断提炼）。"""
    raw = str(os.environ.get(name, "")).strip()
    if not raw:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _limits() -> tuple:
    """当前生效的三条门槛：(user 短, assistant 短, 助手回复判错误)。

    每次调用都重读 env —— 测试在导入后改 env 即可生效，不用 reload 模块。
    默认值 = 改前硬编码值，所以不设 env 时生产行为不变。
    """
    return (_int_env("LIBMEM_WARM_MIN_USER", _DEFAULT_MIN_USER),
            _int_env("LIBMEM_WARM_MIN_ASSIST", _DEFAULT_MIN_ASSIST),
            _int_env("LIBMEM_WARM_MIN_ASSIST_ERROR", _DEFAULT_MIN_ASSIST_ERROR))


def _is_error_response(text: str) -> bool:
    """检查助手回复是否属于错误/无意义回复"""
    _min_user, _min_assist, min_assist_error = _limits()
    text_short = text[:100]
    for pattern in _ERROR_PATTERNS:
        if pattern in text_short:
            return True
    if len(text.strip()) < min_assist_error:
        return True
    return False


def _skip_reason(user: str, assistant: str) -> str:
    """写入侧该不该筛掉这一轮：返回 "" = 放行，否则是规则名。

    与 `extract_warm_from_date` 里的两次 continue 一一对应。抽成函数只为两件事：
    单测能直接打；抽样脚本按**同一份口径**判断，不另抄一份规则出去走样。
    """
    min_user, min_assist, _ = _limits()
    if len(user) < min_user and len(assistant) < min_assist:
        return "short_turn"
    if _is_error_response(assistant):
        return "error_response"
    return ""

def _protocol_prompt(user: str, assistant: str) -> str:
    """按「模型协议」表生成 prompt；协议不可用时回退旧 prompt（绝不中断提炼）。

    ★ 2026-12-08（facts 接入，`features.warm_facts` 默认关）：
      开关关时 `facts_vocab=None` → `build_prompt` 输出与接入前**逐字一致**；
      开关开时才追加 facts 段与受控属性词表。
    """
    try:
        from .protocol import build_prompt
        slots = _task_type_slots()
        vocab = None
        try:
            from . import facts as _facts
            if _facts.enabled():
                vocab = _facts.PROMPT_VOCAB
        except Exception:                                    # noqa: BLE001
            vocab = None
        return build_prompt(user, assistant,
                            task_values=slots.get("task_values", "").replace(" ", "").split("/"),
                            task_judges=slots.get("task_judges", ""),
                            facts_vocab=vocab)
    except Exception:                                            # noqa: BLE001
        return EXTRACT_PROMPT.format(user=user, assistant=assistant, **_task_type_slots())


def _protocol_validate(result, keep_facts: bool = False) -> dict:
    """按协议表校验输出；失败不丢整条，只记日志（能救的字段留下）。

    `keep_facts=True`（仅 `features.warm_facts` 开）时先把 `facts` 摘出来，
    避免被协议表当成"未知字段"丢弃；facts 的校验在 `_payload_from_result` 里做。
    """
    raw_facts = None
    if keep_facts and isinstance(result, dict) and "facts" in result:
        raw_facts = result.get("facts")
        result = {k: v for k, v in result.items() if k != "facts"}
    try:
        from .protocol import validate
        cleaned, errors = validate(result)
        if errors:
            _eprint(f"  [协议] {len(errors)} 处不合规：" + "；".join(errors[:4]))
        out = cleaned if cleaned else (result or {})
    except Exception:                                            # noqa: BLE001
        out = result or {}
    if keep_facts and raw_facts is not None:
        out["facts"] = raw_facts
    return out


def _get_warm_dir() -> str:
    from services.shared.config.loader import get_data_path
    path = get_data_path("warm_dir", "./data/warm")
    os.makedirs(path, exist_ok=True)
    return path

EXTRACT_PROMPT = """从以下对话记录中提取关键信息，生成一条温记忆 JSON。

格式: {{
  "task_type": "下面七类中的**一个**",
  "summary": "一句话摘要",
  "topics": ["关键词1","关键词2"],
  "entities": ["核心名词/项目/技术，最多4个"],
  "relations": ["主语→谓语→宾语因果短句，最多3条"],
  "temporal": ["时间/阶段标签，最多2个"],
  "drafted": false
}}

★ task_type 的封闭取值（只能用这些，**不许自造**）：{task_values}

★ 标引视角：**这条对话记录的是哪一种活动**（回顾式），不是"用户想干什么"。
  摘要里的动词是有用的线索（决定/改为/采用 → 决策；测试/对比/确认 → 验证）。

task_type 判据：
{task_judges}

规则:
- task_type: 必须从上面七类里选**一个**，不许自造、不许留空
- entities: 禁止提取"AI、项目、东西"等泛词
- relations: 必须是"主语→谓语→宾语"的因果链
- temporal: 优先提取"版本号、月份、阶段名"
- 数组字段如果没有内容则填空数组[]

只返回 JSON，不要其他内容。

对话:
用户: {user}
助手: {assistant}
JSON:"""


def _task_type_slots() -> dict:
    """把封闭取值与判据从 `task_types.yaml` 取出来填进 prompt。

    为什么不在 prompt 里写死：**没有编目规则的字段等于没有字段**。
    取值与判据是「数据」，改 YAML 就能改标引口径，不用动代码。
    取不到时退回一份最小占位（绝不静默编造词表）。
    """
    try:
        from services.shared import task_types as TT
        return {"task_values": " / ".join(TT.values()), "task_judges": TT.judge_block()}
    except Exception:                                            # noqa: BLE001
        return {"task_values": "研究 / 决策 / 验证 / 规划 / 闲聊 / 求助 / 其他",
                "task_judges": "（判据文件不可用，按上面取值就近选择）"}


RELEVANCE_FILTER_PROMPT = """从以下记忆摘要中，选出与用户问题真正相关的条目。返回 JSON 数组，包含相关条目的序号(从0开始)。

用户问题: {question}

{entries}

相关序号数组:"""

def _read_warm_ids(filepath: str) -> set:
    """读文件里现存的 id 集合（写入前的查重用）。"""
    ids = set()
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    ids.add(json.loads(line.strip()).get("id", ""))
                except Exception:
                    pass
    return ids


def _append_warm_entry(filepath: str, payload: dict, date_str: str,
                       uid: str, existing_ids: set) -> str:
    """把一条温记忆追加进当天 jsonl，返回 "ok" / "dup"。

    为什么是「开→写→关」而不是在 for 循环外开一个长期 `open(..., "a")`：
    持有追加句柄时，`update_warm_entry_call_count()` 的整文件重写会踩上来 ——
    重写在 POSIX 上把文件换成新 inode，追加句柄还指着旧的，之后写的全部落进
    一个没人读的文件；在 Windows 上重写直接撞共享冲突失败。每次追加多开一次
    文件的代价，相对每条 6s 的小模型调用可以忽略。

    查重必须在**锁里重读文件**：`existing_ids` 是循环开始时的快照，而模型调用
    期间另一个进程完全可能已经写进了同一条（跨进程去重是 2026-09-25 补的，
    此前只有进程内的 `_WRITE_LOCK`，挡不住另一个解释器实例）。
    """
    with file_lock(filepath):
        with _WRITE_LOCK:
            if uid in _read_warm_ids(filepath):
                return "dup"
            with open(filepath, "a", encoding="utf-8") as wf:
                wf.write(json.dumps(payload, ensure_ascii=False) + "\n")
                wf.flush()
                os.fsync(wf.fileno())
            _WRITTEN_UIDS.setdefault(date_str, set()).add(uid)
            existing_ids.add(uid)
    return "ok"


def _facts_enabled() -> bool:
    """facts 层是否开（默认关；开关见 `services/shared/features.py`）。"""
    try:
        from . import facts as _facts
        return bool(_facts.enabled())
    except Exception:                                            # noqa: BLE001
        return False


def _payload_from_result(result: dict, entry: dict, date_str: str, uid: str,
                         extract_source: str = "") -> tuple[dict, dict | None]:
    """把模型输出拼成落盘 payload。

    ★ 2026-12-08：`features.warm_facts` 关时返回的字典**与接入前逐字相同**
      （没有 facts / raw_excerpt / status 三个键）；
      开时才追加 facts（已逐字校验）、raw_excerpt（≤300 字原文）、status=unknown。
    """
    payload = dict(result)
    payload["id"] = uid
    payload["ref"] = f"{date_str}#{entry.get('id','')}"
    payload["callCount"] = 0
    payload["createdAt"] = datetime.now().isoformat()
    payload["source_date"] = date_str
    # ★ 2026-12-02（v1.4.3）：冷库行的 `session_id` 透传进温层。
    #   为什么必须做：温层是 B3 的**唯一原料**，B3 用 `bulk_insert()` 重写整批
    #   记忆。温层不带这一列，重提炼就等于拿空值去覆盖库里已经回填好的值
    #   （实测会把 571 条 session_id 全冲掉，见 sqlite_store 的 UPSERT 注释）。
    #   取不到时写 `None`（JSON null），**不编造** —— B3 侧的 COALESCE 会保留旧值。
    payload["session_id"] = entry.get("session_id") or None
    # ★ 2026-12-10：记忆级来源标记（cloud:model / local:model）。
    #   空串表示「历史数据、来源不明」，不要伪造成 local —— 那会让回填算错对象。
    if extract_source:
        payload["extract_source"] = extract_source

    fstats = None
    if _facts_enabled():
        try:
            from . import facts as _facts
            original = f"{entry.get('user', '')}\n{entry.get('assistant', '')}"
            facts, fstats = _facts.validate_facts(
                result.get("facts"), original, date_str)
            # ★ 2026-12-10：给每条 fact 打来源，便于**按条**分清云端/本机产物。
            #   没有它，回填/覆盖时不知道这条是谁抽的，也没法做分源 A/B（避坑 #15）。
            if extract_source:
                for _fact in facts:
                    _fact["src"] = extract_source
            payload["facts"] = facts
            payload["raw_excerpt"] = _facts.build_raw_excerpt(original, facts)
            # 逐条猜 status 实测只有 82%/69% 准确率（审计报告 §3.4），一律 unknown；
            # 真正的现行/作废由已有冲突边（features.state_header）在归并层填。
            payload["status"] = "unknown"
        except Exception as error:                               # noqa: BLE001
            _eprint(f"  [facts] 校验失败（保留空 facts，不影响摘要）：{error}")
            payload.setdefault("facts", [])
            payload.setdefault("raw_excerpt", "")
            payload.setdefault("status", "unknown")
    return payload, fstats


def extract_warm_from_date(date_str: str, llm) -> int:
    from services.B1_cold_memory.cold_watcher import read_cold_memory
    entries = read_cold_memory(date_str, max_entries=99999)
    if not entries:
        return 0
    warm_dir = _get_warm_dir()
    filepath = os.path.join(warm_dir, f"{date_str}.jsonl")

    existing_ids = set()
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line.strip())
                    existing_ids.add(e.get("id", ""))
                except: pass
    # 把「文件里的」和「本进程里别的线程刚写进去的」合起来看 —— 否则并发时
    # 两边都只看到文件里的旧内容，各写一遍（2026-09-23 实测踩到）。
    with _WRITE_LOCK:
        shared = _WRITTEN_UIDS.setdefault(date_str, set())
        shared |= existing_ids
        existing_ids = set(shared)

    new_count = 0
    dup_inflight = 0
    total = len(entries)
    for i, entry in enumerate(entries):
        user = entry.get("user", ""); assistant = entry.get("assistant", "")
        # ★ 2026-11-06 修：原先只看 `len(user) < 10` 就整轮跳过，实测造成**实质内容丢失**——
        #   用户说"继续/搞定了"（2~9 字），助手回了 2,000~8,000 字，整轮永久不入库、
        #   检索永远说"没有记录"。实测：冷库 686 条里 101 条没进温层，其中 82 条(81%)
        #   是这条规则拦下的，57 条属于"用户短 + 助手 ≥500 字"，正文合计 12.7 万字符。
        #   修法：**只在"用户短且助手也短"时才跳过**（寒暄/确认类），有实质内容就提炼。
        #   证据：eval/20261106-lis-fix/work/lead/quantify_loss.py
        # ★ 2026-12-08：门槛走 `_skip_reason`（默认 10/400/15，可用 env 放宽；
        #   抽样/单测与这里共用同一份口径，不另抄一份规则）。
        reason = _skip_reason(user, assistant)
        if reason == "short_turn":
            if i % 50 == 0:
                _eprint(f"  [{i+1}/{total}] 跳过（用户与助手都很短）")
            continue
        if reason == "error_response":
            if i % 20 == 0:
                _eprint(f"  [{i+1}/{total}] 跳过（助手回复包含错误信息）")
            continue
        uid = hashlib.md5(f"{date_str}#{entry.get('id','')}".encode()).hexdigest()[:12]
        if uid in existing_ids:
            if i % 20 == 0:
                _eprint(f"  [{i+1}/{total}] 跳过（已存在）")
            continue
        _win = _prompt_window()
        prompt = _protocol_prompt(user[:_win], assistant[:_win])
        backend_name = (llm.extract_backend_name() if hasattr(llm, "extract_backend_name")
                        else getattr(llm.small, "name", "small"))
        _eprint(f"  [{i+1}/{total}] 调用提炼模型 ({backend_name})...", end=" ", flush=True)
        # 2026-12-10：cloud_extract 开 → 云端（失败/没 key 自动回落本机，见 factory）
        if llm and hasattr(llm, "infer_extract_json"):
            result = llm.infer_extract_json(prompt, task_type="warm_extract")
        else:
            result = llm.infer_small_json(prompt, task_type="warm_extract") if llm else {}
        facts_on = _facts_enabled()
        if result:
            result = _protocol_validate(result, keep_facts=facts_on)
        if result and isinstance(result, dict) and "summary" in result:
            payload, fstats = _payload_from_result(result, entry, date_str, uid,
                                                   extract_source=backend_name)
            if _append_warm_entry(filepath, payload, date_str, uid, existing_ids) == "dup":
                dup_inflight += 1
                _eprint(f"重复（另一进程/线程已写入同一条 {uid}），丢弃")
                continue
            new_count += 1
            entities = payload.get('entities', [])
            _eprint(f"OK {payload.get('task_type') or payload.get('type','?')} | {payload.get('summary','')[:40]}" + (f" | entities={entities}" if entities else ""))
            if fstats is not None:
                _eprint(f"     facts {fstats['kept']}/{fstats['input']} 条"
                        f"（quote 通过 {fstats['quote_pass']}/{fstats['quote_checked']}，"
                        f"属性越界丢弃 {fstats['dropped_attribute']}）")
        else:
            _eprint(f"WARN 未提取到有效摘要")
    if dup_inflight:
        _eprint(f"  [去重] 本轮的并发重复写入被拦下 {dup_inflight} 条（否则温层会多出重复行）")
    # ★ P1 心跳（2026-10-12）：提炼是一个工位，跑完留一条"我干完了、结果如何"。
    #   为什么需要：此前工位卡住时不吭声 —— 实测有过"记忆里只留下'正在勘察'，
    #   做没做成查不到"的事故。心跳失败绝不影响提炼结果。
    try:
        from services.shared import heartbeat
        heartbeat.stamp('b2.extract', 'ok' if new_count or not total else 'skipped',
                        counts={'cold_lines': total, 'new': new_count,
                                'already': len(existing_ids), 'dup_blocked': dup_inflight},
                        note=f'{date_str}')
    except Exception:                       # noqa: BLE001
        pass
    # ★ 2026-11-06（A 组 · 工作段改造）：提炼完某天 → 重算该天的**工作段**（派生层）。
    #   为什么挂在这里：段的原料是「当天冷库轮次 + 温层 entities」，而这两样在本函数返回时才是齐的。
    #   三条纪律：① 派生层（只写 segments.db，不删不改任何原有数据）；
    #            ② 失败绝不影响提炼结果（所以整套包在 try 里，异常只打日志）；
    #            ③ 可整体推倒重算（segmenter.recompute_segments / drop_segments）。
    try:
        from services.B2_warm_extract.segmenter import recompute_segments
        _seg = recompute_segments(date_str)
        _eprint(f"  [工作段] {date_str}: 重算 {_seg.get('segments', 0)} 段")
    except Exception as _e:                 # noqa: BLE001
        _eprint(f"  [工作段] 重算失败（不影响提炼）：{_e}")
    return new_count

def load_all_warm_entries() -> list:
    warm_dir = _get_warm_dir()
    entries = []
    if os.path.exists(warm_dir):
        for fname in sorted(os.listdir(warm_dir)):
            if fname.endswith(".jsonl"):
                date_str = fname.replace(".jsonl", "")
                try:
                    with open(os.path.join(warm_dir, fname), "r", encoding="utf-8") as f:
                        for line in f:
                            try:
                                e = json.loads(line.strip())
                                if isinstance(e, dict):
                                    if "source_date" not in e:
                                        e["source_date"] = date_str
                                    entries.append(e)
                            except: pass
                except: pass
    return entries

def update_warm_entry_call_count(entry_id: str, delta: int = 1, ref: str = ""):
    """把某条温记忆的 callCount 加 delta（会影响热度的"常用浮现"回路）。

    2026-09-25 两处加固：
      * **原子写** —— 原先读全文后直接 `open(path, "w")` 重写，写一半进程被杀
        就把当天温层截断（jsonl 一行一条记忆，截断即丢记忆，且没有任何报错）。
        现在走 `atomic_write_text()`（临时文件 + `os.replace()`）；
      * **跨进程锁** —— 与 `_append_warm_entry()` 的追加互斥。此前只有进程内的
        `threading.Lock`，挡不住另一个解释器实例（例如计划任务与 MCP 进程同时跑）。
    """
    warm_dir = _get_warm_dir()
    date_str = ref.split("#")[0] if ref else ""
    if not date_str:
        return
    filepath = os.path.join(warm_dir, f"{date_str}.jsonl")
    if not os.path.exists(filepath):
        return
    try:
        with file_lock(filepath):
            with open(filepath, "r", encoding="utf-8") as f:
                lines = f.readlines()
            modified = False
            for i, line in enumerate(lines):
                try:
                    entry = json.loads(line.strip())
                    if entry.get("id") == entry_id:
                        entry["callCount"] = entry.get("callCount", 0) + delta
                        lines[i] = json.dumps(entry, ensure_ascii=False) + "\n"
                        modified = True
                        break
                except Exception:
                    pass
            if modified:
                atomic_write_text(filepath, "".join(lines))
    except Exception:
        pass

def filter_warm_by_relevance(question: str, candidates: list, llm) -> list:
    if not candidates:
        return []
    if len(candidates) <= 5:
        return candidates
    if not llm or not llm.small:
        return candidates[:5]

    limit = min(len(candidates), 6)
    lines = []
    for i, c in enumerate(candidates[:limit]):
        lines.append(f"{i}. [{c.get('task_type') or c.get('type','')}] {c.get('summary','')}")

    prompt = RELEVANCE_FILTER_PROMPT.format(
        question=question,
        entries="\n".join(lines)
    )

    _eprint(f"  [相关性过滤] {len(lines)} 条摘要...", end=" ", flush=True)
    try:
        result = llm.infer_small_json(prompt, task_type="relevance_filter") if llm else None
    except Exception as e:
        _eprint(f"失败: {e}")
        return candidates[:5]

    if not result:
        _eprint(f"无返回，取前5条")
        return candidates[:5]

    if isinstance(result, list):
        indices = []
        for x in result:
            try:
                if isinstance(x, (int, float)):
                    indices.append(int(x))
                elif isinstance(x, str) and x.strip().isdigit():
                    indices.append(int(x.strip()))
            except: pass
    elif isinstance(result, dict):
        indices = [int(v) for v in result.values() if isinstance(v, (int, float))]
    else:
        indices = []

    filtered = [candidates[i] for i in indices if 0 <= i < len(candidates)]
    _eprint(f"{len(filtered)} 条相关")
    if not filtered:
        return candidates[:3]
    return filtered[:5]
