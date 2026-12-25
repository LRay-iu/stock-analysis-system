# -*- coding: utf-8 -*-
"""WorkBuddy 资料库只读数据源（历史数据三级优先级的第 1 级之一）。

数据读取顺序：资料库 → 本地 SQLite 数据库/缓存 → 外部公开接口（仅补缺）。

为避免每次查询都启动子进程，资料库表快照写入 SQLite api_cache（默认 TTL 30 分钟）。
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import time
from typing import Any

import database

BASE_DIR = database.RUNTIME_DIR
TABLES_JSON = os.path.join(database.RESOURCE_DIR, "backend", "index_tables.json")
LIB_CACHE_TTL = 1800  # 资料库表快照缓存 30 分钟

# 个人空间根目录已有的个股主题表（沪深300 成分同步产出）
STOCK_TABLES = {
    "company_fin": "4o5vdKJJ5IBnY83bxe0lLG",     # 公司业绩
    "balance": "oROafsH24qJE3C8V9IHDrL",          # 资产负债表（汇总口径）
    "dividend": "AKc2AkHav18W11tJRjXeLk",         # 公司分红
    "share_mcap": "Vh9sZA5wUj37SGF5JQRtaN",       # 股本与市值
}


def _skill_db_dir() -> str:
    candidates = sorted(
        glob.glob("D:/application/WorkBuddy/versions/*/resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/skills/library/database"),
        reverse=True,
    )
    for c in candidates:
        if os.path.isfile(os.path.join(c, "db_query.py")):
            return c
    return "D:/application/WorkBuddy/versions/5.13.2/resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/skills/library/database"


QUERY_SCRIPT = os.path.join(_skill_db_dir(), "db_query.py")


def table_records(db_id: str, ttl: float = LIB_CACHE_TTL) -> list[dict[str, Any]]:
    """读取资料库整张表的记录列表（带 30 分钟 SQLite 缓存）。"""
    ck = f"lib_table:{db_id}"
    hit = database.cache_get(ck, ttl, namespace=database.NS_INDEX)
    if hit and hit["fresh"]:
        return hit["payload"]
    if getattr(sys, "frozen", False) or not os.path.isfile(QUERY_SCRIPT):
        return hit["payload"] if hit is not None else []
    try:
        p = subprocess.run(
            [sys.executable, QUERY_SCRIPT, "--target", db_id, "--target-kind", "id",
             "--ask", "records", "--limit", "10000"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=150,
        )
        out = p.stdout.decode("utf-8", errors="replace")
        records: list[dict] = []
        for line in out.splitlines():
            if line.startswith("KS_DB_QUERY_OK") and "\t" in line:
                d = json.loads(line.split("\t", 1)[1])
                records = d.get("results") or []
                break
        else:
            if p.returncode != 0:
                raise RuntimeError(p.stderr.decode("utf-8", errors="replace")[:200] or "db_query failed")
        database.cache_set(ck, records, ttl, namespace=database.NS_INDEX)
        return records
    except Exception:  # noqa: BLE001
        if hit is not None:  # 拉取失败降级旧快照
            return hit["payload"]
        return []


def index_table_id(key: str) -> str | None:
    try:
        with open(TABLES_JSON, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return ((cfg.get("tables") or {}).get(key) or {}).get("database_id")
    except Exception:  # noqa: BLE001
        return None


def _num(v):
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _txt(v) -> str:
    if isinstance(v, dict):
        for k in ("text", "number"):
            if k in v:
                return "" if v[k] is None else str(v[k])
        return ""
    return "" if v is None else str(v)


def filtered_records(db_id: str, filter_obj: dict, ttl: float = LIB_CACHE_TTL) -> list[dict]:
    """按服务端 filter 条件读取资料库记录（避免整表过大被截断），结果按条件缓存到 SQLite。"""
    fjson = json.dumps(filter_obj, ensure_ascii=False, sort_keys=True)
    ck = f"lib_filter:{db_id}:{fjson}"
    hit = database.cache_get(ck, ttl, namespace=database.NS_INDEX)
    if hit and hit["fresh"]:
        return hit["payload"]
    if getattr(sys, "frozen", False) or not os.path.isfile(QUERY_SCRIPT):
        return hit["payload"] if hit is not None else []
    try:
        p = subprocess.run(
            [sys.executable, QUERY_SCRIPT, "--target", db_id, "--target-kind", "id",
             "--ask", "records", "--filter", fjson, "--limit", "200"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=120,
        )
        out = p.stdout.decode("utf-8", errors="replace")
        records: list[dict] = []
        for line in out.splitlines():
            if line.startswith("KS_DB_QUERY_OK") and "\t" in line:
                records = json.loads(line.split("\t", 1)[1]).get("results") or []
                break
        database.cache_set(ck, records, ttl, namespace=database.NS_INDEX)
        return records
    except Exception:  # noqa: BLE001
        return hit["payload"] if hit is not None else []


def company_financials(code: str) -> list[dict]:
    """从资料库「公司业绩」表按股票代码过滤读取某公司累计财报（单位换算为「元」）。"""
    out = []
    for r in filtered_records(STOCK_TABLES["company_fin"], {"股票代码": str(code)}):
        if _txt(r.get("股票代码")).strip() != str(code):
            continue
        rd = _txt(r.get("报告期"))[:10]
        if len(rd) < 10:
            continue
        rev_yi = _num(r.get("营业收入_亿元"))
        np_yi = _num(r.get("归母净利润_亿元"))
        out.append({
            "report_date": rd,
            "revenue": rev_yi * 1e8 if rev_yi is not None else None,
            "revenue_yoy_pct": _num(r.get("营收同比_pct")),
            "net_profit": np_yi * 1e8 if np_yi is not None else None,
            "net_profit_yoy_pct": _num(r.get("净利同比_pct")),
            "roe_pct": _num(r.get("加权ROE_pct")),
            "gross_margin_pct": None,
            "eps": _num(r.get("每股收益_元")),
            "_source": "资料库/公司业绩",
        })
    out.sort(key=lambda x: x["report_date"], reverse=True)
    return out


def index_history(key: str) -> dict | None:
    """从资料库对应指数表恢复历史估值序列与季度营收汇总（跳过已作废行）。"""
    db_id = index_table_id(key)
    if not db_id:
        return None
    records = table_records(db_id)
    if not records:
        return None
    series = []
    qrows = []
    latest_upd = ""
    for r in records:
        upd = _txt(r.get("更新时间"))
        if upd > latest_upd:
            latest_upd = upd
        rtype = _txt(r.get("记录类型"))
        dval = _txt(r.get("日期"))
        note = _txt(r.get("口径说明"))
        if note.startswith("已作废"):
            continue
        if rtype == "估值序列":
            month = dval[:7]
            if len(month) < 7:
                continue
            series.append({
                "month": month, "date": dval,
                "pe": _num(r.get("PE")), "pb": _num(r.get("PB")), "ps": _num(r.get("PS")),
                "pe_med": None, "pb_med": None, "ps_med": None,
                "pe_pct5": _num(r.get("PE_5年分位_pct")), "pb_pct5": _num(r.get("PB_5年分位_pct")),
                "ps_pct5": _num(r.get("PS_5年分位_pct")), "pe_pct10": _num(r.get("PE_10年分位_pct")),
                "pb_pct10": _num(r.get("PB_10年分位_pct")), "ps_pct10": _num(r.get("PS_10年分位_pct")),
                "count": int(_num(r.get("统计成分数")) or 0),
            })
        elif rtype == "季度营收":
            per = _txt(r.get("季度")) or dval
            rev = _num(r.get("营业收入_亿"))
            if not per or rev is None:
                continue
            qrows.append({
                "period": per, "revenue": rev,
                "yoy": _num(r.get("营收同比_pct")), "qoq": _num(r.get("营收环比_pct")),
                "count": int(_num(r.get("统计成分数")) or 0), "yoy_single": None,
            })
    series.sort(key=lambda x: x["month"])
    qrows.sort(key=lambda x: x["period"])
    # 去重（同 month 或同 period 保留后出现的）
    ded_s = {}
    for p in series:
        ded_s[p["month"]] = p
    ded_q = {}
    for q in qrows:
        ded_q[q["period"]] = q
    if not ded_s and not ded_q:
        return None
    return {
        "series": [ded_s[k] for k in sorted(ded_s.keys())],
        "quarters": [ded_q[k] for k in sorted(ded_q.keys())],
        "latest_updated": latest_upd,
        "db_id": db_id,
    }
