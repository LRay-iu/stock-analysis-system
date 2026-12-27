# -*- coding: utf-8 -*-
"""把自选股按「一股一个 4-sheet xlsx」同步到资料库「自选股」文件夹。

复用 A股文件夹的档案文件（同源 4 张资料库原生表，append-only 生成），
以 node_id 原地覆盖，避免重复建文件。无对应数据的标的跳过，不建空壳。

用法：python backend/export_watchlist_files.py
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import database  # noqa: E402
import wb_paths  # noqa: E402

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(wb_paths.DATA_DIR, "stock_workbooks")
MANIFEST_FILE = os.path.join(OUT_DIR, "manifest.json")
WATCH_MAP_FILE = os.path.join(OUT_DIR, "watchlist_node_map.json")
DEFAULT_SPACE_ID = "aiQb2giytMfNa3FRHdjyHJ"
DEFAULT_WATCH_FOLDER_ID = "Z5MxQ8UTJih5fyVTqxkiEn"
TZ_BJ = dt.timezone(dt.timedelta(hours=8))


def _targets() -> tuple[str, str]:
    m = wb_paths.read_mapping()
    return str(m.get("space_id") or DEFAULT_SPACE_ID), wb_paths.folder_id("自选股") or DEFAULT_WATCH_FOLDER_ID


def _script(rel: str) -> str:
    d = wb_paths.skill_dir()
    return os.path.join(d, rel) if d else ""


def _run(args: list[str], timeout: int = 180) -> tuple[int, str, str]:
    return wb_paths.run_silent(args, timeout=timeout)


def _parse_ok(out: str) -> dict:
    return wb_paths.parse_ok(out, ("KS_DRIVE_UPLOAD_OK",))


def save_map(m: dict) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = WATCH_MAP_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    os.replace(tmp, WATCH_MAP_FILE)


def load_map() -> dict:
    if os.path.isfile(WATCH_MAP_FILE):
        try:
            with open(WATCH_MAP_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            pass
    m: dict[str, str] = {}
    space_id, folder_id = _targets()
    api = _script("space_api.py")
    if not api:
        save_map(m)
        return m
    offset = 0
    while True:
        code, out, _ = _run([sys.executable, api, "space.workspace.list-nodes",
                             "--space-id", space_id, "--parent-node-id", folder_id,
                             "--limit", "100", "--offset", str(offset)], timeout=60)
        if code != 0:
            break
        try:
            d = json.loads(out).get("data") or {}
        except ValueError:
            break
        for n in d.get("nodes") or []:
            key = n.get("name") or (str(n.get("title") or "") + ".xlsx")
            if key and key.endswith(".xlsx") and n.get("id"):
                m[key] = n["id"]
        if not d.get("hasMore"):
            break
        offset += len(d.get("nodes") or [])
        if offset > 2000:
            break
    save_map(m)
    return m


def upload_one(item: dict, node_map: dict, lock, space_id: str, folder_id: str) -> dict:
    uploader = _script(os.path.join("drive", "upload_drive_file.py"))
    if not uploader:
        return {"code": item["code"], "filename": item["filename"], "ok": False, "error": "未检测到 WorkBuddy 资料库脚本"}
    fname = item["filename"]
    nid = node_map.get(fname)
    args = [sys.executable, uploader, item["file"], "--file-name", fname, "--space-id", space_id]
    args += ["--node-id", nid] if nid else ["--parent-id", folder_id]
    try:
        code, out, err = _run(args, timeout=180)
        payload = _parse_ok(out)
        if not (code == 0 and payload):
            code, out, err = _run(args, timeout=180)
            payload = _parse_ok(out)
        if code == 0 and payload:
            new_id = payload.get("node_block_id") or nid
            with lock:
                if new_id and node_map.get(fname) != new_id:
                    node_map[fname] = new_id
                    save_map(node_map)
            return {"code": item["code"], "filename": fname, "ok": True,
                    "action": "updated" if nid else "created", "url": payload.get("url") or ""}
        return {"code": item["code"], "filename": fname, "ok": False, "error": (err or out)[:250]}
    except Exception as exc:  # noqa: BLE001
        return {"code": item["code"], "filename": fname, "ok": False, "error": str(exc)}


def main() -> int:
    database.get_conn()
    if not os.path.isfile(MANIFEST_FILE):
        print("WATCHLIST_FILES_FAIL 缺少 A股档案清单，请先执行 export_stock_workbooks.py --build", file=sys.stderr)
        return 1
    with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
        by_code = {str(m["code"]): m for m in json.load(f)}
    wl = database.watchlist_list()
    targets = []
    skipped = []
    for r in wl:
        code = str(r.get("code") or r.get("symbol") or "").strip()
        m = by_code.get(code)
        if m and os.path.isfile(m["file"]):
            targets.append({"code": code, "filename": m["filename"], "file": m["file"]})
        else:
            skipped.append({"code": r.get("symbol"), "name": r.get("name"), "market": r.get("market")})
    node_map = load_map()
    space_id, folder_id = _targets()
    lock = threading.Lock()
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(upload_one, t, node_map, lock, space_id, folder_id) for t in targets]
        for fut in concurrent.futures.as_completed(futs):
            results.append(fut.result())
    ok = sum(1 for x in results if x["ok"])
    updated = sum(1 for x in results if x.get("action") == "updated")
    failed = [x for x in results if not x["ok"]]
    report = {
        "at": dt.datetime.now(TZ_BJ).isoformat(timespec="seconds"),
        "ok": ok, "updated": updated, "created": ok - updated,
        "failed": failed, "skipped_no_data": skipped,
    }
    with open(os.path.join(OUT_DIR, "watchlist_files_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("WATCHLIST_FILES_OK " + json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
