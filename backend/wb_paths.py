# -*- coding: utf-8 -*-
"""WorkBuddy 资料库桥接公共层：跨平台路径发现、静默子进程、账号映射。

主程序（股票分析服务）不依赖本模块；仅在资料库同步链路中使用。
未安装 WorkBuddy 或未登录时，is_available() 返回 False，同步静默跳过。
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
MAPPING_FILE = os.path.join(DATA_DIR, "library_mapping.json")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
SUB_REL = os.path.join("app.asar.unpacked", "resources", "plugins", "workbuddy-builtin", "skills", "library")


def config_dir() -> str:
    """定位 WorkBuddy 宿主 IPC 发现目录（不依赖 USERPROFILE 是否存在）。"""
    cands = []
    env_cfg = os.environ.get("WORKBUDDY_CONFIG_DIR", "").strip()
    if env_cfg:
        cands.append(env_cfg)
    home = os.path.expanduser("~")
    if home and home != "~":
        cands.append(os.path.join(home, ".workbuddy"))
    cands.extend(sorted(glob.glob("C:/Users/*/.workbuddy"), reverse=True))
    cands.extend(sorted(glob.glob("/Users/*/.workbuddy"), reverse=True))
    for c in cands:
        if os.path.isfile(os.path.join(c, "wbipc", "endpoint.json")):
            return c
    return env_cfg or (os.path.join(home, ".workbuddy") if home != "~" else (cands[-1] if cands else ""))


def skill_dir() -> str:
    """跨平台发现 WorkBuddy 内置 library 技能目录；找不到返回空串。"""
    cands = []
    res = os.environ.get("WORKBUDDY_RESOURCES_PATH", "").strip()
    if res:
        cands.append(os.path.join(res, SUB_REL))
    for pat in (
        "D:/application/WorkBuddy/versions/*/resources/" + SUB_REL.replace("\\", "/"),
        "C:/Program Files/WorkBuddy/versions/*/resources/" + SUB_REL.replace("\\", "/"),
        "C:/Program Files (x86)/WorkBuddy/versions/*/resources/" + SUB_REL.replace("\\", "/"),
        os.path.join(os.path.expanduser("~"), "AppData", "Local", "Programs", "WorkBuddy", "versions", "*", "resources", SUB_REL),
        "C:/Users/*/AppData/Local/Programs/WorkBuddy/versions/*/resources/" + SUB_REL.replace("\\", "/"),
        "/Applications/WorkBuddy.app/Contents/Resources/" + SUB_REL.replace("\\", "/"),
        os.path.expanduser("~/Applications/WorkBuddy.app/Contents/Resources/" + SUB_REL.replace("\\", "/")),
    ):
        cands.extend(sorted(glob.glob(pat), reverse=True))
    for c in cands:
        if os.path.isfile(os.path.join(c, "space_api.py")):
            return c
    return ""


def is_available() -> bool:
    """同时具备宿主会话通道与官方技能脚本，才允许资料库同步。"""
    cfg = config_dir()
    return bool(cfg and skill_dir() and os.path.isfile(os.path.join(cfg, "wbipc", "endpoint.json")))


def clean_env() -> dict:
    """独立进程清除宿主会话变量，避免 IPC 判会话串用；补齐 UTF-8 与 IPC 目录。"""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith(("CODEBUDDY_", "CLAUDE_")) or k.startswith("BASH_FUNC_"):
            env.pop(k, None)
    cfg = config_dir()
    if cfg:
        env["WORKBUDDY_CONFIG_DIR"] = cfg
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["NO_PROXY"] = "127.0.0.1,localhost"
    return env


def read_mapping() -> dict:
    if os.path.isfile(MAPPING_FILE):
        try:
            with open(MAPPING_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:  # noqa: BLE001
            pass
    return {"space_id": "", "folders": {}, "tables": {}}


def write_mapping(m: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = MAPPING_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    os.replace(tmp, MAPPING_FILE)


def table_id(key: str) -> str:
    return str((read_mapping().get("tables") or {}).get(key) or "")


def folder_id(key: str) -> str:
    return str((read_mapping().get("folders") or {}).get(key) or "")


def run_silent(args: list[str], stdin_text: str | None = None, timeout: int = 180,
               env: dict | None = None) -> tuple[int, str, str]:
    """统一静默子进程：不弹黑色控制台窗口，输入为 None 时关闭 stdin。"""
    kw = {"stdin": subprocess.DEVNULL} if stdin_text is None else {}
    p = subprocess.run(
        args,
        input=stdin_text.encode("utf-8") if stdin_text is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=timeout,
        env=env or clean_env(),
        creationflags=NO_WINDOW,
        **kw,
    )
    return p.returncode, p.stdout.decode("utf-8", errors="replace"), p.stderr.decode("utf-8", errors="replace")


def parse_ok(out: str, tags: tuple[str, ...] = ("KS_DB_QUERY_OK", "KS_DB_EDIT_OK",
                                               "KS_DB_CREATE_OK", "KS_DRIVE_UPLOAD_OK")) -> dict:
    for line in out.splitlines():
        for tag in tags:
            for sep in ("\t", " "):
                if line.startswith(tag + sep):
                    try:
                        return json.loads(line[len(tag) + len(sep):].strip())
                    except ValueError:
                        return {}
    return {}
