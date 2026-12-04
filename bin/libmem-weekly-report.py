r"""libmem 产品周报（WP2 · 2026-12-04，三项交付书 §2.2.2「每周产出一份 md 周报落 docs/」）

**做什么**
==========
调 `bin/libmem-metrics.py`（子进程，`--json`）拿三个数，产出一份 markdown 周报：
    docs/reports/LibMem-周报-YYYYMMDD.md
内容：三数 + 分子/分母 + 区间 + 样本量 + 与上一份周报的对比（若有）+ 只采集不干预说明。

**脱敏**
========
周报只出现**数字、口径名、样本量、日期**；不出现用户原文、记忆摘要、memory_id。
库路径只留文件名（`header.db`），不写完整路径。

**只读 / 零 LLM**
=================
指标全部由 `bin/libmem-metrics.py` 从 `header.db` 只读计算（连接级 `PRAGMA query_only=ON`），
本脚本只做排版，不连库、不调模型、不写任何数据表。

**用法**
========
    python bin/libmem-weekly-report.py              # 最近 7 天
    python bin/libmem-weekly-report.py --days 30    # 覆盖月窗口
    python bin/libmem-weekly-report.py --dry-run    # 只打印不落盘

    # 沙箱副本：
    set SHUFANG_DATA_DIR=D:\Deepseek Harness\scratch\libmem-wp\sandbox
    python bin/libmem-weekly-report.py

**回滚**
========
删掉生成的周报文件即可；本脚本不写库、不改任何既有行为。
"""
from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import subprocess
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
METRICS_SCRIPT = os.path.join(PLUGIN_ROOT, "bin", "libmem-metrics.py")
REPORTS_DIR = os.path.join(PLUGIN_ROOT, "docs", "reports")
CALIBER_DOC = "docs/LibMem-产品度量-口径.md"
MARKER_RE = re.compile(r"<!--\s*libmem-metrics-json\s*(\{.*?\})\s*-->", re.DOTALL)

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                       # noqa: BLE001
        pass


# ================================================================ 取数
def collect(days: int) -> dict:
    """子进程跑指标脚本，拿回 JSON（stdout 是纯 JSON；loader 横幅在 stderr）。"""
    proc = subprocess.run(
        [sys.executable, METRICS_SCRIPT, "--days", str(days), "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=dict(os.environ), cwd=PLUGIN_ROOT,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr or "")
        raise SystemExit(f"指标脚本退出码 {proc.returncode}，周报未生成")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        sys.stderr.write(proc.stdout[:2000])
        raise SystemExit(f"指标脚本输出不是 JSON：{exc}")


def previous_report(reports_dir: str, today_name: str) -> str:
    """上一份周报（按文件名日期倒序，排除今天这份）；没有返回空串。"""
    pattern = os.path.join(reports_dir, "LibMem-周报-*.md")
    candidates = []
    for path in glob.glob(pattern):
        name = os.path.basename(path)
        if name == today_name:
            continue
        m = re.search(r"(\d{8})\.md$", name)
        if m:
            candidates.append((m.group(1), path))
    if not candidates:
        return ""
    candidates.sort()
    return candidates[-1][1]


def parse_previous(path: str) -> dict:
    """从上一份周报的机读标记里读回三数（读不到就返回空 → 报告写"无上一期"）。"""
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return {}
    match = MARKER_RE.search(text)
    if not match:
        return {}
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return {}


# ================================================================ 排版工具
def _pct(value) -> str:
    return "未测" if value is None else f"{value * 100:.1f}%"


def _ci(value) -> str:
    if not value:
        return "—"
    return f"[{value[0] * 100:.1f}%, {value[1] * 100:.1f}%]"


def _ci_num(value, unit="") -> str:
    if not value:
        return "—"
    return f"[{value[0]:.2f}{unit}, {value[1]:.2f}{unit}]"


def _num(value, unit="") -> str:
    return "未测" if value is None else f"{value:.2f}{unit}"


def _delta_rate(current, previous) -> str:
    """比例指标的对比（百分点）；降低=好。"""
    if current is None or previous is None:
        return "—"
    diff = (current - previous) * 100
    if abs(diff) < 0.05:
        return "持平"
    return f"{diff:+.1f} pp {'（更好）' if diff < 0 else '（变差）'}"


def _delta_num(current, previous, unit="") -> str:
    if current is None or previous is None:
        return "—"
    diff = current - previous
    if abs(diff) < 1e-9:
        return "持平"
    return f"{diff:+.2f}{unit} {'（更好）' if diff < 0 else '（变差）'}"


def _sample_note(metric: dict) -> str:
    n = metric.get("denominator") or 0
    if not metric.get("available"):
        return f"未测（{metric.get('unavailable_reason') or '无样本'}）"
    if n < 20:
        return f"n={n} ⚠️ 小样本（<20，只报区间不作结论）"
    return f"n={n}"


def _ratio(metric: dict) -> str:
    """分子/分母；未测时给 —（分母 0 不写 0/0）。"""
    if not metric.get("available"):
        return "—"
    return f"{metric.get('numerator')}/{metric.get('denominator')}"


# ================================================================ 报告
def render(result: dict, previous: dict, previous_path: str) -> str:
    metrics = result["metrics"]
    repeat = metrics["repeat_tell_rate"]
    raw = metrics["contradiction_rate_raw"]
    chain = metrics["false_chain_rate"]
    cost = metrics["retrieval_cost"]

    prev_metrics = (previous or {}).get("metrics") or {}
    prev_repeat = (prev_metrics.get("repeat_tell_rate") or {})
    prev_raw = (prev_metrics.get("contradiction_rate_raw") or {})
    prev_chain = (prev_metrics.get("false_chain_rate") or {})
    prev_cost = (prev_metrics.get("retrieval_cost") or {})

    today = datetime.date.today().isoformat()
    lines = []
    lines.append(f"# LibMem 产品周报 · {today}")
    lines.append("")
    lines.append("> 自动生成：`python bin/libmem-weekly-report.py`（可复跑，只读库、零 LLM）。")
    lines.append(f"> 数据窗口：最近 {result['days']} 天"
                 f"（记忆 source_date ≥ {result['window']['memories_source_date_since']}；"
                 f"审计 ts ≥ {result['window']['audit_ts_since_utc']}）。")
    lines.append("> 这是**产品健康层**的数，与尺子 v2 主成绩（LoCoMo F1 / 卷 A 回归）"
                 "**并列报、不相加**。")
    lines.append("")

    lines.append("## 一、三个数（本期）")
    lines.append("")
    lines.append("| 指标 | 本期 | 95% 区间 | 分子 / 分母 | 样本量 | 口径来源 |")
    lines.append("|---|---|---|---|---|---|")
    lines.append(f"| 重复交代率 | {_pct(repeat.get('rate'))} | {_ci(repeat.get('ci95'))} "
                 f"| {_ratio(repeat)} "
                 f"| {_sample_note(repeat)} | {repeat.get('caliber_source')} |")
    lines.append(f"| 矛盾率 · 原始矛盾率 | {_pct(raw.get('rate'))} | {_ci(raw.get('ci95'))} "
                 f"| {_ratio(raw)} "
                 f"| {_sample_note(raw)} | {raw.get('caliber_source')} |")
    lines.append(f"| 矛盾率 · 假链率 | {_pct(chain.get('rate'))} | {_ci(chain.get('ci95'))} "
                 f"| {_ratio(chain)} "
                 f"| {_sample_note(chain)} | {chain.get('caliber_source')} |")
    if cost.get("available"):
        lines.append(f"| 找回成本 · 平均轮次 | {_num(cost.get('avg_rounds'), ' 次')} "
                     f"| {_ci_num(cost.get('rounds_ci95'), ' 次')} "
                     f"| {_ratio(cost)} "
                     f"| {_sample_note(cost)} | {cost.get('caliber_source')} |")
        lines.append(f"| 找回成本 · 平均墙钟 | {_num(cost.get('avg_seconds'), ' 秒')} "
                     f"| {_ci_num(cost.get('seconds_ci95'), ' 秒')} "
                     f"| 同上分母 | {_sample_note(cost)} | {cost.get('caliber_source')} |")
    else:
        lines.append(f"| 找回成本 | 未测 | — | — | 未测（{cost.get('unavailable_reason')}） "
                     f"| {cost.get('caliber_source')} |")
    lines.append("")
    lines.append("> **WP3.1 修 work 键之前，矛盾率只报双口径，不报单一数**"
                 "（交付书 §2.2 / §2.3#5）。原始矛盾率偏高主要是 work 键太宽，"
                 "必须与假链率并列读。")
    lines.append("")

    lines.append("## 二、与上一份周报对比")
    lines.append("")
    if previous_path:
        lines.append(f"上一份：`{os.path.basename(previous_path)}`")
        lines.append("")
        lines.append("| 指标 | 上期 | 本期 | 变化 |")
        lines.append("|---|---|---|---|")
        lines.append(f"| 重复交代率 | {_pct(prev_repeat.get('rate'))} "
                     f"| {_pct(repeat.get('rate'))} "
                     f"| {_delta_rate(repeat.get('rate'), prev_repeat.get('rate'))} |")
        lines.append(f"| 原始矛盾率 | {_pct(prev_raw.get('rate'))} "
                     f"| {_pct(raw.get('rate'))} "
                     f"| {_delta_rate(raw.get('rate'), prev_raw.get('rate'))} |")
        lines.append(f"| 假链率 | {_pct(prev_chain.get('rate'))} "
                     f"| {_pct(chain.get('rate'))} "
                     f"| {_delta_rate(chain.get('rate'), prev_chain.get('rate'))} |")
        lines.append(f"| 找回成本 · 平均轮次 | {_num(prev_cost.get('avg_rounds'), ' 次')} "
                     f"| {_num(cost.get('avg_rounds'), ' 次')} "
                     f"| {_delta_num(cost.get('avg_rounds'), prev_cost.get('avg_rounds'), ' 次')} |")
        lines.append(f"| 找回成本 · 平均墙钟 | {_num(prev_cost.get('avg_seconds'), ' 秒')} "
                     f"| {_num(cost.get('avg_seconds'), ' 秒')} "
                     f"| {_delta_num(cost.get('avg_seconds'), prev_cost.get('avg_seconds'), ' 秒')} |")
        lines.append("")
        lines.append("> 对比只做**同口径**比较：口径换过的指标不在这里给 Δ（见口径文档变更记录）。")
    else:
        lines.append("无上一份周报（首份或历史周报没有机读标记），本期作为基线。")
    lines.append("")

    lines.append("## 三、样本量与可信度")
    lines.append("")
    for key in result.get("metric_keys") or []:
        metric = metrics.get(key) or {}
        lines.append(f"- `{key}`（{metric.get('name', key)}）：{_sample_note(metric)}"
                     + ("；已报 95% 区间" if metric.get("available") else "；不报点估计"))
    lines.append("")
    lines.append("样本量规则：分母为 0 → 「未测」；分母 <20 → 必须报区间、只作诊断不作结论"
                 "（避坑指南 五#6「小样本当结论」）。")
    lines.append("")

    lines.append("## 四、口径注脚")
    lines.append("")
    lines.append(f"完整定义、分子分母、数据来源、采集频率、限制见 **{CALIBER_DOC}**。"
                 "一句话版本：")
    lines.append("")
    lines.append("- `repeat_tell_rate`（重复交代率）：窗口内「同实体+同值」被再次陈述的记忆条数 / "
                 "窗口内记忆条数。纯规则、零 LLM，归一化复用 `B8_catalog.authority`。")
    lines.append("- `contradiction_rate_raw`（原始矛盾率）：检索交付命中「多值 work」却未带出现行"
                 "条目的次数 / 命中多值 work 的检索交付次数（交付条件口径，WP3 上线后换交付级口径）。")
    lines.append("- `false_chain_rate`（假链率）：succession 的 supersede 边里规则判「并非真换值」"
                 "的比例（库内快照口径，不分窗口）。")
    lines.append("- `retrieval_cost`（找回成本）：一次 search + 其后 drilldown L3 的轮次/墙钟均值；"
                 "零新增采集，全部用 `audit_log` 现有字段。")
    lines.append("")

    lines.append("## 五、已知局限（本期）")
    lines.append("")
    for item in result.get("limitations") or []:
        lines.append(f"- {item}")
    lines.append("")

    lines.append("## 六、只采集不干预")
    lines.append("")
    lines.append("- 本周报**只采集、不干预**：没有改检索/交付/写入路径，没有改表结构，"
                 "没有为指标调任何阈值。")
    lines.append("- 基线期 2 周：先建立基线，此后任何改动，产品三数与尺子 v2 六元组并列报、不相加。")
    lines.append("- 数据只在本机；本报告已脱敏（只有数字与口径，无用户原文/记忆内容），"
                 "外发前仍按数据主权规则复核。")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"*生成脚本：`bin/libmem-weekly-report.py`；指标脚本：`bin/libmem-metrics.py`；"
                 f"库文件：`{os.path.basename(result.get('db') or 'header.db')}`（只读）。*")
    # 机读标记：给下一份周报做对比用（只有数字和口径名，无内容）
    slim = {}
    for key, metric in (result.get("metrics") or {}).items():
        slim[key] = {
            "available": metric.get("available"),
            "rate": metric.get("rate"),
            "numerator": metric.get("numerator"),
            "denominator": metric.get("denominator"),
            "ci95": metric.get("ci95"),
            "avg_rounds": metric.get("avg_rounds"),
            "avg_seconds": metric.get("avg_seconds"),
        }
    payload = {
        "generated_at": result.get("generated_at"),
        "days": result.get("days"),
        "window": result.get("window"),
        "metrics": slim,
    }
    lines.append("")
    lines.append(f"<!-- libmem-metrics-json {json.dumps(payload, ensure_ascii=False)} -->")
    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="libmem 产品周报（WP2，只读、零 LLM）")
    parser.add_argument("--days", type=int, default=7, help="报告窗口天数（默认 7）")
    parser.add_argument("--outdir", default=REPORTS_DIR, help="周报输出目录（默认 docs/reports）")
    parser.add_argument("--dry-run", action="store_true", help="只打印报告，不落盘")
    args = parser.parse_args(argv)

    result = collect(args.days)
    today_name = f"LibMem-周报-{datetime.date.today().strftime('%Y%m%d')}.md"
    prev_path = previous_report(args.outdir, today_name)
    previous = parse_previous(prev_path)
    text = render(result, previous, prev_path)

    if args.dry_run:
        print(text)
        return 0

    os.makedirs(args.outdir, exist_ok=True)
    out_path = os.path.join(args.outdir, today_name)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")

    print(text)
    print(f"\n✅ 周报已生成：{os.path.abspath(out_path)}")
    if prev_path:
        print(f"   对比基线：{os.path.abspath(prev_path)}")
    else:
        print("   对比基线：无（本期作为基线）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
