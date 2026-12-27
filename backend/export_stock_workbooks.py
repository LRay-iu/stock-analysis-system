# -*- coding: utf-8 -*-
"""把资料库 4 张个股主题原生表按股票拆成「一股一文件」的 4-sheet xlsx，并批量上传。

三个步骤（每一步可单独运行，纯 Python 标准库，无需 openpyxl）：
    python backend/export_stock_workbooks.py --fetch
    python backend/export_stock_workbooks.py --build
    python backend/export_stock_workbooks.py --upload

文件结构：每只股票一个 xlsx，4 个工作表按截图顺序：
    公司业绩 | 公司分红 | 资产负债表 | 股本与市值
写入策略：append-only，读旧文件只追加全新行，不使用任何第三方库。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wb_paths  # noqa: E402
import xlsx_writer  # noqa: E402

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(wb_paths.DATA_DIR, "stock_workbooks")
RECORDS_FILE = os.path.join(OUT_DIR, "records.json")
MANIFEST_FILE = os.path.join(OUT_DIR, "manifest.json")
REPORT_FILE = os.path.join(OUT_DIR, "upload_report.json")
NODE_MAP_FILE = os.path.join(OUT_DIR, "node_map.json")
DEFAULT_SPACE_ID = "aiQb2giytMfNa3FRHdjyHJ"
DEFAULT_A_FOLDER_ID = "FZSgcXx0fJbWA6KqbIa4ZA"

# 表名 -> (字段顺序严格对齐现有原生表 schema, 排序字段)
SHEETS: dict[str, dict] = {
    "公司业绩": {
        "fields": ["同步日期", "股票代码", "公司名称", "报告期", "营业收入_亿元", "营收同比_pct",
                   "归母净利润_亿元", "净利同比_pct", "加权ROE_pct", "毛利率_pct", "每股收益_元"],
        "sort": "报告期",
    },
    "公司分红": {
        "fields": ["同步日期", "股票代码", "公司名称", "报告期", "每10股税前分红_元", "送股比例",
                   "转增比例", "股息率_pct", "方案公告日期", "股权登记日", "除权除息日", "分配进度", "方案说明"],
        "sort": "报告期",
    },
    "资产负债表": {
        "fields": ["同步日期", "股票代码", "公司名称", "报告期", "资产合计_亿元", "货币资金_亿元",
                   "应收账款_亿元", "存货_亿元", "固定资产_亿元", "其他资产合并项_亿元", "负债合计_亿元",
                   "应付账款_亿元", "其他负债合并项_亿元", "所有者权益合计_亿元", "资产负债率_pct",
                   "流动比率", "权益占比_pct"],
        "sort": "报告期",
    },
    "股本与市值": {
        "fields": ["同步日期", "股票代码", "公司名称", "所属行业", "总股本_亿股", "流通A股_亿股",
                   "总市值_亿元", "流通市值_亿元", "收盘价_元", "涨跌幅_pct", "PE_TTM", "PB_MRQ",
                   "PS_TTM", "PEG", "行情日期"],
        "sort": "同步日期",
    },
}
SHEET_ORDER = ["公司业绩", "公司分红", "资产负债表", "股本与市值"]
BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


def _run(args: list[str], stdin_text: str | None = None, timeout: int = 180) -> tuple[int, str, str]:
    return wb_paths.run_silent(args, stdin_text=stdin_text, timeout=timeout)


def parse_ok_line(out: str, tags: tuple[str, ...]) -> dict:
    return wb_paths.parse_ok(out, tags)


def _script(rel: str) -> str:
    d = wb_paths.skill_dir()
    return os.path.join(d, rel) if d else ""


def cmd_fetch() -> None:
    query = _script(os.path.join("database", "db_query.py"))
    if not query:
        raise RuntimeError("未检测到 WorkBuddy 资料库脚本，跳过读取")
    tables = wb_paths.read_mapping().get("tables") or {}
    os.makedirs(OUT_DIR, exist_ok=True)
    data: dict[str, list[dict]] = {}
    for name in SHEET_ORDER:
        db_id = str(tables.get(name) or "")
        if not db_id:
            data[name] = []
            print(f"FETCH {name}: 当前账号未配置表，跳过", flush=True)
            continue
        code, out, err = _run([sys.executable, query, "--target", db_id, "--target-kind", "id",
                               "--ask", "records", "--limit", "10000"])
        if code != 0:
            raise RuntimeError(f"读取「{name}」失败：{err or out[:300]}")
        payload = parse_ok_line(out, ("KS_DB_QUERY_OK",))
        rows = payload.get("results") or []
        if payload.get("truncated"):
            raise RuntimeError(f"「{name}」记录超过单次上限，需要分页处理")
        data[name] = rows
        print(f"FETCH {name}: {len(rows)} 行", flush=True)
    with open(RECORDS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    print("FETCH_OK " + RECORDS_FILE, flush=True)


def safe_filename(code: str, name: str) -> str:
    return BAD_CHARS.sub("_", f"{code}_{name or '未知名称'}").strip()[:100] + ".xlsx"


def cmd_build(limit: int = 0) -> None:
    if not os.path.isfile(RECORDS_FILE):
        raise RuntimeError("缺少 records.json，请先运行 --fetch")
    with open(RECORDS_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    codes: dict[str, dict] = {}
    for name in SHEET_ORDER:
        for r in data.get(name, []):
            c = str(r.get("股票代码") or "").strip()
            if not c:
                continue
            info = codes.setdefault(c, {"code": c, "name": "", "industry": ""})
            if r.get("公司名称"):
                info["name"] = str(r["公司名称"])
            if r.get("所属行业"):
                info["industry"] = str(r["所属行业"])

    ordered = [codes[k] for k in sorted(codes)]
    if limit > 0:
        ordered = ordered[:limit]
    wb_dir = os.path.join(OUT_DIR, "A股")
    os.makedirs(wb_dir, exist_ok=True)

    manifest = []
    for idx, info in enumerate(ordered, 1):
        code = info["code"]
        fname = safe_filename(code, info["name"])
        path = os.path.join(wb_dir, fname)
        sheets: dict[str, tuple[list[str], list[list]]] = {}
        appended_total = 0
        has_data = False
        for sheet_name in SHEET_ORDER:
            cfg = SHEETS[sheet_name]
            fields = cfg["fields"]
            rows = [r for r in data.get(sheet_name, []) if str(r.get("股票代码") or "").strip() == code]
            rows.sort(key=lambda r: str(r.get(cfg["sort"]) or ""), reverse=True)
            old_headers, old_rows = xlsx_writer.read_sheet_rows(path, sheet_name, fields)
            if old_headers and old_headers != fields:
                # 字段结构变化时保留旧表，绝不丢历史
                sheets[(sheet_name + "_历史")[:31]] = (old_headers, old_rows)
                old_rows = []
            seen = {tuple(xlsx_writer.sig_value(v) for v in r) for r in old_rows}
            final_rows = list(old_rows)
            for r in rows:
                vals = [r.get(k) for k in fields]
                sig = tuple(xlsx_writer.sig_value(v) for v in vals)
                if sig in seen:
                    continue
                final_rows.append(vals)
                seen.add(sig)
                appended_total += 1
            sheets[sheet_name] = (fields, final_rows)
            if final_rows:
                has_data = True
        if not has_data:
            print(f"SKIP {code} 无有效记录", flush=True)
            continue
        xlsx_writer.write_workbook(path, sheets)
        manifest.append({"code": code, "name": info["name"], "industry": info["industry"],
                         "file": path, "filename": fname, "appended": appended_total})
        if idx % 50 == 0 or idx == len(ordered):
            print(f"BUILD {idx}/{len(ordered)}", flush=True)
    with open(MANIFEST_FILE, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print(f"BUILD_OK {len(manifest)} 个文件，本次追加新行 {sum(m.get('appended', 0) for m in manifest)} -> {wb_dir}", flush=True)


def save_node_map(node_map: dict) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = NODE_MAP_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(node_map, f, ensure_ascii=False, indent=1)
    os.replace(tmp, NODE_MAP_FILE)


def load_node_map(parent_id: str, space_id: str) -> dict:
    """文件名 -> 资料库 nodeBlockId；首次运行从目标文件夹现有节点反推，避免重复建文件。"""
    if os.path.isfile(NODE_MAP_FILE):
        try:
            with open(NODE_MAP_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            pass
    node_map: dict[str, str] = {}
    api = _script("space_api.py")
    if parent_id and space_id and api:
        offset = 0
        while True:
            code, out, _ = _run([sys.executable, api, "space.workspace.list-nodes",
                                 "--space-id", space_id, "--parent-node-id", parent_id,
                                 "--limit", "100", "--offset", str(offset)], timeout=60)
            if code != 0:
                break
            try:
                d = json.loads(out).get("data") or {}
            except ValueError:
                break
            for n in d.get("nodes") or []:
                key = n.get("name") or (str(n.get("title") or "") + ".xlsx")
                if key and n.get("id"):
                    node_map[key] = n["id"]
            if not d.get("hasMore"):
                break
            offset += len(d.get("nodes") or [])
            if offset > 5000:
                break
    save_node_map(node_map)
    return node_map


def upload_one(item: dict, parent_id: str, space_id: str, node_map: dict, lock) -> dict:
    uploader = _script(os.path.join("drive", "upload_drive_file.py"))
    if not uploader:
        return {"code": item["code"], "filename": item["filename"], "ok": False, "error": "未检测到 WorkBuddy 资料库脚本"}
    nid = node_map.get(item["filename"])
    args = [sys.executable, uploader, item["file"], "--file-name", item["filename"]]
    args += (["--node-id", nid] if nid else ["--parent-id", parent_id])
    if space_id:
        args += ["--space-id", space_id]
    try:
        code, out, err = _run(args, timeout=180)
        payload = parse_ok_line(out, ("KS_DRIVE_UPLOAD_OK",))
        if not (code == 0 and payload):
            time.sleep(1.2)
            code, out, err = _run(args, timeout=180)
            payload = parse_ok_line(out, ("KS_DRIVE_UPLOAD_OK",))
        if code == 0 and payload:
            new_id = payload.get("node_block_id") or nid
            with lock:
                if new_id and node_map.get(item["filename"]) != new_id:
                    node_map[item["filename"]] = new_id
                    save_node_map(node_map)
            return {"code": item["code"], "filename": item["filename"], "ok": True,
                    "action": "updated" if nid else "created", "url": payload.get("url") or ""}
        return {"code": item["code"], "filename": item["filename"], "ok": False, "error": (err or out)[:300]}
    except Exception as exc:  # noqa: BLE001
        return {"code": item["code"], "filename": item["filename"], "ok": False, "error": str(exc)}


def cmd_upload(parent_id: str, space_id: str, workers: int, limit: int, offset: int = 0) -> None:
    mapping = wb_paths.read_mapping()
    parent_id = parent_id or wb_paths.folder_id("A股") or DEFAULT_A_FOLDER_ID
    space_id = space_id or str(mapping.get("space_id") or DEFAULT_SPACE_ID)
    with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    if offset > 0:
        manifest = manifest[offset:]
    if limit > 0:
        manifest = manifest[:limit]
    node_map = load_node_map(parent_id, space_id)
    lock = threading.Lock()
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(upload_one, item, parent_id, space_id, node_map, lock) for item in manifest]
        for i, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            r = fut.result()
            results.append(r)
            if i % 25 == 0 or i == len(manifest):
                print(f"UPLOAD {i}/{len(manifest)} 成功 {sum(1 for x in results if x['ok'])}", flush=True)
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    ok = sum(1 for x in results if x["ok"])
    updated = sum(1 for x in results if x.get("action") == "updated")
    failed = [x for x in results if not x["ok"]]
    print(f"UPLOAD_OK {ok}/{len(results)}（原地更新 {updated}，新建 {ok - updated}），失败 {len(failed)}，报告 {REPORT_FILE}", flush=True)
    for x in failed[:10]:
        print(f"  FAIL {x['filename']}: {x['error']}", flush=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--fetch", action="store_true", help="从资料库 4 张原生表读取全部记录")
    p.add_argument("--build", action="store_true", help="追加生成每只股票的 4-sheet xlsx")
    p.add_argument("--upload", action="store_true", help="批量上传 xlsx 到资料库文件夹")
    p.add_argument("--parent-id", default="", help="上传目标文件夹 nodeId")
    p.add_argument("--space-id", default="", help="上传目标 spaceId（可选）")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--limit", type=int, default=0, help="仅构建/上传前 N 只（测试用）")
    p.add_argument("--offset", type=int, default=0, help="上传时跳过 manifest 前 N 只（断点续传）")
    args = p.parse_args()
    if args.fetch:
        cmd_fetch()
    if args.build:
        cmd_build(args.limit)
    if args.upload:
        cmd_upload(args.parent_id, args.space_id, args.workers, args.limit, args.offset)
    if not (args.fetch or args.build or args.upload):
        p.print_help()


if __name__ == "__main__":
    main()
