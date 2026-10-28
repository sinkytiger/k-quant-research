"""발굴 탭: 10년 꾸준함 · 현금 · 가치 · 주주환원 지표와 백분위 점수 (현재 KOSPI200·KOSDAQ150).

기존 스크리너(valuation.py)는 최근 4분기(TTM) 단면이다. 여기서는 사업보고서 10년치로
"오래 꾸준했나 · 이익이 현금으로 들어오나 · 싼가 · 주주에게 돌려주나"를 본다.

- 손익·재무상태: DART 주요계정(dart_fin), 연결 우선. 연간 = 사업보고서(4분기 누적).
- 현금흐름: DART 전체 재무제표(dart_cf). FCF = 영업활동현금흐름 − 유형자산 취득 − 무형자산 취득.
  TTM = 직전 사업보고서 + 올해 누적 − 작년 같은 기간 누적 (셋 다 있을 때만, 아니면 직전 연간).
- 금융업(은행·카드·증권·보험·금융지주 등, is_financial)은 영업현금흐름에 대출·예금 증감이 섞여 FCF 가 뜻이 없다 → 현금 묶음·FCF 수익률·부채비율을 쓰지 않는다.
- 점수 = 유니버스 안 백분위(0~100). 높을수록 그 지표가 '좋은' 쪽. 묶음 점수 = 지표 백분위 평균(절반 이상 있을 때),
  종합 = 묶음 점수 평균(세 묶음 이상 있을 때). 순위일 뿐 기대수익이 아니다(fin_factor_v1: ep 는 IC 통과, roe 는 미달).
"""
from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd

from src import valuation as v

FIN_SECTORS = {"증권", "보험"}
# KIS 업종 '금융'에는 지주회사(LG·SK·GS·CJ 등)와 에코프로까지 들어 있다 → 이름으로 실제 금융사만 고른다
FIN_NAME = re.compile(r"금융|은행|뱅크|카드|증권|보험|생명|화재|해상|투자|신한지주|페이|KCP")


def is_financial(sector: str, name: str) -> bool:
    return sector in FIN_SECTORS or (sector == "금융" and bool(FIN_NAME.search(str(name))))
YEARS = 10

# (키, 묶음, 이름, 높을수록 좋은가, 금융업 제외)
METRICS = [
    ("roe_avg", "꾸준함", "10년 평균 ROE", True, False),
    ("roe_min", "꾸준함", "10년 최저 ROE", True, False),
    ("loss_years", "꾸준함", "적자 연도 수", False, False),
    ("rev_cagr", "꾸준함", "매출 연평균 성장률", True, False),
    ("opm_sd", "꾸준함", "영업이익률 표준편차", False, False),
    ("debt", "꾸준함", "부채비율", False, True),
    ("fcf_pos", "현금", "FCF 흑자 연도 비율", True, True),
    ("cash_conv", "현금", "이익의 현금 전환율", True, True),
    ("per", "가치", "PER", False, False),
    ("pbr", "가치", "PBR", False, False),
    ("fcf_yield", "가치", "FCF 수익률", True, True),
    ("sh_yield", "가치", "주주환원 수익률", True, False),
    ("div_streak", "환원", "배당 연속 연수", True, False),
    ("payout_3y", "환원", "3년 배당성향", True, False),
    ("buyback_3y", "환원", "3년 자사주 취득 결정", True, False),
    ("cancel_3y", "환원", "3년 주식 소각 결정", True, False),
]
GROUPS = ["꾸준함", "현금", "가치", "환원"]


def annual_fin(fin: pd.DataFrame) -> pd.DataFrame:
    """(stock_code, year) → revenue, op, ni, assets, liab, equity (연간·연말)."""
    w = v.wide(fin)
    if w.empty:
        return w
    per = w.index.get_level_values("period")
    a = w[(per - 1) % 4 + 1 == 4].copy()
    a.index = pd.MultiIndex.from_arrays([a.index.get_level_values("stock_code"), (a.index.get_level_values("period") - 1) // 4],
                                        names=["stock_code", "year"])
    return a


CF_COLS = ["ocf", "capex", "div_paid", "buyback", "fcf", "ni_own", "eq_own"]
FLOW = ("ocf", "capex", "fcf", "div_paid", "buyback", "ni_own")


def cf_table(cf: pd.DataFrame) -> pd.DataFrame:
    """(stock_code, year, q) → ocf, capex, div_paid, buyback, fcf, ni_own, eq_own. 연결 우선. 흐름 값은 연초부터 누적."""
    if cf.empty:
        return pd.DataFrame(columns=CF_COLS)
    d = cf.copy()
    has_cfs = set(map(tuple, d.loc[d["fs"] == "CFS", ["stock_code", "year", "q"]].drop_duplicates().values))
    keep = [(t in has_cfs) == (fs == "CFS") for t, fs in zip(map(tuple, d[["stock_code", "year", "q"]].values), d["fs"])]
    d = d[keep]
    t = d.pivot_table(index=["stock_code", "year", "q"], columns="item", values="value", aggfunc="first")
    for c in ("ocf", "capex_ppe", "capex_int", "div_paid", "buyback", "ni_own", "eq_own"):
        if c not in t:
            t[c] = np.nan
    t["capex"] = t["capex_ppe"].fillna(0) + t["capex_int"].fillna(0)
    t["fcf"] = t["ocf"] - t["capex"]
    has_cf = t["ocf"].notna()
    for c in ("div_paid", "buyback"):
        t[c] = t[c].where(~has_cf, t[c].fillna(0))
    return t[CF_COLS]


def ttm_cf(ct: pd.DataFrame, code: str, last_annual: int) -> tuple[dict, str]:
    """흐름 = 직전 사업보고서 + 올해 최신 누적 − 작년 같은 누적 (없으면 연간만).
    eq_own = 최신 보고서 지배주주 자본, eq_own_prev = 1년 전 같은 시점."""
    try:
        g = ct.xs(code, level="stock_code")
    except KeyError:
        return {}, ""
    if (last_annual, 4) not in g.index:
        return {}, ""
    base = g.loc[(last_annual, 4)]
    cur = g[(g.index.get_level_values("year") == last_annual + 1) & (g.index.get_level_values("q") < 4)]
    if len(cur):
        qn = int(cur.index.get_level_values("q").max())
        if (last_annual, qn) in g.index:
            c, p = g.loc[(last_annual + 1, qn)], g.loc[(last_annual, qn)]
            out = {k: base[k] + c[k] - p[k] for k in FLOW}
            return {**out, "eq_own": c["eq_own"], "eq_own_prev": p["eq_own"]}, f"{str(last_annual + 1)[2:]}.{qn}Q TTM"
    prev = g.loc[(last_annual - 1, 4), "eq_own"] if (last_annual - 1, 4) in g.index else np.nan
    return {**{k: base[k] for k in FLOW}, "eq_own": base["eq_own"], "eq_own_prev": prev}, f"{last_annual} 연간"


def _clean(x):
    return None if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else x


def filing_counts(fl: pd.DataFrame, asof: pd.Timestamp) -> tuple[dict, dict]:
    """종목별 최근 3년 자사주 취득·소각 결정, 최근 1년 IR 건수 + 이벤트 목록. 정정·자회사 공시는 뺀다."""
    if fl.empty:
        return {}, {}
    d = fl[(fl["rcept_dt"] > asof - pd.DateOffset(years=3)) & (fl["rcept_dt"] <= asof)].copy()
    nm = d["report_nm"].astype(str).str.strip()
    base = ~nm.str.startswith("[") & ~nm.str.contains("자회사")
    kinds = {
        "buyback": base & nm.str.contains(r"자기주식취득결정|자기주식취득신탁계약체결결정"),
        "cancel": base & nm.str.contains("주식소각결정"),
        "ir": base & nm.str.contains("기업설명회"),
        "div": base & nm.str.contains("현금ㆍ현물배당결정|현금배당결정"),
    }
    label = {"buyback": "자사주 취득", "cancel": "주식 소각", "ir": "IR 개최", "div": "배당 결정"}
    counts, events = {}, {}
    for k, mask in kinds.items():
        for code, r in d[mask].groupby("stock_code"):
            c = counts.setdefault(code, {"buyback_3y": 0, "cancel_3y": 0, "ir_1y": 0, "last_ir": None})
            if k == "buyback":
                c["buyback_3y"] = len(r)
            elif k == "cancel":
                c["cancel_3y"] = len(r)
            elif k == "ir":
                c["ir_1y"] = int((r["rcept_dt"] > asof - pd.DateOffset(years=1)).sum())
                c["last_ir"] = f"{r['rcept_dt'].max():%Y-%m-%d}"
            ev = events.setdefault(code, [])
            r = r.sort_values("rcept_dt", ascending=False)
            if k == "ir":  # IR 안내는 많아서(NDR·컨퍼런스 포함) 최근 5건만 목록에
                r = r.head(5)
            ev += [[f"{t:%Y-%m-%d}", label[k], n, no] for t, n, no in zip(r["rcept_dt"], r["report_nm"].str.strip(), r["rcept_no"])]
    for code in events:
        events[code].sort(reverse=True)
    return counts, events


def build(fin: pd.DataFrame, cf: pd.DataFrame, filings: pd.DataFrame, info: pd.DataFrame, asof: pd.Timestamp) -> dict:
    """info: index=종목코드, 열 name·market·sector·mcap (대상 종목만).
    반환: rows(지표·점수), hist(종목별 10년), events, meta."""
    fin = fin[fin["stock_code"].isin(info.index)]
    af = annual_fin(fin)
    ct = cf_table(cf)
    m = v.metrics(v.quarterly(v.wide(fin)), info["mcap"].dropna().to_dict()) if not fin.empty else pd.DataFrame()
    fc, ev = filing_counts(filings, asof)
    rows, hist = [], {}
    for code, inf in info.iterrows():
        fin_sec = is_financial(inf["sector"], inf["name"])
        r = {"code": code, "name": inf["name"], "market": inf["market"], "sector": inf["sector"], "mcap": _clean(inf["mcap"]), "fin": fin_sec}
        try:
            g = af.xs(code, level="stock_code").sort_index()
        except KeyError:
            g = pd.DataFrame()
        if len(g):
            last = int(g.index.max())
            g = g[g.index > last - YEARS].copy()
            try:
                c = ct.xs(code, level="stock_code")
                ca = c[c.index.get_level_values("q") == 4].droplevel("q")
                ca = ca[ca.index > last - YEARS]
            except KeyError:
                ca = pd.DataFrame(columns=CF_COLS)
            # 지배주주 순이익·자본이 있는 해는 그 값을 쓴다 (주요계정 값은 비지배지분 포함)
            own_ni, own_eq = ca["ni_own"].reindex(g.index), ca["eq_own"].reindex(g.index)
            g["ni"] = own_ni.where(own_ni.notna(), g["ni"])
            g["equity"] = own_eq.where(own_eq.notna(), g["equity"])
            r["own_basis"] = bool(own_ni.notna().any())
            eq_prev = g["equity"].shift(1)
            avg_eq = pd.concat([g["equity"], eq_prev], axis=1).mean(axis=1)
            roe = (g["ni"] / avg_eq).where(avg_eq > 0)
            rr = roe.dropna()
            r["years"] = int(g["ni"].notna().sum())
            r["last_year"] = last
            if len(rr) >= 5:
                r["roe_avg"], r["roe_min"] = float(rr.mean()), float(rr.min())
            r["loss_years"] = int((g["ni"] <= 0).sum()) if g["ni"].notna().sum() >= 5 else None
            rev = g["revenue"].dropna()
            if len(rev) >= 5 and rev.iloc[0] > 0 and rev.iloc[-1] > 0:
                r["rev_cagr"] = float((rev.iloc[-1] / rev.iloc[0]) ** (1 / (rev.index[-1] - rev.index[0])) - 1)
            opm = (g["op"] / g["revenue"]).where(g["revenue"] > 0).dropna()
            if len(opm) >= 5:
                r["opm_sd"] = float(opm.std())
            ca = ca[ca["ocf"].notna()]
            if not fin_sec and len(ca) >= 5:
                r["fcf_pos"] = float((ca["fcf"] > 0).mean())
                ni_sum = g["ni"].reindex(ca.index).sum()
                if ni_sum > 0:
                    r["cash_conv"] = float(ca["ocf"].sum() / ni_sum)
            if last in ca.index:  # 최근 사업연도 현금흐름이 있어야 연속 연수를 센다
                streak = 0
                for y in range(last, last - YEARS, -1):
                    if y in ca.index and ca.at[y, "div_paid"] > 0:
                        streak += 1
                    else:
                        break
                r["div_streak"] = streak
                y3 = [y for y in range(last - 2, last + 1) if y in ca.index]
                ni3 = g["ni"].reindex(y3).sum()
                if len(y3) == 3 and ni3 > 0:
                    r["payout_3y"] = float(min(ca.loc[y3, "div_paid"].sum() / ni3, 1.5))
            t, lab = ttm_cf(ct, code, last)
            cap = inf["mcap"]
            if t and cap and cap > 0:
                r["cf_label"] = lab
                if t["ocf"] == t["ocf"]:
                    if not fin_sec:
                        r["fcf_ttm"], r["fcf_yield"] = float(t["fcf"]), float(t["fcf"] / cap)
                    r["sh_yield"] = float((t["div_paid"] + t["buyback"]) / cap)
                if t["ni_own"] == t["ni_own"] and t["eq_own"] == t["eq_own"]:  # 지배주주 기준 PER·PBR·ROE
                    r["val_basis"] = "지배주주 " + lab
                    r["loss"] = bool(t["ni_own"] <= 0)
                    r["per"] = float(cap / t["ni_own"]) if t["ni_own"] > 0 else None
                    r["pbr"] = float(cap / t["eq_own"]) if t["eq_own"] > 0 else None
                    eqs = [x for x in (t["eq_own"], t["eq_own_prev"]) if x == x]
                    r["roe_ttm"] = float(t["ni_own"] / np.mean(eqs)) if np.mean(eqs) > 0 else None
            eok = lambda s: [None if x != x else round(float(x) / 1e8) for x in s]  # noqa: E731
            yrs = list(range(last - YEARS + 1, last + 1))
            hist[code] = {"y": yrs, "rev": eok(g["revenue"].reindex(yrs)), "op": eok(g["op"].reindex(yrs)),
                          "ni": eok(g["ni"].reindex(yrs)), "roe": [None if x != x else round(float(x), 4) for x in roe.reindex(yrs)],
                          "ocf": eok(ca["ocf"].reindex(yrs)), "fcf": eok(ca["fcf"].reindex(yrs)) if not fin_sec else [None] * len(yrs),
                          "div": eok(ca["div_paid"].reindex(yrs)), "bb": eok(ca["buyback"].reindex(yrs))}
        if code in m.index:  # 지배주주 값이 없으면 주요계정(비지배 포함) TTM
            mm = m.loc[code]
            if "val_basis" not in r:
                r["val_basis"] = "전체 " + str(mm["label"])
                r["per"], r["pbr"], r["roe_ttm"], r["loss"] = _clean(mm["per"]), _clean(mm["pbr"]), _clean(mm["roe"]), bool(mm["loss"])
            if not fin_sec:
                r["debt"] = _clean(mm["debt"])
        c3 = fc.get(code, {})
        r["buyback_3y"], r["cancel_3y"] = c3.get("buyback_3y", 0), c3.get("cancel_3y", 0)
        r["ir_1y"], r["last_ir"] = c3.get("ir_1y", 0), c3.get("last_ir")
        rows.append(r)
    df = pd.DataFrame(rows).set_index("code")
    score(df)
    return {"rows": df, "hist": hist, "events": {k: e[:30] for k, e in ev.items() if k in info.index}}


def score(df: pd.DataFrame) -> None:
    """지표 백분위(s_<키>) → 묶음 점수(g_<묶음>) → 종합(total). 제자리에서 열을 붙인다."""
    for k, _, _, hi, fin_ex in METRICS:
        if k not in df:
            df[k] = np.nan
        x = pd.to_numeric(df[k], errors="coerce")
        if k == "per":  # 적자(PER 없음)는 가장 비싼 쪽으로
            loss = df["loss"] if "loss" in df else pd.Series(False, index=df.index)
            x = x.where(~loss.astype("boolean").fillna(False).astype(bool), np.inf)
        if fin_ex:
            x = x.where(~df["fin"])
        pct = x.rank(pct=True, ascending=hi) * 100
        df["s_" + k] = pct.round(1)
    for grp in GROUPS:
        ks = ["s_" + k for k, gg, _, _, fx in METRICS if gg == grp]
        sub = df[ks]
        need = math.ceil(len(ks) / 2)
        if grp == "현금":
            need = 1
        df["g_" + grp] = sub.mean(axis=1).where(sub.notna().sum(axis=1) >= need).round(1)
    gs = df[["g_" + g for g in GROUPS]]
    df["total"] = gs.mean(axis=1).where(gs.notna().sum(axis=1) >= 3).round(1)


def load_inputs() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.Timestamp]:
    """저장된 데이터에서 (fin, cf, filings, info, asof). 대상 = 오늘 기준 KOSPI200·KOSDAQ150."""
    from src import krx_api
    from src.data import dart, dart_cf, dart_fin
    from src.universe import kis_master, krx_daily, membership

    codes = set(kis_master.current_members("KOSPI200")) | set(kis_master.current_members("KOSDAQ150"))
    try:
        sec = kis_master.sectors()
    except Exception:  # noqa: BLE001
        sec = {}
    names = membership.load_names()
    rows = {}
    asof = None
    for ds, label in (("ksq", "코스닥"), ("stk", "코스피")):
        days = krx_daily.saved_days(ds)
        if not days:
            continue
        asof = max(asof, pd.Timestamp(days[-1])) if asof is not None else pd.Timestamp(days[-1])
        r = krx_daily.load_snapshots(ds, start=days[-1])
        for c, n, cap in zip(r["ISU_CD"].astype(str), r["ISU_NM"].astype(str), r["MKTCAP"].map(krx_api.to_num)):
            if c in codes:
                rows[c] = {"name": n or names.get(c, c), "market": label, "sector": sec.get(c, "기타"), "mcap": cap}
    info = pd.DataFrame.from_dict(rows, orient="index")
    asof = asof or pd.Timestamp.today().normalize()
    parts = [x for x in (dart.load_all(start=asof - pd.DateOffset(years=3)), dart.load_corps()) if len(x)]
    fl = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=[*dart.COLS])
    fl["stock_code"] = fl["stock_code"].astype(str).str.zfill(6)
    fl = fl.drop_duplicates("rcept_no")
    return dart_fin.load_all(), dart_cf.load_all(), fl, info, asof
