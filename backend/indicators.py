# -*- coding: utf-8 -*-
"""技术指标 + 多维评分引擎（纯 Python 标准库实现）。

方法论依据：
- 技术面采用「趋势 / 均值回归 / 量价」三维投票，趋势方向优先、短期信号最后。
- 估值位置采用 8 年历史分位（30% 以下偏低 / 30%-70% 中性 / 70% 以上偏高）+ 横截面参考。
- 风险采用年化波动率、最大回撤、历史 VaR95、ATR 占比。
- 所有评分为结构化信息聚合，不构成投资建议。
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

WEIGHTS = {
    "fundamental": 0.20,
    "valuation": 0.20,
    "technical": 0.30,
    "flow": 0.20,
    "risk": 0.10,
}

THRESHOLDS = {
    "adx_trend": 25,
    "rsi_oversold": 30,
    "rsi_overbought": 70,
    "flow_material_pct": 0.5,
    "val_percentile_low": 30,
    "val_percentile_high": 70,
}


def sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    k = 2.0 / (n + 1)
    prev = None
    for i, v in enumerate(values):
        prev = v if prev is None else v * k + prev * (1 - k)
        out.append(prev if i >= n - 1 else None)
    return out


def macd(closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> dict:
    ef, es = ema(closes, fast), ema(closes, slow)
    dif = [(f - s) if (f is not None and s is not None) else None for f, s in zip(ef, es)]
    valid = [x for x in dif if x is not None]
    dea_valid = ema(valid, signal)
    dea: list[float | None] = [None] * (len(dif) - len(valid)) + dea_valid
    hist = [(d - e) * 2 if (d is not None and e is not None) else None for d, e in zip(dif, dea)]
    return {"dif": dif, "dea": dea, "hist": hist}


def rsi(closes: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = sum(gains[:n]) / n
    al = sum(losses[:n]) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
        out[i + 1] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def kdj(bars: list[dict], n: int = 9, m1: int = 3, m2: int = 3) -> dict:
    k_vals: list[float | None] = [None] * len(bars)
    d_vals: list[float | None] = [None] * len(bars)
    j_vals: list[float | None] = [None] * len(bars)
    k, d = 50.0, 50.0
    for i in range(len(bars)):
        if i < n - 1:
            continue
        window = bars[i - n + 1 : i + 1]
        hi = max(b["high"] for b in window)
        lo = min(b["low"] for b in window)
        rsv = 50.0 if hi == lo else (bars[i]["close"] - lo) / (hi - lo) * 100
        k = (m1 - 1) / m1 * k + 1 / m1 * rsv
        d = (m2 - 1) / m2 * d + 1 / m2 * k
        k_vals[i], d_vals[i], j_vals[i] = k, d, 3 * k - 2 * d
    return {"k": k_vals, "d": d_vals, "j": j_vals}


def boll(closes: list[float], n: int = 20, k: float = 2.0) -> dict:
    mid = sma(closes, n)
    up: list[float | None] = []
    low: list[float | None] = []
    for i in range(len(closes)):
        if mid[i] is None:
            up.append(None)
            low.append(None)
            continue
        seg = closes[i - n + 1 : i + 1]
        m = mid[i]
        std = math.sqrt(sum((x - m) ** 2 for x in seg) / n)
        up.append(m + k * std)
        low.append(m - k * std)
    return {"mid": mid, "upper": up, "lower": low}


def atr(bars: list[dict], n: int = 14) -> list[float | None]:
    tr = []
    for i, b in enumerate(bars):
        if i == 0:
            tr.append(b["high"] - b["low"])
        else:
            pc = bars[i - 1]["close"]
            tr.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    return sma(tr, n)


def adx(bars: list[dict], n: int = 14) -> dict:
    plus_dm, minus_dm, tr = [], [], []
    for i, b in enumerate(bars):
        if i == 0:
            plus_dm.append(0.0)
            minus_dm.append(0.0)
            tr.append(b["high"] - b["low"])
            continue
        up = b["high"] - bars[i - 1]["high"]
        dn = bars[i - 1]["low"] - b["low"]
        plus_dm.append(up if up > dn and up > 0 else 0.0)
        minus_dm.append(dn if dn > up and dn > 0 else 0.0)
        pc = bars[i - 1]["close"]
        tr.append(max(b["high"] - b["low"], abs(b["high"] - pc), abs(b["low"] - pc)))
    atr_n = sma(tr, n)
    pdi = [None if (atr_n[i] is None or atr_n[i] == 0) else 100 * sma(plus_dm, n)[i] / atr_n[i] for i in range(len(bars))]
    mdi = [None if (atr_n[i] is None or atr_n[i] == 0) else 100 * sma(minus_dm, n)[i] / atr_n[i] for i in range(len(bars))]
    dx = [
        None if (pdi[i] is None or mdi[i] is None or (pdi[i] + mdi[i]) == 0)
        else 100 * abs(pdi[i] - mdi[i]) / (pdi[i] + mdi[i])
        for i in range(len(bars))
    ]
    dx_valid = [x for x in dx if x is not None]
    adx_valid = sma(dx_valid, n)
    adx_series: list[float | None] = [None] * (len(dx) - len(dx_valid)) + adx_valid
    return {"pdi": pdi, "mdi": mdi, "adx": adx_series}


def obv(bars: list[dict]) -> list[float]:
    out = [0.0]
    for i in range(1, len(bars)):
        if bars[i]["close"] > bars[i - 1]["close"]:
            out.append(out[-1] + bars[i]["volume"])
        elif bars[i]["close"] < bars[i - 1]["close"]:
            out.append(out[-1] - bars[i]["volume"])
        else:
            out.append(out[-1])
    return out


def _last(series: list[float | None], offset: int = 0) -> float | None:
    if not series:
        return None
    idx = len(series) - 1 - offset
    if idx < 0:
        return None
    return series[idx]


def _percentile(sorted_vals: list[float], v: float) -> float:
    if not sorted_vals:
        return 50.0
    below = sum(1 for x in sorted_vals if x < v)
    return 100.0 * below / len(sorted_vals)


def _piecewise(v: float | None, points: list[tuple[float, float]]) -> float | None:
    """分段线性映射：points 按阈值升序，返回对应分值。"""
    if v is None:
        return None
    if v <= points[0][0]:
        return points[0][1]
    for (t0, s0), (t1, s1) in zip(points, points[1:]):
        if v <= t1:
            return s0 + (s1 - s0) * (v - t0) / (t1 - t0)
    return points[-1][1]


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def risk_metrics(bars: list[dict]) -> dict:
    closes = [b["close"] for b in bars]
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]
    recent = rets[-252:] if rets else []
    if not recent:
        return {"available": False}
    mean = sum(recent) / len(recent)
    std = math.sqrt(sum((r - mean) ** 2 for r in recent) / max(len(recent) - 1, 1))
    vol = std * math.sqrt(252) * 100
    peak = -1e18
    max_dd = 0.0
    for c in closes[-252:]:
        peak = max(peak, c)
        dd = (c / peak - 1) * 100 if peak > 0 else 0.0
        max_dd = min(max_dd, dd)
    sorted_rets = sorted(recent)
    var95 = sorted_rets[max(0, int(0.05 * len(sorted_rets)))] * 100
    tail = [r for r in sorted_rets if r <= var95 / 100]
    cvar95 = (sum(tail) / len(tail) * 100) if tail else var95
    atr14 = _last(atr(bars, 14))
    atr_pct = (atr14 / closes[-1] * 100) if (atr14 and closes[-1]) else None
    hi52 = max(closes[-252:])
    lo52 = min(closes[-252:])
    pos52 = (closes[-1] - lo52) / (hi52 - lo52) * 100 if hi52 > lo52 else None
    return {
        "available": True,
        "annual_vol_pct": round(vol, 2),
        "max_drawdown_1y_pct": round(max_dd, 2),
        "var95_daily_pct": round(var95, 2),
        "cvar95_daily_pct": round(cvar95, 2),
        "atr14": round(atr14, 4) if atr14 else None,
        "atr_pct": round(atr_pct, 2) if atr_pct else None,
        "price_pos_52w_pct": round(pos52, 1) if pos52 is not None else None,
        "sample_days": len(recent),
    }


def technical_signals(bars: list[dict], quote: dict) -> dict:
    closes = [b["close"] for b in bars]
    n = len(closes)
    ma5, ma20, ma80 = sma(closes, 5), sma(closes, 20), sma(closes, 80)
    e20, e80 = ema(closes, 20), ema(closes, 80)
    m = macd(closes)
    r14 = rsi(closes, 14)
    k = kdj(bars)
    b = boll(closes, 20)
    a = adx(bars, 14)
    o = obv(bars)
    atr14 = _last(atr(bars, 14))

    c = closes[-1]
    e20v, e80v = _last(e20), _last(e80)
    adxv, rsi_v = _last(a["adx"]), _last(r14)
    vol_ratio = quote.get("volume_ratio")
    boll_up, boll_low = _last(b["upper"]), _last(b["lower"])

    # 趋势维：EMA20/80 方向 + ADX 强度（趋势优先）
    if e20v is not None and e80v is not None:
        if e20v > e80v * 1.005 and c > e20v:
            trend_sig = 1
        elif e20v < e80v * 0.995 and c < e20v:
            trend_sig = -1
        else:
            trend_sig = 0
    else:
        trend_sig = 0
    trend_strength = "强" if (adxv or 0) >= THRESHOLDS["adx_trend"] else "弱/震荡"

    # 均值回归维：RSI 30/70 + 布林带位置
    mr_sig = 0
    if rsi_v is not None:
        if rsi_v <= THRESHOLDS["rsi_oversold"]:
            mr_sig += 1
        elif rsi_v >= THRESHOLDS["rsi_overbought"]:
            mr_sig -= 1
    if boll_low and c <= boll_low * 1.01:
        mr_sig += 1
    if boll_up and c >= boll_up * 0.99:
        mr_sig -= 1
    mr_sig = max(-1, min(1, mr_sig))

    # 量价维：OBV 20 日斜率 + 量比
    obv_slope = (o[-1] - o[-21]) / 20 if len(o) >= 21 else None
    vp_sig = 0
    if obv_slope is not None:
        if obv_slope > 0 and (vol_ratio or 1) >= 1:
            vp_sig = 1
        elif obv_slope < 0 and (vol_ratio or 1) < 0.8:
            vp_sig = -1

    dims = [
        {"name": "趋势维", "signal": trend_sig, "detail": f"EMA20/80 {'多头' if trend_sig > 0 else '空头' if trend_sig < 0 else '缠绕'}，ADX={adxv:.1f}（{trend_strength}）" if adxv is not None else "数据不足"},
        {"name": "均值回归维", "signal": mr_sig, "detail": f"RSI14={rsi_v:.1f}，布林位置 {'下轨附近' if boll_low and c <= boll_low*1.01 else '上轨附近' if boll_up and c >= boll_up*0.99 else '中轨区间'}" if rsi_v is not None else "数据不足"},
        {"name": "量价维", "signal": vp_sig, "detail": f"OBV20日斜率 {'上行' if (obv_slope or 0) > 0 else '下行'}，量比={vol_ratio:.2f}" if (obv_slope is not None and vol_ratio is not None) else "量比或OBV数据不足"},
    ]
    tech_score = _clamp(50 + 50 * (0.5 * trend_sig + 0.2 * mr_sig + 0.3 * vp_sig))
    return {
        "available": True,
        "score": round(tech_score, 1),
        "dimensions": dims,
        "values": {
            "ma5": _last(ma5), "ma20": _last(ma20), "ma80": _last(ma80),
            "ema20": e20v, "ema80": e80v,
            "dif": _last(m["dif"]), "dea": _last(m["dea"]), "macd_hist": _last(m["hist"]),
            "rsi14": rsi_v, "kdj_k": _last(k["k"]), "kdj_d": _last(k["d"]), "kdj_j": _last(k["j"]),
            "boll_upper": boll_up, "boll_mid": _last(b["mid"]), "boll_lower": boll_low,
            "adx14": adxv, "pdi": _last(a["pdi"]), "mdi": _last(a["mdi"]),
            "atr14": atr14, "obv_slope_20": obv_slope,
        },
        "series": {"dates": [x["date"] for x in bars], "ma5": ma5, "ma20": ma20, "ma80": ma80, **m, "rsi14": r14, **k, **b, "adx14": a["adx"]},
        "coverage": "完整（基于日线前复权 OHLCV）",
    }


def flow_signals(flow: list[dict], kline: list[dict]) -> dict:
    if not flow:
        return {"available": False, "score": None, "signal": 0, "detail": "资金流数据源未覆盖"}
    recent = flow[-20:]
    recent_main = sum(x["main_net"] for x in recent)
    recent_amt = sum(x["amount"] for x in kline[-len(recent):])
    ratio_20 = recent_main / recent_amt * 100 if recent_amt > 0 else None
    f5 = flow[-5:]
    main_5 = sum(x["main_net"] for x in f5)
    amt_5 = sum(x["amount"] for x in kline[-len(f5):])
    ratio_5 = main_5 / amt_5 * 100 if amt_5 > 0 else None
    thr = THRESHOLDS["flow_material_pct"]
    sig = 0
    if ratio_5 is not None:
        if ratio_5 >= thr:
            sig = 1
        elif ratio_5 <= -thr:
            sig = -1
    score = _clamp(50 + 50 * (0.6 * sig + 0.4 * (1 if (ratio_20 or 0) > 0 else -1 if (ratio_20 or 0) < 0 else 0)))
    return {
        "available": True,
        "signal": sig,
        "score": round(score, 1),
        "main_net_5d": main_5,
        "main_net_20d": recent_main,
        "main_ratio_5d_pct": round(ratio_5, 3) if ratio_5 is not None else None,
        "main_ratio_20d_pct": round(ratio_20, 3) if ratio_20 is not None else None,
        "detail": f"主力5日净{'流入' if main_5 >= 0 else '流出'} {abs(main_5)/1e8:.2f}亿（占成交额 {ratio_5:.2f}%）" if ratio_5 is not None else "成交额缺失，无法计算资金占比",
        "series": [{"date": x["date"], "main_net": x["main_net"]} for x in flow[-20:]],
        "coverage": "东方财富资金流向（主力净额口径）",
    }


def fundamental_signals(quote: dict, financials: list[dict]) -> dict:
    parts = []
    # 成长性（A股财报或行情字段中的同比）
    rev_yoy = quote.get("revenue_yoy_pct")
    np_yoy = quote.get("net_profit_yoy_pct")
    if financials:
        latest = financials[0]
        rev_yoy = latest.get("revenue_yoy_pct") if latest.get("revenue_yoy_pct") is not None else rev_yoy
        np_yoy = latest.get("net_profit_yoy_pct") if latest.get("net_profit_yoy_pct") is not None else np_yoy
    growth = None
    g_vals = [x for x in (_piecewise(rev_yoy, [(-20, 25), (0, 45), (10, 65), (25, 85), (50, 95)]),
                          _piecewise(np_yoy, [(-20, 25), (0, 45), (10, 65), (25, 85), (50, 95)])) if x is not None]
    if g_vals:
        growth = sum(g_vals) / len(g_vals)
        parts.append(("成长性", growth))
    roe = quote.get("roe_pct")
    if roe is None and financials:
        roe = financials[0].get("roe_pct")
    roe_score = _piecewise(roe, [(-5, 20), (0, 40), (5, 55), (10, 70), (15, 85), (25, 95)])
    if roe_score is not None:
        parts.append(("盈利能力ROE", roe_score))
    gm = quote.get("gross_margin_pct")
    gm_score = _piecewise(gm, [(5, 35), (15, 50), (30, 65), (45, 80), (70, 90)])
    if gm_score is not None:
        parts.append(("毛利率", gm_score))
    if not parts:
        return {"available": False, "score": None, "parts": [], "missing": ["营收/净利同比", "ROE", "毛利率"], "detail": "基本面数据源未覆盖"}
    score = sum(p[1] for p in parts) / len(parts)
    missing = []
    if growth is None:
        missing.append("营收/净利同比")
    if roe_score is None:
        missing.append("ROE")
    if gm_score is None:
        missing.append("毛利率")
    return {
        "available": True,
        "score": round(score, 1),
        "parts": [{"name": k, "score": round(v, 1)} for k, v in parts],
        "coverage_items": len(parts),
        "total_items": 3,
        "latest_report": financials[0]["report_date"] if financials else None,
        "missing": missing,
        "detail": "A股财报 + 行情估值字段" if quote["market"] == "CN" else "仅行情接口提供的 ROE 字段；成长与毛利未覆盖",
    }


def valuation_signals(quote: dict, val_history: list[dict]) -> dict:
    parts: list[tuple[str, float]] = []
    pe = quote.get("pe_ttm")
    pb = quote.get("pb")
    pe_hist = [x["pe_ttm"] for x in val_history if x.get("pe_ttm") is not None]
    pct = None
    if pe and pe_hist:
        pct = _percentile(sorted(pe_hist), pe)
        pct_score = _piecewise(pct, [(0, 90), (30, 80), (50, 60), (70, 40), (100, 25)])
        parts.append(("近8年PE分位", pct_score))
    pe_score = _piecewise(pe, [(5, 85), (15, 80), (25, 65), (40, 45), (60, 30), (100, 20)])
    if pe_score is not None:
        parts.append(("PE TTM横截面", pe_score))
    pb_score = _piecewise(pb, [(0.5, 85), (1.5, 75), (3, 65), (6, 45), (10, 30), (20, 20)])
    if pb_score is not None:
        parts.append(("PB横截面", pb_score))
    if not parts:
        return {"available": False, "score": None, "detail": "估值数据源未覆盖（PE/PB 缺失）"}
    score = sum(p[1] for p in parts) / len(parts)
    # 近 8 年 PE_TTM 均值与样本标准差（用于均值 ±1σ 水平带）
    pe_band = None
    if len(pe_hist) >= 2:
        mean = sum(pe_hist) / len(pe_hist)
        std = math.sqrt(sum((v - mean) ** 2 for v in pe_hist) / (len(pe_hist) - 1))
        pe_band = {
            "window": "近8年",
            "sample_days": len(pe_hist),
            "mean": round(mean, 2),
            "std": round(std, 2),
            "mean_plus_1sd": round(mean + std, 2),
            "mean_minus_1sd": round(max(mean - std, 0), 2),
            "current_z": round((pe - mean) / std, 2) if (pe and std > 0) else None,
        }
    return {
        "available": True,
        "score": round(score, 1),
        "parts": [{"name": k, "score": round(v, 1)} for k, v in parts],
        "pe_percentile_3y": round(pct, 1) if pct is not None else None,
        "pe_hist_count": len(pe_hist),
        "percentile_available": pct is not None,
        "pe_band": pe_band,
        "detail": f"PE TTM 处于近8年 {pct:.1f}% 分位" if pct is not None else "港美股暂无历史估值分位，仅横截面参考",
    }


def _mean_std(values: list[float]) -> dict | None:
    """样本均值与样本标准差（n-1），派生 ±1σ 水平带。"""
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return None
    mean = sum(vals) / len(vals)
    std = math.sqrt(sum((v - mean) ** 2 for v in vals) / (len(vals) - 1))
    return {
        "sample_count": len(vals),
        "mean": round(mean, 2),
        "std": round(std, 2),
        "mean_minus_1sd": round(max(mean - std, 0), 2),
        "mean_plus_1sd": round(mean + std, 2),
    }


def dividend_yield_series(val_history: list[dict], dividends: list[dict]) -> list[dict]:
    """按估值历史每个交易日计算近 12 个月累计税前股息率（%）。"""
    if not val_history:
        return []
    divs = sorted((d for d in dividends if d.get("pretax_per_share")), key=lambda x: x["ex_dividend_date"])
    out = []
    for row in val_history:
        date = row["date"]
        close = row.get("close")
        if not close or close <= 0:
            out.append({"date": date, "dividend_yield": None})
            continue
        cutoff = (dt.date.fromisoformat(date) - dt.timedelta(days=365)).isoformat()
        dps = sum(d["pretax_per_share"] for d in divs if cutoff <= d["ex_dividend_date"] <= date)
        out.append({"date": date, "dividend_yield": round(dps / close * 100, 3)})
    return out


def valuation_bands(val_history: list[dict], div_series: list[dict]) -> dict:
    """PE TTM / PS TTM / PB MRQ / 股息率 四条 8 年序列的均值 ±1σ 带。"""
    sources = {
        "pe_ttm": [x.get("pe_ttm") for x in val_history],
        "ps_ttm": [x.get("ps_ttm") for x in val_history],
        "pb": [x.get("pb") for x in val_history],
        "dividend_yield": [x.get("dividend_yield") for x in div_series],
    }
    out = {}
    for key, vals in sources.items():
        band = _mean_std(vals)
        if band:
            cur = vals[-1] if vals else None
            band["window"] = "近8年"
            band["current"] = round(cur, 2) if cur is not None else None
            band["current_z"] = round((cur - band["mean"]) / band["std"], 2) if (cur is not None and band["std"] > 0) else None
        out[key] = band
    return out


def performance_mcap_series(quarterly_fin: list[dict], val_history: list[dict]) -> list[dict]:
    """周线总市值与单季结算业绩对齐到同一周时间轴（年份从小到大）。

    市值按每个自然周最后一个交易日采样（周线结算）；业绩按财报单季结算，
    落到报告日所在周或之后首个周线点，避免提前计入尚未进入周轴的报告期。
    """
    if not val_history:
        return []
    weeks: dict[tuple[int, int], dict] = {}
    for row in val_history:
        if not row.get("market_cap") or not row.get("date"):
            continue
        d = dt.date.fromisoformat(row["date"])
        iso = d.isocalendar()
        weeks[(iso[0], iso[1])] = row
    axis = [weeks[k] for k in sorted(weeks)]
    if not axis:
        return []
    out = [
        {
            "date": x["date"],
            "market_cap": x["market_cap"],
            "report_date": None,
            "period_label": None,
            "revenue": None,
            "net_profit": None,
            "deduct_net_profit": None,
            "net_margin_pct": None,
            "gross_margin_pct": None,
        }
        for x in axis
    ]
    dates = [x["date"] for x in out]
    for f in sorted(quarterly_fin or [], key=lambda x: x["report_date"]):
        rd = f["report_date"]
        lo, hi = 0, len(dates)
        while lo < hi:
            mid = (lo + hi) // 2
            if dates[mid] < rd:
                lo = mid + 1
            else:
                hi = mid
        if lo >= len(dates):
            continue
        out[lo].update(
            {
                "report_date": rd,
                "period_label": f.get("period_label"),
                "revenue": f.get("revenue"),
                "net_profit": f.get("net_profit"),
                "deduct_net_profit": f.get("deduct_net_profit"),
                "net_margin_pct": f.get("net_margin_pct"),
                "gross_margin_pct": f.get("gross_margin_pct"),
            }
        )
    return out


def cash_flow_summary(rows: list[dict], meta: dict | None = None) -> dict:
    meta = meta or {}
    annual = [r for r in rows if r.get("is_annual") or str(r.get("report_date") or "").endswith("-12-31")][:8]
    return {
        "available": bool(annual),
        "unit": "元",
        "currency_name": meta.get("currency_name") or "人民币",
        "fiscal_label": bool(meta.get("fiscal_label")),
        "source": meta.get("source") or "东方财富现金流量表（RPT_DMSK_FN_CASHFLOW，A股年报累计口径）",
        "methodology": meta.get("methodology") or "近 8 个完整披露年度（12-31 年报累计数），非季度窗口拼接",
        "periods": annual,
    }


# 完整资产负债表科目映射：(显示名, 东财字段名或候选列表, 层级)
# 层级：0=普通明细项（进构成图）；1=小计（不进图，加粗）；2=总计（不进图，高亮）；9=其中项/备查项（不进图防重复）
ASSET_SPEC = [
    ("货币资金", "MONETARYFUNDS", 0),
    ("其中：客户资金存款", "CUSTOMER_DEPOSIT", 9),
    ("结算备付金", "SETTLE_EXCESS_RESERVE", 0),
    ("其中：客户备付金", "CUSTOMER_EXCESS_RESERVE", 9),
    ("现金及存放中央银行款项", "CASH_DEPOSIT_PBC", 0),
    ("存放同业款项", "DEPOSIT_INTERBANK", 0),
    ("拆出资金", "LEND_FUND", 0),
    ("融出资金", "FIN_FUND", 0),
    ("交易性金融资产", ["TRADE_FINASSET", "TRADE_FINASSET_NOTFVTPL", "FVTPL_FINASSET"], 0),
    ("指定以公允价值计量金融资产", "APPOINT_FVTPL_FINASSET", 0),
    ("衍生金融资产", "DERIVE_FINASSET", 0),
    ("应收票据", "NOTE_RECE", 0),
    ("应收账款", "ACCOUNTS_RECE", 0),
    ("应收款项融资", "FINANCE_RECE", 0),
    ("预付款项", "PREPAYMENT", 0),
    ("其他应收款", ["TOTAL_OTHER_RECE", "OTHER_RECE"], 0),
    ("买入返售金融资产", "BUY_RESALE_FINASSET", 0),
    ("存货", "INVENTORY", 0),
    ("合同资产", "CONTRACT_ASSET", 0),
    ("持有待售资产", ["DIV_HOLDSALE_ASSET", "HOLDSALE_ASSET"], 0),
    ("一年内到期的非流动资产", "NONCURRENT_ASSET_1YEAR", 0),
    ("其他流动资产", "OTHER_CURRENT_ASSET", 0),
    ("流动资产合计", "TOTAL_CURRENT_ASSETS", 1),
    ("发放贷款及垫款", "LOAN_ADVANCE", 0),
    ("债权投资", ["CREDITOR_INVEST", "AMORTIZE_COST_FINASSET"], 0),
    ("其他债权投资", ["OTHER_CREDITOR_INVEST", "FVTOCI_FINASSET"], 0),
    ("可供出售金融资产", "AVAILABLE_SALE_FINASSET", 0),
    ("持有至到期投资", "HOLD_MATURITY_INVEST", 0),
    ("长期应收款", "LONG_RECE", 0),
    ("长期股权投资", "LONG_EQUITY_INVEST", 0),
    ("其他权益工具投资", "OTHER_EQUITY_INVEST", 0),
    ("其他非流动金融资产", "OTHER_NONCURRENT_FINASSET", 0),
    ("投资性房地产", "INVEST_REALESTATE", 0),
    ("固定资产", "FIXED_ASSET", 0),
    ("在建工程", "CIP", 0),
    ("生产性生物资产", "PRODUCTIVE_BIOLOGY_ASSET", 0),
    ("油气资产", "OIL_GAS_ASSET", 0),
    ("使用权资产", "USERIGHT_ASSET", 0),
    ("无形资产", "INTANGIBLE_ASSET", 0),
    ("开发支出", "DEVELOP_EXPENSE", 0),
    ("商誉", "GOODWILL", 0),
    ("长期待摊费用", "LONG_PREPAID_EXPENSE", 0),
    ("递延所得税资产", "DEFER_TAX_ASSET", 0),
    ("其他非流动资产", "OTHER_NONCURRENT_ASSET", 0),
    ("非流动资产合计", "TOTAL_NONCURRENT_ASSETS", 1),
    ("其他资产", "OTHER_ASSET", 0),
    ("资产合计", "TOTAL_ASSETS", 2),
]

LIAB_SPEC = [
    ("短期借款", "SHORT_LOAN", 0),
    ("向中央银行借款", "LOAN_PBC", 0),
    ("拆入资金", "BORROW_FUND", 0),
    ("交易性金融负债", ["TRADE_FINLIAB", "TRADE_FINLIAB_NOTFVTPL", "FVTPL_FINLIAB"], 0),
    ("衍生金融负债", "DERIVE_FINLIAB", 0),
    ("应付票据", "NOTE_PAYABLE", 0),
    ("应付账款", "ACCOUNTS_PAYABLE", 0),
    ("预收款项", "ADVANCE_RECEIVABLES", 0),
    ("合同负债", "CONTRACT_LIAB", 0),
    ("应付职工薪酬", "STAFF_SALARY_PAYABLE", 0),
    ("应交税费", "TAX_PAYABLE", 0),
    ("其他应付款", ["TOTAL_OTHER_PAYABLE", "OTHER_PAYABLE"], 0),
    ("卖出回购金融资产款", "SELL_REPO_FINASSET", 0),
    ("吸收存款及同业存放", "ACCEPT_DEPOSIT", 0),
    ("代理买卖证券款", "AGENT_TRADE_SECURITY", 0),
    ("代理承销证券款", "AGENT_UNDERWRITE_SECURITY", 0),
    ("应付利息", "INTEREST_PAYABLE", 0),
    ("应付股利", "DIVIDEND_PAYABLE", 0),
    ("应付手续费及佣金", "FEE_COMMISSION_PAYABLE", 0),
    ("持有待售负债", ["DIV_HOLDSALE_LIAB", "HOLDSALE_LIAB"], 0),
    ("一年内到期的非流动负债", "NONCURRENT_LIAB_1YEAR", 0),
    ("其他流动负债", "OTHER_CURRENT_LIAB", 0),
    ("流动负债合计", "TOTAL_CURRENT_LIAB", 1),
    ("长期借款", "LONG_LOAN", 0),
    ("应付债券", "BOND_PAYABLE", 0),
    ("其中：优先股", "PREFERRED_SHARES_PAYBALE", 9),
    ("其中：永续债", "PERPETUAL_BOND_PAYBALE", 9),
    ("租赁负债", "LEASE_LIAB", 0),
    ("长期应付款", "LONG_PAYABLE", 0),
    ("长期应付职工薪酬", "LONG_STAFFSALARY_PAYABLE", 0),
    ("预计负债", "PREDICT_LIAB", 0),
    ("递延收益", ["DEFER_INCOME", "DEFER_INCOME_1YEAR"], 0),
    ("递延所得税负债", "DEFER_TAX_LIAB", 0),
    ("其他非流动负债", "OTHER_NONCURRENT_LIAB", 0),
    ("非流动负债合计", "TOTAL_NONCURRENT_LIAB", 1),
    ("其他负债", "OTHER_LIAB", 0),
    ("负债合计", "TOTAL_LIABILITIES", 2),
]

EQUITY_SPEC = [
    ("实收资本（或股本）", "SHARE_CAPITAL", 0),
    ("其他权益工具", "OTHER_EQUITY_TOOL", 0),
    ("其中：优先股", "PREFERRED_SHARES", 9),
    ("其中：永续债", "PERPETUAL_BOND", 9),
    ("资本公积", "CAPITAL_RESERVE", 0),
    ("减：库存股", "TREASURY_SHARES", 0),
    ("其他综合收益", "OTHER_COMPRE_INCOME", 0),
    ("专项储备", "SPECIAL_RESERVE", 0),
    ("盈余公积", "SURPLUS_RESERVE", 0),
    ("一般风险准备", "GENERAL_RISK_RESERVE", 0),
    ("未分配利润", "UNASSIGN_RPOFIT", 0),
    ("归属于母公司股东权益合计", "TOTAL_PARENT_EQUITY", 1),
    ("少数股东权益", "MINORITY_EQUITY", 0),
    ("所有者权益合计（含少数股东权益）", "TOTAL_EQUITY", 2),
]


def _bs_pick(fields: dict, key_or_keys) -> float | None:
    keys = key_or_keys if isinstance(key_or_keys, list) else [key_or_keys]
    fallback = None
    for k in keys:
        v = fields.get(k)
        if v is not None and v != 0:
            return v
        if fallback is None and v is not None:
            fallback = v
    return fallback


def _build_detail_items(spec: list, fields: dict, base_total: float | None) -> list[dict]:
    items = []
    for name, key, level in spec:
        v = _bs_pick(fields, key)
        if v is None or v == 0:
            continue
        items.append({
            "name": name,
            "value": v,
            "level": level,
            "share_pct": round(v / base_total * 100, 2) if (base_total and v >= 0) else None,
        })
    # 应收票据及应收账款 / 应付票据及应付账款：仅在未单独披露票据与账款明细时采用合并列示字段
    return items


def _apply_combined_note_items(items: list[dict], fields: dict, combined_key: str, label: str,
                               first_key: str, base_total: float | None) -> list[dict]:
    if first_key in ("NOTE_RECE", "NOTE_PAYABLE"):
        has_separate = any(it["name"] in ("应收票据", "应收账款") for it in items)
    else:
        has_separate = any(it["name"] in ("应付票据", "应付账款") for it in items)
    if has_separate:
        return items
    v = fields.get(combined_key)
    if v is None or v == 0:
        return items
    entry = {
        "name": label, "value": v, "level": 0,
        "share_pct": round(v / base_total * 100, 2) if (base_total and v >= 0) else None,
    }
    out = []
    inserted = False
    anchor = "预付款项" if first_key == "NOTE_RECE" else "预收款项"
    for it in items:
        if not inserted and it["name"] in (anchor, "其他应收款", "合同负债"):
            out.append(entry)
            inserted = True
        out.append(it)
    if not inserted:
        out.insert(0, entry)
    return out


# 构成柱状图专用「合并同类项」规则：顺序匹配首个命中桶，未命中进最后的「其他」桶，最多 8 组
_ASSET_CHART_GROUPS: list[tuple[str, list[str]]] = [
    ("货币资金及存放款项", ["货币资金", "现金及存放中央银行", "结算备付金", "存放同业"]),
    ("金融投资及债券资产", ["交易性金融资产", "衍生金融资产", "债权投资", "其他债权投资",
                        "其他权益工具投资", "其他非流动金融资产", "公允价值计量金融资产", "发放贷款及垫款", "短期投资", "长期投资", "其他投资", "有价证券", "指定以公允价值", "按公允价值", "贷款及垫款", "客户贷款"]),
    ("应收票据账款及预付", ["应收票据", "应收账款", "应收款项融资", "预付款项", "其他应收款", "长期应收款", "应收利息", "应收保费", "应收分保", "应收帐款", "预付按金", "预付款按金", "应收", "预付"]),
    ("存货与合同资产", ["存货", "合同资产", "持有待售资产"]),
    ("固定及在建等长期资产", ["固定资产", "在建工程", "工程物资", "使用权资产", "使用权", "油气资产", "生产性生物资产", "固定资产清理", "物业厂房及设备", "物业、厂房及设备", "物业及设备", "厂房及设备", "投资性房地产"]),
    ("无形、商誉及长期待摊", ["无形资产", "商誉", "开发支出", "长期待摊费用", "递延所得税资产", "递延税项"]),
    ("同业拆借及融出买入", ["融出资金", "拆出资金", "买入返售", "存出保证金"]),
]
_LIAB_CHART_GROUPS: list[tuple[str, list[str]]] = [
    ("借款、债券及交易性负债", ["短期借款", "长期借款", "应付债券", "应付短期债券", "一年内到期的非流动负债", "交易性金融负债", "衍生金融负债", "短期贷款", "长期贷款", "借款", "贷款", "公司债券", "租赁负债", "短期债务", "长期债务", "长期负债", "有息负债", "计息负债"]),
    ("同业负债与客户资金", ["吸收存款", "同业存放", "存放款项", "拆入资金", "卖出回购", "代理买卖证券款", "代理承销证券款", "其他金融机构存放"]),
    ("应付票据及应付账款", ["应付票据", "应付账款", "应付帐款"]),
    ("合同负债与预收款项", ["合同负债", "预收款项", "递延收入"]),
    ("应付薪酬、税费及股利", ["应付职工薪酬", "应交税费", "应付股利", "应付利息", "应付税项", "应付税款", "递延税项负债", "所得税"]),
    ("保险合同准备金", ["保险合同准备金", "未到期责任准备金", "未决赔款准备金", "寿险责任准备金", "长期健康险责任准备金", "责任准备金"]),
    ("其他应付款项", ["其他应付款", "其他应付", "应计费用", "拨备"]),
]


def _chart_items(items: list[dict], total: float | None, side: str = "asset") -> list[dict]:
    """将 level=0 明细科目合并同类项为不超过 8 个分组（仅排除合计/小计/其中项，不做总额倒算）。"""
    rules = _ASSET_CHART_GROUPS if side == "asset" else _LIAB_CHART_GROUPS
    other_name = "其他资产（合并）" if side == "asset" else "其他负债（合并）"
    groups: dict[str, dict] = {}
    for x in items:
        if x.get("level") != 0 or x.get("value") in (None, 0):
            continue
        name = x["name"]
        target = other_name
        for gname, kws in rules:
            if any(kw in name for kw in kws):
                target = gname
                break
        g = groups.setdefault(target, {"name": target, "value": 0.0, "members": []})
        g["value"] += x["value"]
        g["members"].append(name)
    arr = sorted(groups.values(), key=lambda g: abs(g["value"]), reverse=True)
    return [{
        "name": g["name"],
        "value": g["value"],
        "share_pct": round(g["value"] / total * 100, 2) if (total and g["value"] >= 0) else None,
        "members": g["members"],
        "member_count": len(g["members"]),
    } for g in arr]


def balance_sheet_summary(rows: list[dict]) -> dict:
    """完整资产负债表：按资产 / 负债 / 所有者权益详细科目列示，并提供去合计的构成图数据。

    优先使用完整报表（通用 GBALANCE / 银行 BBALANCE / 证券 SBALANCE / 保险 IBALANCE）的 fields 明细，
    仅列示报告期披露的非零科目；无 fields 时回退摘要主要科目。
    """
    periods = []
    detailed = False
    org_label = "通用企业"
    report_name = "RPT_F10_FINANCE_GBALANCE"
    for r in rows:
        ta, tl, te = r.get("total_assets"), r.get("total_liabilities"), r.get("total_equity")
        fields = r.get("fields")
        org_label = r.get("org_label") or org_label
        report_name = r.get("report_name") or report_name
        di = r.get("detail_items")
        if di:
            detailed = True
            a_items = [dict(x) for x in di.get("assets") or []]
            l_items = [dict(x) for x in di.get("liab") or []]
            e_items = [dict(x) for x in di.get("equity") or []]
        elif fields:
            detailed = True
            a_items = _build_detail_items(ASSET_SPEC, fields, ta)
            a_items = _apply_combined_note_items(a_items, fields, "NOTE_ACCOUNTS_RECE", "应收票据及应收账款", "NOTE_RECE", ta)
            l_items = _build_detail_items(LIAB_SPEC, fields, tl)
            l_items = _apply_combined_note_items(l_items, fields, "NOTE_ACCOUNTS_PAYABLE", "应付票据及应付账款", "NOTE_PAYABLE", tl)
            e_items = _build_detail_items(EQUITY_SPEC, fields, te)
        else:
            a_items = [
                {"name": n, "value": r.get(k), "level": 0}
                for n, k in [("货币资金", "cash"), ("应收账款", "accounts_rece"), ("存货", "inventory"), ("固定资产", "fixed_asset")]
                if r.get(k) is not None
            ]
            a_items.append({"name": "资产合计", "value": ta, "level": 2})
            l_items = [
                {"name": n, "value": r.get(k), "level": 0}
                for n, k in [("应付账款", "accounts_payable"), ("预收款项", "advance_receivables"), ("短期借款", "short_loan")]
                if r.get(k) is not None
            ]
            l_items.append({"name": "负债合计", "value": tl, "level": 2})
            e_items = [{"name": "所有者权益合计（含少数股东权益）", "value": te, "level": 2}]

        # 明细表占比统一为「占总资产比重」，便于两侧结构对照
        for it in a_items + l_items + e_items:
            it["share_pct"] = round(it["value"] / ta * 100, 2) if (ta and it.get("value") is not None and it["value"] >= 0) else None

        total_le = (tl or 0) + (te or 0) if (tl is not None or te is not None) else None
        dar = r.get("debt_asset_ratio_pct")
        if dar is None and ta and tl is not None:
            dar = tl / ta * 100
        tca, tcl = r.get("total_current_assets"), r.get("total_current_liab")
        cr = r.get("current_ratio")
        if cr is None and tca is not None and tcl:
            cr = tca / tcl
        periods.append({
            "report_date": r["report_date"],
            "report_type": r.get("report_type") or "",
            "assets": {"total": ta, "items": a_items},
            "liabilities": {"total": tl, "items": l_items},
            "equity": {"total": te, "items": e_items},
            "total_le": total_le,
            "chart_assets": _chart_items(a_items, ta, "asset"),
            "chart_liab": _chart_items(l_items, tl, "liab"),
            "ratios": {
                "debt_asset_ratio_pct": round(dar, 2) if dar is not None else None,
                "current_ratio": cr,
                "equity_ratio_pct": round(te / ta * 100, 2) if (te is not None and ta) else None,
            },
            "has_missing_detail": False,
        })
    src = f"东方财富完整资产负债表（{report_name}，{org_label}）" if detailed else "东方财富摘要资产负债表（RPT_DMSK_FN_BALANCE）"
    note = (
        "明细取自完整资产负债表原表，按科目标准顺序仅列示报告期披露的非零科目（不设「其他合并项」倒算差额）；"
        "层级 1 为流动/非流动小计、层级 2 为报表总计，均直接引用原表数值；明细表占比 = 科目金额 ÷ 资产合计。"
        "下方构成柱状图已将普通明细科目按同类合并精简（每侧最多 8 组，如货币资金、金融投资、应收款项、借款融资等，未匹配项并入「其他」），"
        "不含小计、总计及「其中：」备查项，按合并后金额降序排列，避免重复计数；上方明细表仍保留全部原始披露科目。"
        if detailed else
        "完整明细接口暂不可用，已回退摘要资产负债表主要科目。"
    )
    return {
        "available": bool(periods),
        "detailed": detailed,
        "org_label": org_label,
        "region_label": next((r.get("region_label") for r in rows if r.get("region_label")), "A股"),
        "currency_name": next((r.get("currency_name") for r in rows if r.get("currency_name")), "人民币"),
        "unit": "元",
        "source": src,
        "merge_note": note,
        "periods": periods,
    }


def risk_signals(rm: dict) -> dict:
    if not rm.get("available"):
        return {"available": False, "score": None, "detail": "风险指标数据不足"}
    vol_penalty = _piecewise(rm["annual_vol_pct"], [(10, 0), (20, 10), (35, 25), (60, 40), (100, 50)]) or 0
    dd_penalty = _piecewise(abs(rm["max_drawdown_1y_pct"]), [(5, 0), (15, 10), (30, 25), (60, 40)]) or 0
    score = _clamp(100 - (vol_penalty + dd_penalty) * 1.2)
    return {
        "available": True,
        "score": round(score, 1),
        "metrics": rm,
        "detail": f"年化波动 {rm['annual_vol_pct']:.1f}%，近1年最大回撤 {rm['max_drawdown_1y_pct']:.1f}%",
    }


def composite_score(dims: dict[str, dict]) -> dict:
    avail = {k: v for k, v in dims.items() if v.get("available") and v.get("score") is not None}
    total_w = sum(WEIGHTS[k] for k in avail)
    if total_w <= 0:
        return {"score": None, "effective_weights": {}, "coverage": []}
    score = sum(WEIGHTS[k] * avail[k]["score"] for k in avail) / total_w
    eff = {k: round(WEIGHTS[k] / total_w, 3) for k in avail}
    return {
        "score": round(score, 1),
        "effective_weights": eff,
        "coverage": list(avail.keys()),
        "missing": [k for k in WEIGHTS if k not in avail],
    }


def build_analysis(
    quote: dict,
    kline: list[dict],
    flow: list[dict],
    financials: list[dict],
    val_history: list[dict],
    balance: list[dict] | None = None,
    financials_8y: list[dict] | None = None,
    dividends: list[dict] | None = None,
    cash_flow: list[dict] | None = None,
    quarterly_financials: list[dict] | None = None,
    cash_flow_meta: dict | None = None,
) -> dict:
    bars = kline  # 接口返回按日期升序（旧 -> 新）
    tech = technical_signals(bars, quote)
    fund = flow_signals(flow, bars)
    funda = fundamental_signals(quote, financials)
    val = valuation_signals(quote, val_history)
    div_series = dividend_yield_series(val_history, dividends or [])
    bands = valuation_bands(val_history, div_series)
    if bands.get("pe_ttm"):
        val["pe_band"] = bands["pe_ttm"]
    risk = risk_signals(risk_metrics(bars))
    comp = composite_score(
        {"fundamental": funda, "valuation": val, "technical": tech, "flow": fund, "risk": risk}
    )
    # 客观信号摘要（不做买卖判断）
    summary_bits = []
    for d in tech["dimensions"]:
        tag = "偏多" if d["signal"] > 0 else "偏空" if d["signal"] < 0 else "中性"
        summary_bits.append(f"{d['name']}{tag}")
    if fund["available"]:
        summary_bits.append("主力资金5日" + ("净流入" if fund["signal"] > 0 else "净流出" if fund["signal"] < 0 else "均衡"))
    return {
        "quote": quote,
        "composite": comp,
        "dimensions": {
            "fundamental": funda,
            "valuation": val,
            "technical": tech,
            "flow": fund,
            "risk": risk,
        },
        "summary": "；".join(summary_bits),
        "financials": financials,
        "financials_8y": financials_8y or [],
        "quarterly_financials": quarterly_financials or [],
        "performance_mcap": performance_mcap_series(quarterly_financials or [], val_history),
        "valuation_history": val_history,
        "dividend_yield_series": div_series,
        "valuation_bands": bands,
        "balance_sheet": balance_sheet_summary(balance or []),
        "cash_flow": cash_flow_summary(cash_flow or [], cash_flow_meta),
        "meta": {
            "source": "东方财富公开行情接口（行情/K线/资金流/财报/资产负债表/现金流量表/分红/历史估值）",
            "fetched_at": quote.get("fetched_at"),
            "kline_range": f"{bars[0]['date']} ~ {bars[-1]['date']}（{len(bars)} 个交易日，前复权）",
            "weights": WEIGHTS,
            "thresholds": THRESHOLDS,
            "disclaimer": "评分仅用于信息聚合与结构化展示，不构成投资建议。",
        },
    }


PE_BUCKETS = ["<15", "15-25", "25-40", "40-60", ">60", "亏损/无PE"]
PB_BUCKETS = ["<1", "1-3", "3-6", "6-10", ">10", "无PB"]


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def _pe_bucket(pe: float | None) -> str:
    if pe is None:
        return "亏损/无PE"
    if pe < 15:
        return "<15"
    if pe < 25:
        return "15-25"
    if pe < 40:
        return "25-40"
    if pe < 60:
        return "40-60"
    return ">60"


def _pb_bucket(pb: float | None) -> str:
    if pb is None:
        return "无PB"
    if pb < 1:
        return "<1"
    if pb < 3:
        return "1-3"
    if pb < 6:
        return "3-6"
    if pb < 10:
        return "6-10"
    return ">10"


def market_valuation_summary(raw: dict) -> dict:
    """把各市场大市值样本池聚合为可横向对比的估值统计。"""
    out = {}
    for market, block in raw["markets"].items():
        samples = sorted(block["samples"], key=lambda x: x["mcap"] or 0, reverse=True)
        pes = [x["pe_ttm"] for x in samples if x["pe_ttm"] is not None]
        pbs = [x["pb"] for x in samples if x["pb"] is not None]
        pe_trimmed = [p for p in pes if p <= 150]
        pe_cap = sum(x["mcap"] for x in samples if x["pe_ttm"] and x["mcap"])
        pe_earn = sum(x["mcap"] / x["pe_ttm"] for x in samples if x["pe_ttm"] and x["mcap"])
        pb_cap = sum(x["mcap"] for x in samples if x["pb"] and x["mcap"])
        pb_book = sum(x["mcap"] / x["pb"] for x in samples if x["pb"] and x["mcap"])
        pe_cnt = {k: 0 for k in PE_BUCKETS}
        pb_cnt = {k: 0 for k in PB_BUCKETS}
        for x in samples:
            pe_cnt[_pe_bucket(x["pe_ttm"])] += 1
            pb_cnt[_pb_bucket(x["pb"])] += 1
        total = len(samples) or 1
        out[market] = {
            "label": block["label"],
            "currency": block["currency"],
            "sample_count": len(samples),
            "valid_pe_count": len(pes),
            "valid_pb_count": len(pbs),
            "pe_coverage_pct": round(100 * len(pes) / total, 1),
            "pe_median": round(_median(pes), 2) if pes else None,
            "pe_mean_trimmed": round(sum(pe_trimmed) / len(pe_trimmed), 2) if pe_trimmed else None,
            "pe_weighted": round(pe_cap / pe_earn, 2) if pe_earn > 0 else None,
            "pb_median": round(_median(pbs), 2) if pbs else None,
            "pb_weighted": round(pb_cap / pb_book, 2) if pb_book > 0 else None,
            "pe_buckets": {k: {"count": v, "pct": round(100 * v / total, 1)} for k, v in pe_cnt.items()},
            "pb_buckets": {k: {"count": v, "pct": round(100 * v / total, 1)} for k, v in pb_cnt.items()},
            "samples": samples,
            "fetched_at": block["fetched_at"],
        }
    return {
        "source": raw["source"],
        "fetched_at": raw["fetched_at"],
        "top": raw["top"],
        "markets": out,
        "methodology": (
            "各市场按总市值降序取前 N 只大市值样本；PE TTM / PB 取行情接口字段。"
            "中位数为主要集中趋势指标；算术均值仅统计 0<PE≤150 的样本以抑制极端值；"
            "市值加权 PE = Σ市值 / Σ(市值/PE)，权益口径接近整体法。"
            "这是大市值样本池统计，不等同于全市场指数估值；亏损及缺失 PE 单列，不参与均值与加权计算。"
        ),
        "disclaimer": "统计仅用于信息聚合与结构化展示，不构成投资建议。",
    }


def market_history_summary(raw: dict) -> dict:
    """为市场历史估值折线计算均值 ±1σ 带（与个股估值同色规则）。"""
    metrics = ("pe_median", "pe_weighted", "pb_median", "pb_weighted", "ps_median", "ps_weighted")
    bands = {}
    for key in metrics:
        vals = [p.get(key) for p in raw.get("points", [])]
        bands[key] = _mean_std(vals)
    out = dict(raw)
    out["bands"] = bands
    return out
