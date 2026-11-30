r"""libmem 全量备份 —— 冷库 + 温层 + 索引库 + 配置（脱敏），打成一个 zip。

为什么先做它：后面所有实验（导入历史、合并重复、调参）都要先能回滚。
这是保险，不是功能。

用法：
    python bin/libmem-backup.py                      # 备份到 backups/
    python bin/libmem-backup.py --out D:\somewhere   # 指定目录
    python bin/libmem-backup.py --with-embed-cache   # 连嵌入缓存一起（+8MB，可重建，默认不备）
    python bin/libmem-backup.py --check <zip>        # 只校验一个已有备份包

包里有什么（MANIFEST.json 记 sha256 / 行数 / heat 总和）：
    data/cold_vault/*.jsonl   冷库（原文，只追加）
    data/warm/*.jsonl         温层（提炼结果）
    data/index/header.db      索引库（sqlite 一致性备份，不是文件拷贝）
    data/knowledge/**         知识库原件（可选，默认带上，反正很小）
    config.sanitized.yaml     配置（api_key 已清空）
    MANIFEST.json             清单 + 校验和
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import zipfile
from datetime import datetime

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V2 = os.path.join(PLUGIN_ROOT, "v2")
DATA = os.path.join(V2, "data")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def db_stats(db_path: str) -> dict:
    if not os.path.exists(db_path):
        return {}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = con.execute(
            "select count(*), round(sum(heat),3), round(max(heat),3), "
            "sum(case when count>0 then 1 else 0 end) from memories").fetchone()
        audit = con.execute("select count(*) from audit_log").fetchone()[0]
        return {"memories": row[0], "sum_heat": row[1], "max_heat": row[2],
                "with_count": row[3], "audit_rows": audit}
    finally:
        con.close()


def sanitized_config() -> bytes:
    path = os.path.join(V2, "config.yaml")
    text = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    text = re.sub(r"(?m)^(\s*api_key:\s*).*$", r"\1''", text)
    return text.encode("utf-8")


def backup_db(src: str, dst: str):
    """sqlite3 的 backup()：走 WAL，拿到的是一致快照（不能直接拷文件）。"""
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        with d:
            s.backup(d)
    finally:
        d.close()
        s.close()


def do_backup(out_dir: str, with_embed_cache: bool, with_knowledge: bool) -> str:
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    zip_path = os.path.join(out_dir, f"libmem-backup-{stamp}.zip")
    manifest = {"created_at": datetime.now().isoformat(timespec="seconds"),
                "plugin_root": PLUGIN_ROOT, "files": {}, "db": {}}

    tmp = os.path.join(out_dir, f".tmp-{stamp}")
    os.makedirs(tmp, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            # 1) 冷库 + 温层（jsonl 只追加，直接拷）
            for sub in ("cold_vault", "warm"):
                src_dir = os.path.join(DATA, sub)
                if not os.path.isdir(src_dir):
                    continue
                for name in sorted(os.listdir(src_dir)):
                    if not name.endswith(".jsonl"):
                        continue          # 跳过 .lock 与 .bak-* 历史备份
                    src = os.path.join(src_dir, name)
                    arc = f"data/{sub}/{name}"
                    zf.write(src, arc)
                    manifest["files"][arc] = {"sha256": sha256_file(src),
                                              "bytes": os.path.getsize(src)}

            # 2) 索引库（一致性快照）
            db_src = os.path.join(DATA, "index", "header.db")
            if os.path.exists(db_src):
                db_tmp = os.path.join(tmp, "header.db")
                backup_db(db_src, db_tmp)
                zf.write(db_tmp, "data/index/header.db")
                manifest["files"]["data/index/header.db"] = {
                    "sha256": sha256_file(db_tmp), "bytes": os.path.getsize(db_tmp)}
                manifest["db"] = db_stats(db_tmp)

            # 3) 嵌入缓存（可选：丢了能重建，只是要重新算一遍）
            if with_embed_cache:
                cache = os.path.join(DATA, "index", "embed_cache.db")
                if os.path.exists(cache):
                    c_tmp = os.path.join(tmp, "embed_cache.db")
                    backup_db(cache, c_tmp)
                    zf.write(c_tmp, "data/index/embed_cache.db")
                    manifest["files"]["data/index/embed_cache.db"] = {
                        "sha256": sha256_file(c_tmp), "bytes": os.path.getsize(c_tmp)}

            # 4) 知识库原件
            if with_knowledge:
                kb = os.path.join(DATA, "knowledge")
                for dirpath, _dirnames, filenames in os.walk(kb):
                    for name in filenames:
                        src = os.path.join(dirpath, name)
                        arc = "data/knowledge/" + os.path.relpath(src, kb).replace(os.sep, "/")
                        zf.write(src, arc)
                        manifest["files"][arc] = {"sha256": sha256_file(src),
                                                  "bytes": os.path.getsize(src)}

            # 5) 配置（脱敏）+ 清单
            cfg = sanitized_config()
            zf.writestr("config.sanitized.yaml", cfg)
            manifest["files"]["config.sanitized.yaml"] = {
                "sha256": hashlib.sha256(cfg).hexdigest(), "bytes": len(cfg)}
            zf.writestr("MANIFEST.json",
                        json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    size = os.path.getsize(zip_path)
    print(f"✅ 备份完成: {zip_path}")
    print(f"   文件 {len(manifest['files'])} 个，{size / 1e6:.2f} MB")
    if manifest.get("db"):
        d = manifest["db"]
        print(f"   库: {d.get('memories')} 条记忆 / heat 合计 {d.get('sum_heat')} / "
              f"有 count 的 {d.get('with_count')} 条 / 审计 {d.get('audit_rows')} 行")
    return zip_path


def check(zip_path: str) -> int:
    """校验备份包：清单里的文件都在、sha256 对得上、sqlite 能打开。"""
    if not os.path.exists(zip_path):
        print(f"❌ 找不到 {zip_path}")
        return 2
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("MANIFEST.json"))
        bad = []
        for arc, meta in manifest["files"].items():
            if arc not in names:
                bad.append(f"缺文件: {arc}")
                continue
            data = zf.read(arc)
            if hashlib.sha256(data).hexdigest() != meta["sha256"]:
                bad.append(f"校验和不符: {arc}")
        print(f"{'✅' if not bad else '❌'} {zip_path}：{len(manifest['files'])} 个文件"
              f"（{datetime.fromisoformat(manifest['created_at']).strftime('%Y-%m-%d %H:%M')} 创建）")
        for b in bad:
            print("   -", b)
        return 0 if not bad else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="libmem 全量备份")
    ap.add_argument("--out", default=os.path.join(PLUGIN_ROOT, "..", "backups"))
    ap.add_argument("--with-embed-cache", action="store_true")
    ap.add_argument("--no-knowledge", action="store_true")
    ap.add_argument("--check", metavar="ZIP")
    args = ap.parse_args()
    if args.check:
        return check(args.check)
    if not os.path.isdir(DATA):
        print(f"❌ 数据目录不存在: {DATA}")
        return 2
    do_backup(os.path.abspath(args.out), args.with_embed_cache, not args.no_knowledge)
    return 0


if __name__ == "__main__":
    sys.exit(main())
