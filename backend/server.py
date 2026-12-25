# -*- coding: utf-8 -*-
"""股票分析系统本地服务（Python 标准库，无第三方依赖）。

启动：python backend/server.py
默认监听 127.0.0.1:8765，可用环境变量 PORT 覆盖。
"""

from __future__ import annotations

import json
import mimetypes
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adapter  # noqa: E402
import indicators  # noqa: E402

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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
    financials = adapter.get_financials(sym["code"]) if is_cn else []
    financials_8y = adapter.get_financials_8y(sym["code"]) if is_cn else []
    quarterly_financials = adapter.get_quarterly_financials(sym["code"]) if is_cn else []
    val_history = adapter.get_valuation_history(sym["code"]) if is_cn else []
    dividends = adapter.get_dividend_history(sym["code"]) if is_cn else []
    balance = adapter.get_balance_sheet(sym["secid"]) if is_cn else []
    cash_flow = adapter.get_cash_flow(sym["secid"]) if is_cn else []
    result = indicators.build_analysis(
        quote, kline, flow, financials, val_history, balance, financials_8y, dividends, cash_flow,
        quarterly_financials,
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
            if path == "/api/compare":
                raw = qs.get("symbols", "")
                syms = [s.strip() for s in raw.split(",") if s.strip()][:6]
                if not syms:
                    return self._json(400, {"error": "缺少 symbols 参数"})
                items, errors = [], []
                for s in syms:
                    try:
                        items.append(analyze_one(s, compact=True))
                    except Exception as exc:  # noqa: BLE001
                        errors.append({"symbol": s, "error": str(exc)})
                return self._json(200, {"items": items, "errors": errors, "fetched_at": adapter.ts_str()})
            if path.startswith("/api/"):
                return self._json(404, {"error": "未知接口"})
            return self._static(path)
        except adapter.DataUnavailable as exc:
            return self._json(404, {"error": str(exc), "time": adapter.ts_str()})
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


def main() -> None:
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Stock Analysis System ready at http://{HOST}:{PORT}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
