# -*- coding: utf-8 -*-
"""把同步生成的 4 份 CSV 增量 upsert 到资料库原生表格（不删除任何记录）。

依赖 library 技能的官方表格脚本（db_query.py / db_edit.py），
先按主键读取现有 record_id，已存在则更新、不存在则插入，避免 CSV 覆盖触发不可逆确认。

用法：python backend/sync_library_upsert.py [--skip-fetch] [--batch 100]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wb_paths  # noqa: E402

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYNC_DIR = os.path.join(BASE_DIR, "data", "sync")


def _scripts() -> tuple[str, str]:
    d = wb_paths.skill_dir()
    if not d:
        return "", ""
    return os.path.join(d, "database", "db_query.py"), os.path.join(d, "database", "db_edit.py")


def _databases() -> dict[str, str]:
    tables = wb_paths.read_mapping().get("tables") or {}
    return {k: str(tables.get(k) or "") for k in STOCK_TABLES}


STOCK_TABLES = ["公司分红", "资产负债表", "公司业绩", "股本与市值"]
PRIMARY_KEYS = {
    "公司分红": ["股票代码", "报告期", "方案公告日期"],
    "资产负债表": ["股票代码", "报告期"],
    "公司业绩": ["股票代码", "报告期"],
    "股本与市值": ["股票代码", "同步日期"],
}


def run_script(args: list[str], stdin_text: str | None = None) -> dict:
    code, out, err = wb_paths.run_silent([sys.executable] + args, stdin_text=stdin_text, timeout=180)
    out = out.strip()
    err = err.strip()
    if code != 0:
        raise RuntimeError(f"脚本失败 {args[0]}: {err or out[:400]}")
    for line in out.splitlines():
        if line.startswith("KS_DB_") and "\t" in line:
            prefix, payload = line.split("\t", 1)
            if "UNVERIFIED" in prefix or "NEED_CHOICE" in prefix or "IMPACT" in prefix:
                raise RuntimeError(f"写入未确认：{prefix} {payload[:400]}")
            return json.loads(payload)
    raise RuntimeError(f"无法解析脚本输出：{out[:400]}")


def schema_types(database_id: str, query: str) -> dict[str, str]:
    result = run_script([query, "--target", database_id, "--target-kind", "id", "--ask", "schema"])
    props = result.get("properties") or result.get("schema") or []
    return {p["name"]: p["type"] for p in props if isinstance(p, dict) and "name" in p}


def existing_records(database_id: str, query: str) -> list[dict]:
    result = run_script([query, "--target", database_id, "--target-kind", "id", "--ask", "records", "--limit", "10000"])
    return result.get("results") or []


def csv_rows(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def make_properties(row: dict, field_types: dict[str, str]) -> dict:
    props = {}
    for k, v in row.items():
        if v is None or v == "":
            continue
        t = field_types.get(k)
        if t == "text":
            props[k] = {"text": str(v)}
        elif t == "number":
            try:
                props[k] = {"number": float(v)}
            except ValueError:
                continue
    return props


def upsert_one(name: str, database_id: str, batch_size: int, query: str, edit: str) -> dict:
    path = os.path.join(SYNC_DIR, name + ".csv")
    rows = csv_rows(path)
    if not rows:
        raise RuntimeError(f"{name} CSV 为空，跳过写入")
    field_types = schema_types(database_id, query)
    pk = PRIMARY_KEYS[name]
    existing = existing_records(database_id, query)
    key_to_id = {tuple(str(r.get(k) or "") for k in pk): r["record_id"] for r in existing if r.get("record_id")}

    payloads = []
    add_count = 0
    upd_count = 0
    for row in rows:
        key = tuple(str(row.get(k) or "") for k in pk)
        props = make_properties(row, field_types)
        if not props:
            continue
        rec = {"properties": props}
        if key in key_to_id:
            rec["record_id"] = key_to_id[key]
            upd_count += 1
        else:
            add_count += 1
        payloads.append(rec)

    for i in range(0, len(payloads), batch_size):
        batch = payloads[i : i + batch_size]
        run_script([edit, "--database-id", database_id, "--op", "set-records", "--stdin"], json.dumps({"records": batch}, ensure_ascii=False))
    return {"table": name, "database_id": database_id, "csv_rows": len(rows), "updates": upd_count, "adds": add_count, "existing_before": len(existing)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-fetch", action="store_true", help="跳过重新抓数，直接用现有 CSV")
    parser.add_argument("--batch", type=int, default=100)
    parser.add_argument("--only", choices=STOCK_TABLES, help="仅同步指定表（用于测试）")
    args = parser.parse_args()
    query, edit = _scripts()
    if not query or not edit:
        raise RuntimeError("未检测到 WorkBuddy 资料库脚本，跳过同步")
    dbs = _databases()
    targets = [args.only] if args.only else [k for k in STOCK_TABLES if dbs.get(k)]

    if not args.skip_fetch:
        subprocess.run([sys.executable, os.path.join(BASE_DIR, "backend", "sync_library.py")],
                       check=True, creationflags=wb_paths.NO_WINDOW)
    report = []
    for name in targets:
        item = upsert_one(name, dbs[name], args.batch, query, edit)
        report.append(item)
        print(f"UPSERT {name}: 更新 {item['updates']}，新增 {item['adds']}（CSV {item['csv_rows']} 行）", flush=True)
    print("UPSERT_OK " + json.dumps(report, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"UPSERT_FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
