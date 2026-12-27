# -*- coding: utf-8 -*-
"""一键拉起源码版本地服务（非打包 exe）。

用法：
    python start.py             # 启动服务并在就绪后自动打开浏览器（已在运行则直接复用）
    python start.py --no-browser  # 只启动，不自动打开浏览器
    python start.py --stop      # 停止当前正在运行的本地服务
    python start.py --sync      # 启动服务后手动触发一次资料库同步
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(ROOT, "data", "server_run.log")
PORT_RANGE = range(8765, 8785)

# 本地健康检查必须绕过系统代理，否则 urllib 走代理会导致超时误判
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _probe_port(p: int) -> int | None:
    try:
        raw = OPENER.open(f"http://127.0.0.1:{p}/api/health", timeout=0.35).read()
        return p if json.loads(raw).get("status") == "ok" else None
    except Exception:  # noqa: BLE001
        return None


def find_running() -> list[int]:
    """并发探测端口，避免串行超时拖慢启动（原串行 20 端口实测 11.5s）。"""
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(PORT_RANGE)) as pool:
        return sorted(p for p in pool.map(_probe_port, PORT_RANGE) if p is not None)


def listening_pids(ports: list[int]) -> list[int]:
    pids: set[int] = set()
    try:
        out = subprocess.check_output(["netstat", "-ano"], stderr=subprocess.DEVNULL,
                                      creationflags=NO_WINDOW).decode("utf-8", errors="ignore")
    except Exception:  # noqa: BLE001
        return []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3].upper() == "LISTENING":
            for p in ports:
                if parts[1].endswith(f":{p}"):
                    try:
                        pids.add(int(parts[4]))
                    except ValueError:
                        pass
    return sorted(pids)


def stop_services() -> int:
    ports = find_running()
    if not ports:
        print("未检测到正在运行的本地服务。")
        return 0
    pids = listening_pids(ports)
    for pid in pids:
        print(f"正在停止进程 PID={pid} …")
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    time.sleep(1)
    still = find_running()
    if still:
        print(f"提示：端口 {still} 仍有响应，可能未完全退出。")
        return 1
    print("本地服务已全部停止。")
    return 0


def main() -> int:
    args = set(sys.argv[1:])
    if "--stop" in args:
        return stop_services()

    no_browser = "--no-browser" in args
    alive = find_running()
    if alive:
        url = f"http://127.0.0.1:{alive[0]}/"
        print(f"服务已在运行：{url}（直接复用，不重复启动）")
        if not no_browser:
            webbrowser.open(url)
        return 0

    # 优先当前解释器（跨机通用，不依赖任何固定安装路径）
    py = sys.executable or "python"

    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    log_f = open(LOG_FILE, "w", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"

    creationflags = NO_WINDOW
    if os.name == "nt":
        # 脱离启动脚本的控制台独立运行：脚本/bat 窗口关闭后服务继续后台常驻，且不弹黑色控制台
        creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

    print("正在后台拉起源码服务 …")
    proc = subprocess.Popen(
        [py, "-u", os.path.join("backend", "server.py")],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=log_f,
        stderr=subprocess.STDOUT,
        env=env,
        creationflags=creationflags,
    )

    deadline = time.time() + 25
    ready_port = None
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        alive_now = find_running()
        if alive_now:
            ready_port = alive_now[0]
            break
        time.sleep(0.4)

    log_f.close()
    if ready_port is None:
        print("服务启动超时或进程退出，最近日志如下：")
        try:
            lines = open(LOG_FILE, encoding="utf-8", errors="replace").read().splitlines()
            for ln in lines[-20:]:
                print("  " + ln)
        except OSError:
            pass
        return 1

    url = f"http://127.0.0.1:{ready_port}/"
    print("=" * 54)
    print("  启动成功！")
    print(f"  访问地址：{url}")
    print(f"  进程 PID：{proc.pid}（后台独立运行，关闭本窗口不影响服务）")
    print(f"  运行日志：{LOG_FILE}")
    print(f"  停止服务：python start.py --stop")
    if "--sync" in args:
        # 仅显式要求时后台触发一次资料库同步（默认不自动上传，结果看 data/auto_sync.log）
        try:
            det = NO_WINDOW | (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS if os.name == "nt" else 0)
            sync_env = dict(env)
            for k in list(sync_env):
                if k.startswith(("CODEBUDDY_", "CLAUDE_")):
                    sync_env.pop(k, None)
            sync_log = open(os.path.join(ROOT, "data", "auto_sync_run.log"), "w", encoding="utf-8")
            subprocess.Popen(
                [py, "-u", os.path.join("backend", "auto_sync.py")],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=sync_log,
                stderr=subprocess.STDOUT, env=sync_env, creationflags=det,
            )
            print("  资料库自动同步：已在后台启动（日志 data/auto_sync.log）")
        except Exception as exc:  # noqa: BLE001
            print(f"  资料库自动同步启动失败（不影响服务）：{exc}")
    print("=" * 54)
    if not no_browser:
        webbrowser.open(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
