r"""1.4.6 版本号 + CHANGELOG + 备份记录落地脚本（一次性，2026-12-04）。

为什么用脚本：**不能再用 PowerShell 写 package.json** —— 上次 1.4.5 就是
`Set-Content -Encoding utf8` 写出 UTF-8 BOM，Node 解析失败 → 插件整个不挂载。
这里用 Python 以「UTF-8 无 BOM」重写，写完立刻用严格 JSON 校验。
"""
import json
import os
import re
import subprocess
import sys

ROOT = r"D:\Deepseek Harness\dsh-libmem"
NEW = "1.4.6"


def write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def main():
    # 1) VERSION
    write_text(os.path.join(ROOT, "VERSION"), NEW + "\n")

    # 2) package.json（无 BOM + 严格校验）
    pkg_path = os.path.join(ROOT, "package.json")
    pkg = json.load(open(pkg_path, encoding="utf-8-sig"))
    pkg["version"] = NEW
    write_text(pkg_path, json.dumps(pkg, ensure_ascii=False, indent=2) + "\n")
    raw = open(pkg_path, "rb").read()
    assert raw[:3] != b"\xef\xbb\xbf", "package.json 仍是 BOM！"
    json.loads(raw.decode("utf-8"))
    print("package.json:", pkg["version"], "| 无 BOM 且 JSON 合法")

    # 3) CHANGELOG 顶部插入 1.4.6
    cl_path = os.path.join(ROOT, "CHANGELOG.md")
    cl = open(cl_path, encoding="utf-8-sig").read()
    entry = """## [1.4.6] - 2026-12-04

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

### 文档
- `docs/LibMem-三项交付书-进度-20261204.md`（WP1/WP2/WP3 逐条状态）
- `docs/LibMem-WP3.2-状态头-实现说明.md`（含独立复核 P0=0 / P1×2 已修）
- `docs/reports/补漏记录-20261204.md`

"""
    if "## [1.4.6]" not in cl:
        # 插到第一个 `## [` 之前
        m = re.search(r"^## \[", cl, flags=re.M)
        cl = (cl[:m.start()] + entry + cl[m.start():]) if m else (entry + cl)
        write_text(cl_path, cl)
        print("CHANGELOG: 已加 [1.4.6]")
    else:
        print("CHANGELOG: [1.4.6] 已存在，跳过")


if __name__ == "__main__":
    sys.exit(main())
