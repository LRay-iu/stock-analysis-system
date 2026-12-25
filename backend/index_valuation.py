# -*- coding: utf-8 -*-
"""指数估值与季度营收引擎：7 个固定指数，成分股历史序列自下而上推算。

数据来源（全部运行时真实拉取，缺失留 None，绝不填 0）：
- A股成分：东方财富 RPT_INDEX_COMPONENT（精确指数成分）
- 其他指数成分：跟踪 ETF 年报全量持仓（fundf10 jjcc，作为成分近似并显式标注）
- A股估值历史：RPT_VALUEANALYSIS_DET（个股日度 PE_TTM/PB_MRQ/PS_TTM/总市值），按月最后交易日采样聚合
- 港美股估值历史：成分股不复权历史月末收盘价 × 期末股数（回退当前总股本）得历史市值，
  除以滚动四季（TTM）净利/营收与最新净资产推算 PE/PB/PS，按月整体法与中位数聚合；
  财报指标自报告期末 + 65 天（年报 + 90 天）后生效，避免未来函数；港币与人民币间按月末汇率折算。
- 季度营收：A股取 RPT_LICO_FN_CPD 累计营收按季度差减得单季；港美股取利润表单季记录或按同财年累计差减得单季；
  营收同比按「按年（滚动12个月 TTM）可比成分池」口径计算，消除 Q4 与次年 Q1 的季节/披露口径跳变。

缓存与数据源优先级：
1. 本地统一 SQLite 数据库（data/stock_analysis.db），结果有效期 24 小时；
2. 本地缺失时优先从 WorkBuddy 资料库「市场估值分析」7 张表恢复历史数据；
3. 仍缺失或本地过期时才通过外部接口查询（成分个股历史缓存同样存于 SQLite，只拉缺失部分），
   完成后同时回写 SQLite 与资料库。
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import glob
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import adapter  # noqa: E402
import database  # noqa: E402
import library_source  # noqa: E402

BASE_DIR = database.RUNTIME_DIR
CACHE_DIR = os.path.join(BASE_DIR, "data", "cache", "idx")
RESULT_DIR = os.path.join(BASE_DIR, "data", "market_index")
TABLES_JSON = os.path.join(database.RESOURCE_DIR, "backend", "index_tables.json")

TTL_SECONDS = 86400  # 结果缓存有效期：1 天
SOURCE_NAME = "东方财富公开数据接口 / 天天基金ETF年报持仓 / 腾讯行情月线"

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Referer": "https://data.eastmoney.com/",
}
DC = "https://datacenter-web.eastmoney.com/api/data/v1/get"
DC_F10 = "https://datacenter.eastmoney.com/securities/api/data/v1/get"

INDICES: list[dict[str, Any]] = [
    {"key": "CSI300", "name": "沪深300", "region": "CN", "index_code": "000300", "currency": "CNY", "unit": "亿元"},
    {"key": "CSI500", "name": "中证500", "region": "CN", "index_code": "000905", "currency": "CNY", "unit": "亿元"},
    {"key": "CSI1000", "name": "中证1000", "region": "CN", "index_code": "000852", "currency": "CNY", "unit": "亿元"},
    {"key": "SPHLV50", "name": "南方标普红利低波50", "region": "CN", "etf_code": "515450", "currency": "CNY", "unit": "亿元",
     "proxy_name": "南方红利低波50ETF（515450）"},
    {"key": "HSIII", "name": "恒生互联网指数", "region": "HK", "etf_code": "513330", "currency": "HKD", "unit": "亿港元",
     "proxy_name": "恒生互联网ETF（513330）"},
    {"key": "SPX", "name": "美国标普500", "region": "US", "etf_code": "513500", "currency": "USD", "unit": "亿美元",
     "proxy_name": "标普500ETF博时（513500）"},
    {"key": "NDX100", "name": "美国纳斯达克100", "region": "US", "etf_code": "513100", "currency": "USD", "unit": "亿美元",
     "proxy_name": "纳指ETF国泰（513100）"},
]
INDEX_MAP = {x["key"]: x for x in INDICES}

_TEN_YEARS_DAYS = 3650 + 31

# 港美股财报候选科目（优先级从高到低）
US_REV_ITEMS = ("营业收入", "主营收入", "收入总额")
HK_REV_ITEMS = ("营运收入", "营业额", "营业收入", "收入总额")
US_NP_ITEMS = ("归属于普通股股东净利润", "归属于母公司股东净利润", "净利润")
HK_NP_ITEMS = ("股东应占溢利", "除税后溢利", "净利润")
US_EQ_ITEMS = ("归属于母公司股东权益", "股东权益合计")
HK_EQ_ITEMS = ("净资产", "总权益")
US_SHARES_ITEMS = ("摊薄加权平均股数-普通股", "基本加权平均股数-普通股")


# ---------------------------------------------------------------------------
# 基础 HTTP / 本地缓存
# ---------------------------------------------------------------------------

def _now_ts() -> float:
    return time.time()


def _http_get_bytes(url: str, referer: str | None = None, timeout: int = 30, retries: int = 4) -> bytes:
    headers = dict(UA)
    if referer:
        headers["Referer"] = referer
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(min(0.5 * (2 ** attempt), 4.0))
    raise RuntimeError(f"请求失败 {url[:100]}: {type(last).__name__}: {last}")


def _http_json(url: str, referer: str | None = None) -> dict:
    raw = _http_get_bytes(url, referer=referer)
    return json.loads(raw.decode("utf-8-sig", errors="replace"))


def _dc_get(params: dict, referer: str = "https://data.eastmoney.com/", f10: bool = False) -> list[dict]:
    """请求 datacenter 接口并拉取所有分页（最多 8 页防御）。"""
    base = DC_F10 if f10 else DC
    rows: list[dict] = []
    page = 1
    while page <= 8:
        q = {
            "pageNumber": str(page),
            "pageSize": "500" if f10 else "2600",
            "source": "HSF10" if f10 else "WEB",
            "client": "PC" if f10 else "WEB",
            **params,
        }
        url = base + "?" + urllib.parse.urlencode(q)
        d = _http_json(url, referer=referer)
        result = d.get("result") or {}
        batch = result.get("data") or []
        rows.extend(batch)
        pages = int(result.get("pages") or 1)
        if page >= pages or not batch:
            break
        page += 1
    return rows


def _cache_path(key: str) -> str:
    return os.path.join(CACHE_DIR, hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")


def _cached(key: str, ttl: int, fn, allow_stale: bool = True) -> Any:
    """成分股/汇率/成分列表缓存：统一存 SQLite api_cache（首次自动导入旧 JSON 缓存文件）。"""
    ck = "idx:" + key
    hit = database.cache_get(ck, ttl, namespace=database.NS_INDEX, legacy_path=_cache_path(key))
    if hit and hit["fresh"]:
        return hit["payload"]
    try:
        payload = fn()
    except Exception:
        if allow_stale and hit is not None:
            return hit["payload"]
        raise
    database.cache_set(ck, payload, ttl, namespace=database.NS_INDEX)
    return payload


# ---------------------------------------------------------------------------
# 日期与统计辅助
# ---------------------------------------------------------------------------

def _cutoff_date() -> dt.date:
    return adapter.now_bj().date() - dt.timedelta(days=_TEN_YEARS_DAYS)


def _month_keys(months: int = 120) -> list[str]:
    today = adapter.now_bj().date()
    y, m = today.year, today.month
    out = []
    for _ in range(months):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return sorted(out)


def _last_day_of_month(month_key: str) -> dt.date:
    y, m = int(month_key[:4]), int(month_key[5:7])
    if m == 12:
        return dt.date(y, 12, 31)
    return dt.date(y, m + 1, 1) - dt.timedelta(days=1)


def _quarter_label(end_date: str) -> str | None:
    if not end_date or len(end_date) < 7:
        return None
    y, m = int(end_date[:4]), int(end_date[5:7])
    q = (m - 1) // 3 + 1
    return f"{y}Q{q}"


def _median(vals: list[float]) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    mid = len(s) // 2
    return round(s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2, 2)


def _num(v: Any) -> float | None:
    if v is None or v in ("", "-") or isinstance(v, bool):
        return None
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def _norm_ccy(s: str | None, default: str = "USD") -> str:
    m = {"人民币": "CNY", "港币": "HKD", "港元": "HKD", "美元": "USD",
         "CNY": "CNY", "HKD": "HKD", "USD": "USD"}
    return m.get(s or "", default)


def _percentile(sorted_vals: list[float], v: float | None) -> float | None:
    if v is None or not sorted_vals:
        return None
    below = sum(1 for x in sorted_vals if x < v)
    return round(100.0 * below / len(sorted_vals), 1)


def _secid_from_a_code(code: str) -> str:
    if code.startswith(("6", "9")):
        return "1." + code
    return "0." + code


# ---------------------------------------------------------------------------
# 汇率序列（用于港币/美元财报折算到指数计价币种）
# ---------------------------------------------------------------------------

def _tencent_month_bars(symbol: str) -> list[list[str]]:
    """拉取腾讯不复权月 K（10 年约 122 根），返回 [date, open, close, high, low, ...] 列表。"""
    start = (_cutoff_date() - dt.timedelta(days=60)).isoformat()
    end = adapter.now_bj().strftime("%Y-%m-%d")
    url = f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={symbol},month,{start},{end},130"
    d = _http_json(url, referer="https://gu.qq.com/")
    inner = (d.get("data") or {}).get(symbol) or {}
    return inner.get("month") or []


# 标准拆股/合股比例（拆股检测吸附用；现金分红只引起 <15% 缓慢漂移，不会触发）
STD_SPLITS = (
    0.05, 0.1, 0.125, 0.2, 1 / 7, 0.25, 1 / 3, 0.5, 2 / 3, 0.8,
    1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50,
)


def _tencent_qfq_month_close(secid: str, region: str) -> dict[str, float]:
    """拉取腾讯真前复权月线（仅用于识别拆股因子跳变，不直接用于市值，避免分红扣减扭曲历史市值）。"""
    code = secid.split(".")[1]
    start = (_cutoff_date() - dt.timedelta(days=60)).isoformat()
    end = adapter.now_bj().strftime("%Y-%m-%d")

    def _load() -> dict[str, float]:
        path = "hkfqkline/get" if region == "HK" else "usfqkline/get"
        candidates = [f"hk{code}"] if region == "HK" else [f"us{code}.OQ", f"us{code}.N"]
        best: dict[str, float] = {}
        for sym in candidates:
            url = f"https://web.ifzq.gtimg.cn/appstock/app/{path}?param={sym},month,{start},{end},130,qfq"
            try:
                d = _http_json(url, referer="https://gu.qq.com/")
            except Exception:  # noqa: BLE001
                continue
            arr = ((d.get("data") or {}).get(sym) or {}).get("qfqmonth") or []
            out = {}
            for p in arr:
                if len(p) >= 3:
                    c = _num(p[2])
                    if c and c > 0:
                        out[p[0][:7]] = c
            if len(out) > len(best):
                best = out
            if len(best) >= 100:
                break
        return best

    return _cached(f"qfqmon_v1_{secid}", TTL_SECONDS, _load)


def _build_split_adjusted_close(month_close: dict, qfq_close: dict[str, float]) -> dict[str, float]:
    """从不复权月末价中提取纯拆股调整后的月末价（已折算到当前股本单位，不含分红扣减）。

    原理：前复权价 qfq 以最新价为锚点；未复权价 u 与 qfq 的比值 f = u/qfq 在拆股月会发生整数倍跳变
    （如 20 拆 1 时 f 从 20 变为 1），而无拆股月份 f 只随分红轻微漂移（通常 <2%）。
    从最新月向前回溯，仅吸收比值比中大于 15% 的跳变并吸附到标准拆股比例，得到纯拆股因子 K(t)，
    纯拆股调整价 = u(t) × K(t)。
    """
    months = sorted(m for m in month_close.keys() if m in qfq_close and month_close[m][1] and qfq_close.get(m))
    if not months:
        return {m: v[1] for m, v in month_close.items()}
    factor = {m: month_close[m][1] / qfq_close[m] for m in months}
    mult: dict[str, float] = {months[-1]: 1.0}
    for i in range(len(months) - 2, -1, -1):
        m_prev, m_curr = months[i], months[i + 1]
        nxt = mult[m_curr]
        if factor[m_prev] > 0 and factor[m_curr] > 0:
            s = factor[m_prev] / factor[m_curr]
            if s > 1.15 or s < 0.87:
                q = min(STD_SPLITS, key=lambda x: abs(math.log(s / x)))
                mult[m_prev] = nxt / q
                continue
        mult[m_prev] = nxt
    return {m: month_close[m][1] * mult.get(m, 1.0) for m in month_close}


def get_fx_map() -> dict[str, dict[str, float]]:
    """返回 {month: {'HKD': 1HKD兑CNY, 'USD': 1USD兑CNY}}（腾讯外汇月线）。"""

    def _load() -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        for ccy, symbol in (("HKD", "whHKDCNY"), ("USD", "whUSDCNY")):
            rows = _tencent_month_bars(symbol)
            for row in rows:
                if len(row) >= 3 and _num(row[2]) is not None:
                    out.setdefault(row[0][:7], {})[ccy] = float(row[2])
        # 前向填充缺失月份
        keys = sorted(out.keys())
        last: dict[str, float] = {}
        for k in keys:
            cur = {**last, **out[k]}
            last = cur
            out[k] = cur
        return out

    fx = _cached("fx_map_tx", TTL_SECONDS, _load)
    try:
        database.save_fx_map(fx)
    except Exception:  # noqa: BLE001
        pass
    return fx


def _to_cny(amount: float, ccy: str, month: str, fx: dict) -> float | None:
    if ccy == "CNY":
        return amount
    rate = (fx.get(month) or {}).get(ccy)
    if not rate:
        # 找早于该月的最近一个「确实含该币种汇率」的月份
        cand = [k for k in fx if k <= month and (fx[k] or {}).get(ccy)]
        if cand:
            rate = fx[max(cand)][ccy]
        else:
            later = sorted(k for k in fx if (fx[k] or {}).get(ccy))
            if later:
                rate = fx[later[0]][ccy]
    if not rate:
        return None
    return amount * rate


def _convert_ccy(amount: float | None, from_ccy: str | None, to_ccy: str, month: str, fx: dict) -> float | None:
    """把金额从 from_ccy 折算为 to_ccy（经由人民币中间价桥接）。"""
    if amount is None or from_ccy is None:
        return None
    if from_ccy == to_ccy:
        return amount
    cny = _to_cny(amount, from_ccy, month, fx)
    if cny is None:
        return None
    if to_ccy == "CNY":
        return cny
    rate_t = (fx.get(month) or {}).get(to_ccy)
    if not rate_t:
        cand = [k for k in fx if k <= month and (fx[k] or {}).get(to_ccy)]
        if not cand:
            return None
        rate_t = fx[max(cand)][to_ccy]
    return cny / rate_t


# ---------------------------------------------------------------------------
# 成分获取
# ---------------------------------------------------------------------------

def get_constituents(cfg: dict) -> dict:
    """返回 {stocks: [{secid, code, name, weight}], note, count}。"""

    def _load() -> dict:
        if "index_code" in cfg:
            rows = _dc_get({
                "reportName": "RPT_INDEX_COMPONENT",
                "columns": "SECURITY_CODE,INDEX_CODE",
                "filter": f'(INDEX_CODE="{cfg["index_code"]}")',
                "sortColumns": "SECURITY_CODE",
                "sortTypes": "1",
            })
            stocks, seen = [], set()
            for r in rows:
                c = str(r.get("SECURITY_CODE") or "").strip()
                if not re.fullmatch(r"\d{6}", c) or c in seen:
                    continue
                seen.add(c)
                stocks.append({"secid": _secid_from_a_code(c), "code": c, "name": "", "weight": None})
            return {
                "stocks": stocks,
                "note": f"沪深/中证官方成分接口（RPT_INDEX_COMPONENT，INDEX_CODE={cfg['index_code']}）精确成分",
                "as_of": adapter.ts_str(),
            }

        # ETF 年报全量持仓（year 参数指定年度，month=12 第 4 个表块为年报全量持仓）
        year_now = adapter.now_bj().year
        chosen_year, stocks, as_of_label = None, [], ""
        for yr in (year_now - 1, year_now - 2):
            url = (
                f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code={cfg['etf_code']}"
                f"&topline=1000&year={yr}&month=12"
            )
            t = _http_get_bytes(url, referer=f"https://fundf10.eastmoney.com/ccmx_{cfg['etf_code']}.html").decode(
                "utf-8", errors="replace"
            )
            m = re.search(r'content:"(.*)",arryear', t, re.S)
            if not m:
                continue
            html = m.group(1).replace('\\"', '"').replace("\\/", "/")
            blocks = html.split("<h4 class='t'>")[1:]
            for b in blocks:
                header = re.sub("<[^>]+>", "", b.split("</h4>")[0])
                if f"{yr}年4季度" not in header:
                    continue
                parsed = []
                for tr in b.split("<tr>")[1:]:
                    ids = re.findall(r"unify/r/([0-9]+\.[A-Za-z0-9]+)", tr)
                    if not ids:
                        continue
                    secid = ids[0]
                    prefix, scode = secid.split(".", 1)
                    if prefix not in ("0", "1", "116", "105", "106", "107"):
                        continue
                    links = re.findall(r"<a[^>]*>(.*?)</a>", tr, re.S)
                    texts = [re.sub("<[^>]+>", "", x).strip() for x in links]
                    name = ""
                    for tx in texts:
                        if tx and tx != scode and tx not in ("股吧", "行情", "资料") and not re.fullmatch(r"[0-9.]+", tx):
                            name = tx
                            break
                    tds = [re.sub("<[^>]+>", "", td).strip().replace(",", "") for td in tr.split("<td>")[1:]]
                    nums = []
                    for td in tds:
                        v = _num(td)
                        if v is not None:
                            nums.append(v)
                    # 基金持仓表数值列：持股数、持股市值(元)等；占净值比在最后几列
                    mcap = None
                    for v in nums:
                        if v and v > 1e7:
                            mcap = v
                            break
                    parsed.append({"secid": secid, "code": scode, "name": name, "weight": mcap})
                if len(parsed) >= 20:
                    chosen_year, stocks, as_of_label = yr, parsed, header.strip()
                    break
            if chosen_year:
                break

        dedup, seen = [], set()
        for s in stocks:
            if s["secid"] in seen:
                continue
            seen.add(s["secid"])
            dedup.append(s)
        as_of_clean = re.sub(r"\s+", " ", str(as_of_label).replace("&nbsp;", " ")).strip()
        return {
            "stocks": dedup,
            "note": (
                f"以跟踪 ETF（{cfg.get('proxy_name')}）{chosen_year} 年报全量股票投资明细近似指数成分"
                f"（{as_of_clean}，共 {len(dedup)} 只；ETF 持仓含少量备选/零散标的，与指数成分存在细微差异）"
            ),
            "as_of": adapter.ts_str(),
        }

    return _cached(f"constituents_v3_{cfg['key']}", TTL_SECONDS, _load)


# ---------------------------------------------------------------------------
# A股估值历史与季度营收
# ---------------------------------------------------------------------------

def _fetch_cn_val_points(secid: str) -> dict:
    code = secid.split(".")[1]
    start = (_cutoff_date() - dt.timedelta(days=20)).isoformat()

    def _run() -> dict:
        rows = _dc_get({
            "reportName": "RPT_VALUEANALYSIS_DET",
            "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,TRADE_DATE,PE_TTM,PB_MRQ,PS_TTM,TOTAL_MARKET_CAP,CLOSE_PRICE",
            "filter": f"(SECURITY_CODE=\"{code}\")(TRADE_DATE>='{start}')",
            "sortColumns": "TRADE_DATE",
            "sortTypes": "1",
        })
        monthly: dict[str, list] = {}
        name = ""
        for r in rows:
            date = str(r.get("TRADE_DATE") or "")[:10]
            if len(date) < 10:
                continue
            name = r.get("SECURITY_NAME_ABBR") or name
            mcap = _num(r.get("TOTAL_MARKET_CAP"))
            pe = _num(r.get("PE_TTM"))
            pb = _num(r.get("PB_MRQ"))
            ps = _num(r.get("PS_TTM"))
            monthly[date[:7]] = [date, pe if pe and pe > 0 else None, pb if pb and pb > 0 else None,
                                 ps if ps and ps > 0 else None, mcap if mcap and mcap > 0 else None]
        return {"code": code, "name": name, "monthly": monthly}

    return _cached(f"cnval_{secid}", TTL_SECONDS, _run)


def _quarter_report_dates() -> list[str]:
    """近 11.5 年的季度末报告期（升序），保证差减与同比所需的上年同期数据。"""
    today = adapter.now_bj().date()
    start = dt.date(today.year - 12, 1, 1)
    out = []
    y, m = start.year, 3
    while True:
        d = dt.date(y, m, {3: 31, 6: 30, 9: 30, 12: 31}[m])
        if d > today:
            break
        if d >= start:
            out.append(d.isoformat())
        m += 3
        if m > 12:
            m = 3
            y += 1
    return out


def get_cn_quarter_raw() -> dict[str, dict[str, list]]:
    """返回 {report_date: {code: [累计营收, 同比%]}}，供各 A股指数共用。

    历史报告期数据不会变，TTL 设 30 天；最近 3 个报告期仍在披露中，TTL 设 1 天。
    """
    dates = _quarter_report_dates()
    out: dict[str, dict[str, list]] = {}

    def _fetch_period(rd: str) -> tuple[str, dict]:
        url_base = {
            "reportName": "RPT_LICO_FN_CPD",
            "columns": "SECURITY_CODE,REPORTDATE,TOTAL_OPERATE_INCOME,YSTZ",
            "filter": f"(REPORTDATE='{rd}')",
            "sortColumns": "SECURITY_CODE",
            "sortTypes": "1",
        }

        def _run() -> list:
            rows, page = [], 1
            while True:
                q = {**url_base, "pageNumber": str(page), "pageSize": "500", "source": "WEB", "client": "WEB"}
                d = _http_json(DC + "?" + urllib.parse.urlencode(q), referer="https://data.eastmoney.com/")
                res = d.get("result") or {}
                batch = res.get("data") or []
                rows.extend(batch)
                if page >= int(res.get("pages") or 1) or not batch:
                    break
                page += 1
            return [[str(r.get("SECURITY_CODE")), _num(r.get("TOTAL_OPERATE_INCOME")), _num(r.get("YSTZ"))]
                    for r in rows if r.get("SECURITY_CODE")]

        recent = rd in dates[-3:]
        raw = _cached(f"cpd_{rd}", TTL_SECONDS if recent else 30 * TTL_SECONDS, _run)
        return rd, {c: [rev, yoy] for c, rev, yoy in raw}

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for rd, mapping in pool.map(_fetch_period, dates):
            out[rd] = mapping
    return out


# ---------------------------------------------------------------------------
# 港美股个股财报与估值序列推算
# ---------------------------------------------------------------------------

def _fetch_us_hk_stock(secid: str, region: str) -> dict:
    """拉取单只港美股的历史月线、财报与股数并缓存精简结果：

    - month_close: 不复权月末收盘价 {month: (date, close)}
    - quarters: [{end, label, rev_s, np_s, days, ccy, avail}] 单期营收/净利
    - equity: [{end, val, ccy, avail}] 期末归母权益
    - shares_seq: [{end, avail, shares}] 当期真实股数序列（不含年报回溯调整行）
    """

    def _run() -> dict:
        # 1) 腾讯不复权月线（东财行情域被封时的可用源）
        scode = secid.split(".")[1]
        prefix = secid.split(".")[0]
        if prefix == "116":
            bars = _tencent_month_bars("hk" + scode.zfill(5))
        elif prefix in ("105", "106", "107"):
            suffix = ".OQ" if prefix == "105" else ".N"
            bars = _tencent_month_bars(f"us{scode}{suffix}")
            if len(bars) < 50:
                alt = ".N" if suffix == ".OQ" else ".OQ"
                alt_bars = _tencent_month_bars(f"us{scode}{alt}")
                if len(alt_bars) > len(bars):
                    bars = alt_bars
        else:
            raise RuntimeError(f"非港美股代码 {secid}")

        month_close: dict[str, list] = {}
        for p in bars:
            if len(p) >= 3 and len(p[0]) >= 10:
                c = _num(p[2])
                if c is not None and c > 0:
                    month_close[p[0][:7]] = [p[0], c]

        market_prefix = prefix
        is_us = market_prefix in ("105", "106", "107")

        rn_inc = "RPT_USF10_FN_INCOME" if market_prefix in ("105", "106", "107") else "RPT_HKF10_FN_INCOME"
        rn_bal = "RPT_USF10_FN_BALANCE" if market_prefix in ("105", "106", "107") else "RPT_HKF10_FN_BALANCE"
        secu = f"{secid.split('.')[1]}.{'O' if market_prefix == '105' else 'N' if market_prefix == '106' else 'A' if market_prefix == '107' else 'HK'}"
        rev_items = US_REV_ITEMS if market_prefix in ("105", "106", "107") else HK_REV_ITEMS
        np_items = US_NP_ITEMS if market_prefix in ("105", "106", "107") else HK_NP_ITEMS
        eq_items = US_EQ_ITEMS if market_prefix in ("105", "106", "107") else HK_EQ_ITEMS

        inc_cols = "SECUCODE,SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,START_DATE,REPORT_TYPE,ITEM_NAME,AMOUNT,CURRENCY"
        share_items = list(US_SHARES_ITEMS) if is_us else []
        items_str = ",".join(f'"{x}"' for x in (list(rev_items) + list(np_items) + share_items))
        inc_rows = _dc_get({
            "reportName": rn_inc, "columns": inc_cols,
            "filter": f'(SECUCODE="{secu}")(REPORT_DATE>=\'2014-12-01\')(ITEM_NAME in ({items_str}))',
            "sortColumns": "REPORT_DATE", "sortTypes": "1",
        }, referer="https://emweb.securities.eastmoney.com/", f10=True)
        bal_rows = _dc_get({
            "reportName": rn_bal, "columns": "SECUCODE,REPORT_DATE,ITEM_NAME,AMOUNT,CURRENCY",
            "filter": f'(SECUCODE="{secu}")(REPORT_DATE>=\'2014-12-01\')(ITEM_NAME in ({",".join(chr(34)+x+chr(34) for x in eq_items)}))',
            "sortColumns": "REPORT_DATE", "sortTypes": "1",
        }, referer="https://emweb.securities.eastmoney.com/", f10=True)

        name = ""
        # 按报告期 + 单季/累计 分开存记录，绝不混用金额与天数
        by_rep: dict[str, dict] = {}
        for r in inc_rows:
            rd = str(r.get("REPORT_DATE") or "")[:10]
            sd = str(r.get("START_DATE") or "")[:10]
            item = r.get("ITEM_NAME")
            amt = _num(r.get("AMOUNT"))
            if len(rd) < 10 or amt is None:
                continue
            name = r.get("SECURITY_NAME_ABBR") or name
            is_single_row = (r.get("REPORT_TYPE") or "") == "单季报"
            key = rd + ("|S" if is_single_row else "|C")
            rec = by_rep.setdefault(key, {
                "end": rd, "rtype": r.get("REPORT_TYPE") or "", "sd": sd, "days": 0, "is_single": is_single_row,
                "rev_direct": {}, "rev_cum": {}, "np_direct": {}, "np_cum": {},
                "ccy": _norm_ccy(r.get("CURRENCY"), "USD"),
            })
            try:
                days = (dt.date.fromisoformat(rd) - dt.date.fromisoformat(sd)).days
            except ValueError:
                days = 0
            rec["days"] = days
            if item in rev_items:
                bucket = rec["rev_direct"] if is_single_row else rec["rev_cum"]
                bucket.setdefault(item, amt)
            elif item in np_items:
                bucket = rec["np_direct"] if is_single_row else rec["np_cum"]
                bucket.setdefault(item, amt)

        def _pick(d: dict, prio: tuple) -> float | None:
            for k in prio:
                if k in d:
                    return d[k]
            return None

        # 1) 累计季报按财年起始日 sd 分组差减：组内首条为当年首期单期值，其余 = 本期累计 - 上期累计
        #    差减结果与 seg_days 严格绑定成同一元组，杜绝「单季金额 + 累计天数」错配
        cum_single: dict[str, dict] = {}
        cum_groups: dict[str, list[tuple[str, dict]]] = {}
        for key, rec in by_rep.items():
            if rec["is_single"] or not rec["sd"]:
                continue
            cum_groups.setdefault(rec["sd"], []).append((rec["end"], rec))

        for sd_key, lst in cum_groups.items():
            lst.sort(key=lambda x: x[0])
            prev_rec, prev_days = None, 0
            for rd, rec in lst:
                cur_days = rec["days"] or 90
                if prev_rec is not None and prev_days > 0 and cur_days > prev_days:
                    seg_days = cur_days - prev_days
                    prev_rev = _pick(prev_rec["rev_cum"], rev_items)
                    prev_np = _pick(prev_rec["np_cum"], np_items)
                    cur_rev = _pick(rec["rev_cum"], rev_items)
                    cur_np = _pick(rec["np_cum"], np_items)
                    rev_s = (cur_rev - prev_rev) if (cur_rev is not None and prev_rev is not None) else None
                    np_s = (cur_np - prev_np) if (cur_np is not None and prev_np is not None) else None
                else:
                    # 组内第一条：累计值本身就是该段（首季）单期值；天数即 cur_days
                    seg_days = cur_days
                    rev_s = _pick(rec["rev_cum"], rev_items)
                    np_s = _pick(rec["np_cum"], np_items)
                cum_single[rd] = {
                    "end": rd, "rev_s": rev_s, "np_s": np_s,
                    "days": seg_days, "ccy": rec["ccy"] or "USD",
                }
                prev_rec, prev_days = rec, cur_days

        # 2) 单季报记录直接给出单期金额：天数取真实天数（异常缺失回退 91 天），不回填跨段累计差值
        single_map: dict[str, dict] = {}
        all_rd = {rec["end"] for rec in by_rep.values()}
        for rd in all_rd:
            s_rec = by_rep.get(rd + "|S")
            if s_rec and (s_rec["rev_direct"] or s_rec["np_direct"]):
                real_days = s_rec["days"]
                days = real_days if 40 <= real_days <= 115 else 91
                single_map[rd] = {
                    "end": rd,
                    "rev_s": _pick(s_rec["rev_direct"], rev_items),
                    "np_s": _pick(s_rec["np_direct"], np_items),
                    "days": days, "ccy": s_rec["ccy"] or "USD",
                }
            elif rd in cum_single:
                cs = cum_single[rd]
                single_map[rd] = {
                    "end": rd, "rev_s": cs["rev_s"], "np_s": cs["np_s"],
                    "days": cs["days"] if cs["days"] >= 30 else 91, "ccy": cs["ccy"],
                }

        quarters = []
        for rd in sorted(single_map.keys()):
            q = single_map[rd]
            if q["rev_s"] is None and q["np_s"] is None:
                continue
            lbl = _quarter_label(q["end"])
            if lbl:
                q["label"] = lbl
                q["avail"] = (dt.date.fromisoformat(rd) + dt.timedelta(days=65)).isoformat()
                quarters.append(q)

        # 净资产
        eq_map: dict[str, dict] = {}
        for r in bal_rows:
            rd = str(r.get("REPORT_DATE") or "")[:10]
            item = r.get("ITEM_NAME")
            amt = _num(r.get("AMOUNT"))
            if len(rd) < 10 or amt is None:
                continue
            d = eq_map.setdefault(rd, {"end": rd, "items": {}, "ccy": _norm_ccy(r.get("CURRENCY"), "USD")})
            d["items"][item] = amt
        equity_list = []
        for rd in sorted(eq_map.keys()):
            d = eq_map[rd]
            val = _pick(d["items"], eq_items)
            if val is not None:
                equity_list.append({
                    "end": rd, "val": val, "ccy": d["ccy"],
                    "avail": (dt.date.fromisoformat(rd) + dt.timedelta(days=90)).isoformat(),
                })

        # 当前总股本作为兜底（行情接口带缓存与备用源）
        quote_shares = None
        try:
            q = adapter.get_quote(secid)
            quote_shares = q.get("total_shares")
            name = name or (q.get("name") or "")
        except Exception:  # noqa: BLE001
            pass
        # 当期股数序列：直接取「单季报」行的摊薄/基本股数，与当期不复权股价匹配（自动处理拆股）
        sh_pick: dict[str, dict[str, float]] = {}
        for r in inc_rows:
            if r.get("REPORT_TYPE") != "单季报" or r.get("ITEM_NAME") not in US_SHARES_ITEMS:
                continue
            rd = str(r.get("REPORT_DATE") or "")[:10]
            amt = _num(r.get("AMOUNT"))
            if len(rd) >= 10 and amt and amt > 0:
                sh_pick.setdefault(rd, {})[r["ITEM_NAME"]] = amt
        shares_seq = []
        for rd in sorted(sh_pick.keys()):
            sh_val = _pick(sh_pick[rd], US_SHARES_ITEMS)
            if sh_val:
                shares_seq.append({
                    "end": rd,
                    "avail": (dt.date.fromisoformat(rd) + dt.timedelta(days=65)).isoformat(),
                    "shares": sh_val,
                })
        if not quote_shares and shares_seq:
            quote_shares = shares_seq[-1]["shares"]

        return {"secid": secid, "name": name, "month_close": month_close, "quarters": quarters,
                "equity": equity_list, "shares": quote_shares, "shares_seq": shares_seq}

    return _cached(f"hkus_v2_{secid}", TTL_SECONDS, _run)


def _calc_stock_month_metrics(stk: dict, fx: dict, index_ccy: str) -> dict[str, dict]:
    """计算单只港美股在各月末的 {mcap, np_ttm, rev_ttm, equity}（均已折算为指数计价币种）。"""
    months = sorted(stk["month_close"].keys())
    months = [m for m in months if m >= _month_keys(120)[0]]
    quarters = sorted(stk["quarters"], key=lambda q: q["end"])
    equity_list = sorted(stk["equity"], key=lambda e: e["end"])
    out: dict[str, dict] = {}
    local_ccy = "HKD" if local_is_hk(stk) else "USD"
    region = "HK" if local_is_hk(stk) else "US"
    try:
        qfq_close = _tencent_qfq_month_close(stk["secid"], region)
    except Exception:  # noqa: BLE001
        qfq_close = {}
    # 纯拆股调整月末价（当前股本单位，不扣现金分红）× 当前总股本 = 历史市值
    adj_close = _build_split_adjusted_close(stk["month_close"], qfq_close)
    sh = stk.get("shares")
    if not sh and stk.get("shares_seq"):
        sh = stk["shares_seq"][-1]["shares"]

    for m in months:
        md_date = stk["month_close"][m][0]
        close_adj = adj_close.get(m)
        disclosed_q = [q for q in quarters if q["avail"] <= md_date]
        mcap_local = close_adj * sh if (sh and close_adj) else None

        # TTM：从最新已披露期往回累加至覆盖约 12 个月（兼容季报 4 段、半年报 2 段，断档拒绝）
        def _ttm(key: str) -> tuple[float | None, str | None]:
            vals = [q for q in disclosed_q if q.get(key) is not None and (q.get("days") or 0) >= 40]
            if not vals:
                return None, None
            total, dsum = 0.0, 0
            ccy = vals[-1]["ccy"]
            prev_end = None
            for q in reversed(vals):
                if q["ccy"] != ccy:
                    return None, None
                if prev_end is not None:
                    gap = (dt.date.fromisoformat(prev_end) - dt.date.fromisoformat(q["end"])).days
                    if gap > q["days"] + 35:
                        return None, None  # 中间缺期断档，不硬凑 TTM
                total += q[key]
                dsum += q["days"]
                prev_end = q["end"]
                if dsum >= 350:
                    break
            if dsum < 350 or dsum > 405:
                return None, None
            return total, ccy

        rev_ttm_local, rev_ccy = _ttm("rev_s")
        np_ttm_local, np_ccy = _ttm("np_s")

        mcap_index = _convert_ccy(mcap_local, local_ccy, index_ccy, m, fx)
        rev_ttm = _convert_ccy(rev_ttm_local, rev_ccy, index_ccy, m, fx)
        np_ttm = _convert_ccy(np_ttm_local, np_ccy, index_ccy, m, fx)

        eq_val = None
        avail_eq = [e for e in equity_list if e["avail"] <= md_date]
        if avail_eq:
            eq_val = _convert_ccy(avail_eq[-1]["val"], avail_eq[-1]["ccy"], index_ccy, m, fx)
        out[m] = {"date": md_date, "mcap": mcap_index, "np": np_ttm, "rev": rev_ttm, "equity": eq_val}
    return out


def local_is_hk(stk: dict) -> bool:
    return stk["secid"].startswith("116.")


# ---------------------------------------------------------------------------
# 聚合与分位
# ---------------------------------------------------------------------------

def _aggregate_monthly(month_map: dict[str, dict]) -> list[dict]:
    """month_map: {month: {secid: {'mcap','pe','pb','ps'}}} 直接由外部构造的分子分母聚合整体法序列。

    输入结构：month -> {'mcap_sum', 'pe_num', 'pe_den', ...}
    """
    series = []
    for m in sorted(month_map.keys()):
        e = month_map[m]
        point = {
            "month": m, "date": e.get("date"), "count": e.get("count", 0),
            "pe": round(e["pe_num"] / e["pe_den"], 2) if e.get("pe_den") and e.get("pe_num") is not None and e["pe_den"] > 0 else None,
            "pb": round(e["pb_num"] / e["pb_den"], 2) if e.get("pb_den") and e.get("pb_num") is not None and e["pb_den"] > 0 else None,
            "ps": round(e["ps_num"] / e["ps_den"], 2) if e.get("ps_den") and e.get("ps_num") is not None and e["ps_den"] > 0 else None,
            "pe_med": _median(e.get("pe_list", [])), "pb_med": _median(e.get("pb_list", [])),
            "ps_med": _median(e.get("ps_list", [])),
        }
        series.append(point)
    return series


def _add_rolling_percentiles(series: list[dict]) -> None:
    """为每个点写入截至当月的近 5 年（60 个月样本）/ 10 年（120 个月样本）滚动分位。"""
    keys = ("pe", "pb", "ps")
    for i, p in enumerate(series):
        for k in keys:
            for span, tag in ((60, "5"), (120, "10")):
                seg = [x[k] for x in series[max(0, i + 1 - span): i + 1] if x.get(k) is not None]
                p[f"{k}_pct{tag}"] = _percentile(seg, p.get(k)) if len(seg) >= 12 else None


def _build_cn_val_series(stock_vals: list[dict]) -> list[dict]:
    """A股：把各股月度点聚合为整体法估值序列。"""
    months: dict[str, dict] = {}
    for sv in stock_vals:
        for m, row in sv["monthly"].items():
            _date, pe, pb, ps, mcap = row
            if mcap is None or mcap <= 0:
                continue
            e = months.setdefault(m, {"date": row[0], "count": 0, "pe_num": 0.0, "pe_den": 0.0,
                                      "pb_num": 0.0, "pb_den": 0.0, "ps_num": 0.0, "ps_den": 0.0,
                                      "pe_list": [], "pb_list": [], "ps_list": []})
            e["date"] = max(e["date"] or "", row[0])
            e["count"] += 1
            if pe is not None and pe > 0:
                e["pe_num"] += mcap
                e["pe_den"] += mcap / pe
                e["pe_list"].append(pe)
            if pb is not None and pb > 0:
                e["pb_num"] += mcap
                e["pb_den"] += mcap / pb
                e["pb_list"].append(pb)
            if ps is not None and ps > 0:
                e["ps_num"] += mcap
                e["ps_den"] += mcap / ps
                e["ps_list"].append(ps)
    return _aggregate_monthly(months)


def _build_hkus_val_series(stock_metrics: list[dict], months: list[str]) -> list[dict]:
    """港美股：由个股历史市值与 TTM 财务指标聚合整体法 PE/PB/PS（同池口径）。"""
    out = []
    for m in months:
        e = {"month": m, "date": None, "count": 0, "pe_num": 0.0, "pe_den": 0.0,
             "pb_num": 0.0, "pb_den": 0.0, "ps_num": 0.0, "ps_den": 0.0,
             "pe_list": [], "pb_list": [], "ps_list": []}
        for sm in stock_metrics:
            d = sm.get(m)
            if not d or not d.get("mcap"):
                continue
            mcap = d["mcap"]
            if d.get("np") is not None:
                e["pe_num"] += mcap
                e["pe_den"] += d["np"]
                if d["np"] > 0:
                    e["pe_list"].append(mcap / d["np"])
            if d.get("equity") is not None:
                e["pb_num"] += mcap
                e["pb_den"] += d["equity"]
                if d["equity"] > 0:
                    e["pb_list"].append(mcap / d["equity"])
            if d.get("rev") is not None:
                e["ps_num"] += mcap
                e["ps_den"] += d["rev"]
                if d["rev"] > 0:
                    e["ps_list"].append(mcap / d["rev"])
            e["count"] += 1
            e["date"] = max(e["date"] or "", d["date"])
        out.append(_aggregate_monthly({m: e})[0])
    return out


def _build_quarter_summary(period_quarters: dict[str, dict[str, float | None]], periods: list[str], fx_note_unit: float) -> dict:
    """period_quarters: {label: {code: rev_single_in_index_ccy}}。

    汇总指数季度营收：
    - revenue：单季营收合计（单位已折算）
    - yoy：营收同比（按年口径 = 滚动12个月 TTM 营收同比，可比成分池，消除 Q4→次年Q1 季节与披露口径跳变）
    - yoy_single：单季同比（参考）
    - qoq：单季环比（参考）
    - ttm_revenue：近 4 个季度营收合计
    """
    revenue, yoy, yoy_single, qoq, ttm_revenue, counts = [], [], [], [], [], []
    for i, lbl in enumerate(periods):
        cur_map = {c: v for c, v in (period_quarters.get(lbl) or {}).items() if v is not None}
        cur_sum = sum(cur_map.values()) / fx_note_unit if cur_map else None
        revenue.append(round(cur_sum, 2) if cur_sum is not None else None)
        counts.append(len(cur_map))

        def _base_map(idx_list: list[int]) -> dict[str, float] | None:
            """公司近 4 季完整营收合计映射（任一季度缺失则该公司不进池）。"""
            out_m: dict[str, float] = {}
            for c in cur_map:
                vals = []
                ok = True
                for j in idx_list:
                    v = (period_quarters.get(periods[j]) or {}).get(c)
                    if v is None:
                        ok = False
                        break
                    vals.append(v)
                if ok and vals:
                    out_m[c] = sum(vals)
            return out_m if out_m else None

        def _ratio(prev_map_raw: dict) -> float | None:
            common = [c for c in cur_map if prev_map_raw.get(c) is not None]
            if len(common) < max(10, len(cur_map) * 0.5):
                return None
            s_cur = sum(cur_map[c] for c in common)
            s_prev = sum(prev_map_raw[c] for c in common)
            return round((s_cur / s_prev - 1) * 100, 2) if s_prev > 0 else None

        prev_year_lbl = None
        if len(lbl) >= 6:
            try:
                prev_year_lbl = f"{int(lbl[:4]) - 1}{lbl[4:]}"
            except ValueError:
                prev_year_lbl = None
        yoy_single.append(_ratio(period_quarters.get(prev_year_lbl) or {}) if prev_year_lbl else None)
        prev_q_lbl = periods[i - 1] if i > 0 else None
        qoq.append(_ratio(period_quarters.get(prev_q_lbl) or {}) if prev_q_lbl else None)

        # 按年（TTM）同比：本期滚动四季合计 vs 上一年度同期滚动四季合计
        ttm_cur_map = _base_map(list(range(i - 3, i + 1))) if i >= 3 else None
        ttm_prev_map = _base_map(list(range(i - 7, i - 3))) if i >= 7 else None
        y_ttm = None
        if ttm_cur_map and ttm_prev_map:
            common = list(set(ttm_cur_map.keys()) & set(ttm_prev_map.keys()))
            if len(common) >= max(10, len(cur_map) * 0.5):
                s_cur = sum(ttm_cur_map[c] for c in common)
                s_prev = sum(ttm_prev_map[c] for c in common)
                y_ttm = round((s_cur / s_prev - 1) * 100, 2) if s_prev > 0 else None
        yoy.append(y_ttm)
        seg4 = [revenue[j] for j in range(i - 3, i + 1)] if i >= 3 else []
        ttm_revenue.append(round(sum(seg4), 2) if len(seg4) == 4 and all(v is not None for v in seg4) else None)

    return {"periods": periods, "revenue": revenue, "yoy": yoy, "yoy_single": yoy_single,
            "qoq": qoq, "ttm_revenue": ttm_revenue, "count": counts}


def _upgrade_legacy_rev_summary(rs: dict) -> dict:
    """给旧版 JSON/资料库恢复出的 revenue_summary 补齐 TTM 同比字段（按近4季合计比例推算）。"""
    rs = dict(rs)
    periods = rs.get("periods") or []
    rev = rs.get("revenue") or []
    ttm = list(rs.get("ttm_revenue") or [])
    if len(ttm) < len(periods):
        ttm = []
        for i in range(len(periods)):
            seg = rev[i - 3: i + 1] if i >= 3 else []
            ttm.append(round(sum(seg), 2) if len(seg) == 4 and all(v is not None for v in seg) else None)
    rs["ttm_revenue"] = ttm
    old_yoy = list(rs.get("yoy_single") or rs.get("yoy") or [])
    if len(old_yoy) < len(periods):
        old_yoy = list(old_yoy) + [None] * (len(periods) - len(old_yoy))
    rs["yoy_single"] = old_yoy[:len(periods)]
    yoy_ttm = []
    for i in range(len(periods)):
        v = None
        if i >= 4 and ttm[i] is not None and ttm[i - 4]:
            v = round((ttm[i] / ttm[i - 4] - 1) * 100, 2)
        yoy_ttm.append(v)
    rs["yoy"] = yoy_ttm
    qoq = list(rs.get("qoq") or [])
    if len(qoq) < len(periods):
        qoq = list(qoq) + [None] * (len(periods) - len(qoq))
    rs["qoq"] = qoq[:len(periods)]
    rs["count"] = list(rs.get("count") or [])[:len(periods)]
    return rs


def _cn_quarter_aggregation(codes: set[str], stock_names: dict[str, str], mcap_rank: dict[str, float],
                            unit_div: float = 1e8) -> tuple[dict, dict]:
    raw = get_cn_quarter_raw()
    all_periods = sorted(raw.keys())
    # 先把每个公司的累计营收按年差减得单季营收
    single: dict[str, dict[str, float]] = {c: {} for c in codes}  # label -> rev_single (元)
    for c in codes:
        yearly: dict[int, dict[int, tuple[str, float]]] = {}
        for rd in all_periods:
            rec = raw[rd].get(c)
            if not rec or rec[0] is None:
                continue
            y, m = int(rd[:4]), int(rd[5:7])
            qn = (m - 1) // 3 + 1
            yearly.setdefault(y, {})[qn] = (rd, rec[0])
        for y, qmap in yearly.items():
            for qn in (1, 2, 3, 4):
                if qn not in qmap:
                    continue
                cur = qmap[qn][1]
                prev = qmap.get(qn - 1, [None, None])[1] if qn > 1 else 0.0
                if qn > 1 and prev is None:
                    val = None
                else:
                    val = cur - prev
                lbl = f"{y}Q{qn}"
                if val is not None:
                    single[c][lbl] = val / unit_div

    # 近 40 个季度标签（最近 10 年）
    today = adapter.now_bj().date()
    periods = []
    y, m = today.year, (today.month - 1) // 3 * 3 + 3
    for _ in range(40):
        periods.append(f"{y}Q{(m - 1) // 3 + 1}")
        m -= 3
        if m <= 0:
            m += 12
            y -= 1
    periods = sorted(periods)
    # 只保留有数据的季度区间尾部 40 个
    periods = [p for p in periods if p in all_periods_labels(all_periods)] or periods[-40:]

    lq_map = {lbl: {c: single[c].get(lbl) for c in codes if single[c].get(lbl) is not None} for lbl in periods}
    summary = _build_quarter_summary(lq_map, periods, 1.0)

    # 公司级季度营收（按市值降序）
    ordered = sorted(codes, key=lambda c: mcap_rank.get(c, 0), reverse=True)
    companies = []
    for c in ordered:
        vals = [round(single[c][p], 4) if p in single[c] else None for p in periods]
        if any(v is not None for v in vals):
            companies.append({"code": c, "name": stock_names.get(c) or c, "revenue": vals})
    return summary, {"periods": periods, "companies": companies}


def all_periods_labels(all_periods: list[str]) -> set[str]:
    return {_quarter_label(rd) for rd in all_periods if _quarter_label(rd)}


def _hkus_quarter_aggregation(stocks_data: list[tuple[str, dict, dict]], index_ccy: str, fx: dict,
                              unit_div: float = 1e8) -> tuple[dict, dict]:
    """stocks_data: [(secid, stock_raw, company_rev_by_label_ccy_div)]"""
    today = adapter.now_bj().date()
    periods = []
    y, m = today.year, (today.month - 1) // 3 * 3 + 3
    for _ in range(40):
        periods.append(f"{y}Q{(m - 1) // 3 + 1}")
        m -= 3
        if m <= 0:
            m += 12
            y -= 1
    periods = sorted(periods)[-40:]

    per_stock_lbl: dict[str, dict[str, float]] = {}
    names: dict[str, str] = {}
    for secid, stk, _ in stocks_data:
        code = secid.split(".")[1]
        names[secid] = stk.get("name") or code
        m: dict[str, float] = {}
        for q in stk["quarters"]:
            lbl = q["label"]
            if lbl not in periods or q.get("rev_s") is None or not (40 <= (q.get("days") or 0) <= 115):
                continue  # 仅纳入严格单季度段（半年度差减段不计入单季汇总）
            if q["ccy"] == index_ccy:
                val = q["rev_s"]  # 同币种直接采用，不经汇率折算
            else:
                val = _convert_ccy(q["rev_s"], q["ccy"], index_ccy, q["end"][:7], fx)
                if val is None:
                    continue
            m[lbl] = val / unit_div
        if m:
            per_stock_lbl[secid] = m
    # 保护性约束：days 必须 >= 40，已在循环内由 <=115 与 >=40 区间控制

    lq_map = {lbl: {s: per_stock_lbl[s][lbl] for s in per_stock_lbl if lbl in per_stock_lbl[s]} for lbl in periods}
    summary = _build_quarter_summary(lq_map, periods, 1.0)
    # 排序：按近 4 个季度营收合计降序（比市值更直观或保持一致；此处按最近可得季度营收）
    def _rank(sid: str) -> float:
        vals = [per_stock_lbl[sid].get(p) for p in periods[-4:]]
        vals = [v for v in vals if v is not None]
        return sum(vals) if vals else 0.0

    companies = []
    for sid in sorted(per_stock_lbl.keys(), key=_rank, reverse=True):
        companies.append({
            "code": sid.split(".")[1],
            "name": names.get(sid) or sid,
            "revenue": [round(per_stock_lbl[sid][p], 4) if p in per_stock_lbl[sid] else None for p in periods],
        })
    return summary, {"periods": periods, "companies": companies}


# ---------------------------------------------------------------------------
# 指数完整构建
# ---------------------------------------------------------------------------

def _result_path(key: str) -> str:
    os.makedirs(RESULT_DIR, exist_ok=True)
    return os.path.join(RESULT_DIR, f"{key}.json")


def _load_result(key: str) -> dict | None:
    """从 SQLite 读取指数结果；若首次运行未迁移则自动导入旧 JSON 结果文件并落库。"""
    payload = database.load_index_bundle(key)
    if payload is not None:
        return payload
    p = _result_path(key)
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if payload.get("revenue_summary"):
                payload["revenue_summary"] = _upgrade_legacy_rev_summary(payload["revenue_summary"])
            _save_result(key, payload)
            return payload
        except Exception:  # noqa: BLE001
            return None
    return None


def _save_result(key: str, payload: dict) -> None:
    database.save_index_bundle(payload)


def _merge_index_payloads(local_p: dict | None, lib_data: dict, key: str) -> dict:
    """把资料库历史数据合并进本地 SQLite 结果（本地已有非空值优先，资料库补缺月份/季度）。"""
    cfg = INDEX_MAP[key]
    lib_series = {p["month"]: p for p in lib_data.get("series") or []}
    if local_p is None:
        now_ts = 0.0
        payload = {
            "key": key, "name": cfg["name"], "currency": cfg["currency"], "revenue_unit": cfg["unit"],
            "ts": now_ts, "fetched_at": adapter.ts_str(), "build_seconds": 0,
            "constituent_count": max([p.get("count") or 0 for p in lib_series.values()] or [0]),
            "universe_note": "本地缺失，已从资料库恢复历史估值与营收（成分口径详见本指数资料库表）",
            "source": library_source.__doc__.splitlines()[0] or SOURCE_NAME,
            "val_methodology": "资料库历史估值序列恢复（整体法 PE/PB/PS 及 5/10 年分位）",
            "rev_methodology": "资料库季度营收恢复；营收同比按滚动12个月（TTM）年度口径计算",
            "series": [], "summary": {}, "revenue_summary": {"periods": []},
            "company_revenue": {"periods": [], "companies": []}, "library": _library_info(key),
            "hydrated_from": "资料库",
        }
        local_series: dict[str, dict] = {}
        local_q: dict[str, dict] = {}
    else:
        payload = dict(local_p)
        local_series = {p["month"]: dict(p) for p in local_p.get("series") or []}
        rs0 = local_p.get("revenue_summary") or {}
        local_q = {}
        for i, per in enumerate(rs0.get("periods") or []):
            local_q[per] = {
                "period": per, "revenue": (rs0.get("revenue") or [None] * len(rs0["periods"]))[i],
                "yoy": (rs0.get("yoy") or [None] * len(rs0["periods"]))[i],
                "yoy_single": (rs0.get("yoy_single") or [None] * len(rs0["periods"]))[i],
                "qoq": (rs0.get("qoq") or [None] * len(rs0["periods"]))[i],
                "ttm_revenue": (rs0.get("ttm_revenue") or [None] * len(rs0["periods"]))[i],
                "count": (rs0.get("count") or [None] * len(rs0["periods"]))[i],
            }

    for m, lp in lib_series.items():
        if m in local_series:
            cur = local_series[m]
            for k, v in lp.items():
                if cur.get(k) is None and v is not None:
                    cur[k] = v
        else:
            local_series[m] = dict(lp)

    for q in lib_data.get("quarters") or []:
        per = q["period"]
        if per in local_q:
            cur = local_q[per]
            for k in ("revenue", "yoy", "yoy_single", "qoq", "count"):
                if cur.get(k) is None and q.get(k) is not None:
                    cur[k] = q.get(k)
        else:
            local_q[per] = dict(q)

    series = [local_series[m] for m in sorted(local_series.keys())]
    # 重算滚动分位，确保合并后的序列分位自洽
    _add_rolling_percentiles(series)
    qperiods = sorted(local_q.keys())
    revenue_summary = {
        "periods": qperiods,
        "revenue": [local_q[p]["revenue"] for p in qperiods],
        "yoy": [local_q[p].get("yoy") for p in qperiods],
        "yoy_single": [local_q[p].get("yoy_single") for p in qperiods],
        "qoq": [local_q[p].get("qoq") for p in qperiods],
        "count": [local_q[p].get("count") for p in qperiods],
    }
    revenue_summary = _upgrade_legacy_rev_summary(revenue_summary)
    # 若本地/资料库已存按年 TTM 同比则优先保留，仅对缺失位置用近4季合计比值补齐
    orig_yoy = [local_q[p].get("yoy") for p in qperiods]
    revenue_summary["yoy"] = [orig_yoy[i] if orig_yoy[i] is not None else revenue_summary["yoy"][i] for i in range(len(qperiods))]

    payload["series"] = series
    payload["revenue_summary"] = revenue_summary
    # 保持 summary 与最新一个月点同步
    latest = series[-1] if series else {}
    old_summary = dict(payload.get("summary") or {})
    old_summary.update({
        "pe": latest.get("pe") if latest.get("pe") is not None else old_summary.get("pe"),
        "pb": latest.get("pb") if latest.get("pb") is not None else old_summary.get("pb"),
        "ps": latest.get("ps") if latest.get("ps") is not None else old_summary.get("ps"),
        "as_of_month": latest.get("month") or old_summary.get("as_of_month"),
        "as_of_date": latest.get("date") or old_summary.get("as_of_date"),
    })
    payload["summary"] = old_summary
    if not payload.get("ts"):
        payload["ts"] = 0.0  # 视为过期，触发后台接口补缺
    payload["hydrated_from"] = "资料库"
    _save_result(key, payload)
    return payload


def hydrate_from_library(key: str) -> dict | None:
    """本地 SQLite 缺失或需补齐时，优先从资料库对应指数表恢复历史数据。"""
    if key not in INDEX_MAP:
        return None
    try:
        lib_data = library_source.index_history(key)
    except Exception:  # noqa: BLE001
        lib_data = None
    if not lib_data:
        return None
    return _merge_index_payloads(_load_result(key), lib_data, key)


def build_index(key: str, sync_library: bool = True) -> dict:
    cfg = INDEX_MAP[key]
    t0 = time.time()
    print(f"[{key}] 开始构建：{cfg['name']}", flush=True)
    cons = get_constituents(cfg)
    stocks = cons["stocks"]
    secids = [s["secid"] for s in stocks]
    # 成分与证券主数据写入通用数据库共享表
    try:
        now_ts = time.time()
        cons_rows = [{
            "index_key": key, "secid": s["secid"], "code": s.get("code") or s["secid"].split(".")[-1],
            "name": s.get("name") or "", "as_of": cons.get("as_of") or "", "updated_at": now_ts,
        } for s in stocks]
        database.upsert_rows("index_constituents", cons_rows)
        sec_rows = [{
            "secid": s["secid"], "code": s.get("code") or s["secid"].split(".")[-1],
            "name": s.get("name") or s.get("code") or s["secid"], "market": cfg["region"],
            "currency": cfg["currency"], "source": "constituent", "extra_json": None, "updated_at": now_ts,
        } for s in stocks]
        database.upsert_rows("securities", sec_rows)
    except Exception as exc:  # noqa: BLE001
        print(f"[{key}] 成分入库告警：{exc}", flush=True)
    print(f"[{key}] 成分股数量：{len(secids)}", flush=True)
    fx = get_fx_map()
    months = _month_keys(120)
    # 只保留有数据的月份键（至少到最后一个月份），不做未来月份
    today_ym = adapter.now_bj().strftime("%Y-%m")
    months = [m for m in months if m <= today_ym]

    stock_names: dict[str, str] = {s["secid"]: s.get("name") or "" for s in stocks}
    mcap_rank: dict[str, float] = {}
    cons_note_extra = ""

    if cfg["region"] == "CN":
        val_by_sec: dict[str, dict] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            futs = {pool.submit(_fetch_cn_val_points, s): s for s in secids}
            done = 0
            for fut in concurrent.futures.as_completed(futs):
                s = futs[fut]
                try:
                    r = fut.result()
                    val_by_sec[s] = r
                    if r.get("name"):
                        stock_names[s] = r["name"]
                        mcap_rank[s] = 0.0
                        last_m = max(r["monthly"].keys()) if r["monthly"] else None
                        if last_m:
                            mcap_rank[s] = r["monthly"][last_m][4] or 0.0
                except Exception as exc:  # noqa: BLE001
                    print(f"[{key}] 估值拉取失败 {s}: {exc}", flush=True)
                done += 1
                if done % 100 == 0:
                    print(f"[{key}] 估值进度 {done}/{len(secids)}（耗时 {time.time()-t0:.0f}s）", flush=True)
        series = _build_cn_val_series(list(val_by_sec.values()))
        codes = {s["secid"].split(".")[1] for s in stocks}
        for sv in val_by_sec.values():
            pass
        # 为营收统计补充名称（A股代码 -> 名称）
        code_to_name = {sv["code"]: sv["name"] for sv in val_by_sec.values() if sv.get("name")}
        mcap_by_code = {}
        for s in stocks:
            sv = val_by_sec.get(s["secid"])
            if sv and sv["monthly"]:
                last_m = max(sv["monthly"].keys())
                mcap_by_code[sv["code"]] = sv["monthly"][last_m][4] or 0.0
        rev_summary, comp_rev = _cn_quarter_aggregation(codes, code_to_name, mcap_by_code)
        # 补齐 A股股票名称映射键为纯代码
        stock_names = code_to_name
        val_method = "A股成分股日度估值（PE_TTM/PB_MRQ/PS_TTM）按月末最后交易日采样，整体法（Σ市值 ÷ Σ(市值/估值)，剔除负值/缺失）聚合；缺失样本不参与该指标当月聚合。数据源个股估值明细库起始月为 2018-01，故 A股 10 年跨度下估值序列自 2018-01 起（约 9 年），季度营收仍覆盖完整所选周期"
    else:
        raw_stocks: dict[str, dict] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            futs = {pool.submit(_fetch_us_hk_stock, s, cfg["region"]): s for s in secids}
            done = 0
            for fut in concurrent.futures.as_completed(futs):
                s = futs[fut]
                try:
                    r = fut.result()
                    raw_stocks[s] = r
                    if r.get("name"):
                        stock_names[s] = r["name"]
                except Exception as exc:  # noqa: BLE001
                    print(f"[{key}] 个股序列失败 {s}: {exc}", flush=True)
                done += 1
                if done % 30 == 0:
                    print(f"[{key}] 港美股历史序列进度 {done}/{len(secids)}（耗时 {time.time()-t0:.0f}s）", flush=True)
        # 同一发行人双重股权去重（如 GOOGL/GOOG、FOXA/FOX、NWSA/NWS）：总股本一致且仅 A/B/C 后缀不同，避免重复计入公司市值与利润
        issuer_groups: dict[str, list[str]] = {}
        for sid, st in raw_stocks.items():
            stem = re.sub(r"(公司)?[-－](A|B|C)$", "", st.get("name") or "")
            issuer_groups.setdefault(stem or sid, []).append(sid)
        dedup_stocks: dict[str, dict] = {}
        merged_classes = 0
        for stem, sids in issuer_groups.items():
            if len(sids) == 1:
                dedup_stocks[sids[0]] = raw_stocks[sids[0]]
                continue
            # 校验总股本近似一致才认定为同一发行人的不同股权类别
            base = sids[0]
            same_group = [base]
            base_sh = raw_stocks[base].get("shares") or 0
            for other in sids[1:]:
                osh = raw_stocks[other].get("shares") or 0
                if base_sh and osh and abs(base_sh - osh) / max(base_sh, osh) < 0.03:
                    same_group.append(other)
                else:
                    dedup_stocks[other] = raw_stocks[other]
            rep = sorted(same_group, key=lambda x: (0 if (raw_stocks[x].get("name") or "").endswith("-A") else 1, x))[0]
            dedup_stocks[rep] = raw_stocks[rep]
            merged_classes += len(same_group) - 1
        raw_stocks = dedup_stocks
        cons_note_extra = f"；同一发行人双重股权合并去重 {merged_classes} 个重复股权代码，按 {len(raw_stocks)} 个独立发行人汇总" if merged_classes else ""

        stock_metrics = [_calc_stock_month_metrics(st, fx, cfg["currency"]) for st in raw_stocks.values()]
        series = _build_hkus_val_series(stock_metrics, months)
        names_backup = {sid: st.get("name") or "" for sid, st in raw_stocks.items()}
        rev_summary, comp_rev = _hkus_quarter_aggregation(
            [(sid, st, None) for sid, st in raw_stocks.items()], cfg["currency"], fx
        )
        val_method = (
            "历史月末市值 = 纯拆股调整后的不复权月末价（以未复权价与前复权价比值跳变识别拆股比例并吸附标准比例，不扣现金分红）× 当前总股本"
            "（同一发行人 A/B/C 双重股权已按总股本一致性合并去重，避免重复计算；假设股本长期近似不变，回购注销带来的股本缓慢漂移未逐季还原）；"
            "PE/PB/PS 分别以滚动 12 个月（TTM，兼容季报与半年报，断档不计）净利 / 期末归母权益 / 滚动 12 个月营收为分母做整体法聚合，"
            "财报数据自报告期末 +65 天（净资产 +90 天）起纳入以避免未来函数；跨币种按月末人民币汇率折算到指数计价币种"
        )
        stock_names = names_backup

    # 过滤掉全空月份
    series = [p for p in series if any(p.get(k) is not None for k in ("pe", "pb", "ps"))]
    _add_rolling_percentiles(series)

    # 裁掉末尾尚未披露（全空）或披露覆盖率明显不足（< 前 8 季中位数的 65%）的未完成季度
    r_periods = rev_summary.get("periods", [])
    r_vals = rev_summary.get("revenue", [])
    r_cnts = rev_summary.get("count", [])
    end = len(r_periods)
    while end > 1:
        i = end - 1
        ref = [c for c in r_cnts[max(0, i - 8):i] if c]
        med_ref = _median(ref) if ref else None
        if r_vals[i] is None:
            end -= 1
        elif med_ref and (r_cnts[i] or 0) < 0.65 * med_ref:
            end -= 1
        else:
            break
    if end < len(r_periods):
        rev_summary = {k: (v[:end] if isinstance(v, list) else v) for k, v in rev_summary.items()}
        comp_rev = {
            "periods": comp_rev["periods"][:end],
            "companies": [{"code": c["code"], "name": c["name"], "revenue": c["revenue"][:end]}
                          for c in comp_rev["companies"]],
        }

    # 当前值：取序列最后一个点
    latest = series[-1] if series else {}
    windows = {}
    for span_key, span_n in (("5", 60), ("10", 120)):
        seg = series[-span_n:]
        windows[span_key] = {
            "count": len(seg),
            "pe_pct": _percentile([x["pe"] for x in seg if x.get("pe") is not None], latest.get("pe")),
            "pb_pct": _percentile([x["pb"] for x in seg if x.get("pb") is not None], latest.get("pb")),
            "ps_pct": _percentile([x["ps"] for x in seg if x.get("ps") is not None], latest.get("ps")),
        }

    unit_div_note = "人民币亿元" if cfg["currency"] == "CNY" else ("港元亿元（已折算）" if cfg["currency"] == "HKD" else "美元亿元（已折算）")
    payload = {
        "key": key,
        "name": cfg["name"],
        "currency": cfg["currency"],
        "revenue_unit": cfg["unit"],
        "ts": time.time(),
        "fetched_at": adapter.ts_str(),
        "build_seconds": round(time.time() - t0, 1),
        "constituent_count": len(stocks),
        "universe_note": cons["note"] + cons_note_extra,
        "source": SOURCE_NAME,
        "val_methodology": val_method,
        "rev_methodology": (
            "季度营收按报告期差减得到各公司单季营收（累计口径 Q2=H1-Q1、Q3=前三季-H1、Q4=全年-前三季，缺前期不强行差减），"
            f"汇总单位 {unit_div_note}；营收同比改为按年口径（滚动12个月 TTM 营收 ÷ 上年同期滚动12个月营收 − 1，剔除当季同比在 Q4 与次年 Q1 间的季节/披露口径跳变），环比与单季同比仅作参考，均按两期/两窗口均有完整数据的可比成分池计算；"
            "港美股按报告期末所属自然季度归集（不同公司财年截止月不同会带来口径差异），跨币种按期末月份汇率折算"
        ),
        "series": series,
        "summary": {
            "pe": latest.get("pe"), "pb": latest.get("pb"), "ps": latest.get("ps"),
            "pe_med": latest.get("pe_med"), "pb_med": latest.get("pb_med"), "ps_med": latest.get("ps_med"),
            "as_of_month": latest.get("month"), "as_of_date": latest.get("date"),
            "windows": windows,
        },
        "revenue_summary": rev_summary,
        "company_revenue": comp_rev,
        "library": _library_info(key),
    }
    _save_result(key, payload)
    print(f"[{key}] 构建完成，用时 {payload['build_seconds']}s；月度点 {len(series)}，季度 {len(rev_summary['periods'])}，公司 {len(comp_rev['companies'])}", flush=True)

    if sync_library:
        try:
            sync_res = sync_index_to_library(key, payload)
            payload["library_sync"] = sync_res
            _save_result(key, payload)
            print(f"[{key}] 资料库同步完成：更新 {sync_res['updated']} 新增 {sync_res['added']}", flush=True)
        except Exception as exc:  # noqa: BLE001
            payload["library_sync"] = {"ok": False, "error": str(exc)}
            _save_result(key, payload)
            print(f"[{key}] 资料库同步失败（不影响本地缓存）：{exc}", flush=True)
    return payload


# ---------------------------------------------------------------------------
# 资料库同步（官方 db_query.py / db_edit.py upsert）
# ---------------------------------------------------------------------------

def _resolve_skill_db() -> str:
    candidates = sorted(glob.glob("D:/application/WorkBuddy/versions/*/resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/skills/library/database"), reverse=True)
    for c in candidates:
        if os.path.isfile(os.path.join(c, "db_edit.py")):
            return c
    fallback = "D:/application/WorkBuddy/versions/5.13.2/resources/app.asar.unpacked/resources/plugins/workbuddy-builtin/skills/library/database"
    return fallback


SKILL_DB = _resolve_skill_db()
QUERY_SCRIPT = os.path.join(SKILL_DB, "db_query.py")
EDIT_SCRIPT = os.path.join(SKILL_DB, "db_edit.py")


def _library_info(key: str) -> dict:
    if os.path.exists(TABLES_JSON):
        try:
            with open(TABLES_JSON, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            info = (cfg.get("tables") or {}).get(key)
            if info:
                return {**info, "folder_id": cfg.get("folder_id"), "folder_url": cfg.get("folder_url")}
        except Exception:  # noqa: BLE001
            pass
    return {}


def _run_db_script(args: list[str], stdin_text: str | None = None) -> dict:
    if getattr(sys, "frozen", False) or not args or not os.path.isfile(args[0]):
        raise RuntimeError("当前运行环境未接入 WorkBuddy 资料库脚本，已跳过资料库同步（本地数据库不受影响）")
    p = subprocess.run(
        [sys.executable] + args,
        input=stdin_text.encode("utf-8") if stdin_text is not None else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=180,
    )
    out = p.stdout.decode("utf-8", errors="replace").strip()
    err = p.stderr.decode("utf-8", errors="replace").strip()
    if p.returncode != 0:
        raise RuntimeError(f"资料库脚本失败 {args[0]}: {err or out[:400]}")
    for line in out.splitlines():
        if line.startswith("KS_DB_") and "\t" in line:
            prefix, payload = line.split("\t", 1)
            if any(tag in prefix for tag in ("UNVERIFIED", "NEED_CHOICE", "IMPACT", "DRYRUN")):
                raise RuntimeError(f"资料库写入未确认：{prefix} {payload[:300]}")
            return json.loads(payload)
    raise RuntimeError(f"资料库脚本输出无法解析：{out[:300]}")


def _extract_text(val: Any) -> str:
    if isinstance(val, dict):
        for k in ("text", "number"):
            if k in val:
                return "" if val[k] is None else str(val[k])
        return ""
    return "" if val is None else str(val)


def sync_index_to_library(key: str, payload: dict, batch_size: int = 100) -> dict:
    info = payload.get("library") or _library_info(key)
    db_id = info.get("database_id")
    if not db_id:
        raise RuntimeError(f"未找到 {key} 对应资料库表 ID")

    schema = _run_db_script([QUERY_SCRIPT, "--target", db_id, "--target-kind", "id", "--ask", "schema"])
    props_meta = schema.get("properties") or schema.get("schema") or []
    types = {p["name"]: p["type"] for p in props_meta if isinstance(p, dict) and "name" in p}

    existing = _run_db_script([QUERY_SCRIPT, "--target", db_id, "--target-kind", "id", "--ask", "records", "--limit", "10000"]).get("results") or []
    key_to_id = {}
    for r in existing:
        k = (_extract_text(r.get("记录类型")), _extract_text(r.get("日期")))
        if k[0] and k[1] and r.get("record_id"):
            key_to_id[k] = r["record_id"]

    rows: list[dict] = []
    unit_note = payload["revenue_unit"]
    now_str = adapter.ts_str()
    for p in payload["series"]:
        rows.append({
            "记录类型": "估值序列", "日期": p["date"] or p["month"], "季度": "",
            "PE": p.get("pe"), "PB": p.get("pb"), "PS": p.get("ps"),
            "PE_5年分位_pct": p.get("pe_pct5"), "PB_5年分位_pct": p.get("pb_pct5"), "PS_5年分位_pct": p.get("ps_pct5"),
            "PE_10年分位_pct": p.get("pe_pct10"), "PB_10年分位_pct": p.get("pb_pct10"), "PS_10年分位_pct": p.get("ps_pct10"),
            "营业收入_亿": None, "营收同比_pct": None, "营收环比_pct": None,
            "统计成分数": p.get("count"), "更新时间": now_str, "口径说明": f"整体法（{unit_note}口径另见营收行）",
        })
    rs = payload["revenue_summary"]
    for i, per in enumerate(rs["periods"]):
        rows.append({
            "记录类型": "季度营收", "日期": per, "季度": per,
            "PE": None, "PB": None, "PS": None,
            "PE_5年分位_pct": None, "PB_5年分位_pct": None, "PS_5年分位_pct": None,
            "PE_10年分位_pct": None, "PB_10年分位_pct": None, "PS_10年分位_pct": None,
            "营业收入_亿": rs["revenue"][i], "营收同比_pct": rs["yoy"][i], "营收环比_pct": rs["qoq"][i],
            "统计成分数": rs["count"][i], "更新时间": now_str,
            "口径说明": (
                f"单季营收合计，单位：{unit_note}；营收同比_pct 为按年(TTM滚动12个月)可比池同比，"
                f"单季同比为 {rs.get('yoy_single', [None]*len(rs['periods']))[i]}%，环比为可比池口径"
            ),
        })

    def _num_or_none(v):
        return v if isinstance(v, (int, float)) else None

    payloads, adds, updates = [], 0, 0
    for row in rows:
        props = {}
        for k, v in row.items():
            if v is None or v == "":
                continue
            t = types.get(k)
            if t == "number":
                nv = _num_or_none(v)
                if nv is not None:
                    props[k] = {"number": nv}
            elif t == "text":
                props[k] = {"text": str(v)}
        if not props:
            continue
        rec = {"properties": props}
        rk = (row["记录类型"], row["日期"])
        if rk in key_to_id:
            rec["record_id"] = key_to_id[rk]
            updates += 1
        else:
            adds += 1
        payloads.append(rec)

    # 清理资料库里已不在最新结果中的历史行（如原先披露不全、后移出窗口的季度），避免残留过期数值
    current_keys = {(r["记录类型"], r["日期"]) for r in rows}
    stale_cleansed = 0
    for rk, rid in key_to_id.items():
        if rk not in current_keys:
            props = {k: {"number": None} for k in (
                "PE", "PB", "PS", "PE_5年分位_pct", "PB_5年分位_pct", "PS_5年分位_pct",
                "PE_10年分位_pct", "PB_10年分位_pct", "PS_10年分位_pct",
                "营业收入_亿", "营收同比_pct", "营收环比_pct",
            )}
            props["口径说明"] = {"text": "已作废：该期数据披露不足或已移出最新窗口，由系统同步自动清理"}
            props["更新时间"] = {"text": now_str}
            payloads.append({"record_id": rid, "properties": props})
            stale_cleansed += 1

    for i in range(0, len(payloads), batch_size):
        body = json.dumps({"records": payloads[i: i + batch_size]}, ensure_ascii=False)
        for attempt in range(3):
            try:
                _run_db_script(
                    [EDIT_SCRIPT, "--database-id", db_id, "--op", "set-records", "--stdin"],
                    body,
                )
                break
            except Exception:  # noqa: BLE001
                if attempt == 2:
                    raise
                time.sleep(1.5 * (attempt + 1))
    return {"ok": True, "database_id": db_id, "updated": updates, "added": adds,
            "stale_cleansed": stale_cleansed, "synced_at": now_str}


# ---------------------------------------------------------------------------
# 对外缓存接口与后台刷新
# ---------------------------------------------------------------------------

_REFRESH_LOCK = threading.Lock()
_REFRESHING: set[str] = set()
_REFRESH_ERROR: dict[str, str] = {}


def is_stale(payload: dict) -> bool:
    return (time.time() - payload.get("ts", 0)) >= TTL_SECONDS


def is_refreshing(key: str) -> bool:
    with _REFRESH_LOCK:
        return key in _REFRESHING


def last_error(key: str) -> str | None:
    with _REFRESH_LOCK:
        return _REFRESH_ERROR.get(key)


def refresh_async(key: str, force: bool = True) -> bool:
    if key not in INDEX_MAP:
        return False
    with _REFRESH_LOCK:
        if key in _REFRESHING:
            return False
        _REFRESHING.add(key)
        _REFRESH_ERROR.pop(key, None)

    def _job() -> None:
        try:
            build_index(key, sync_library=True)
        except Exception as exc:  # noqa: BLE001
            with _REFRESH_LOCK:
                _REFRESH_ERROR[key] = f"{type(exc).__name__}: {exc}"
            print(f"[{key}] 后台刷新失败：{type(exc).__name__}: {exc}", flush=True)
        finally:
            with _REFRESH_LOCK:
                _REFRESHING.discard(key)

    threading.Thread(target=_job, daemon=True).start()
    return True


def _slice_series_for_windows(series: list[dict], window_count: int) -> list[dict]:
    out = []
    for p in series[-window_count:]:
        out.append({
            "date": p.get("date"), "month": p.get("month"), "count": p.get("count"),
            "pe": p.get("pe"), "pb": p.get("pb"), "ps": p.get("ps"),
            "pe_med": p.get("pe_med"), "pb_med": p.get("pb_med"), "ps_med": p.get("ps_med"),
            "pe_pct5": p.get("pe_pct5"), "pe_pct10": p.get("pe_pct10"),
            "pb_pct5": p.get("pb_pct5"), "pb_pct10": p.get("pb_pct10"),
            "ps_pct5": p.get("ps_pct5"), "ps_pct10": p.get("ps_pct10"),
        })
    return out


def view_payload(key: str, years: int = 5) -> dict | None:
    # 历史数据读取优先级：1) 本地 SQLite；2) 资料库恢复补缺；3) 外部接口（由 server 触发后台补缺）
    payload = _load_result(key)
    if payload is None:
        payload = hydrate_from_library(key)
    if payload is None:
        return None
    years = 10 if int(years) == 10 else 5
    m_count = 120 if years == 10 else 60
    q_count = 40 if years == 10 else 20
    seg = payload["series"][-m_count:]
    latest = seg[-1] if seg else {}

    def _pct(field: str, val: float | None) -> float | None:
        return _percentile([x[field] for x in seg if x.get(field) is not None], val)

    windows_pct = {
        "pe": _pct("pe", latest.get("pe")),
        "pb": _pct("pb", latest.get("pb")),
        "ps": _pct("ps", latest.get("ps")),
    }
    rs = payload["revenue_summary"]
    rs_seg = {k: (v[-q_count:] if isinstance(v, list) else v) for k, v in rs.items()}
    cr = payload["company_revenue"]
    cr_seg = {"periods": cr["periods"][-q_count:],
              "companies": [{"code": c["code"], "name": c["name"], "revenue": c["revenue"][-q_count:]}
                            for c in cr["companies"]]}
    return {
        "key": payload["key"],
        "name": payload["name"],
        "proxy_name": INDEX_MAP.get(key, {}).get("proxy_name"),
        "years": years,
        "currency": payload["currency"],
        "revenue_unit": payload["revenue_unit"],
        "ts": payload["ts"],
        "fetched_at": payload["fetched_at"],
        "build_seconds": payload["build_seconds"],
        "stale": is_stale(payload),
        "refreshing": is_refreshing(key),
        "constituent_count": payload["constituent_count"],
        "universe_note": payload["universe_note"],
        "source": payload["source"],
        "val_methodology": payload["val_methodology"],
        "rev_methodology": payload["rev_methodology"],
        "summary": {
            "pe": latest.get("pe"), "pb": latest.get("pb"), "ps": latest.get("ps"),
            "pe_med": latest.get("pe_med"), "pb_med": latest.get("pb_med"), "ps_med": latest.get("ps_med"),
            "as_of_date": latest.get("date"), "as_of_month": latest.get("month"),
            "pct": windows_pct,
        },
        "series": _slice_series_for_windows(payload["series"], m_count),
        "revenue_summary": rs_seg,
        "company_revenue": cr_seg,
        "library": payload.get("library") or {},
        "library_sync": payload.get("library_sync"),
    }


def main() -> int:
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--build-all", action="store_true")
    p.add_argument("--index", help="指定指数 key")
    p.add_argument("--no-library", action="store_true", help="只写本地缓存不同步资料库")
    args = p.parse_args()
    sync_lib = not args.no_library

    if args.build_all:
        # 先快后慢，尽早出产出
        order = ["HSIII", "SPHLV50", "NDX100", "CSI300", "CSI500", "SPX", "CSI1000"]
        ok, failed = [], []
        for k in order:
            try:
                build_index(k, sync_library=sync_lib)
                ok.append(k)
            except Exception as exc:  # noqa: BLE001
                failed.append((k, str(exc)))
                print(f"[{k}] FAILED: {type(exc).__name__}: {exc}", flush=True)
        print("BUILD_ALL_DONE ok=" + json.dumps(ok) + " failed=" + json.dumps(failed, ensure_ascii=False), flush=True)
        return 0 if not failed else 1
    if args.index:
        build_index(args.index, sync_library=sync_lib)
        return 0
    p.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
