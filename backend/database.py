# -*- coding: utf-8 -*-
"""统一轻量数据库层（SQLite，Python 标准库实现）。

定位：个股分析、自选对比、市场估值三个模块共用的本地权威存储，替代散落的 JSON 文件缓存。
数据库文件：data/stock_analysis.db（WAL 模式，支持多线程并发读写）。

表分组：
1. 主数据与自选：securities / watchlist / indices / index_constituents
2. 通用缓存：api_cache（替代 data/cache/*.json 与 data/cache/idx/*.json）
3. 个股与市场共用行情财务：quotes / kline_bars / fund_flow_daily / financial_reports /
   valuation_history / company_statements / fx_rates
4. 市场估值结果：index_meta / index_valuation_monthly / index_revenue_quarterly / index_company_revenue
5. 运维：schema_meta（记录 schema 版本与迁移标记）
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import threading
import time
from typing import Any

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IS_FROZEN = bool(getattr(sys, "frozen", False))
# 可写运行目录：打包为 exe 时放 exe 同级目录（退出后数据持久保留），源码运行放项目根目录
RUNTIME_DIR = os.path.dirname(os.path.abspath(sys.executable)) if IS_FROZEN else BASE_DIR
# 只读资源目录：PyInstaller onefile 下指向 _MEIPASS 临时解压目录
RESOURCE_DIR = getattr(sys, "_MEIPASS", BASE_DIR) if IS_FROZEN else BASE_DIR
DB_PATH = os.environ.get("SA_DB_PATH") or os.path.join(RUNTIME_DIR, "data", "stock_analysis.db")
SCHEMA_VERSION = "1"

_local = threading.local()
_write_lock = threading.RLock()
_init_lock = threading.Lock()
_initialized = False

# 表名 -> (列定义 SQL, 主键列 tuple)
TABLE_SPECS: dict[str, tuple[str, tuple[str, ...]]] = {
    "schema_meta": (
        "key TEXT, value TEXT",
        ("key",),
    ),
    "securities": (
        """secid TEXT, code TEXT, name TEXT, market TEXT, currency TEXT,
        source TEXT, extra_json TEXT, updated_at REAL""",
        ("secid",),
    ),
    "watchlist": (
        """symbol TEXT, secid TEXT, code TEXT, name TEXT, market TEXT,
        position INTEGER, added_at REAL, updated_at REAL""",
        ("symbol",),
    ),
    "indices": (
        """key TEXT, name TEXT, region TEXT, currency TEXT, proxy_name TEXT,
        universe_note TEXT, updated_at REAL""",
        ("key",),
    ),
    "index_constituents": (
        """index_key TEXT, secid TEXT, code TEXT, name TEXT, as_of TEXT, updated_at REAL""",
        ("index_key", "secid"),
    ),
    "api_cache": (
        """cache_key TEXT, namespace TEXT, payload_json TEXT, fetched_at REAL, ttl_seconds REAL""",
        ("cache_key",),
    ),
    "quotes": (
        """secid TEXT, code TEXT, name TEXT, price REAL, change_pct REAL, total_mcap REAL,
        pe_ttm REAL, pb REAL, currency TEXT, source TEXT, payload_json TEXT, updated_at REAL""",
        ("secid",),
    ),
    "kline_bars": (
        """secid TEXT, period TEXT, bar_date TEXT, open REAL, close REAL, high REAL, low REAL,
        volume REAL, amount REAL, source TEXT, updated_at REAL""",
        ("secid", "period", "bar_date"),
    ),
    "fund_flow_daily": (
        """secid TEXT, trade_date TEXT, main_net REAL, source TEXT, updated_at REAL""",
        ("secid", "trade_date"),
    ),
    "financial_reports": (
        """secid TEXT, code TEXT, report_date TEXT, period_type TEXT,
        revenue REAL, revenue_yoy_pct REAL, net_profit REAL, net_profit_yoy_pct REAL,
        deduct_net_profit REAL, roe_pct REAL, gross_margin_pct REAL, net_margin_pct REAL,
        eps REAL, bps REAL, currency TEXT, source TEXT, updated_at REAL""",
        ("secid", "report_date", "period_type"),
    ),
    "valuation_history": (
        """secid TEXT, code TEXT, granularity TEXT, trade_date TEXT, close REAL,
        pe_ttm REAL, pb REAL, ps_ttm REAL, mcap REAL, source TEXT, updated_at REAL""",
        ("secid", "granularity", "trade_date"),
    ),
    "company_statements": (
        """secid TEXT, stmt_type TEXT, report_date TEXT, org_type TEXT, fields_json TEXT, updated_at REAL""",
        ("secid", "stmt_type", "report_date"),
    ),
    "fx_rates": (
        """month TEXT, ccy TEXT, rate_to_cny REAL, updated_at REAL""",
        ("month", "ccy"),
    ),
    "index_meta": (
        """index_key TEXT, ts REAL, payload_json TEXT, updated_at REAL""",
        ("index_key",),
    ),
    "index_valuation_monthly": (
        """index_key TEXT, month TEXT, date TEXT, pe REAL, pb REAL, ps REAL,
        pe_med REAL, pb_med REAL, ps_med REAL,
        pe_pct5 REAL, pb_pct5 REAL, ps_pct5 REAL, pe_pct10 REAL, pb_pct10 REAL, ps_pct10 REAL,
        count INTEGER, updated_at REAL""",
        ("index_key", "month"),
    ),
    "index_revenue_quarterly": (
        """index_key TEXT, period TEXT, revenue REAL, yoy REAL, yoy_single REAL, qoq REAL,
        ttm_revenue REAL, count INTEGER, source TEXT, updated_at REAL""",
        ("index_key", "period"),
    ),
    "index_company_revenue": (
        """index_key TEXT, period TEXT, code TEXT, name TEXT, revenue REAL, updated_at REAL""",
        ("index_key", "period", "code"),
    ),
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_securities_code ON securities(code)",
    "CREATE INDEX IF NOT EXISTS idx_api_cache_ns ON api_cache(namespace, fetched_at)",
    "CREATE INDEX IF NOT EXISTS idx_kline_lookup ON kline_bars(secid, period, bar_date)",
    "CREATE INDEX IF NOT EXISTS idx_fin_code ON financial_reports(code, report_date)",
    "CREATE INDEX IF NOT EXISTS idx_val_code ON valuation_history(code, trade_date)",
    "CREATE INDEX IF NOT EXISTS idx_icr_period ON index_company_revenue(index_key, period)",
    "CREATE INDEX IF NOT EXISTS idx_cons_key ON index_constituents(index_key)",
]

# api_cache 中不同模块的命名空间，避免哈希碰撞
NS_ADAPTER = "adapter"
NS_INDEX = "idx"


def _columns(table: str) -> list[str]:
    cols = []
    for part in TABLE_SPECS[table][0].split(","):
        cols.append(part.strip().split()[0])
    return cols


def get_conn() -> sqlite3.Connection:
    global _initialized
    if not _initialized:
        with _init_lock:
            if not _initialized:
                os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
                if not os.path.exists(DB_PATH):
                    seed_db = os.path.join(RESOURCE_DIR, "seed", "stock_analysis.db")
                    if os.path.isfile(seed_db):
                        try:
                            shutil.copy2(seed_db, DB_PATH)
                        except OSError:
                            pass
                conn = sqlite3.connect(DB_PATH, timeout=20)
                _apply_pragmas(conn)
                for tbl, (ddl, pks) in TABLE_SPECS.items():
                    pk_sql = ",".join(pks)
                    conn.execute(f"CREATE TABLE IF NOT EXISTS {tbl} ({ddl}, PRIMARY KEY ({pk_sql}))")
                for sql in INDEXES:
                    conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_meta(key,value) VALUES('schema_version',?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (SCHEMA_VERSION,),
                )
                conn.commit()
                conn.close()
                _initialized = True
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=20)
        conn.row_factory = sqlite3.Row
        _apply_pragmas(conn)
        _local.conn = conn
    return conn


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=15000")


def execute_write(fn):
    """串行化写事务并重试偶发锁冲突。fn(conn) 在 with conn: 块内执行。"""
    for attempt in range(4):
        try:
            with _write_lock:
                conn = get_conn()
                with conn:
                    return fn(conn)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() and attempt < 3:
                time.sleep(0.15 * (attempt + 1))
                continue
            raise


def upsert_rows(table: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    cols = _columns(table)
    pks = TABLE_SPECS[table][1]
    placeholders = ",".join("?" for _ in cols)
    updates = ",".join(f"{c}=excluded.{c}" for c in cols if c not in pks)
    sql = (
        f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT({','.join(pks)}) DO UPDATE SET {updates}"
    )
    now = time.time()
    tuples = []
    for r in rows:
        r = dict(r)
        if "updated_at" in cols and r.get("updated_at") is None:
            r["updated_at"] = now
        tuples.append(tuple(r.get(c) for c in cols))

    def _do(conn):
        for i in range(0, len(tuples), 400):
            conn.executemany(sql, tuples[i: i + 400])
        return len(tuples)

    return execute_write(_do)


def query_all(sql: str, params: tuple | list = ()) -> list[dict]:
    conn = get_conn()
    cur = conn.execute(sql, tuple(params))
    return [dict(r) for r in cur.fetchall()]


def query_one(sql: str, params: tuple | list = ()) -> dict | None:
    rows = query_all(sql, params)
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# 通用接口缓存（替代 data/cache/*.json 与 data/cache/idx/*.json）
# ---------------------------------------------------------------------------

def cache_get(cache_key: str, ttl: float, namespace: str = NS_ADAPTER,
              legacy_path: str | None = None) -> dict | None:
    """读取缓存。返回 {'payload':..., 'fetched_at':..., 'fresh':bool}，找不到返回 None。

    若数据库未命中但存在旧版 JSON 缓存文件，则自动导入数据库后返回（一次性迁移）。
    """
    row = query_one("SELECT payload_json, fetched_at, ttl_seconds FROM api_cache WHERE cache_key=?", (cache_key,))
    if row is None and legacy_path and os.path.isfile(legacy_path):
        try:
            with open(legacy_path, "r", encoding="utf-8") as f:
                entry = json.load(f)
            ts = float(entry.get("_ts") or 0)
            payload = entry.get("payload")
            if payload is not None and ts > 0:
                cache_set(cache_key, payload, ttl, namespace, fetched_at=ts)
                row = {"payload_json": json.dumps(payload, ensure_ascii=False), "fetched_at": ts, "ttl_seconds": ttl}
        except Exception:  # noqa: BLE001
            pass
    if row is None:
        return None
    try:
        payload = json.loads(row["payload_json"])
    except Exception:  # noqa: BLE001
        return None
    ts = float(row["fetched_at"] or 0)
    eff_ttl = ttl if ttl is not None else float(row["ttl_seconds"] or 0)
    return {"payload": payload, "fetched_at": ts, "fresh": (time.time() - ts) < eff_ttl}


def cache_set(cache_key: str, payload: Any, ttl: float, namespace: str = NS_ADAPTER,
              fetched_at: float | None = None) -> None:
    upsert_rows("api_cache", [{
        "cache_key": cache_key,
        "namespace": namespace,
        "payload_json": json.dumps(payload, ensure_ascii=False),
        "fetched_at": time.time() if fetched_at is None else fetched_at,
        "ttl_seconds": ttl,
    }])


# ---------------------------------------------------------------------------
# 证券主数据与自选列表
# ---------------------------------------------------------------------------

def upsert_security(secid: str, code: str = "", name: str = "", market: str = "",
                   currency: str = "", source: str = "", extra: dict | None = None) -> None:
    if not secid:
        return
    existing = query_one("SELECT name, market, currency FROM securities WHERE secid=?", (secid,))
    upsert_rows("securities", [{
        "secid": secid,
        "code": code or (existing or {}).get("code") or "",
        "name": name or (existing or {}).get("name") or "",
        "market": market or (existing or {}).get("market") or "",
        "currency": currency or (existing or {}).get("currency") or "",
        "source": source,
        "extra_json": json.dumps(extra, ensure_ascii=False) if extra else None,
        "updated_at": time.time(),
    }])


def watchlist_list() -> list[dict]:
    return query_all("SELECT * FROM watchlist ORDER BY position ASC, added_at ASC LIMIT 50")


def watchlist_save(symbols: list[str], resolved_map: dict[str, dict] | None = None) -> list[dict]:
    """按给定顺序整体保存自选列表（上限 50 条）。"""
    resolved_map = resolved_map or {}
    now = time.time()
    clean = []
    seen = set()
    for s in symbols:
        s = str(s or "").strip()
        if s and s.upper() not in seen:
            seen.add(s.upper())
            clean.append(s)
    clean = clean[:50]

    def _do(conn):
        conn.execute("DELETE FROM watchlist")
        for i, sym in enumerate(clean):
            info = resolved_map.get(sym.upper(), {})
            conn.execute(
                "INSERT INTO watchlist(symbol,secid,code,name,market,position,added_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (sym, info.get("secid"), info.get("code"), info.get("name"),
                 info.get("market"), i, now, now),
            )
            if info.get("secid"):
                conn.execute(
                    "INSERT INTO securities(secid,code,name,market,updated_at) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(secid) DO UPDATE SET code=excluded.code, "
                    "name=CASE WHEN excluded.name!='' THEN excluded.name ELSE securities.name END, "
                    "market=CASE WHEN excluded.market!='' THEN excluded.market ELSE securities.market END, "
                    "updated_at=excluded.updated_at",
                    (info["secid"], info.get("code") or "", info.get("name") or "", info.get("market") or "", now),
                )
        return len(clean)

    execute_write(_do)
    return watchlist_list()


# ---------------------------------------------------------------------------
# 行情、K线、资金流、财务、估值、报表
# ---------------------------------------------------------------------------

def save_quote(secid: str, q: dict) -> None:
    if not secid or not q:
        return
    upsert_rows("quotes", [{
        "secid": secid, "code": q.get("code") or secid.split(".")[-1],
        "name": q.get("name") or "", "price": q.get("price"), "change_pct": q.get("change_pct"),
        "total_mcap": q.get("total_mcap") or q.get("total_market_cap") or q.get("mcap") or q.get("total_mv"),
        "pe_ttm": q.get("pe_ttm"), "pb": q.get("pb"), "currency": q.get("currency") or "",
        "source": q.get("source") or q.get("quote_source") or "",
        "payload_json": json.dumps(q, ensure_ascii=False), "updated_at": time.time(),
    }])
    upsert_security(secid, q.get("code") or "", q.get("name") or "", q.get("market") or "",
                    currency=q.get("currency") or "", source="quote")


def get_quote(secid: str, max_age: float = 60) -> dict | None:
    row = query_one("SELECT payload_json, updated_at FROM quotes WHERE secid=?", (secid,))
    if not row or time.time() - row["updated_at"] > max_age:
        return None
    try:
        return json.loads(row["payload_json"])
    except Exception:  # noqa: BLE001
        return None


def save_kline(secid: str, bars: list[dict], period: str = "day", source: str = "") -> None:
    if not secid or not bars:
        return
    rows = [{
        "secid": secid, "period": period, "bar_date": b["date"],
        "open": b.get("open"), "close": b.get("close"), "high": b.get("high"), "low": b.get("low"),
        "volume": b.get("volume"), "amount": b.get("amount"), "source": source, "updated_at": time.time(),
    } for b in bars if b.get("date")]
    upsert_rows("kline_bars", rows)


def get_kline(secid: str, period: str = "day", limit: int = 260, max_age: float = 1800) -> list[dict]:
    """读取最近更新的 K 线（若最新一根 bar 写入时间在 max_age 内则视为新鲜）。"""
    meta = query_one(
        "SELECT MAX(updated_at) AS mu, COUNT(*) AS n FROM kline_bars WHERE secid=? AND period=?",
        (secid, period),
    )
    if not meta or not meta["n"] or (time.time() - (meta["mu"] or 0)) > max_age:
        return []
    rows = query_all(
        "SELECT bar_date,open,close,high,low,volume,amount FROM kline_bars "
        "WHERE secid=? AND period=? ORDER BY bar_date DESC LIMIT ?",
        (secid, period, limit),
    )
    rows.reverse()
    return [{"date": r["bar_date"], "open": r["open"], "close": r["close"], "high": r["high"],
             "low": r["low"], "volume": r["volume"] or 0, "amount": r["amount"] or 0} for r in rows]


def save_financials(secid: str, code: str, rows: list[dict], period_type: str = "cum",
                   source: str = "eastmoney", currency: str = "CNY") -> None:
    if not rows:
        return
    now = time.time()
    out = []
    for r in rows:
        rd = r.get("report_date")
        if not rd:
            continue
        out.append({
            "secid": secid, "code": code, "report_date": rd, "period_type": period_type,
            "revenue": r.get("revenue"), "revenue_yoy_pct": r.get("revenue_yoy_pct"),
            "net_profit": r.get("net_profit"), "net_profit_yoy_pct": r.get("net_profit_yoy_pct"),
            "deduct_net_profit": r.get("deduct_net_profit"), "roe_pct": r.get("roe_pct"),
            "gross_margin_pct": r.get("gross_margin_pct"), "net_margin_pct": r.get("net_margin_pct"),
            "eps": r.get("eps"), "bps": r.get("bps"), "currency": r.get("currency") or currency,
            "source": source, "updated_at": now,
        })
    upsert_rows("financial_reports", out)


def get_financials(secid: str, period_type: str = "cum", limit: int = 20) -> list[dict]:
    rows = query_all(
        "SELECT report_date,revenue,revenue_yoy_pct,net_profit,net_profit_yoy_pct,deduct_net_profit,"
        "roe_pct,gross_margin_pct,net_margin_pct,eps,bps,source,updated_at FROM financial_reports "
        "WHERE secid=? AND period_type=? ORDER BY report_date DESC LIMIT ?",
        (secid, period_type, limit),
    )
    return rows


def save_valuation_history(secid: str, code: str, rows: list[dict],
                          granularity: str = "day", source: str = "eastmoney") -> None:
    if not rows:
        return
    now = time.time()
    out = []
    for r in rows:
        d = r.get("date") or r.get("trade_date")
        if not d:
            continue
        out.append({
            "secid": secid, "code": code, "granularity": granularity, "trade_date": d,
            "close": r.get("close") or r.get("close_price"),
            "pe_ttm": r.get("pe_ttm"), "pb": r.get("pb"), "ps_ttm": r.get("ps_ttm") or r.get("ps"),
            "mcap": r.get("mcap") or r.get("market_cap") or r.get("total_market_cap"),
            "source": source, "updated_at": now,
        })
    upsert_rows("valuation_history", out)


def save_statement(secid: str, stmt_type: str, rows: list[dict], org_type: str = "") -> None:
    if not rows:
        return
    now = time.time()
    out = []
    for r in rows:
        rd = r.get("report_date") or r.get("ex_dividend_date") or r.get("date")
        if not rd:
            continue
        out.append({
            "secid": secid, "stmt_type": stmt_type, "report_date": rd,
            "org_type": org_type or r.get("org_label") or "",
            "fields_json": json.dumps(r, ensure_ascii=False), "updated_at": now,
        })
    upsert_rows("company_statements", out)


def replace_statement_set(secid: str, stmt_type: str, rows: list[dict], org_type: str = "") -> None:
    """整组替换某证券某类报表记录（清理旧周期口径残留行）。"""
    if not rows:
        return

    def _do(conn):
        conn.execute("DELETE FROM company_statements WHERE secid=? AND stmt_type=?", (secid, stmt_type))
        return None

    execute_write(_do)
    save_statement(secid, stmt_type, rows, org_type)


def get_statement(secid: str, stmt_type: str, limit: int = 10, max_age: float = 7200) -> list[dict]:
    meta = query_one("SELECT MAX(updated_at) AS mu FROM company_statements WHERE secid=? AND stmt_type=?",
                     (secid, stmt_type))
    if not meta or not meta["mu"] or (time.time() - meta["mu"]) > max_age:
        return []
    rows = query_all(
        "SELECT report_date,org_type,fields_json FROM company_statements "
        "WHERE secid=? AND stmt_type=? ORDER BY report_date DESC LIMIT ?",
        (secid, stmt_type, limit),
    )
    out = []
    for r in rows:
        try:
            d = json.loads(r["fields_json"])
            if r["org_type"] and isinstance(d, dict):
                d.setdefault("org_label", r["org_type"])
            out.append(d)
        except Exception:  # noqa: BLE001
            pass
    return out


def save_fx_map(fx: dict) -> None:
    now = time.time()
    rows = []
    for month, m in (fx or {}).items():
        for ccy, rate in (m or {}).items():
            rows.append({"month": month, "ccy": ccy, "rate_to_cny": rate, "updated_at": now})
    upsert_rows("fx_rates", rows)


# ---------------------------------------------------------------------------
# 市场估值结果（结构化表为权威数据源）
# ---------------------------------------------------------------------------

def save_index_bundle(payload: dict) -> None:
    key = payload["key"]
    now = time.time()
    meta = {k: v for k, v in payload.items() if k not in ("series", "revenue_summary", "company_revenue")}

    def _do(conn):
        conn.execute(
            "INSERT INTO index_meta(index_key,ts,payload_json,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(index_key) DO UPDATE SET ts=excluded.ts, payload_json=excluded.payload_json, updated_at=excluded.updated_at",
            (key, payload.get("ts") or now, json.dumps(meta, ensure_ascii=False), now),
        )
        conn.execute(
            "INSERT INTO indices(key,name,currency,universe_note,updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET name=excluded.name, currency=excluded.currency, "
            "universe_note=excluded.universe_note, updated_at=excluded.updated_at",
            (key, payload.get("name"), payload.get("currency"), payload.get("universe_note"), now),
        )
        # 月度估值序列全量覆盖
        conn.execute("DELETE FROM index_valuation_monthly WHERE index_key=?", (key,))
        for p in payload.get("series") or []:
            conn.execute(
                "INSERT INTO index_valuation_monthly(index_key,month,date,pe,pb,ps,pe_med,pb_med,ps_med,"
                "pe_pct5,pb_pct5,ps_pct5,pe_pct10,pb_pct10,ps_pct10,count,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, p.get("month"), p.get("date"), p.get("pe"), p.get("pb"), p.get("ps"),
                 p.get("pe_med"), p.get("pb_med"), p.get("ps_med"),
                 p.get("pe_pct5"), p.get("pb_pct5"), p.get("ps_pct5"),
                 p.get("pe_pct10"), p.get("pb_pct10"), p.get("ps_pct10"),
                 p.get("count"), now),
            )
        # 季度营收汇总全量覆盖
        conn.execute("DELETE FROM index_revenue_quarterly WHERE index_key=?", (key,))
        rs = payload.get("revenue_summary") or {}
        periods = rs.get("periods") or []

        def _at(name, i):
            arr = rs.get(name) or []
            return arr[i] if i < len(arr) and isinstance(arr, list) else None

        for i, per in enumerate(periods):
            conn.execute(
                "INSERT INTO index_revenue_quarterly(index_key,period,revenue,yoy,yoy_single,qoq,ttm_revenue,count,source,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (key, per, _at("revenue", i), _at("yoy", i), _at("yoy_single", i),
                 _at("qoq", i), _at("ttm_revenue", i), _at("count", i), rs.get("source"), now),
            )
        # 公司季度营收明细全量覆盖
        cr = payload.get("company_revenue") or {}
        cperiods = cr.get("periods") or []
        conn.execute("DELETE FROM index_company_revenue WHERE index_key=?", (key,))
        batch = []
        for comp in cr.get("companies") or []:
            vals = comp.get("revenue") or []
            for i, per in enumerate(cperiods):
                v = vals[i] if i < len(vals) else None
                batch.append((key, per, str(comp.get("code") or ""), comp.get("name") or "", v, now))
        conn.executemany(
            "INSERT INTO index_company_revenue(index_key,period,code,name,revenue,updated_at) VALUES(?,?,?,?,?,?)",
            batch,
        )
        return True

    execute_write(_do)


def load_index_bundle(key: str) -> dict | None:
    meta_row = query_one("SELECT payload_json FROM index_meta WHERE index_key=?", (key,))
    if not meta_row:
        return None
    try:
        payload = json.loads(meta_row["payload_json"])
    except Exception:  # noqa: BLE001
        return None
    s_rows = query_all("SELECT * FROM index_valuation_monthly WHERE index_key=? ORDER BY month ASC", (key,))
    series = []
    for r in s_rows:
        series.append({
            "month": r["month"], "date": r["date"], "pe": r["pe"], "pb": r["pb"], "ps": r["ps"],
            "pe_med": r["pe_med"], "pb_med": r["pb_med"], "ps_med": r["ps_med"],
            "pe_pct5": r["pe_pct5"], "pb_pct5": r["pb_pct5"], "ps_pct5": r["ps_pct5"],
            "pe_pct10": r["pe_pct10"], "pb_pct10": r["pb_pct10"], "ps_pct10": r["ps_pct10"],
            "count": r["count"],
        })
    q_rows = query_all("SELECT * FROM index_revenue_quarterly WHERE index_key=? ORDER BY period ASC", (key,))
    revenue_summary = {
        "periods": [r["period"] for r in q_rows],
        "revenue": [r["revenue"] for r in q_rows],
        "yoy": [r["yoy"] for r in q_rows],
        "yoy_single": [r["yoy_single"] for r in q_rows],
        "qoq": [r["qoq"] for r in q_rows],
        "ttm_revenue": [r["ttm_revenue"] for r in q_rows],
        "count": [r["count"] for r in q_rows],
    }
    c_rows = query_all(
        "SELECT code,name,period,revenue FROM index_company_revenue WHERE index_key=? ORDER BY code, period",
        (key,),
    )
    q_index = {p: i for i, p in enumerate(revenue_summary["periods"])}
    comp_order: list[str] = []
    comp_map: dict[str, dict] = {}
    for r in c_rows:
        if r["period"] not in q_index:
            continue
        code = r["code"]
        if code not in comp_map:
            comp_map[code] = {"code": code, "name": r["name"], "revenue": [None] * len(q_index)}
            comp_order.append(code)
        comp_map[code]["revenue"][q_index[r["period"]]] = r["revenue"]
    # 保持与公司最近季度营收排序一致：按最后非空营收降序
    def _last_val(c):
        vals = [v for v in c["revenue"] if v is not None]
        return vals[-1] if vals else -1.0

    comp_order.sort(key=lambda c: -_last_val(comp_map[c]))
    payload["series"] = series
    payload["revenue_summary"] = revenue_summary
    payload["company_revenue"] = {"periods": revenue_summary["periods"], "companies": [comp_map[c] for c in comp_order]}
    return payload
