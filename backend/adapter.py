# -*- coding: utf-8 -*-
"""数据源适配层：东方财富公开行情接口，统一 A股 / 港股 / 美股口径。

设计原则：
1. 所有行情/财务/估值/资金流数据一律运行时动态拉取，禁止硬编码数值。
2. 每个数据块附带来源、统计口径与抓取时间（北京时间）。
3. 数据缺失时返回 None 并注明"未覆盖"，绝不填 0 或编造替代值。
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import database  # noqa: E402
import library_source  # noqa: E402

BASE_DIR = database.RUNTIME_DIR
CACHE_DIR = os.path.join(BASE_DIR, "data", "cache")
SOURCE_NAME = "东方财富公开行情接口"

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Referer": "https://quote.eastmoney.com/",
}
SUGGEST_TOKEN = "D43BF722C8E33BDC906FB84D85E326E8"

MARKET_META = {
    "CN": {"label": "A股", "currency": "¥", "market_ids": (0, 1)},
    "HK": {"label": "港股", "currency": "HK$", "market_ids": (116,)},
    "US": {"label": "美股", "currency": "US$", "market_ids": (105, 106, 107)},
}


class DataUnavailable(Exception):
    """目标数据源无数据或请求失败。"""


def now_bj() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def ts_str() -> str:
    return now_bj().strftime("%Y-%m-%d %H:%M:%S") + " 北京时间"


def _http_json(url: str, timeout: int = 10, referer: str | None = None) -> dict:
    headers = dict(UA)
    if referer:
        headers["Referer"] = referer
    last_err = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(0.25)
    raise DataUnavailable(f"请求失败：{type(last_err).__name__}: {last_err}")


def _cache_path(url: str) -> str:
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return os.path.join(CACHE_DIR, key + ".json")


def _cached_json_fresh(url: str, ttl: int, referer: str | None = None) -> dict:
    """只返回未过期 SQLite 缓存或实时抓取结果；上游失败直接抛错，不降级到旧缓存。"""
    hit = database.cache_get(url, ttl, namespace=database.NS_ADAPTER, legacy_path=_cache_path(url))
    if hit and hit["fresh"]:
        return hit["payload"]
    payload = _http_json(url, referer=referer)
    database.cache_set(url, payload, ttl, namespace=database.NS_ADAPTER)
    return payload


def _cached_json(url: str, ttl: int, referer: str | None = None) -> dict:
    """优先读本地 SQLite 缓存（兼容导入旧 JSON 缓存文件），过期或缺失才请求外部接口，失败降级旧缓存。"""
    hit = database.cache_get(url, ttl, namespace=database.NS_ADAPTER, legacy_path=_cache_path(url))
    if hit and hit["fresh"]:
        return hit["payload"]
    try:
        payload = _http_json(url, referer=referer)
    except DataUnavailable as exc:
        # 上游短暂限流/断连时降级到最近一次 SQLite 缓存，并显式标注缓存时点，绝不伪造实时数据
        if hit is not None:
            ts = hit["fetched_at"]
            cached_at = dt.datetime.fromtimestamp(ts, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
            p = hit["payload"]
            payload = dict(p) if isinstance(p, dict) else {"data": p}
            payload["_stale_cache"] = {"cached_at": cached_at, "error": str(exc)}
            return payload
        raise
    database.cache_set(url, payload, ttl, namespace=database.NS_ADAPTER)
    return payload


def _num(value: Any, scale: float = 1.0) -> float | None:
    if value is None or value == "-" or value == "" or isinstance(value, bool):
        return None
    try:
        v = float(value) / scale
        if v != v:  # NaN
            return None
        return v
    except (TypeError, ValueError):
        return None


def _positive(value: float | None) -> float | None:
    return value if value is not None and value > 0 else None


def market_of_secid(secid: str) -> str:
    m = int(secid.split(".")[0])
    if m in MARKET_META["CN"]["market_ids"]:
        return "CN"
    if m in MARKET_META["HK"]["market_ids"]:
        return "HK"
    if m in MARKET_META["US"]["market_ids"]:
        return "US"
    return "UNKNOWN"


def search_symbols(query: str, limit: int = 8) -> list[dict]:
    """按代码 / 名称 / 拼音检索标的，返回可解析的 secid。"""
    q = (query or "").strip()
    if not q:
        return []
    url = (
        "https://searchapi.eastmoney.com/api/suggest/get?"
        + urllib.parse.urlencode(
            {"input": q, "type": "14", "token": SUGGEST_TOKEN, "count": str(max(limit, 8))}
        )
    )
    try:
        data = _cached_json(url, ttl=1800)
        rows = data.get("QuotationCodeTable", {}).get("Data") or []
    except DataUnavailable:
        return []
    out = []
    for r in rows:
        quote_id = r.get("QuoteID") or ""
        if "." not in quote_id:
            continue
        market = market_of_secid(quote_id)
        if market == "UNKNOWN":
            continue
        out.append(
            {
                "secid": quote_id,
                "code": r.get("Code", ""),
                "name": r.get("Name", ""),
                "market": market,
                "market_label": MARKET_META[market]["label"],
                "exchange": r.get("JYS", ""),
                "security_type": r.get("SecurityTypeName", ""),
            }
        )
    # 优先精确匹配代码
    ql = q.lower()
    out.sort(key=lambda x: (0 if x["code"].lower() == ql else 1, 0 if x["name"] == q else 1))
    return out[:limit]


def resolve_symbol(raw: str) -> dict:
    """把用户输入解析为唯一标的。支持 600519 / 600519.SH / 00700.HK / AAPL / 腾讯控股。"""
    s = (raw or "").strip().upper()
    if not s:
        raise DataUnavailable("请输入股票代码或名称")

    # 显式后缀
    m = re.match(r"^(\d{5,6})\.(HK|SH|SZ)$", s)
    if m:
        code, suffix = m.group(1), m.group(2)
        if suffix == "HK":
            secid = f"116.{code.zfill(5)}"
        else:
            secid = f"{1 if suffix == 'SH' or code.startswith(('6', '5', '9')) else 0}.{code}"
        return _resolve_by_secid(secid)

    # 纯数字代码
    if re.fullmatch(r"\d{6}", s):
        secid = f"{1 if s.startswith(('6', '5', '9')) else 0}.{s}"
        return _resolve_by_secid(secid)
    if re.fullmatch(r"\d{5}", s):
        return _resolve_by_secid(f"116.{s}")

    # 名称 / 英文 ticker：走搜索接口
    hits = search_symbols(s, limit=8)
    if not hits:
        raise DataUnavailable(f"未找到标的「{raw}」，请尝试输入标准代码（如 600519 / 00700 / AAPL）")
    exact = [h for h in hits if h["code"].upper() == s or h["name"].upper() == s]
    chosen = exact[0] if exact else hits[0]
    return _resolve_by_secid(chosen["secid"])


def _resolve_by_secid(secid: str) -> dict:
    q = _quote_raw(secid)
    data = q.get("data")
    if not data or not data.get("f58"):
        raise DataUnavailable(f"数据源未覆盖标的 {secid}")
    market = market_of_secid(secid)
    return {
        "secid": secid,
        "code": data.get("f57", secid.split(".")[1]),
        "name": data["f58"],
        "market": market,
        "market_label": MARKET_META[market]["label"],
        "currency": MARKET_META[market]["currency"],
    }


def _tencent_symbol(secid: str) -> str | None:
    prefix, code = secid.split(".", 1)
    m = int(prefix)
    if m == 1:
        return "sh" + code
    if m == 0:
        return ("bj" if code.startswith(("4", "8")) else "sz") + code
    if m == 116:
        return "hk" + code
    if m in (105, 106, 107):
        return "us" + code
    return None


def _quote_time_epoch(text: str) -> float | None:
    """把行情时间字符串（YYYYMMDDHHMMSS / YYYY-MM-DD HH:MM:SS / YYYY/MM/DD HH:MM:SS）转为北京时间时间戳。"""
    digits = re.sub(r"\D", "", text)
    if len(digits) < 14:
        return None
    try:
        return dt.datetime.strptime(digits[:14], "%Y%m%d%H%M%S").replace(
            tzinfo=dt.timezone(dt.timedelta(hours=8))
        ).timestamp()
    except ValueError:
        return None


def _map_tencent_quote(text: str, secid: str) -> dict:
    """把腾讯行情原始串映射为东财 push2 口径。

    只映射与东财缓存逐项核对一致的高置信度字段；无对应字段留空，绝不填 0 或猜测。
    """
    if '="' not in text:
        raise DataUnavailable(f"备用行情未返回有效数据：{secid}")
    p = text.split('="', 1)[1].rstrip('";\n \r').split("~")
    if len(p) < 40 or not p[1] or not p[3]:
        raise DataUnavailable(f"备用行情未覆盖标的 {secid}")

    def _v(i: int, scale: float = 1.0) -> float | None:
        if i >= len(p) or p[i] in ("", "-"):
            return None
        v = _num(p[i])
        return v * scale if v is not None else None

    market = market_of_secid(secid)
    data = {
        "f57": p[2] or secid.split(".")[1],
        "f58": p[1],
        "f43": _v(3, 100),
        "f60": _v(4, 100),
        "f46": _v(5, 100),
        "f44": _v(33, 100),
        "f45": _v(34, 100),
        "f169": _v(31, 100),
        "f170": _v(32, 100),
        "f86": _quote_time_epoch(p[30]) if len(p) > 30 else None,
        "f116": _positive(_v(45, 1e8)),
        "f117": _positive(_v(44, 1e8)),
        "f164": _positive(_v(39, 100)),
    }
    if market == "CN":
        data.update({
            "f59": 2,
            "f47": _v(6),
            "f48": _v(57, 1e4) if len(p) > 57 else _v(37, 1e4),
            "f50": _positive(_v(49, 100)),
            "f51": _positive(_v(47, 100)),
            "f52": _positive(_v(48, 100)),
            "f84": _positive(_v(72)),
            "f85": _positive(_v(73)),
            "f162": _positive(_v(52, 100)),
            "f163": _positive(_v(53, 100)),
            "f167": _positive(_v(46, 100)),
            "f168": _positive(_v(38, 100)),
        })
    else:
        data.update({
            "f47": _v(6),
            "f48": _v(37),
            "f51": _positive(_v(48, 100)),
            "f52": _positive(_v(49, 100)),
            # 港美股总股本位置（已与腾讯控股/苹果核对：港股 p[69]、美股 p[62]）
            "f84": _positive(_v(69)) if market == "HK" else _positive(_v(62)),
        })
    return {"data": data, "_source": "tencent"}


def _quote_tencent_cached(secid: str) -> dict:
    sym = _tencent_symbol(secid)
    if not sym:
        raise DataUnavailable(f"备用行情源未覆盖 {secid}")
    url = f"https://qt.gtimg.cn/q={sym}"
    path = _cache_path(url)
    text = None
    stale = None
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                entry = json.load(f)
            if time.time() - entry.get("_ts", 0) < 45:
                text = entry.get("text")
        except Exception:  # noqa: BLE001
            pass
    if text is None:
        try:
            text = urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": UA["User-Agent"]}), timeout=10
            ).read().decode("gbk", errors="replace")
        except Exception as exc:  # noqa: BLE001
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        entry = json.load(f)
                    text = entry.get("text")
                    cached_at = dt.datetime.fromtimestamp(entry.get("_ts", 0), dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
                    stale = {"cached_at": cached_at, "error": f"备用行情请求失败：{type(exc).__name__}: {exc}"}
                except Exception:  # noqa: BLE001
                    pass
            if text is None:
                raise DataUnavailable(f"备用行情请求失败：{type(exc).__name__}: {exc}")
        else:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"_ts": time.time(), "text": text}, f, ensure_ascii=False)
            except OSError:
                pass
    payload = _map_tencent_quote(text, secid)
    if stale:
        payload["_stale_cache"] = stale
    return payload


_QUOTE_BREAKER = {"failures": 0, "open_until": 0.0}


def _quote_raw(secid: str) -> dict:
    fields = (
        "f43,f44,f45,f46,f47,f48,f50,f51,f52,f57,f58,f59,f60,f84,f85,f86,"
        "f116,f117,f162,f163,f164,f167,f168,f169,f170,f173,f183,f184,f185,f186,f187,f188,f189"
    )
    em_url = f"https://push2.eastmoney.com/api/qt/stock/get?secid={secid}&fields={fields}"
    # 熔断期内直接走备用源，避免每个标的都白等东财超时
    if time.time() < _QUOTE_BREAKER["open_until"]:
        try:
            return _quote_tencent_cached(secid)
        except DataUnavailable:
            pass
    try:
        payload = _cached_json_fresh(em_url, ttl=45)
        _QUOTE_BREAKER["failures"] = 0
        payload["_source"] = "eastmoney"
        return payload
    except DataUnavailable as em_err:
        _QUOTE_BREAKER["failures"] += 1
        if _QUOTE_BREAKER["failures"] >= 3:
            _QUOTE_BREAKER["open_until"] = time.time() + 600
        # 东财 push2 行情节点断连/限流时切备用源；备用源也不可用才退回东财旧缓存
        try:
            return _quote_tencent_cached(secid)
        except DataUnavailable:
            stale = _cached_json(em_url, ttl=45)
            stale["_source"] = "eastmoney"
            stale.setdefault("_stale_cache", {})["error"] = (
                stale.get("_stale_cache", {}).get("error", "") + "；备用源亦不可用：" + str(em_err)
            ).strip("；")
            return stale


def get_quote(secid: str) -> dict:
    raw = _quote_raw(secid)
    data = raw.get("data")
    if not data or not data.get("f58"):
        raise DataUnavailable(f"实时行情未覆盖 {secid}")
    dec = int(_num(data.get("f59"), 1) or 2)
    scale = 10 ** dec
    market = market_of_secid(secid)
    fetched = ts_str()
    stale = raw.get("_stale_cache")
    if stale:
        fetched += "（行情源暂不可用，使用 " + stale["cached_at"] + " 缓存）"
    quote_source = SOURCE_NAME if raw.get("_source") != "tencent" else SOURCE_NAME + " / 腾讯行情（备用源）"
    f86 = _num(data.get("f86"))
    quote_time = (
        dt.datetime.fromtimestamp(f86, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")
        if f86
        else None
    )
    q = {
        "code": data.get("f57"),
        "name": data.get("f58"),
        "market": market,
        "market_label": MARKET_META[market]["label"],
        "currency": MARKET_META[market]["currency"],
        "decimal": dec,
        "price": _num(data.get("f43"), scale),
        "open": _num(data.get("f46"), scale),
        "high": _num(data.get("f44"), scale),
        "low": _num(data.get("f45"), scale),
        "prev_close": _num(data.get("f60"), scale),
        "change": _num(data.get("f169"), 100),
        "change_pct": _num(data.get("f170"), 100),
        "volume": _num(data.get("f47")),
        "amount": _num(data.get("f48")),
        "volume_ratio": _positive(_num(data.get("f50"), 100)),
        "high_52w": _positive(_num(data.get("f51"), scale)),
        "low_52w": _positive(_num(data.get("f52"), scale)),
        "total_shares": _positive(_num(data.get("f84"))),
        "total_mcap": _positive(_num(data.get("f116"))),
        "float_mcap": _positive(_num(data.get("f117"))),
        "pe_ttm": _positive(_num(data.get("f164"), 100)),
        "pe_static": _positive(_num(data.get("f163"), 100)),
        "pb": _positive(_num(data.get("f167"), 100)),
        "turnover_pct": _positive(_num(data.get("f168"), 100)),
        "roe_pct": _num(data.get("f173"), 1),
        "revenue": _positive(_num(data.get("f183"))),
        "revenue_yoy_pct": _num(data.get("f184"), 1) if market == "CN" else None,
        "net_profit_yoy_pct": _num(data.get("f185"), 1) if market == "CN" else None,
        "gross_margin_pct": _num(data.get("f186"), 1) if market == "CN" else None,
        "net_margin_pct": _num(data.get("f187"), 1) if market == "CN" else None,
        "eps": _num(data.get("f188"), 100),
        "listing_date": str(data.get("f189")) if data.get("f189") else None,
        "quote_time": quote_time,
        "source": quote_source,
        "fetched_at": fetched,
        "trading_status": trading_status(market),
    }
    try:
        database.save_quote(secid, q)
    except Exception:  # noqa: BLE001
        pass
    return q


_PUSH2HIS_BREAKER = {"failures": 0, "open_until": 0.0}


def _push2his_available() -> bool:
    return time.time() >= _PUSH2HIS_BREAKER["open_until"]


def _push2his_failed() -> None:
    _PUSH2HIS_BREAKER["failures"] += 1
    if _PUSH2HIS_BREAKER["failures"] >= 2:
        _PUSH2HIS_BREAKER["open_until"] = time.time() + 600


def _kline_symbol_candidates(secid: str) -> tuple[str, list[str]]:
    """返回 (接口路径, 腾讯代码候选列表)。美股腾讯复权日 K 需带交易所后缀。"""
    prefix, code = secid.split(".", 1)
    if prefix == "116":
        return "hkfqkline/get", [f"hk{code}"]
    if prefix in ("105", "106", "107"):
        first = "OQ" if prefix in ("105", "107") else "N"
        second = "N" if first == "OQ" else "OQ"
        return "fqkline/get", [f"us{code}.{first}", f"us{code}.{second}", f"us{code}"]
    sym = _tencent_symbol(secid)
    return "fqkline/get", ([sym] if sym else [])


def _kline_tencent(secid: str, limit: int, klt: int) -> list[dict]:
    if klt != 101:
        raise DataUnavailable("腾讯备用源当前仅接入日 K 线")
    path, candidates = _kline_symbol_candidates(secid)
    for sym in candidates:
        url = (
            f"https://web.ifzq.gtimg.cn/appstock/app/{path}?"
            + urllib.parse.urlencode({"param": f"{sym},day,,,{limit + 5},qfq"})
        )
        try:
            payload = _cached_json(url, ttl=1800, referer="https://gu.qq.com/")
        except DataUnavailable:
            continue
        inner = (payload.get("data") or {}).get(sym) or {}
        arr = inner.get("qfqday") or inner.get("day") or []
        out = []
        for row in arr:
            if len(row) < 6:
                continue
            o, c, h, l, v = (_num(row[i]) for i in range(1, 6))
            if None in (o, c, h, l):
                continue
            out.append({
                "date": row[0], "open": o, "close": c, "high": h, "low": l,
                "volume": v or 0.0, "amount": 0.0,
            })
        if len(out) >= 20:
            return out[-limit:]
    raise DataUnavailable(f"腾讯备用日 K 亦不可用：{secid}")


def get_kline(secid: str, limit: int = 260, klt: int = 101) -> list[dict]:
    if klt == 101:
        try:
            local_bars = database.get_kline(secid, "day", limit, max_age=1800)
            if len(local_bars) >= 20:
                return local_bars
        except Exception:  # noqa: BLE001
            pass
    em_err: Exception | None = None
    if _push2his_available():
        url = (
            "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
            + urllib.parse.urlencode(
                {
                    "secid": secid,
                    "fields1": "f1,f2,f3,f4,f5,f6",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                    "klt": str(klt),
                    "fqt": "1",
                    "end": "20500101",
                    "lmt": str(limit),
                }
            )
        )
        try:
            data = _cached_json(url, ttl=1800).get("data") or {}
            rows = data.get("klines") or []
            out = []
            for line in rows:
                p = line.split(",")
                if len(p) < 7:
                    continue
                o, c, h, l = map(_num, p[1:5])
                v, amt = _num(p[5]), _num(p[6])
                if None in (o, c, h, l):
                    continue
                out.append(
                    {
                        "date": p[0],
                        "open": o,
                        "close": c,
                        "high": h,
                        "low": l,
                        "volume": v or 0.0,
                        "amount": amt or 0.0,
                    }
                )
            if out:
                database.save_kline(secid, out, "day", "东方财富")
                return out
            em_err = DataUnavailable(f"东财 K 线为空：{secid}")
        except DataUnavailable as exc:
            em_err = exc
        _push2his_failed()
    bars = _kline_tencent(secid, limit, klt)
    database.save_kline(secid, bars, "day", "腾讯行情(备用)")
    return bars


def get_fund_flow(secid: str, limit: int = 60) -> list[dict]:
    if not _push2his_available():
        return []
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/fflow/kline/get?"
        + urllib.parse.urlencode(
            {
                "secid": secid,
                "lmt": str(limit),
                "klt": "101",
                "fields1": "f1,f2,f3,f7",
                "fields2": "f51,f52,f53,f54,f55,f56",
            }
        )
    )
    try:
        data = _cached_json(url, ttl=1800).get("data") or {}
    except DataUnavailable:
        _push2his_failed()
        return []
    out = []
    for line in data.get("klines") or []:
        p = line.split(",")
        if len(p) < 2:
            continue
        v = _num(p[1])
        if v is not None:
            out.append({"date": p[0], "main_net": v})
    if out:
        database.upsert_rows("fund_flow_daily", [
            {"secid": secid, "trade_date": x["date"], "main_net": x["main_net"],
             "source": "东方财富", "updated_at": time.time()} for x in out
        ])
    return out


def _code_to_secid(code: str) -> str:
    return ("1." if code.startswith(("6", "9")) else "0.") + code


def _expected_latest_qend() -> str:
    """按法定披露截止日推算当前应已披露完毕的最新季报期末日。"""
    today = now_bj().date()
    y = today.year
    md = (today.month, today.day)
    if (5, 1) <= md <= (8, 30):
        return f"{y}-03-31"
    if (8, 31) <= md <= (10, 30):
        return f"{y}-06-30"
    if md >= (10, 31):
        return f"{y}-09-30"
    return f"{y - 1}-09-30"


def _merge_fin_rows(*groups: list[dict]) -> list[dict]:
    """按优先级合并财报行（前面的列表优先级更高），同报告期字段互补。"""
    merged: dict[str, dict] = {}
    for group in reversed(groups):
        for r in group:
            rd = r.get("report_date")
            if not rd:
                continue
            cur = merged.setdefault(rd, {"report_date": rd})
            for k, v in r.items():
                if k.startswith("_"):
                    continue
                if v is not None or k not in cur:
                    cur[k] = v
    out = sorted(merged.values(), key=lambda x: x["report_date"], reverse=True)
    return out


def get_financials(code: str, periods: int = 10) -> list[dict]:
    """A股财报摘要（累计口径，同比为累计同比）。

    历史数据读取优先级：本地 SQLite 新鲜缓存 → 资料库「公司业绩」+ 本地 SQLite 合并
    → 仍有缺失或期数不足时再调外部接口补缺。结果统一回写 SQLite。
    """
    secid = _code_to_secid(code)
    local_rows = database.get_financials(secid, "cum", max(periods, 20))
    # 1) 本地数据库足够新且期数充足：直接返回
    if local_rows and len(local_rows) >= periods:
        newest_upd = max(r.get("updated_at") or 0 for r in local_rows)
        if (time.time() - newest_upd) < 7200 and (local_rows[0]["report_date"] >= _expected_latest_qend()):
            return local_rows[:periods]

    # 2) 资料库「公司业绩」+ 本地 SQLite 合并
    lib_rows = []
    try:
        lib_rows = library_source.company_financials(code)
    except Exception:  # noqa: BLE001
        pass
    merged_local_lib = _merge_fin_rows(local_rows, lib_rows)
    enough_local = (
        len(merged_local_lib) >= min(periods, 6)
        and merged_local_lib[0]["report_date"] >= _expected_latest_qend()
    )
    if enough_local:
        database.save_financials(secid, code, merged_local_lib, "cum", source="library+local_db")
        return merged_local_lib[:periods]

    # 3) 缺失部分走外部接口补齐
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        + urllib.parse.urlencode(
            {
                "reportName": "RPT_LICO_FN_CPD",
                "columns": "SECURITY_CODE,REPORTDATE,TOTAL_OPERATE_INCOME,YSTZ,PARENT_NETPROFIT,SJLTZ,WEIGHTAVG_ROE,XSMLL",
                "filter": f'(SECURITY_CODE="{code}")',
                "pageSize": str(max(periods, 12)),
                "pageNumber": "1",
                "sortColumns": "REPORTDATE",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            }
        )
    )
    ext_rows: list[dict] = []
    try:
        rows = (_cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
        ext_rows = [
            {
                "report_date": str(r.get("REPORTDATE", ""))[:10],
                "revenue": _num(r.get("TOTAL_OPERATE_INCOME")),
                "revenue_yoy_pct": _num(r.get("YSTZ")),
                "net_profit": _num(r.get("PARENT_NETPROFIT")),
                "net_profit_yoy_pct": _num(r.get("SJLTZ")),
                "roe_pct": _num(r.get("WEIGHTAVG_ROE")),
                "gross_margin_pct": _num(r.get("XSMLL")),
            }
            for r in rows
        ]
    except DataUnavailable:
        ext_rows = []
    merged = _merge_fin_rows(ext_rows, merged_local_lib)
    if merged:
        database.save_financials(secid, code, merged, "cum", source="eastmoney+library+local")
    return merged[:periods]


BALANCE_FULL_REPORTS = [
    ("RPT_F10_FINANCE_GBALANCE", "通用企业"),
    ("RPT_F10_FINANCE_BBALANCE", "银行"),
    ("RPT_F10_FINANCE_SBALANCE", "证券"),
    ("RPT_F10_FINANCE_IBALANCE", "保险"),
]


def get_balance_sheet(secid: str, periods: int = 6) -> list[dict]:
    """A股完整资产负债表（按通用/银行/证券/保险自动匹配报表，单位：元）。

    每条记录除常用汇总字段外，附带 ``fields`` 原始明细科目字典（剔除 *_YOY/*_RATIO），
    供 indicators.balance_sheet_summary 组装详细科目表与构成图；完整表均不可用时回退摘要表。
    """
    prefix, code = secid.split(".", 1)
    suffix = "SH" if prefix == "1" else ("BJ" if code.startswith(("4", "8")) else "SZ")
    secucode = f"{code}.{suffix}"
    local_st = database.get_statement(secid, "balance", periods, max_age=7200)
    if local_st:
        return local_st[:periods]
    quarter_ends = ("03-31", "06-30", "09-30", "12-31")

    for report_name, org_label in BALANCE_FULL_REPORTS:
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            + urllib.parse.urlencode(
                {
                    "reportName": report_name,
                    "columns": "ALL",
                    "filter": f'(SECUCODE="{secucode}")',
                    "pageSize": str(max(periods * 3, 24)),
                    "pageNumber": "1",
                    "sortColumns": "REPORT_DATE",
                    "sortTypes": "-1",
                    "source": "WEB",
                    "client": "WEB",
                }
            )
        )
        try:
            rows = (_cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
        except DataUnavailable:
            rows = []
        out: list[dict] = []
        seen: set[str] = set()
        for r in rows:
            rd = str(r.get("REPORT_DATE") or "")[:10]
            if len(rd) != 10 or rd[5:] not in quarter_ends or rd in seen:
                continue
            seen.add(rd)
            ta = _num(r.get("TOTAL_ASSETS"))
            tl = _num(r.get("TOTAL_LIABILITIES"))
            te = _num(r.get("TOTAL_EQUITY"))
            tca = _num(r.get("TOTAL_CURRENT_ASSETS"))
            tcl = _num(r.get("TOTAL_CURRENT_LIAB"))
            fields = {
                k: v for k, v in r.items()
                if isinstance(v, (int, float)) and not k.endswith(("_YOY", "_RATIO"))
            }
            out.append({
                "report_date": rd,
                "report_type": r.get("REPORT_TYPE") or "",
                "org_type": r.get("ORG_TYPE") or org_label,
                "org_label": org_label,
                "report_name": report_name,
                "fields": fields,
                "total_assets": ta,
                "total_liabilities": tl,
                "total_equity": te,
                "total_parent_equity": _num(r.get("TOTAL_PARENT_EQUITY")),
                "total_current_assets": tca,
                "total_current_liab": tcl,
                "current_ratio": (tca / tcl) if (tca is not None and tcl) else None,
                "debt_asset_ratio_pct": (tl / ta * 100) if (tl is not None and ta) else None,
            })
            if len(out) >= periods:
                break
        if out:
            database.save_statement(secid, "balance", out, org_label)
            return out

    # 兜底：摘要资产负债表
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        + urllib.parse.urlencode(
            {
                "reportName": "RPT_DMSK_FN_BALANCE",
                "columns": (
                    "REPORT_DATE,TOTAL_ASSETS,MONETARYFUNDS,ACCOUNTS_RECE,INVENTORY,FIXED_ASSET,"
                    "TOTAL_LIABILITIES,ACCOUNTS_PAYABLE,ADVANCE_RECEIVABLES,SHORT_LOAN,"
                    "TOTAL_EQUITY,CURRENT_RATIO,DEBT_ASSET_RATIO"
                ),
                "filter": f'(SECUCODE="{secucode}")',
                "pageSize": str(periods),
                "pageNumber": "1",
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            }
        )
    )
    try:
        rows = (_cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
    except DataUnavailable:
        return []
    out = [
        {
            "report_date": str(r.get("REPORT_DATE", ""))[:10],
            "org_type": "",
            "org_label": "摘要",
            "report_name": "RPT_DMSK_FN_BALANCE",
            "fields": None,
            "total_assets": _num(r.get("TOTAL_ASSETS")),
            "cash": _num(r.get("MONETARYFUNDS")),
            "accounts_rece": _num(r.get("ACCOUNTS_RECE")),
            "inventory": _num(r.get("INVENTORY")),
            "fixed_asset": _num(r.get("FIXED_ASSET")),
            "total_liabilities": _num(r.get("TOTAL_LIABILITIES")),
            "accounts_payable": _num(r.get("ACCOUNTS_PAYABLE")),
            "advance_receivables": _num(r.get("ADVANCE_RECEIVABLES")),
            "short_loan": _num(r.get("SHORT_LOAN")),
            "total_equity": _num(r.get("TOTAL_EQUITY")),
            "current_ratio": _num(r.get("CURRENT_RATIO")),
            "debt_asset_ratio_pct": _num(r.get("DEBT_ASSET_RATIO")),
        }
        for r in rows
    ]
    database.save_statement(secid, "balance", out, "摘要")
    return out


def _secucode_of(secid: str) -> str:
    prefix, code = secid.split(".", 1)
    suffix = "SH" if prefix == "1" else ("BJ" if code.startswith(("4", "8")) else "SZ")
    return f"{code}.{suffix}"


def _secucode_by_code(code: str) -> str:
    suffix = "SH" if code.startswith(("6", "9")) else ("BJ" if code.startswith(("4", "8")) else "SZ")
    return f"{code}.{suffix}"


def get_valuation_history(code: str, years: int = 8) -> list[dict]:
    """A股近 N 年（默认 8 年）PE_TTM / PB_MRQ / PS_TTM / 市值 / 股本 历史序列。"""
    start = (now_bj().date() - dt.timedelta(days=365 * years)).isoformat()
    rows: list[dict] = []
    for page in range(1, 6):
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            + urllib.parse.urlencode(
                {
                    "reportName": "RPT_VALUEANALYSIS_DET",
                    "columns": "TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,CLOSE_PRICE,TOTAL_MARKET_CAP,TOTAL_SHARES",
                    "filter": f'(SECURITY_CODE="{code}")(TRADE_DATE>=\'{start}\')',
                    "pageSize": "2500",
                    "pageNumber": str(page),
                    "sortColumns": "TRADE_DATE",
                    "sortTypes": "-1",
                    "source": "WEB",
                    "client": "WEB",
                }
            )
        )
        try:
            result = _cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}
        except DataUnavailable:
            break
        rows.extend(result.get("data") or [])
        if page >= int(result.get("pages") or 1):
            break
    out = []
    for r in rows:
        out.append(
            {
                "date": str(r.get("TRADE_DATE", ""))[:10],
                "pe_ttm": _positive(_num(r.get("PE_TTM"))),
                "pb": _positive(_num(r.get("PB_MRQ"))),
                "ps_ttm": _positive(_num(r.get("PS_TTM"))),
                "close": _num(r.get("CLOSE_PRICE")),
                "market_cap": _positive(_num(r.get("TOTAL_MARKET_CAP"))),
                "total_shares": _positive(_num(r.get("TOTAL_SHARES"))),
            }
        )
    out.sort(key=lambda x: x["date"])
    database.save_valuation_history(_code_to_secid(code), code, out, "day")
    return out


def get_dividend_history(code: str, years: int = 8) -> list[dict]:
    """A股近 N 年现金分红实施记录（除权除息日、每10股税前分红），用于计算滚动股息率。"""
    start = (now_bj().date() - dt.timedelta(days=365 * years)).isoformat()
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        + urllib.parse.urlencode(
            {
                "reportName": "RPT_SHAREBONUS_DET",
                "columns": "SECURITY_CODE,REPORT_DATE,PRETAX_BONUS_RMB,DIVIDENT_RATIO,EX_DIVIDEND_DATE,ASSIGN_PROGRESS",
                "filter": f'(SECURITY_CODE="{code}")',
                "pageSize": "100",
                "pageNumber": "1",
                "sortColumns": "EX_DIVIDEND_DATE",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            }
        )
    )
    try:
        rows = (_cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
    except DataUnavailable:
        return []
    out = []
    for r in rows:
        ex = str(r.get("EX_DIVIDEND_DATE") or "")[:10]
        per10 = _positive(_num(r.get("PRETAX_BONUS_RMB")))
        if ex and ex >= start and per10 is not None:
            out.append(
                {
                    "ex_dividend_date": ex,
                    "report_date": str(r.get("REPORT_DATE") or "")[:10],
                    "pretax_per_10": per10,
                    "pretax_per_share": per10 / 10.0,
                    "dividend_ratio": _num(r.get("DIVIDENT_RATIO")),
                }
            )
    out.sort(key=lambda x: x["ex_dividend_date"])
    return out


def get_financials_8y(code: str, years: int = 8) -> list[dict]:
    """A股近 N 年年报主要指标（含扣非归母净利润、净利率、毛利率），按报告期降序。"""
    secucode = _secucode_by_code(code)
    rows: list[dict] = []
    for page in range(1, 4):
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            + urllib.parse.urlencode(
                {
                    "reportName": "RPT_F10_FINANCE_MAINFINADATA",
                    "columns": (
                        "SECURITY_CODE,REPORT_DATE,REPORT_TYPE,TOTALOPERATEREVE,PARENTNETPROFIT,"
                        "KCFJCXSYJLR,XSJLL,XSMLL,ROEJQ,TOTALOPERATEREVETZ,PARENTNETPROFITTZ,"
                        "EPSJB,BPS"
                    ),
                    "filter": f'(SECUCODE="{secucode}")',
                    "pageSize": "50",
                    "pageNumber": str(page),
                    "sortColumns": "REPORT_DATE",
                    "sortTypes": "-1",
                    "source": "WEB",
                    "client": "WEB",
                }
            )
        )
        try:
            result = _cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}
        except DataUnavailable:
            break
        rows.extend(result.get("data") or [])
        if page >= int(result.get("pages") or 1):
            break
    out = []
    for r in rows:
        date = str(r.get("REPORT_DATE") or "")[:10]
        if not date.endswith("-12-31"):
            continue
        out.append(
            {
                "report_date": date,
                "revenue": _num(r.get("TOTALOPERATEREVE")),
                "net_profit": _num(r.get("PARENTNETPROFIT")),
                "deduct_net_profit": _num(r.get("KCFJCXSYJLR")),
                "net_margin_pct": _num(r.get("XSJLL")),
                "gross_margin_pct": _num(r.get("XSMLL")),
                "roe_pct": _num(r.get("ROEJQ")),
                "revenue_yoy_pct": _num(r.get("TOTALOPERATEREVETZ")),
                "net_profit_yoy_pct": _num(r.get("PARENTNETPROFITTZ")),
                "eps": _num(r.get("EPSJB")),
                "bps": _num(r.get("BPS")),
            }
        )
    out.sort(key=lambda x: x["report_date"], reverse=True)
    database.save_financials(_code_to_secid(code), code, out, "annual")
    return out[:years]


def get_quarterly_financials(code: str, years: int = 8) -> list[dict]:
    """A股近 N 年季报主要指标，按「单季结算」口径（累计值按季度差减）返回，升序。

    财报接口披露的是年初至今累计值；本函数按自然年做相邻季度差减，得到
    Q1 / Q2 / Q3 / Q4 各自单季营收、归母净利与扣非归母净利，并推导单季利润率。
    首年若缺失 Q1，则不拿累计值冒充单季值，对应字段留空。
    """
    start = dt.date(now_bj().year - years, 1, 1).isoformat()
    secucode = _secucode_by_code(code)
    rows: list[dict] = []
    for page in range(1, 4):
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            + urllib.parse.urlencode(
                {
                    "reportName": "RPT_F10_FINANCE_MAINFINADATA",
                    "columns": (
                        "SECURITY_CODE,REPORT_DATE,REPORT_TYPE,TOTALOPERATEREVE,PARENTNETPROFIT,"
                        "KCFJCXSYJLR,XSJLL,XSMLL"
                    ),
                    "filter": f'(SECUCODE="{secucode}")(REPORT_DATE>=\'{start}\')',
                    "pageSize": "50",
                    "pageNumber": str(page),
                    "sortColumns": "REPORT_DATE",
                    "sortTypes": "-1",
                    "source": "WEB",
                    "client": "WEB",
                }
            )
        )
        try:
            result = _cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}
        except DataUnavailable:
            break
        rows.extend(result.get("data") or [])
        if page >= int(result.get("pages") or 1):
            break

    qmap = {"03-31": 1, "06-30": 2, "09-30": 3, "12-31": 4}
    by_year: dict[int, list[dict]] = {}
    for r in rows:
        date = str(r.get("REPORT_DATE") or "")[:10]
        if len(date) < 10 or date < start or date[5:] not in qmap:
            continue
        by_year.setdefault(int(date[:4]), []).append(
            {
                "report_date": date,
                "quarter": qmap[date[5:]],
                "revenue": _num(r.get("TOTALOPERATEREVE")),
                "net_profit": _num(r.get("PARENTNETPROFIT")),
                "deduct_net_profit": _num(r.get("KCFJCXSYJLR")),
                "gross_margin_pct": _num(r.get("XSMLL")),
            }
        )

    out: list[dict] = []
    for year in sorted(by_year):
        seq = sorted(by_year[year], key=lambda x: x["report_date"])
        prev = None
        for x in seq:
            def _single(key: str) -> float | None:
                cur = x.get(key)
                if cur is None:
                    return None
                if prev is not None and prev.get(key) is not None:
                    return cur - prev[key]
                return cur if x["quarter"] == 1 else None

            q_rev = _single("revenue")
            q_np = _single("net_profit")
            q_ded = _single("deduct_net_profit")
            q_nm = round(q_np / q_rev * 100, 2) if (q_np is not None and q_rev and q_rev > 0) else None
            q_gm = None
            if x["revenue"] is not None and x["gross_margin_pct"] is not None:
                gp = x["revenue"] * x["gross_margin_pct"] / 100.0
                if prev is not None and prev.get("revenue") is not None and prev.get("gross_margin_pct") is not None:
                    gp -= prev["revenue"] * prev["gross_margin_pct"] / 100.0
                if q_rev and q_rev > 0:
                    q_gm = round(gp / q_rev * 100, 2)
            out.append(
                {
                    "report_date": x["report_date"],
                    "period_label": f"{year}Q{x['quarter']}",
                    "quarter": x["quarter"],
                    "revenue": q_rev,
                    "net_profit": q_np,
                    "deduct_net_profit": q_ded,
                    "net_margin_pct": q_nm,
                    "gross_margin_pct": q_gm,
                }
            )
            prev = x
    result = out[-years * 4 :]
    database.save_financials(_code_to_secid(code), code, result, "single")
    return result


def get_cash_flow(secid: str, years: int = 8) -> list[dict]:
    """A股年度现金流量表（近 years 个完整年报口径，12-31，单位：元）。

    多取季度报告期后仅保留 12-31 年报行，确保每个点代表完整自然年度现金流而非 8 个季度累计值。
    本地 SQLite 优先（2 小时内有效），缺失或过期再查东财接口并整组覆盖旧口径行。
    """
    local_all = database.get_statement(secid, "cash_flow", 24, max_age=7200)
    local_annual = [r for r in local_all if str(r.get("report_date") or "").endswith("-12-31")][:years]
    if len(local_annual) >= years:
        return local_annual
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        + urllib.parse.urlencode(
            {
                "reportName": "RPT_DMSK_FN_CASHFLOW",
                "columns": (
                    "REPORT_DATE,NETCASH_OPERATE,NETCASH_INVEST,NETCASH_FINANCE,"
                    "CCE_ADD,BEGIN_CCE,END_CCE,SALES_SERVICES"
                ),
                "filter": f'(SECUCODE="{_secucode_of(secid)}")',
                "pageSize": "48",
                "pageNumber": "1",
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
                "source": "WEB",
                "client": "WEB",
            }
        )
    )
    try:
        rows = (_cached_json(url, ttl=7200, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
    except DataUnavailable:
        local_stale = database.get_statement(secid, "cash_flow", 24, max_age=86400 * 365)
        return [r for r in local_stale if str(r.get("report_date") or "").endswith("-12-31")][:years]
    seen = set()
    out = []
    for r in rows:
        rd = str(r.get("REPORT_DATE") or "")[:10]
        if not rd.endswith("-12-31") or rd in seen:
            continue
        seen.add(rd)
        out.append(
            {
                "report_date": rd,
                "netcash_operate": _num(r.get("NETCASH_OPERATE")),
                "netcash_invest": _num(r.get("NETCASH_INVEST")),
                "netcash_finance": _num(r.get("NETCASH_FINANCE")),
                "cce_add": _num(r.get("CCE_ADD")),
                "end_cce": _num(r.get("END_CCE")),
                "sales_services": _num(r.get("SALES_SERVICES")),
            }
        )
        if len(out) >= years:
            break
    if out:
        database.replace_statement_set(secid, "cash_flow", out, "年度")
    return out


MARKET_BOARD_FS = {
    "CN": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
    "HK": "m:116+t:3,m:116+t:4",
    "US": "m:105+t:1,m:106+t:1,m:107+t:1",
}


def get_market_valuation(top: int = 100) -> dict:
    """按总市值降序取各市场前 N 只样本，聚合真实 PE TTM / PB 估值分布。

    说明：这是大市值样本池统计，不是全市场指数估值；缺失或负值 PE 不参与均值/加权计算。
    """
    fetched = ts_str()
    markets = {}
    for market, fs in MARKET_BOARD_FS.items():
        url = (
            "https://push2.eastmoney.com/api/qt/clist/get?"
            + urllib.parse.urlencode(
                {
                    "pn": "1",
                    "pz": str(top),
                    "po": "1",
                    "np": "1",
                    "fltt": "2",
                    "invt": "2",
                    "fid": "f20",
                    "fs": fs,
                    "fields": "f12,f14,f20,f9,f23,f3",
                }
            )
        )
        try:
            diff = _cached_json(url, ttl=1800).get("data", {}).get("diff") or []
        except DataUnavailable:
            diff = []
        if not diff:
            raise DataUnavailable("行情排行榜数据源暂不可用（东方财富 push2 节点断连）")
        samples = []
        for r in diff:
            pe = _positive(_num(r.get("f9")))
            pb = _positive(_num(r.get("f23")))
            mcap = _positive(_num(r.get("f20")))
            samples.append(
                {
                    "code": r.get("f12", ""),
                    "name": r.get("f14", ""),
                    "market": market,
                    "mcap": mcap,
                    "pe_ttm": pe,
                    "pb": pb,
                    "change_pct": _num(r.get("f3")),
                }
            )
        markets[market] = {
            "label": MARKET_META[market]["label"],
            "currency": MARKET_META[market]["currency"],
            "samples": samples,
            "fetched_at": fetched,
        }
    return {
        "source": "东方财富公开行情接口（clist 总市值排行）",
        "fetched_at": fetched,
        "top": top,
        "markets": markets,
    }


def _market_pool_codes(top: int) -> list[str]:
    """固定样本池：当前 A 股市值前 top 只；若行情榜不可用，回退至沪深300成分。"""
    try:
        samples = get_market_valuation(top=top)["markets"]["CN"]["samples"]
        codes = [str(s["code"]) for s in samples if s.get("code")]
        if len(codes) >= 20:
            return codes
    except DataUnavailable:
        pass
    url = (
        "https://datacenter-web.eastmoney.com/api/data/v1/get?"
        + urllib.parse.urlencode(
            {
                "reportName": "RPT_INDEX_COMPONENT",
                "columns": "SECURITY_CODE",
                "filter": '(INDEX_CODE="000300")',
                "pageSize": "500",
                "pageNumber": "1",
                "source": "WEB",
                "client": "WEB",
            }
        )
    )
    try:
        rows = (_cached_json(url, ttl=86400, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
        return sorted({str(r.get("SECURITY_CODE")) for r in rows if r.get("SECURITY_CODE")})
    except DataUnavailable:
        return []


def get_market_valuation_history(years: int = 8, top: int = 100) -> dict:
    """A股固定大市值池近 8 年月度估值折线 + 年度营业收入柱状图数据。

    说明：使用当前市值前 top 的固定样本池回溯（存在幸存者偏差），
    非时点成分股指数估值；港美股该数据源未覆盖。
    """
    codes = _market_pool_codes(top)
    if not codes:
        raise DataUnavailable("A股样本池取数失败")
    code_filter = "(SECURITY_CODE in (" + ",".join('"' + c + '"' for c in codes) + "))"
    # 交易日历：取 A 股代表标的近 8 年实际交易日，每月最后一个交易日采样
    all_dates = [x["date"] for x in get_valuation_history("600519", years=years)]
    month_ends: list[str] = []
    for d in all_dates:
        if not month_ends or d[:7] != month_ends[-1][:7]:
            month_ends.append(d)
        else:
            month_ends[-1] = d

    def _point(date: str) -> dict | None:
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            + urllib.parse.urlencode(
                {
                    "reportName": "RPT_VALUEANALYSIS_DET",
                    "columns": "SECURITY_CODE,TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,TOTAL_MARKET_CAP",
                    "filter": f"(TRADE_DATE='{date}'){code_filter}",
                    "pageSize": "500",
                    "pageNumber": "1",
                    "source": "WEB",
                    "client": "WEB",
                }
            )
        )
        try:
            rows = (_cached_json(url, ttl=86400, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
        except DataUnavailable:
            return None
        if not rows:
            return None

        def _agg(key: str) -> tuple[float | None, float | None]:
            pairs = [(_positive(_num(r.get(key))), _positive(_num(r.get("TOTAL_MARKET_CAP")))) for r in rows]
            vals = sorted(v for v, _ in pairs if v is not None)
            if not vals:
                return None, None
            mid = len(vals) // 2
            med = vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2
            cap = sum(m for _, m in pairs if m)
            earn = sum(m / v for v, m in pairs if v and m)
            return round(med, 2), round(cap / earn, 2) if earn > 0 else None

        pe_med, pe_w = _agg("PE_TTM")
        pb_med, pb_w = _agg("PB_MRQ")
        ps_med, ps_w = _agg("PS_TTM")
        return {
            "date": date,
            "sample_count": len(rows),
            "pe_median": pe_med,
            "pe_weighted": pe_w,
            "pb_median": pb_med,
            "pb_weighted": pb_w,
            "ps_median": ps_med,
            "ps_weighted": ps_w,
            "total_mcap": sum(_positive(_num(r.get("TOTAL_MARKET_CAP"))) or 0 for r in rows),
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        points = [p for p in pool.map(_point, month_ends) if p]
    points.sort(key=lambda x: x["date"])

    start_year = int(all_dates[0][:4]) if all_dates else now_bj().year - years
    end_year = now_bj().year - 1 if now_bj().month < 12 or now_bj().day < 31 else now_bj().year

    def _revenue(year: int) -> dict | None:
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get?"
            + urllib.parse.urlencode(
                {
                    "reportName": "RPT_DMSK_FN_INCOME",
                    "columns": "SECURITY_CODE,REPORT_DATE,TOTAL_OPERATE_INCOME,PARENT_NETPROFIT",
                    "filter": f"(REPORT_DATE='{year}-12-31'){code_filter}",
                    "pageSize": "500",
                    "pageNumber": "1",
                    "source": "WEB",
                    "client": "WEB",
                }
            )
        )
        try:
            rows = (_cached_json(url, ttl=86400, referer="https://data.eastmoney.com/").get("result") or {}).get("data") or []
        except DataUnavailable:
            return None
        rev = sum(_num(r.get("TOTAL_OPERATE_INCOME")) or 0 for r in rows)
        prof = sum(_num(r.get("PARENT_NETPROFIT")) or 0 for r in rows)
        return {"year": str(year), "revenue": rev if rows else None, "net_profit": prof if rows else None,
                "sample_count": len(rows)}

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        revenues = [r for r in pool.map(_revenue, range(start_year, end_year + 1)) if r and r["revenue"]]
    revenues.sort(key=lambda x: x["year"])
    return {
        "source": "东方财富公开数据接口（RPT_VALUEANALYSIS_DET / RPT_DMSK_FN_INCOME）",
        "fetched_at": ts_str(),
        "years": years,
        "pool_size": len(codes),
        "points": points,
        "revenue": revenues,
        "methodology": (
            f"A股当前总市值前 {len(codes)} 只固定样本池，按近 {years} 年每月最后一个交易日聚合 PE/PB/PS 中位数与市值加权值；"
            "年度营收为同一样本池年报营业收入合计。固定池回溯存在幸存者偏差，不等同于指数官方估值；港美股该历史序列未覆盖。"
        ),
    }


def _us_is_dst(date: dt.date) -> bool:
    # 美国夏令时：3月第二个周日 至 11月第一个周日
    def nth_sunday(year: int, month: int, n: int) -> dt.date:
        d = dt.date(year, month, 1)
        offset = (6 - d.weekday()) % 7
        return d + dt.timedelta(days=offset + 7 * (n - 1))

    return nth_sunday(date.year, 3, 2) <= date < nth_sunday(date.year, 11, 1)


def trading_status(market: str) -> dict:
    """按北京时间判断市场交易状态（不含节假日休市表）。"""
    now = now_bj()
    wd = now.weekday()
    hm = now.hour * 60 + now.minute
    if market == "CN":
        if wd >= 5:
            state = "休市（周末）"
        elif 9 * 60 + 30 <= hm < 11 * 60 + 30 or 13 * 60 <= hm < 15 * 60:
            state = "盘中"
        elif hm < 9 * 60 + 30:
            state = "盘前"
        elif 11 * 60 + 30 <= hm < 13 * 60:
            state = "午间休市"
        else:
            state = "盘后"
    elif market == "HK":
        if wd >= 5:
            state = "休市（周末）"
        elif 9 * 60 + 30 <= hm < 12 * 60 or 13 * 60 <= hm < 16 * 60:
            state = "盘中"
        elif hm < 9 * 60 + 30:
            state = "盘前"
        elif 12 * 60 <= hm < 13 * 60:
            state = "午间休市"
        else:
            state = "盘后"
    elif market == "US":
        # 折算为美东时间（UTC-5 冬令时 / UTC-4 夏令时）
        utc = dt.datetime.now(dt.timezone.utc)
        et_date = utc.date()
        et_hour = utc.hour - (4 if _us_is_dst(et_date) else 5)
        if et_hour < 0:
            et_date -= dt.timedelta(days=1)
            et_hour += 24
        et_min = et_hour * 60 + utc.minute
        is_dst = _us_is_dst(et_date)
        bj_open = "22:30" if is_dst else "21:30"
        if et_date.weekday() >= 5:
            state = "休市（周末）"
        elif 9 * 60 + 30 <= et_min < 16 * 60:
            state = "盘中"
        elif et_min < 9 * 60 + 30:
            state = "盘前"
        else:
            state = "盘后"
        state += f"（北京时间开盘 {bj_open}，{ '夏令时' if is_dst else '冬令时' }）"
    else:
        state = "未知"
    return {"state": state, "as_of": ts_str()}
