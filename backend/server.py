# -*- coding: utf-8 -*-
"""股票分析系统本地服务（Python 标准库，无第三方依赖）。

启动：python backend/server.py
默认监听 127.0.0.1:8765，可用环境变量 PORT 覆盖。
"""

from __future__ import annotations

import concurrent.futures
import json
import mimetypes
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adapter  # noqa: E402
import database  # noqa: E402
import hk_us_finance  # noqa: E402
import indicators  # noqa: E402
import index_valuation  # noqa: E402

BASE_DIR = database.RESOURCE_DIR
STATIC_DIR = os.path.join(BASE_DIR, "static")
HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8765"))


def analyze_one(raw_symbol: str, compact: bool = False) -> dict:
    sym = adapter.resolve_symbol(raw_symbol)
    secid = sym["secid"]
    quote = adapter.get_quote(secid)
    kline = adapter.get_kline(secid, limit=260)
    flow = adapter.get_fund_flow(secid, limit=60)
    is_cn = sym["market"] == "CN"
    if is_cn:
        financials = adapter.get_financials(sym["code"])
        financials_8y = adapter.get_financials_8y(sym["code"])
        quarterly_financials = adapter.get_quarterly_financials(sym["code"])
        val_history = adapter.get_valuation_history(sym["code"])
        dividends = adapter.get_dividend_history(sym["code"])
        balance = adapter.get_balance_sheet(sym["secid"])
        cash_flow = adapter.get_cash_flow(sym["secid"])
        cf_meta = None
    else:
        bundle = hk_us_finance.get_bundle(secid, quote)
        financials = bundle["financials"]
        financials_8y = bundle["financials_8y"]
        quarterly_financials = bundle["quarterly_financials"]
        val_history = bundle["valuation_history"]
        dividends = []
        balance = bundle["balance_rows"]
        cash_flow = bundle.get("cash_flow_rows") or []
        cf_meta = bundle.get("cash_flow_meta")
    result = indicators.build_analysis(
        quote, kline, flow, financials, val_history, balance, financials_8y, dividends, cash_flow,
        quarterly_financials, cash_flow_meta=cf_meta,
    )
    result["kline"] = kline
    result["symbol"] = sym
    if compact:
        d = result["dimensions"]
        result = {
            "symbol": sym,
            "quote": quote,
            "composite": result["composite"],
            "summary": result["summary"],
            "score_technical": d["technical"]["score"],
            "score_flow": d["flow"]["score"],
            "score_valuation": d["valuation"]["score"],
            "score_fundamental": d["fundamental"]["score"],
            "risk": d["risk"].get("metrics", {}),
            "meta": result["meta"],
        }
    return result


def _resolve_watch_symbols(symbols: list[str]) -> tuple[list[str], dict[str, dict]]:
    """解析自选代码为 (保留的展示代码列表, 大写代码 -> 详情映射)。"""
    ordered: list[str] = []
    rmap: dict[str, dict] = {}
    for raw in symbols:
        s = str(raw or "").strip()
        if not s:
            continue
        key = s.upper()
        if key in rmap:
            continue
        info = {"symbol": s, "secid": None, "code": s, "name": s, "market": ""}
        try:
            r = adapter.resolve_symbol(s)
            info.update({
                "secid": r.get("secid"), "code": r.get("code") or s,
                "name": r.get("name") or s, "market": r.get("market") or "",
            })
        except Exception:  # noqa: BLE001
            pass
        ordered.append(s)
        rmap[key] = info
    return ordered, rmap


def _warm_watchlist_data(rmap: dict[str, dict]) -> None:
    """自选入库后后台预热行情与日 K 到统一 SQLite，供自选对比与个股分析直接命中本地库。"""
    def _job():
        for info in list(rmap.values())[:15]:
            secid = info.get("secid")
            if not secid:
                continue
            try:
                adapter.get_quote(secid)
                adapter.get_kline(secid, limit=260)
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_job, daemon=True).start()


_LIB_SYNC_RUNNING = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:  # noqa: A002
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code: int, body: bytes, content_type: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        try:
            if path == "/api/health":
                return self._json(200, {"status": "ok", "time": adapter.ts_str(), "source": adapter.SOURCE_NAME})
            if path == "/api/search":
                q = qs.get("q", "")
                return self._json(200, {"query": q, "results": adapter.search_symbols(q), "fetched_at": adapter.ts_str()})
            if path == "/api/analyze":
                sym = qs.get("symbol", "")
                if not sym:
                    return self._json(400, {"error": "缺少 symbol 参数"})
                return self._json(200, analyze_one(sym))
            if path == "/api/market-valuation":
                top = max(20, min(200, int(qs.get("top", "100"))))
                raw = adapter.get_market_valuation(top=top)
                return self._json(200, indicators.market_valuation_summary(raw))
            if path == "/api/market-history":
                top = max(20, min(200, int(qs.get("top", "100"))))
                years = max(3, min(10, int(qs.get("years", "8"))))
                raw = adapter.get_market_valuation_history(years=years, top=top)
                return self._json(200, indicators.market_history_summary(raw))
            if path == "/api/market-indices":
                folder_url = ""
                tables_cfg = index_valuation._library_info("CSI300")
                folder_url = tables_cfg.get("folder_url") or ""
                items = []
                for cfg in index_valuation.INDICES:
                    k = cfg["key"]
                    p = index_valuation._load_result(k)
                    info = {
                        "key": k, "name": cfg["name"], "region": cfg["region"],
                        "proxy_name": cfg.get("proxy_name"),
                        "revenue_unit": cfg["unit"], "currency": cfg["currency"],
                        "has_cache": p is not None,
                        "stale": index_valuation.is_stale(p) if p else False,
                        "refreshing": index_valuation.is_refreshing(k),
                        "fetched_at": p.get("fetched_at") if p else None,
                        "constituent_count": p.get("constituent_count") if p else None,
                        "summary": (p.get("summary") if p else None),
                        "library": index_valuation._library_info(k),
                        "build_error": index_valuation.last_error(k),
                    }
                    items.append(info)
                return self._json(200, {
                    "indices": items, "folder_url": folder_url,
                    "ttl_seconds": index_valuation.TTL_SECONDS,
                    "server_time": adapter.ts_str(),
                })
            if path == "/api/market-index":
                key = qs.get("key", "")
                if key not in index_valuation.INDEX_MAP:
                    return self._json(400, {"error": f"未知指数 key：{key}，可选：{','.join(index_valuation.INDEX_MAP.keys())}"})
                years = 10 if str(qs.get("years", "5")) == "10" else 5
                if qs.get("refresh") == "1":
                    index_valuation.refresh_async(key, force=True)
                vp = index_valuation.view_payload(key, years)
                if vp is None:
                    started = index_valuation.refresh_async(key, force=True)
                    return self._json(200, {
                        "building": True, "key": key, "years": years,
                        "name": index_valuation.INDEX_MAP[key]["name"],
                        "refreshing": True, "refresh_started": started,
                        "build_error": index_valuation.last_error(key),
                        "library": index_valuation._library_info(key),
                    })
                stale = index_valuation.is_stale({"ts": vp["ts"]})
                if stale and not index_valuation.is_refreshing(key):
                    index_valuation.refresh_async(key, force=False)
                vp["building"] = False
                vp["stale"] = stale
                vp["refreshing"] = index_valuation.is_refreshing(key)
                vp["build_error"] = index_valuation.last_error(key)
                return self._json(200, vp)
            if path == "/api/library/status":
                import auto_sync  # noqa: PLC0415
                import wb_paths  # noqa: PLC0415
                state = {}
                if os.path.isfile(auto_sync.STATE_FILE):
                    with open(auto_sync.STATE_FILE, "r", encoding="utf-8") as f:
                        state = json.load(f)
                logs = []
                if os.path.isfile(auto_sync.LOG_FILE):
                    with open(auto_sync.LOG_FILE, "r", encoding="utf-8") as f:
                        logs = f.read().splitlines()[-40:]
                m = wb_paths.read_mapping()
                return self._json(200, {
                    "available": wb_paths.is_available(),
                    "space_id": m.get("space_id") or "",
                    "folders": len(m.get("folders") or {}),
                    "tables": len(m.get("tables") or {}),
                    "mapping": m,
                    "running": _LIB_SYNC_RUNNING or os.path.isfile(auto_sync.LOCK_FILE),
                    "state": state,
                    "logs": logs,
                    "server_time": adapter.ts_str(),
                })
            if path == "/api/watchlist":
                rows = database.watchlist_list()
                return self._json(200, {
                    "symbols": [r["symbol"] for r in rows],
                    "items": rows,
                    "fetched_at": adapter.ts_str(),
                    "storage": "SQLite data/stock_analysis.db (watchlist/securities)",
                })
            if path == "/api/compare":
                raw = qs.get("symbols", "")
                syms = [s.strip() for s in raw.split(",") if s.strip()][:50]
                if not syms:
                    return self._json(400, {"error": "缺少 symbols 参数"})

                def _one(s):
                    try:
                        return ("ok", analyze_one(s, compact=True))
                    except Exception as exc:  # noqa: BLE001
                        return ("err", {"symbol": s, "error": str(exc)})

                # 8 线程并发拉取，支持最多 50 只自选在合理时间内出结果；pool.map 保持输入顺序
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    results = list(pool.map(_one, syms))
                items = [r[1] for r in results if r[0] == "ok"]
                errors = [r[1] for r in results if r[0] == "err"]
                return self._json(200, {"items": items, "errors": errors, "fetched_at": adapter.ts_str()})
            if path.startswith("/api/"):
                return self._json(404, {"error": "未知接口"})
            return self._static(path)
        except adapter.DataUnavailable as exc:
            return self._json(404, {"error": str(exc), "time": adapter.ts_str()})
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"error": f"服务内部错误：{type(exc).__name__}: {exc}"})

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1024 * 1024:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/library/sync":
                global _LIB_SYNC_RUNNING  # noqa: PLW0603
                import auto_sync  # noqa: PLC0415
                body = self._read_json_body()
                mode = str(body.get("mode") or "full")
                if mode == "bootstrap":
                    import library_bootstrap  # noqa: PLC0415
                    m = library_bootstrap.ensure_mapping(force=bool(body.get("force")))
                    return self._json(200, {"started": False, "done": True, "mode": "bootstrap",
                                            "space_id": m.get("space_id"),
                                            "folders": len(m.get("folders") or {}),
                                            "tables": len(m.get("tables") or {})})
                if mode == "watchlist":
                    tasks = ["watchlist"]
                elif mode == "indexes":
                    tasks = ["indexes"]
                else:
                    tasks = list(auto_sync.DEFAULT_TASKS)
                if body.get("indexes") and "indexes" not in tasks:
                    tasks.append("indexes")
                if _LIB_SYNC_RUNNING or os.path.isfile(auto_sync.LOCK_FILE):
                    return self._json(409, {"error": "已有同步任务正在运行，请等待完成"})
                def _job():
                    global _LIB_SYNC_RUNNING  # noqa: PLW0603
                    _LIB_SYNC_RUNNING = True
                    try:
                        auto_sync.run_once(tasks=tasks, quiet=True)
                    except Exception as exc:  # noqa: BLE001
                        sys.stderr.write(f"[library-sync] {type(exc).__name__}: {exc}\n")
                    finally:
                        _LIB_SYNC_RUNNING = False
                threading.Thread(target=_job, daemon=True, name="library-sync").start()
                return self._json(200, {"started": True, "tasks": tasks})
            if path == "/api/watchlist":
                body = self._read_json_body()
                if "symbols" in body and isinstance(body.get("symbols"), list):
                    ordered, rmap = _resolve_watch_symbols(body["symbols"])
                else:
                    sym = str(body.get("symbol") or "").strip()
                    cur = [r["symbol"] for r in database.watchlist_list()]
                    ordered, rmap = _resolve_watch_symbols(([sym] if sym else []) + cur)
                rows = database.watchlist_save(ordered, rmap)
                _warm_watchlist_data(rmap)
                return self._json(200, {
                    "ok": True, "symbols": [r["symbol"] for r in rows],
                    "items": rows, "fetched_at": adapter.ts_str(),
                })
            return self._json(404, {"error": "未知接口"})
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"error": f"服务内部错误：{type(exc).__name__}: {exc}"})

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        try:
            if parsed.path == "/api/watchlist":
                target = (qs.get("symbol") or "").strip().upper()
                cur = [r["symbol"] for r in database.watchlist_list()]
                kept = [s for s in cur if s.upper() != target]
                rows = database.watchlist_save(kept)
                return self._json(200, {"ok": True, "symbols": [r["symbol"] for r in rows], "items": rows})
            return self._json(404, {"error": "未知接口"})
        except Exception as exc:  # noqa: BLE001
            return self._json(500, {"error": f"服务内部错误：{type(exc).__name__}: {exc}"})

    def _static(self, path: str) -> None:
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.abspath(os.path.join(STATIC_DIR, rel))
        if not full.startswith(os.path.abspath(STATIC_DIR)) or not os.path.isfile(full):
            return self._send(404, b"Not found", "text/plain; charset=utf-8")
        ctype, _ = mimetypes.guess_type(full)
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)


class _LocalHTTPServer(ThreadingHTTPServer):
    # Windows 下 SO_REUSEADDR 会允许多个进程同时监听同一端口并随机分流连接，必须关闭以实现端口顺延
    allow_reuse_address = (os.name != "nt")
    daemon_threads = True


def main() -> None:
    try:
        database.get_conn()
    except Exception as exc:  # noqa: BLE001
        print(f"数据库初始化提示：{exc}", flush=True)
    srv = None
    port = PORT
    for candidate in range(PORT, PORT + 20):
        try:
            srv = _LocalHTTPServer((HOST, candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if srv is None:
        raise SystemExit(f"端口 {PORT}–{PORT + 19} 均被占用，无法启动本地服务")
    url = f"http://{HOST}:{port}/"
    print("=" * 56)
    print("  股票分析系统已启动")
    print(f"  请在浏览器访问：{url}")
    if database.IS_FROZEN:
        print("  数据保存在本程序同目录的 data/ 文件夹中。")
        print("  关闭本窗口（或按 Ctrl+C）即可停止服务。")
        try:
            import webbrowser
            threading.Timer(1.2, lambda: webbrowser.open(url)).start()
        except Exception:  # noqa: BLE001
            pass
    print("=" * 56, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
