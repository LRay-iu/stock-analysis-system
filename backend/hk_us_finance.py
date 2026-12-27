# -*- coding: utf-8 -*-
"""港股 / 美股财报、资产负债表与历史月度估值取数模块。

数据源（均绕过已封禁的 push2/push2his，且支持本地 SQLite 缓存）：
- 利润表 / 资产负债表：东方财富 HSF10（RPT_HKF10_FN_INCOME / BALANCE、RPT_USF10_FN_INCOME / BALANCE）
- 现金流量表：东方财富 HSF10（港股 RPT_HKSK_FN_CASHFLOW、美股 RPT_USSK_FN_CASHFLOW，source=HSF10，年报累计口径）
- 历史月末价、总股本、汇率：复用 index_valuation 已实现的腾讯月线 + 拆股调整 + TTM 算法
  （延迟 import 避免与 index_valuation -> adapter 的导入循环）。
"""
from __future__ import annotations

import datetime as dt
import time
from typing import Any

import database


def _pick(d: dict, prio: tuple) -> float | None:
    for k in prio:
        if k in d and d[k] is not None:
            return d[k]
    return None


def _ccy_cn_to_name(ccy: str) -> str:
    c = (ccy or "").strip()
    return {"CNY": "人民币", "HKD": "港元", "USD": "美元"}.get(c, c or "财报本位币")


def _code_of(secid: str) -> str:
    return secid.split(".", 1)[1]


def _secucode_of(secid: str) -> str:
    prefix, code = secid.split(".", 1)
    suffix = {"116": "HK", "105": "O", "106": "N", "107": "A"}.get(prefix, "HK" if prefix == "116" else "O")
    return f"{code}.{suffix}"


def _dc_hkus(report_name: str, secucode: str, extra_filter: str = "", page_size: int = 500) -> list[dict]:
    from index_valuation import _dc_get  # 延迟 import 避免循环依赖

    ck = f"hkusfin_raw:{report_name}:{secucode}:{extra_filter}"
    hit = database.cache_get(ck, 3600, namespace="hk_us_fin")
    if hit and hit["fresh"]:
        return hit["payload"]
    try:
        flt = f'(SECUCODE="{secucode}")' + extra_filter
        rows = _dc_get(
            {
                "reportName": report_name,
                "columns": "ALL",
                "filter": flt,
                "pageSize": str(page_size),
                "sortColumns": "REPORT_DATE",
                "sortTypes": "-1",
            },
            referer="https://emweb.securities.eastmoney.com/",
            f10=True,
        )
        if rows:
            database.cache_set(ck, rows, 21600, namespace="hk_us_fin")
        return rows
    except Exception:  # noqa: BLE001
        if hit is not None:
            return hit["payload"]
        raise


def _parse_income(secid: str, region: str) -> dict:
    """拉利润表并解析：annuals（年度累计）、quarter_seq（单期序列）、raw_rep（按报告期累计科目）。"""
    from index_valuation import _norm_ccy  # 延迟 import

    inc_name = "RPT_HKF10_FN_INCOME" if region == "HK" else "RPT_USF10_FN_INCOME"
    rows = _dc_hkus(inc_name, _secucode_of(secid), "(REPORT_DATE>='2016-01-01')")

    rev_keys = ("营运收入", "营业额", "收入总额") if region == "HK" else ("营业收入", "主营收入", "收入总额")
    gp_keys = ("毛利", "毛利润", "销售毛利")
    np_keys = ("股东应占溢利", "股东应占利润", "本公司拥有人应占溢利") if region == "HK" else (
        "归属于普通股股东净利润", "归属于母公司股东净利润", "净利润"
    )

    by_rep: dict[str, dict] = {}
    for r in rows:
        rd = str(r.get("REPORT_DATE") or "")[:10]
        sd = str(r.get("START_DATE") or "")[:10]
        item = r.get("ITEM_NAME")
        amt = r.get("AMOUNT")
        if len(rd) < 10 or not isinstance(amt, (int, float)):
            continue
        is_single_row = (r.get("REPORT_TYPE") or "") == "单季报"
        key = rd + ("|S" if is_single_row else "|C")
        rec = by_rep.setdefault(key, {
            "end": rd, "sd": sd, "rtype": r.get("REPORT_TYPE") or "", "days": 0,
            "is_single": is_single_row, "rev": {}, "gp": {}, "np": {},
            "ccy": _norm_ccy(r.get("CURRENCY"), "HKD" if region == "HK" else "USD"),
        })
        if rec["sd"] and sd and sd < rec["sd"]:
            rec["sd"] = sd
        try:
            days = (dt.date.fromisoformat(rd) - dt.date.fromisoformat(sd)).days
        except ValueError:
            days = 0
        rec["days"] = max(rec["days"], days)
        if item in rev_keys:
            rec["rev"].setdefault(item, float(amt))
        elif item in gp_keys:
            rec["gp"].setdefault(item, float(amt))
        elif item in np_keys:
            rec["np"].setdefault(item, float(amt))

    # 单期构造：S 直接取单季值；C 按 START_DATE（财年起始）分组差减
    cum_groups: dict[str, list[tuple[str, dict]]] = {}
    single_map: dict[str, dict] = {}
    for key, rec in by_rep.items():
        if rec["is_single"]:
            rd = rec["end"]
            days = rec["days"] if 30 <= rec["days"] <= 115 else 90
            single_map[rd] = {
                "end": rd, "days": days, "ccy": rec["ccy"],
                "q_idx": None,
                "rev_s": _pick(rec["rev"], rev_keys),
                "gp_s": _pick(rec["gp"], gp_keys),
                "np_s": _pick(rec["np"], np_keys),
            }
        else:
            sd_key = rec["sd"] or (rec["end"][:4] + "-01-01")
            cum_groups.setdefault(sd_key, []).append((rec["end"], rec))

    for sd_key, lst in cum_groups.items():
        lst.sort(key=lambda x: x[0])
        prev_rec, prev_days = None, 0
        for q_idx, (rd, rec) in enumerate(lst, start=1):
            cur_days = rec["days"] or 90
            seg_days = (cur_days - prev_days) if (prev_rec is not None and prev_days > 0 and cur_days > prev_days) else cur_days
            entry = single_map.get(rd)
            if entry is None:
                entry = {"end": rd, "rev_s": None, "gp_s": None, "np_s": None, "days": seg_days, "ccy": rec["ccy"], "q_idx": None}
                single_map[rd] = entry
            cur_rev, prev_rev = _pick(rec["rev"], rev_keys), (_pick(prev_rec["rev"], rev_keys) if prev_rec else None)
            cur_gp, prev_gp = _pick(rec["gp"], gp_keys), (_pick(prev_rec["gp"], gp_keys) if prev_rec else None)
            cur_np, prev_np = _pick(rec["np"], np_keys), (_pick(prev_rec["np"], np_keys) if prev_rec else None)
            if entry["rev_s"] is None:
                entry["rev_s"] = (cur_rev - prev_rev) if (cur_rev is not None and prev_rev is not None) else (cur_rev if prev_rec is None else None)
            if entry["gp_s"] is None:
                entry["gp_s"] = (cur_gp - prev_gp) if (cur_gp is not None and prev_gp is not None) else (cur_gp if prev_rec is None else None)
            if entry["np_s"] is None:
                entry["np_s"] = (cur_np - prev_np) if (cur_np is not None and prev_np is not None) else (cur_np if prev_rec is None else None)
            if entry["days"] < 30 or entry["days"] > 115:
                entry["days"] = seg_days
            entry["q_idx"] = q_idx
            prev_rec, prev_days = rec, cur_days

    quarter_seq = [single_map[k] for k in sorted(single_map.keys()) if 40 <= single_map[k]["days"] <= 115]
    for q in quarter_seq:
        y = int(q["end"][:4])
        m = int(q["end"][5:7])
        q["quarter"] = q.get("q_idx") or ((m - 1) // 3 + 1)
        q["label"] = f"{y}Q{q['quarter']}"

    # 年度累计（年报 days>=340）：按财年起始 sd 排序计算同比最准确
    annual_map: dict[str, dict] = {}
    for key, rec in by_rep.items():
        if rec["is_single"]:
            continue
        if rec["days"] >= 340 and rec["rtype"] in ("年报", "累计季报", ""):
            rd = rec["end"]
            cur = annual_map.get(rd)
            entry = {
                "end": rd, "sd": rec["sd"] or rd[:4] + "-01-01", "days": rec["days"], "ccy": rec["ccy"],
                "revenue": _pick(rec["rev"], rev_keys),
                "gross_profit": _pick(rec["gp"], gp_keys),
                "net_profit": _pick(rec["np"], np_keys),
            }
            if cur is None or (entry["revenue"] and not cur.get("revenue")):
                annual_map[rd] = entry

    annuals = sorted(annual_map.values(), key=lambda x: x["sd"])
    for i, a in enumerate(annuals):
        prev = annuals[i - 1] if i > 0 else None
        # 校验上一期确属上一财年（间隔 300~430 天）
        if prev:
            try:
                gap = (dt.date.fromisoformat(a["end"]) - dt.date.fromisoformat(prev["end"])).days
            except ValueError:
                gap = 0
            if not (300 <= gap <= 430):
                prev = None
        a["revenue_yoy_pct"] = round((a["revenue"] / prev["revenue"] - 1) * 100, 2) if (prev and a["revenue"] and prev["revenue"]) else None
        a["net_profit_yoy_pct"] = round((a["net_profit"] / prev["net_profit"] - 1) * 100, 2) if (prev and a["net_profit"] is not None and prev["net_profit"] and prev["net_profit"] > 0) else None
    annuals.reverse()
    return {"annuals": annuals, "quarter_seq": quarter_seq, "ccy": annuals[0]["ccy"] if annuals else ("HKD" if region == "HK" else "USD")}


_EQUITY_PARENT_KEYS = ("股东权益", "归属于母公司股东权益", "股东权益合计", "母公司股东权益", "归属于母公司股东的权益")
_EQUITY_TOTAL_KEYS = ("净资产", "股东权益合计", "总权益", "权益总额", "股东权益总额", "股东权益")
_TOTAL_ASSET_KEYS = ("总资产", "资产总计", "资产总额")
_TOTAL_LIAB_KEYS = ("总负债", "负债总计", "负债总额")
_ASSET_TOTAL_EXACT = ("总资产", "资产总计")
_LIAB_TOTAL_EXACT = ("总负债", "负债总计")
_SKIP_MEMO_NAMES = ("净流动资产", "总资产减流动负债", "营运资金")
_EQUITY_MARKERS = ("股东权益", "净资产", "少数股东权益", "股本", "储备", "优先股", "库存股", "归属于母公司", "普通股", "实收资本", "留存收益")
_DROP_CROSS = ("总权益及非流动负债", "总权益及总负债", "负债及股东权益合计", "负债和股东权益合计", "负债及股东权益总计", "负债和所有者权益总计", "负债及权益合计", "负债与所有者权益总计")


def _parse_balance(secid: str, region: str) -> dict:
    bal_name = "RPT_HKF10_FN_BALANCE" if region == "HK" else "RPT_USF10_FN_BALANCE"
    rows = _dc_hkus(bal_name, _secucode_of(secid), "(REPORT_DATE>='2016-01-01')")
    if not rows:
        return {"rows": [], "parent_eq_by_rd": {}, "ccy": None, "ccy_code": None}

    from index_valuation import _norm_ccy

    # 按报告期聚合 ITEM_NAME -> AMOUNT（保持原表字段顺序）
    by_rd: dict[str, dict] = {}
    meta_by_rd: dict[str, dict] = {}
    for r in rows:
        rd = str(r.get("REPORT_DATE") or "")[:10]
        item = r.get("ITEM_NAME")
        amt = r.get("AMOUNT")
        if len(rd) < 10 or not item or not isinstance(amt, (int, float)) or amt == 0:
            continue
        items_map = by_rd.setdefault(rd, {})
        if item not in items_map:  # 同名科目同报告期若有多条修订行，取非空首条
            items_map[item] = float(amt)
        if rd not in meta_by_rd:
            ccy_cn = str(r.get("CURRENCY") or "").strip()
            meta_by_rd[rd] = {
                "rtype": r.get("REPORT_TYPE") or "",
                "ccy_name": ccy_cn or _ccy_cn_to_name("HKD" if region == "HK" else "USD"),
                "ccy_code": _norm_ccy(ccy_cn, "HKD" if region == "HK" else "USD"),
            }

    dates = sorted(by_rd.keys(), reverse=True)[:36]
    out_rows = []
    parent_eq_by_rd = {}
    ccy_name, ccy_code = None, None
    org_label = "港股报表" if region == "HK" else "美股报表"

    for rd in dates:
        m = by_rd[rd]
        meta = meta_by_rd.get(rd) or {}
        ccy_name = ccy_name or meta.get("ccy_name")
        ccy_code = ccy_code or meta.get("ccy_code")
        ta = _pick(m, _TOTAL_ASSET_KEYS)
        tl = _pick(m, _TOTAL_LIAB_KEYS)
        te_total = _pick(m, _EQUITY_TOTAL_KEYS)
        te_parent = _pick(m, _EQUITY_PARENT_KEYS) or te_total
        if te_parent is not None:
            parent_eq_by_rd[rd] = te_parent

        a_items: list[dict] = []
        l_items: list[dict] = []
        e_items: list[dict] = []
        zone = "A"
        ta_name = next((k for k in _TOTAL_ASSET_KEYS if k in m), None)
        tl_name = next((k for k in _TOTAL_LIAB_KEYS if k in m), None)

        for item, val in m.items():
            if item in _DROP_CROSS or (item == "总权益" and "净资产" in m) or item == "非运算项目":
                continue
            # 跳过衍生校验行
            level = 0
            if item in _SKIP_MEMO_NAMES:
                level = 9
            elif item in _TOTAL_ASSET_KEYS or item in _TOTAL_LIAB_KEYS:
                level = 2
            elif item.endswith("资产合计") or item.endswith("负债合计") or item == "股东权益":
                level = 1

            if zone == "A":
                if item == ta_name:
                    a_items.append({"name": item, "value": val, "level": 2})
                    zone = "L"
                    continue
                if item not in ("流动资产合计", "非流动资产合计") or val is not None:
                    if item not in ("资产合计",):
                        a_items.append({"name": item, "value": val, "level": level})
            elif zone == "L":
                # 进入权益区的判断：非负债合计/小计行且以权益标志开头
                is_equity_item = (
                    item not in (tl_name, "流动负债合计", "非流动负债合计")
                    and not item.startswith("负债")
                    and any(item == mk or item.startswith(mk) for mk in _EQUITY_MARKERS)
                )
                if is_equity_item:
                    zone = "E"
                else:
                    if item in ("净流动资产", "总资产减流动负债"):
                        # 港股报表校验行插在流动与非流动负债之间：放在负债 items 里并以 level=9 备查样式展示
                        l_items.append({"name": item, "value": val, "level": 9})
                    else:
                        l_items.append({"name": item, "value": val, "level": level})
                    continue

            if zone == "E":
                lvl = 2 if item in ("净资产", "股东权益合计", "股东权益总额") else (1 if item in _EQUITY_PARENT_KEYS else 0)
                # 避免同一权益概念以「合计」名义重复加粗两次
                if item == "股东权益" and "净资产" in m:
                    lvl = 1
                e_items.append({"name": item, "value": val, "level": lvl})

        # 若未发现总资产行但存在资产合计，兜底放末尾
        if ta is None and a_items:
            ta = sum(x["value"] for x in a_items if x["level"] == 0 and x["value"] and x["value"] > 0) or None

        out_rows.append({
            "report_date": rd,
            "report_type": meta.get("rtype") or "",
            "report_name": bal_name,
            "org_label": org_label,
            "region_label": "港股" if region == "HK" else "美股",
            "currency_name": meta.get("ccy_name") or "财报本位币",
            "currency_code": meta.get("ccy_code"),
            "total_assets": ta,
            "total_liabilities": tl,
            "total_equity": te_total if te_total is not None else (ta - tl if (ta is not None and tl is not None) else None),
            "total_current_assets": _pick(m, ("流动资产合计",)),
            "total_current_liab": _pick(m, ("流动负债合计",)),
            "detail_items": {"assets": a_items, "liab": l_items, "equity": e_items},
        })

    return {"rows": out_rows, "parent_eq_by_rd": parent_eq_by_rd, "ccy": ccy_name, "ccy_code": ccy_code}


def _parse_cashflow(secid: str, region: str) -> tuple[list[dict], str | None]:
    """拉港美年度现金流量表（近 8 个完整财年累计口径），并同步本地 SQLite company_statements。

    注意：现金流报表名与利润表不同 —— 港股为 RPT_HKSK_FN_CASHFLOW，美股为 RPT_USSK_FN_CASHFLOW，
    均支持 source=HSF10 与 STD_ITEM_CODE 标准科目编码（003999 经营 / 005999 投资 / 007999 筹资）。
    财年起止按 START_DATE -> REPORT_DATE 计算（苹果财年截至 9 月下旬，非 12-31）。
    """
    local = database.get_statement(secid, "cash_flow", 12, max_age=7200)
    local_ann = [r for r in local if r.get("is_annual") and r.get("netcash_operate") is not None][:8]
    if len(local_ann) >= 8:
        return local_ann, local_ann[0].get("currency_name")

    cf_name = "RPT_HKSK_FN_CASHFLOW" if region == "HK" else "RPT_USSK_FN_CASHFLOW"
    rows = _dc_hkus(cf_name, _secucode_of(secid), '(REPORT_TYPE="年报")(REPORT_DATE>=\'2015-01-01\')')

    by_rd: dict[str, dict[str, float]] = {}
    names_by_rd: dict[str, dict[str, float]] = {}
    meta_by_rd: dict[str, dict] = {}
    for r in rows:
        rd = str(r.get("REPORT_DATE") or "")[:10]
        sd = str(r.get("START_DATE") or "")[:10]
        amt = r.get("AMOUNT")
        if len(rd) < 10 or not isinstance(amt, (int, float)):
            continue
        if sd:
            try:
                days = (dt.date.fromisoformat(rd) - dt.date.fromisoformat(sd)).days
                if days < 340:  # 防御：剔除混入的非完整年度累计行
                    continue
            except ValueError:
                pass
        code = str(r.get("STD_ITEM_CODE") or "")
        item = str(r.get("ITEM_NAME") or "")
        if code:
            by_rd.setdefault(rd, {}).setdefault(code, float(amt))
        if item:
            names_by_rd.setdefault(rd, {}).setdefault(item, float(amt))
        if rd not in meta_by_rd:
            ccy_cn = str(r.get("CURRENCY") or "").strip()
            meta_by_rd[rd] = {"ccy_name": ccy_cn or ("港元" if region == "HK" else "美元")}

    def val_at(rd: str, codes: tuple, names: tuple) -> float | None:
        cm, nm = by_rd.get(rd) or {}, names_by_rd.get(rd) or {}
        v = _pick(cm, codes)
        if v is not None:
            return v
        return _pick(nm, names)

    out: list[dict] = []
    for rd in sorted(by_rd.keys(), reverse=True):
        op = val_at(rd, ("003999",), ("经营业务现金净额", "经营活动产生的现金流量净额"))
        inv = val_at(rd, ("005999",), ("投资业务现金净额", "投资活动产生的现金流量净额"))
        fin = val_at(rd, ("007999",), ("融资业务现金净额", "筹资活动产生的现金流量净额"))
        if region == "HK":
            cce = val_at(rd, ("010999",), ("现金净额", "现金净增加额"))
            beg = val_at(rd, ("011001",), ("期初现金", "期初现金及现金等价物"))
            end = val_at(rd, ("011999",), ("期末现金", "期末现金及现金等价物"))
        else:
            cce = val_at(rd, ("011001",), ("现金及现金等价物增加(减少)额", "现金净增加额"))
            beg = val_at(rd, ("011002",), ("现金及现金等价物期初余额",))
            end = val_at(rd, ("011003",), ("现金及现金等价物期末余额",))
        if cce is None and end is not None and beg is not None:
            cce = end - beg
        if op is None and inv is None and fin is None:
            continue
        out.append({
            "report_date": rd,
            "is_annual": True,
            "report_type": "年报",
            "currency_name": (meta_by_rd.get(rd) or {}).get("ccy_name"),
            "netcash_operate": op,
            "netcash_invest": inv,
            "netcash_finance": fin,
            "cce_add": cce,
            "end_cce": end,
        })
        if len(out) >= 8:
            break

    if out:
        try:
            database.replace_statement_set(secid, "cash_flow", out, "港美年报现金流")
        except Exception as exc:  # noqa: BLE001
            print(f"[hk_us_fin] {secid} 现金流写入本地库失败：{exc}", flush=True)
    return out, out[0]["currency_name"] if out else None


def get_bundle(secid: str, quote: dict) -> dict:
    """供 server.analyze_one 调用：返回港美股财报、估值历史、资产负债表等完整数据块。"""
    import index_valuation as m  # 延迟 import

    region = "HK" if secid.startswith("116.") else "US"
    inc = _parse_income(secid, region)
    bal = _parse_balance(secid, region)
    cf_rows, cf_ccy = _parse_cashflow(secid, region)
    parent_eq = bal["parent_eq_by_rd"]

    # 1) 年度财报序列（最近 8 个完整年度）
    financials_8y = []
    for a in inc["annuals"][:8]:
        eq = parent_eq.get(a["end"])
        np_v = a["net_profit"]
        rev_v = a["revenue"]
        gp_v = a["gross_profit"]
        roe = round(np_v / eq * 100, 2) if (np_v is not None and eq and eq > 0) else None
        financials_8y.append({
            "report_date": a["end"],
            "report_type": "年报",
            "is_annual": True,
            "revenue": rev_v,
            "revenue_yoy_pct": a["revenue_yoy_pct"],
            "net_profit": np_v,
            "net_profit_yoy_pct": a["net_profit_yoy_pct"],
            "deduct_net_profit": None,
            "roe_pct": roe,
            "gross_margin_pct": round(gp_v / rev_v * 100, 2) if (gp_v is not None and rev_v) else None,
            "net_margin_pct": round(np_v / rev_v * 100, 2) if (np_v is not None and rev_v) else None,
        })

    financials = financials_8y[:10]  # fundamental_signals 取最新一期同比与 ROE

    # 2) 单季序列（最近 32 个单季）
    quarterly_financials = []
    for q in inc["quarter_seq"][-32:]:
        rev_s, np_s, gp_s = q["rev_s"], q["np_s"], q["gp_s"]
        quarterly_financials.append({
            "report_date": q["end"],
            "period_label": q["label"],
            "quarter": q["quarter"],
            "revenue": rev_s,
            "net_profit": np_s,
            "deduct_net_profit": None,
            "net_margin_pct": round(np_s / rev_s * 100, 2) if (np_s is not None and rev_s) else None,
            "gross_margin_pct": round(gp_s / rev_s * 100, 2) if (gp_s is not None and rev_s) else None,
        })

    # 3) 历史月度估值序列（月末市值 ÷ TTM 净利/营收/期末净资产，折算为报价币种）
    quote_ccy_code = "HKD" if region == "HK" else "USD"
    val_history = []
    try:
        st = m._fetch_us_hk_stock(secid, region)
        fx = m.get_fx_map()
        sm = m._calc_stock_month_metrics(st, fx, quote_ccy_code)
        for mo in sorted(sm.keys()):
            v = sm[mo]
            mc, np_t, rev_t, eq_v = v.get("mcap"), v.get("np"), v.get("rev"), v.get("equity")
            if not mc:
                continue
            date_str = (st["month_close"].get(mo) or [mo + "-28"])[0]
            val_history.append({
                "date": date_str,
                "close": (st["month_close"].get(mo) or [None, None])[1],
                "market_cap": mc,
                "pe_ttm": round(mc / np_t, 2) if (np_t and np_t > 0) else None,
                "ps_ttm": round(mc / rev_t, 2) if (rev_t and rev_t > 0) else None,
                "pb": round(mc / eq_v, 2) if (eq_v and eq_v > 0) else None,
            })
        val_history.sort(key=lambda x: x["date"])
        val_history = val_history[-108:]  # 与 A股可得月度区间对齐（约 9 年 108 个月）
    except Exception as exc:  # noqa: BLE001
        print(f"[hk_us_fin] {secid} 历史估值计算降级：{type(exc).__name__}: {exc}", flush=True)

    import indicators  # 延迟导入汇总器
    bal_summary = indicators.balance_sheet_summary(bal["rows"])
    return {
        "financials": financials,
        "financials_8y": financials_8y,
        "quarterly_financials": quarterly_financials,
        "valuation_history": val_history,
        "balance_rows": bal["rows"],
        "balance_summary": bal_summary,
        "cash_flow_rows": cf_rows,
        "cash_flow_meta": {
            "currency_name": cf_ccy or ("人民币" if region == "HK" else "美元"),
            "fiscal_label": True,
            "source": (
                "东方财富港股现金流量表（RPT_HKSK_FN_CASHFLOW，年报累计口径）" if region == "HK"
                else "东方财富美股现金流量表（RPT_USSK_FN_CASHFLOW，年报累计口径）"
            ),
            "methodology": "近 8 个完整财年（年报累计数，非季度拼接；按各公司自身财年截止日归属）",
        },
        "currency_name": bal["ccy"] or _ccy_cn_to_name(inc["ccy"]),
        "region_label": "港股" if region == "HK" else "美股",
        "val_ccy_name": "港元" if region == "HK" else "美元",
        "val_unit": "亿港元" if region == "HK" else "亿美元",
    }
