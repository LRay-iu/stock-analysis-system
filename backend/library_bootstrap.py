# -*- coding: utf-8 -*-
"""按当前登录的 WorkBuddy 账号自动识别 / 补建资料库目录与 11 张表。

切账号后无需手工配置：在 WorkBuddy 客户端切换登录，下次同步会自动探测
新账号个人空间，按标题复用已有节点，缺失的文件夹与表按标准字段结构新建，
并把新账号的 space_id / node_id 写入 data/library_mapping.json。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wb_paths  # noqa: E402

try:
    import export_stock_workbooks as _esw
    STOCK_FIELDS = {k: v["fields"] for k, v in _esw.SHEETS.items()}
except Exception:  # noqa: BLE001
    STOCK_FIELDS = {}

INDEX_FIELDS = [
    ("记录类型", "text"), ("日期", "text"), ("季度", "text"),
    ("PE", "number", 2), ("PB", "number", 2), ("PS", "number", 2),
    ("PE_5年分位_pct", "number", 1), ("PB_5年分位_pct", "number", 1), ("PS_5年分位_pct", "number", 1),
    ("PE_10年分位_pct", "number", 1), ("PB_10年分位_pct", "number", 1), ("PS_10年分位_pct", "number", 1),
    ("营业收入_亿", "number", 2), ("营收同比_pct", "number", 2), ("营收环比_pct", "number", 2),
    ("统计成分数", "number", 0), ("更新时间", "text"), ("口径说明", "text"),
]
INDEX_TITLES = {
    "CSI300": "沪深300", "CSI500": "中证500", "CSI1000": "中证1000",
    "SPHLV50": "南方标普红利低波50", "HSIII": "恒生互联网指数",
    "SPX": "美国标普500", "NDX100": "美国纳斯达克100",
}
FOLDER_TITLES = ["A股", "港股", "美股", "自选股", "市场估值分析"]
TEXT_COLUMNS = {"同步日期", "股票代码", "公司名称", "报告期", "方案公告日期", "股权登记日",
                "除权除息日", "分配进度", "方案说明", "所属行业", "行情日期"}
TZ_BJ = dt.timezone(dt.timedelta(hours=8))


def _script(rel: str) -> str:
    d = wb_paths.skill_dir()
    return os.path.join(d, rel) if d else ""


def _call(args: list[str], stdin_text: str | None = None) -> dict:
    code, out, err = wb_paths.run_silent(args, stdin_text=stdin_text, timeout=120)
    payload = wb_paths.parse_ok(out, (
        "KS_DB_CREATE_OK", "KS_DB_QUERY_OK", "KS_FOLDER_CREATE",
    ))
    if payload:
        return payload
    try:
        return json.loads(out.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        return {"error": (err or out)[:300], "rc": code}


def _list_nodes(space_id: str, parent_id: str = "") -> list[dict]:
    api = _script("space_api.py")
    if not api:
        return []
    nodes: list[dict] = []
    offset = 0
    while True:
        args = [sys.executable, api, "space.workspace.list-nodes", "--space-id", space_id, "--limit", "100"]
        if parent_id:
            args += ["--parent-node-id", parent_id]
        args += ["--offset", str(offset)]
        code, out, _ = wb_paths.run_silent(args, timeout=60)
        if code != 0:
            break
        try:
            d = json.loads(out).get("data") or {}
        except ValueError:
            break
        batch = d.get("nodes") or []
        nodes.extend(batch)
        if not d.get("hasMore") or not batch:
            break
        offset += len(batch)
        if offset > 5000:
            break
    return nodes


def _fields_config(fields: dict[str, str]) -> list[dict]:
    out = []
    for name, typ in fields.items():
        if typ == "number":
            out.append({"name": name, "config": {"number": {"decimalPlaces": 2, "useSeparate": False}}})
        else:
            out.append({"name": name, "config": {"text": {}}})
    return out


def index_fields_config() -> list[dict]:
    out = []
    for item in INDEX_FIELDS:
        if item[1] == "number":
            out.append({"name": item[0], "config": {"number": {"decimalPlaces": item[2], "useSeparate": False}}})
        else:
            out.append({"name": item[0], "config": {"text": {}}})
    return out


def _create_folder(title: str, space_id: str) -> dict:
    script = _script(os.path.join("manage", "create_folder.py"))
    if not script:
        return {}
    return _call([sys.executable, script, "--title", title, "--space-id", space_id])


def _create_table(title: str, fields: list[dict], space_id: str, parent_id: str = "") -> dict:
    script = _script(os.path.join("database", "db_create.py"))
    if not script:
        return {}
    args = [sys.executable, script, "--title", title, "--space-id", space_id,
            "--fields", json.dumps(fields, ensure_ascii=False)]
    if parent_id:
        args += ["--parent-id", parent_id]
    return _call(args)


def _find_by_title(nodes: list[dict], title: str, kind: str = "") -> dict:
    for n in nodes:
        if n.get("title") == title and (not kind or n.get("kind") == kind):
            return n
    return {}


def ensure_mapping(force: bool = False) -> dict:
    """返回当前账号的映射；账号切换或节点缺失时自动补建。"""
    m = wb_paths.read_mapping()
    if not wb_paths.is_available():
        return m
    api = _script("space_api.py")
    if not api:
        return m
    code, out, _ = wb_paths.run_silent([sys.executable, api, "space.workspace.list-user-spaces", "--limit", "100"], timeout=30)
    if code != 0:
        return m
    try:
        spaces = (json.loads(out).get("data") or {}).get("spaces") or []
    except ValueError:
        return m
    personal = next((s for s in spaces if s.get("category") == "personal"), None)
    if not personal:
        return m
    space_id = str(personal.get("spaceId") or "")
    if not space_id:
        return m
    need_rebuild = force or m.get("space_id") != space_id
    if not need_rebuild:
        folders = m.get("folders") or {}
        tables = m.get("tables") or {}
        required = set(FOLDER_TITLES) | set(INDEX_TITLES) | set(STOCK_FIELDS)
        if all(folders.get(k) for k in FOLDER_TITLES) and all(tables.get(k) for k in required):
            return m
        need_rebuild = True

    root_nodes = _list_nodes(space_id)
    folders = dict(m.get("folders") or {})
    tables = dict(m.get("tables") or {})
    if need_rebuild and m.get("space_id") != space_id:
        # 账号切换：旧节点 ID 全部作废，重置文件节点映射（本地 xlsx 历史文件保留）
        folders, tables = {}, {}

    for title in FOLDER_TITLES:
        node = _find_by_title(root_nodes, title, "folder")
        if not node:
            res = _create_folder(title, space_id)
            nid = str(res.get("nodeBlockId") or "")
            if nid:
                node = {"id": nid, "url": res.get("url") or ""}
                root_nodes.append({"id": nid, "title": title, "kind": "folder"})
        if node.get("id"):
            folders[title] = node["id"]

    # 4 张个股原生表（根目录，与既有布局一致）
    for title, fields in STOCK_FIELDS.items():
        node = _find_by_title(root_nodes, title, "database")
        if not node:
            fmap = {k: ("text" if k in TEXT_COLUMNS else "number") for k in fields}
            res = _create_table(title, _fields_config(fmap), space_id)
            nid = str(res.get("database_id") or "")
            if nid:
                node = {"id": nid, "url": res.get("url") or ""}
                root_nodes.append({"id": nid, "title": title, "kind": "database"})
        if node.get("id"):
            tables[title] = node["id"]

    # 7 张指数原生表（「市场估值分析」文件夹下）
    val_folder = folders.get("市场估值分析", "")
    val_nodes = _list_nodes(space_id, val_folder) if val_folder else []
    for key, title in INDEX_TITLES.items():
        node = _find_by_title(val_nodes, title, "database")
        if not node:
            res = _create_table(title, index_fields_config(), space_id, val_folder)
            nid = str(res.get("database_id") or "")
            if nid:
                node = {"id": nid, "url": res.get("url") or ""}
                val_nodes.append({"id": nid, "title": title, "kind": "database"})
        if node.get("id"):
            tables[key] = node["id"]

    new_map = {
        "space_id": space_id,
        "space_title": str(personal.get("title") or "我的资料"),
        "folders": folders,
        "tables": tables,
        "updated_at": dt.datetime.now(TZ_BJ).isoformat(timespec="seconds"),
    }
    wb_paths.write_mapping(new_map)
    if need_rebuild and m.get("space_id") != space_id:
        # 新账号：清空旧账号的文件节点映射，避免把文件覆盖到旧账号节点上
        for fname in ("node_map.json", "watchlist_node_map.json"):
            p = os.path.join(wb_paths.DATA_DIR, "stock_workbooks", fname)
            try:
                os.remove(p)
            except OSError:
                pass
    _sync_index_tables_json(new_map)
    return new_map


def _sync_index_tables_json(m: dict) -> None:
    """兼容仍读 backend/index_tables.json 的旧代码路径。"""
    path = os.path.join(wb_paths.BASE_DIR, "backend", "index_tables.json")
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:  # noqa: BLE001
        return
    cfg["space_id"] = m.get("space_id") or cfg.get("space_id", "")
    if m.get("folders", {}).get("市场估值分析"):
        fid = m["folders"]["市场估值分析"]
        cfg["folder_id"] = fid
        cfg["folder_url"] = f"https://www.workbuddy.cn/space/d/{fid}"
    for key, info in (cfg.get("tables") or {}).items():
        if m.get("tables", {}).get(key):
            did = m["tables"][key]
            info["database_id"] = did
            info["url"] = f"https://www.workbuddy.cn/space/d/{did}"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def main() -> int:
    m = ensure_mapping(force="--force" in sys.argv)
    print(json.dumps({"space_id": m.get("space_id"), "folders": len(m.get("folders") or {}),
                      "tables": len(m.get("tables") or {})}, ensure_ascii=False), flush=True)
    return 0 if m.get("space_id") else 1


if __name__ == "__main__":
    raise SystemExit(main())
