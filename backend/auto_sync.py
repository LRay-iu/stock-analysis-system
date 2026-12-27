# -*- coding: utf-8 -*-
"""全自动资料库同步编排（不依赖 AI 对话，不消耗 token，纯标准库）。

前提：WorkBuddy 桌面端在后台运行并处于登录态。未安装 WorkBuddy 时静默跳过，
不影响股票分析主程序。切账号后自动重建该账号的目录与表映射。

用法：
    python backend/auto_sync.py                       # 默认同步 4 原生表 + 单股档案 + 自选股档案
    python backend/auto_sync.py --only watchlist      # 仅同步自选股档案
    python backend/auto_sync.py --indexes             # 额外重建并同步 7 张指数表（较慢）
    python backend/auto_sync.py --check               # 仅检查 WorkBuddy 宿主通道
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wb_paths  # noqa: E402

BASE_DIR = wb_paths.BASE_DIR
BACKEND = os.path.join(BASE_DIR, "backend")
DATA_DIR = wb_paths.DATA_DIR
STATE_FILE = os.path.join(DATA_DIR, "auto_sync_state.json")
LOG_FILE = os.path.join(DATA_DIR, "auto_sync.log")
LOCK_FILE = os.path.join(DATA_DIR, "auto_sync.lock")
TZ_BJ = dt.timezone(dt.timedelta(hours=8))

DEFAULT_TASKS = ["tables", "workbooks", "watchlist"]
ALL_TASKS = DEFAULT_TASKS + ["indexes"]
LOCK_MAX_AGE = 45 * 60
QUIET = False


def log(msg: str) -> None:
    line = dt.datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M:%S") + " " + msg
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if not QUIET:
        print(line, flush=True)


def run_cmd(args: list[str], timeout: int = 1800) -> tuple[bool, str]:
    try:
        code, out, err = wb_paths.run_silent(args, timeout=timeout)
        out = out.strip()
        err = err.strip()
        if code == 0:
            return True, out[-1200:]
        return False, f"rc={code} " + ((err + "\n" + out).strip())[-800:]
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def check_workbuddy() -> tuple[bool, str]:
    if not wb_paths.is_available():
        return False, "未检测到 WorkBuddy 客户端或宿主通道（已跳过资料库同步，主程序不受影响）"
    api = os.path.join(wb_paths.skill_dir(), "space_api.py")
    if not api:
        return False, "未检测到 WorkBuddy 资料库脚本（已跳过资料库同步）"
    ok, out = run_cmd([sys.executable, api, "space.workspace.list-user-spaces", "--limit", "100"], timeout=30)
    if ok:
        try:
            spaces = (json.loads(out).get("data") or {}).get("spaces") or []
            if not spaces:
                return False, "WorkBuddy 已连接但未授权个人空间：请在客户端确认登录与授权"
            return True, f"已连接 WorkBuddy，可见 {len(spaces)} 个空间"
        except ValueError:
            return True, "已连接 WorkBuddy"
    detail = (out or "").strip().replace("\n", " ")[:220]
    return False, "未连接到 WorkBuddy 宿主通道（cfg=" + wb_paths.config_dir() + (("；" + detail) if detail else "") + "）"


def acquire_lock() -> bool:
    os.makedirs(DATA_DIR, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time()}".encode("ascii"))
            os.close(fd)
            return True
        except FileExistsError:
            try:
                with open(LOCK_FILE, "r", encoding="ascii") as f:
                    pid_s, ts_s = f.read().strip().split()
                age = time.time() - float(ts_s)
                pid = int(pid_s)
                alive = False
                if age < LOCK_MAX_AGE:
                    try:
                        os.kill(pid, 0)
                        alive = True
                    except OSError:
                        alive = False
                if not alive:
                    os.remove(LOCK_FILE)
                    continue
            except Exception:  # noqa: BLE001
                if os.path.getmtime(LOCK_FILE) + LOCK_MAX_AGE < time.time():
                    os.remove(LOCK_FILE)
                    continue
            return False
    return False


def release_lock() -> None:
    try:
        os.remove(LOCK_FILE)
    except OSError:
        pass


def run_once(tasks: list[str], quiet: bool = False) -> dict:
    global QUIET  # noqa: PLW0603
    _orig_quiet = QUIET
    QUIET = quiet
    started = dt.datetime.now(TZ_BJ).isoformat(timespec="seconds")
    state = {"started_at": started, "tasks": {}, "ok": False}
    try:
        if not acquire_lock():
            state["error"] = "另一次同步正在运行，跳过"
            return state
        try:
            ok, info = check_workbuddy()
            state["workbuddy"] = {"ok": ok, "info": info}
            if not ok:
                # 未安装 WorkBuddy 属正常环境，不刷失败日志
                log("SKIP " + info)
                return state
            log("CHECK OK " + info)
            import library_bootstrap  # noqa: PLC0415
            mapping = library_bootstrap.ensure_mapping()
            state["space_id"] = mapping.get("space_id")
            log("MAPPING 空间 " + str(mapping.get("space_id")) + "，文件夹 " +
                str(len(mapping.get("folders") or {})) + "，表 " + str(len(mapping.get("tables") or {})))

            if "tables" in tasks:
                t0 = time.time()
                ok, out = run_cmd([sys.executable, os.path.join(BACKEND, "sync_library_upsert.py")], timeout=1800)
                state["tasks"]["tables"] = {"ok": ok, "seconds": round(time.time() - t0, 1), "detail": out[-400:]}
                log(("OK " if ok else "FAIL ") + f"4张原生表 {round(time.time() - t0, 1)}s: {out.splitlines()[-1] if out else ''}")

            if "workbooks" in tasks:
                t0 = time.time()
                steps = [
                    ("fetch", [sys.executable, os.path.join(BACKEND, "export_stock_workbooks.py"), "--fetch"]),
                    ("build", [sys.executable, os.path.join(BACKEND, "export_stock_workbooks.py"), "--build"]),
                    ("upload", [sys.executable, os.path.join(BACKEND, "export_stock_workbooks.py"), "--upload",
                                "--workers", "5"]),
                ]
                details = {}
                all_ok = True
                for tag, cmd in steps:
                    s_ok, s_out = run_cmd(cmd, timeout=1800)
                    details[tag] = {"ok": s_ok, "detail": s_out[-400:]}
                    log(f"  workbooks/{tag}: {'OK' if s_ok else 'FAIL'} {(s_out.splitlines() or [''])[-1]}")
                    if not s_ok:
                        all_ok = False
                        break
                state["tasks"]["workbooks"] = {"ok": all_ok, "seconds": round(time.time() - t0, 1), "steps": details}
                log(("OK " if all_ok else "FAIL ") + f"单股档案 {round(time.time() - t0, 1)}s")

            if "watchlist" in tasks:
                t0 = time.time()
                ok, out = run_cmd([sys.executable, os.path.join(BACKEND, "export_watchlist_files.py")], timeout=600)
                state["tasks"]["watchlist"] = {"ok": ok, "seconds": round(time.time() - t0, 1), "detail": out[-400:]}
                log(("OK " if ok else "FAIL ") + f"自选股单股档案 {round(time.time() - t0, 1)}s: {out.splitlines()[-1] if out else ''}")

            if "indexes" in tasks:
                t0 = time.time()
                ok, out = run_cmd([sys.executable, os.path.join(BACKEND, "index_valuation.py"), "--build-all"], timeout=3600)
                state["tasks"]["indexes"] = {"ok": ok, "seconds": round(time.time() - t0, 1), "detail": out[-500:]}
                log(("OK " if ok else "FAIL ") + f"7张指数表 {round(time.time() - t0, 1)}s: {out.splitlines()[-1] if out else ''}")

            state["ok"] = all(v.get("ok") for v in state["tasks"].values()) if state["tasks"] else False
        finally:
            release_lock()
    finally:
        state["finished_at"] = dt.datetime.now(TZ_BJ).isoformat(timespec="seconds")
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
        QUIET = _orig_quiet
    return state


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="逗号分隔任务：watchlist,tables,workbooks,indexes")
    ap.add_argument("--indexes", action="store_true", help="额外执行 7 张指数表重建（较慢）")
    ap.add_argument("--check", action="store_true", help="仅检查 WorkBuddy 宿主连接")
    ap.add_argument("--quiet", action="store_true", help="不向控制台输出，仅写日志与状态文件")
    args = ap.parse_args()
    if args.check:
        ok, info = check_workbuddy()
        print(("CHECK_OK " if ok else "CHECK_FAIL ") + info, flush=True)
        return 0 if ok else 1
    tasks = [t.strip() for t in args.only.split(",") if t.strip()] if args.only else list(DEFAULT_TASKS)
    tasks = [t for t in tasks if t in ALL_TASKS]
    if args.indexes and "indexes" not in tasks:
        tasks.append("indexes")
    state = run_once(tasks, quiet=args.quiet)
    return 0 if state.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
