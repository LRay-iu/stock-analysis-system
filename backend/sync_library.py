# -*- coding: utf-8 -*-
"""沪深300成分股四类数据同步脚本（Python 标准库，无第三方依赖）。

输出 4 份 CSV 到 data/sync/：公司分红、资产负债表、公司业绩、股本与市值。
数据源：东方财富公开数据接口（datacenter-web），按报告期批量拉取后按沪深300代码过滤，
不填 0、不编造替代值；缺失字段留空。

用法：python backend/sync_library.py [--out-dir DIR]
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUT = os.path.join(BASE_DIR, "data", "sync")
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
    "Referer": "https://data.eastmoney.com/",
}
TZ_BJ = dt.timezone(dt.timedelta(hours=8))

TABLES = ["公司分红", "资产负债表", "公司业绩", "股本与市值"]
# 每张表的唯一键（用于资料库 upsert，避免重复行与删除确认）
PRIMARY_KEYS = {
    "公司分红": ["股票代码", "报告期", "方案公告日期"],
    "资产负债表": ["股票代码", "报告期"],
    "公司业绩": ["股票代码", "报告期"],
    "股本与市值": ["股票代码", "同步日期"],
}
TEXT_COLUMNS = ["同步日期", "股票代码", "公司名称", "报告期", "方案公告日期", "股权登记日", "除权除息日", "分配进度", "方案说明", "所属行业", "行情日期"]


def _get(params: dict, retries: int = 3) -> dict:
    url = BASE + "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8-sig", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.4 * (i + 1))
    raise RuntimeError(f"请求失败 {params.get('reportName')}: {type(last).__name__}: {last}")


def fetch_pages(report: str, columns: str, condition: str, sort_col: str, max_pages: int = 120) -> list[dict]:
    """按 500 条/页分页拉取指定报表，返回合并后的行列表。"""
    rows: list[dict] = []
    for page in range(1, max_pages + 1):
        params = {
            "reportName": report,
            "columns": columns,
            "filter": condition,
            "pageSize": "500",
            "pageNumber": str(page),
            "sortColumns": sort_col,
            "sortTypes": "-1",
            "source": "WEB",
            "client": "WEB",
        }
        d = _get(params)
        if not d.get("success"):
            raise RuntimeError(f"{report} 第 {page} 页失败：{d.get('message')}")
        result = d.get("result") or {}
        batch = result.get("data") or []
        rows.extend(batch)
        pages = int(result.get("pages") or 1)
        if page >= pages or not batch:
            break
        time.sleep(0.05)
    return rows


def num(v, scale: float = 1.0, digits: int = 2):
    if v is None or v == "-" or v == "" or isinstance(v, bool):
        return ""
    try:
        return round(float(v) * scale, digits)
    except (TypeError, ValueError):
        return ""


def pct(v, digits: int = 2):
    """小数比例转百分数（如 0.0169 -> 1.69）。"""
    return num(v, 100.0, digits)


def day(v):
    if v is None or v == "-":
        return ""
    return str(v)[:10]


def recent_report_dates(n: int = 4) -> list[str]:
    """按 A 股披露节奏生成最近 n 个季度末报告期（最新 -> 最早）。"""
    now = dt.datetime.now(TZ_BJ)
    y, m = now.year, now.month
    if m >= 11:
        yq, q = y, 3
    elif m >= 8:
        yq, q = y, 2
    elif m >= 5:
        yq, q = y, 1
    else:
        yq, q = y - 1, 4
    out = []
    for i in range(n):
        qq, yy = q - i, yq
        while qq <= 0:
            qq += 4
            yy -= 1
        month = qq * 3
        last_day = {3: 31, 6: 30, 9: 30, 12: 31}[month]
        out.append(f"{yy}-{month:02d}-{last_day:02d}")
    return out


def fetch_by_periods(report: str, columns: str, date_col: str, dates: list[str]) -> list[dict]:
    """按单一报告期精确拉取，避免多期混合排序分页产生重复/遗漏。"""
    rows: list[dict] = []
    for d in dates:
        rows.extend(fetch_pages(report, columns, f"({date_col}='{d}')", date_col, 20))
    return rows


def hs300_codes() -> list[str]:
    rows = fetch_pages("RPT_INDEX_COMPONENT", "SECURITY_CODE,INDEX_CODE", '(INDEX_CODE="000300")', "SECURITY_CODE", 2)
    return sorted({str(r["SECURITY_CODE"]) for r in rows if r.get("SECURITY_CODE")})


def build_dividends(codes: set[str], sync_day: str) -> list[dict]:
    rows = fetch_pages(
        "RPT_SHAREBONUS_DET",
        "SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,PRETAX_BONUS_RMB,BONUS_RATIO,IT_RATIO,"
        "DIVIDENT_RATIO,PLAN_NOTICE_DATE,EQUITY_RECORD_DATE,EX_DIVIDEND_DATE,ASSIGN_PROGRESS,IMPL_PLAN_PROFILE",
        "(REPORT_DATE>='2022-01-01')",
        "REPORT_DATE",
        80,
    )
    out = []
    for r in rows:
        c = str(r.get("SECURITY_CODE") or "")
        if c not in codes:
            continue
        out.append({
            "同步日期": sync_day,
            "股票代码": c,
            "公司名称": r.get("SECURITY_NAME_ABBR") or "",
            "报告期": day(r.get("REPORT_DATE")),
            "每10股税前分红_元": num(r.get("PRETAX_BONUS_RMB")),
            "送股比例": num(r.get("BONUS_RATIO")),
            "转增比例": num(r.get("IT_RATIO")),
            "股息率_pct": pct(r.get("DIVIDENT_RATIO")),
            "方案公告日期": day(r.get("PLAN_NOTICE_DATE")),
            "股权登记日": day(r.get("EQUITY_RECORD_DATE")),
            "除权除息日": day(r.get("EX_DIVIDEND_DATE")),
            "分配进度": r.get("ASSIGN_PROGRESS") or "",
            "方案说明": r.get("IMPL_PLAN_PROFILE") or "",
        })
    return out


def build_balance(codes: set[str], sync_day: str) -> list[dict]:
    cols = (
        "SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,TOTAL_ASSETS,MONETARYFUNDS,ACCOUNTS_RECE,"
        "INVENTORY,FIXED_ASSET,TOTAL_LIABILITIES,ACCOUNTS_PAYABLE,TOTAL_EQUITY,CURRENT_RATIO,DEBT_ASSET_RATIO"
    )
    periods = recent_report_dates(4)
    rows = fetch_by_periods("RPT_DMSK_FN_BALANCE", cols, "REPORT_DATE", periods)
    by_code: dict[str, list[dict]] = {}
    yi = 1e-8  # 元 -> 亿元
    for r in rows:
        c = str(r.get("SECURITY_CODE") or "")
        if c not in codes:
            continue
        ta, tl, te = (num(r.get(k), yi) for k in ("TOTAL_ASSETS", "TOTAL_LIABILITIES", "TOTAL_EQUITY"))
        cash, ar, inv, fa, ap = (num(r.get(k), yi) for k in ("MONETARYFUNDS", "ACCOUNTS_RECE", "INVENTORY", "FIXED_ASSET", "ACCOUNTS_PAYABLE"))
        # 合并同类项：差额 = 合计 - 已单列明细之和（缺失明细按 0 计），单位亿元
        other_a = round(ta - sum(x for x in (cash, ar, inv, fa) if x != ""), 2) if ta != "" else ""
        other_l = round(tl - (ap if ap != "" else 0), 2) if tl != "" else ""
        dar = r.get("DEBT_ASSET_RATIO")
        if dar is None and ta not in ("", 0) and tl != "":
            dar = tl / ta * 100
        equity_ratio = round(te / ta * 100, 2) if (te != "" and ta not in ("", 0)) else ""
        by_code.setdefault(c, []).append({
            "同步日期": sync_day,
            "股票代码": c,
            "公司名称": r.get("SECURITY_NAME_ABBR") or "",
            "报告期": day(r.get("REPORT_DATE")),
            "资产合计_亿元": ta,
            "货币资金_亿元": cash,
            "应收账款_亿元": ar,
            "存货_亿元": inv,
            "固定资产_亿元": fa,
            "其他资产合并项_亿元": other_a,
            "负债合计_亿元": tl,
            "应付账款_亿元": ap,
            "其他负债合并项_亿元": other_l,
            "所有者权益合计_亿元": te,
            "资产负债率_pct": num(dar),
            "流动比率": num(r.get("CURRENT_RATIO")),
            "权益占比_pct": equity_ratio,
        })
    out = []
    for c in sorted(by_code):
        # 每只保留最近 4 个报告期
        out.extend(sorted(by_code[c], key=lambda x: x["报告期"], reverse=True)[:4])
    return out


def build_financials(codes: set[str], sync_day: str) -> list[dict]:
    cols = (
        "SECURITY_CODE,SECURITY_NAME_ABBR,REPORTDATE,TOTAL_OPERATE_INCOME,YSTZ,PARENT_NETPROFIT,"
        "SJLTZ,WEIGHTAVG_ROE,XSMLL,BASIC_EPS"
    )
    periods = recent_report_dates(4)
    rows = fetch_by_periods("RPT_LICO_FN_CPD", cols, "REPORTDATE", periods)
    by_code: dict[str, list[dict]] = {}
    for r in rows:
        c = str(r.get("SECURITY_CODE") or "")
        if c not in codes:
            continue
        by_code.setdefault(c, []).append({
            "同步日期": sync_day,
            "股票代码": c,
            "公司名称": r.get("SECURITY_NAME_ABBR") or "",
            "报告期": day(r.get("REPORTDATE")),
            "营业收入_亿元": num(r.get("TOTAL_OPERATE_INCOME"), 1e-8),
            "营收同比_pct": num(r.get("YSTZ")),
            "归母净利润_亿元": num(r.get("PARENT_NETPROFIT"), 1e-8),
            "净利同比_pct": num(r.get("SJLTZ")),
            "加权ROE_pct": num(r.get("WEIGHTAVG_ROE")),
            "毛利率_pct": num(r.get("XSMLL")),
            "每股收益_元": num(r.get("BASIC_EPS")),
        })
    out = []
    for c in sorted(by_code):
        out.extend(sorted(by_code[c], key=lambda x: x["报告期"], reverse=True)[:4])
    return out


def build_market_cap(codes: set[str], sync_day: str) -> tuple[list[dict], str]:
    cols = (
        "SECURITY_CODE,SECURITY_NAME_ABBR,BOARD_NAME,TRADE_DATE,TOTAL_SHARES,FREE_SHARES_A,"
        "TOTAL_MARKET_CAP,NOTLIMITED_MARKETCAP_A,CLOSE_PRICE,CHANGE_RATE,PE_TTM,PB_MRQ,PS_TTM,PEG_CAR"
    )
    latest = fetch_pages("RPT_VALUEANALYSIS_DET", "SECURITY_CODE,TRADE_DATE", "", "TRADE_DATE", 1)
    trade_date = day(latest[0].get("TRADE_DATE")) if latest else sync_day
    rows = fetch_pages("RPT_VALUEANALYSIS_DET", cols, f"(TRADE_DATE='{trade_date}')", "TRADE_DATE", 80)
    out = []
    for r in rows:
        c = str(r.get("SECURITY_CODE") or "")
        if c not in codes:
            continue
        out.append({
            "同步日期": sync_day,
            "股票代码": c,
            "公司名称": r.get("SECURITY_NAME_ABBR") or "",
            "所属行业": r.get("BOARD_NAME") or "",
            "总股本_亿股": num(r.get("TOTAL_SHARES"), 1e-8, 4),
            "流通A股_亿股": num(r.get("FREE_SHARES_A"), 1e-8, 4),
            "总市值_亿元": num(r.get("TOTAL_MARKET_CAP"), 1e-8),
            "流通市值_亿元": num(r.get("NOTLIMITED_MARKETCAP_A"), 1e-8),
            "收盘价_元": num(r.get("CLOSE_PRICE")),
            "涨跌幅_pct": num(r.get("CHANGE_RATE")),
            "PE_TTM": num(r.get("PE_TTM")),
            "PB_MRQ": num(r.get("PB_MRQ")),
            "PS_TTM": num(r.get("PS_TTM")),
            "PEG": num(r.get("PEG_CAR")),
            "行情日期": day(r.get("TRADE_DATE")),
        })
    return out, trade_date


def write_csv(path: str, rows: list[dict]) -> None:
    if not rows:
        raise RuntimeError(f"无数据可写入 {path}，中止同步以避免清空表格")
    fields = list(rows[0].keys())
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=DEFAULT_OUT)
    args = parser.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)

    sync_day = dt.datetime.now(TZ_BJ).strftime("%Y-%m-%d")
    fetched_at = dt.datetime.now(TZ_BJ).strftime("%Y-%m-%d %H:%M:%S") + " 北京时间"
    codes = hs300_codes()
    codeset = set(codes)
    print(f"沪深300成分数：{len(codes)}", flush=True)
    if len(codes) < 200:
        raise RuntimeError("沪深300成分数量异常，中止同步")

    dividend_rows = build_dividends(codeset, sync_day)
    balance_rows = build_balance(codeset, sync_day)
    fin_rows = build_financials(codeset, sync_day)
    cap_rows, trade_date = build_market_cap(codeset, sync_day)

    datasets = {
        "公司分红": dividend_rows,
        "资产负债表": balance_rows,
        "公司业绩": fin_rows,
        "股本与市值": cap_rows,
    }
    for name in TABLES:
        path = os.path.join(args.out_dir, name + ".csv")
        write_csv(path, datasets[name])
        print(f"{name}: {len(datasets[name])} 行 -> {path}", flush=True)

    summary = {
        "sync_date": sync_day,
        "fetched_at": fetched_at,
        "source": "东方财富公开数据接口（datacenter-web）",
        "universe": "沪深300成分股（RPT_INDEX_COMPONENT, INDEX_CODE=000300）",
        "constituent_count": len(codes),
        "market_trade_date": trade_date,
        "primary_keys": PRIMARY_KEYS,
        "text_columns": TEXT_COLUMNS,
        "row_counts": {k: len(v) for k, v in datasets.items()},
        "files": {k: os.path.join(args.out_dir, k + ".csv") for k in TABLES},
    }
    with open(os.path.join(args.out_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("SYNC_OK " + json.dumps(summary["row_counts"], ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"SYNC_FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
