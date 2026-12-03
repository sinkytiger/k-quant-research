"""잠정실적 재료 (docs/prereg/2026-12-03_alpha_factory_v2.md "재료 추가").

- table(): 파싱 결과에서 쓸 공시만 골라 공시 한 줄(당기·전년동기 매출·영업이익·순이익, 원 환산 배수)로 만든다.
- panels(table, days, cols): 그날 아는 공시만으로 날짜×종목 패널을 만든다(시점 규칙은 등록 문서 그대로).
  아는 날 = 접수일 다음 거래일. 회사마다 아는 공시 중 키(당기 끝, 연결 우선, 접수일, 접수번호)가 가장 큰 것을 쓴다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

ITEMS = ("revenue", "op", "ni")
BAD_FLAGS = {"unit_missing", "unit_big", "unit_small", "unit_fin", "bad_number", "period_future"}
STALE_DAYS = 200
COLS = ["stock_code", "rcept_no", "rcept_dt", "fs", "cur_end", "unit_won"] + [f"{k}_{i}" for i in ITEMS for k in ("cur", "yoy")]


def table() -> pd.DataFrame:
    from src.data import dart_prelim as P

    d = P.load_docs()
    flag_names = d["flags"].fillna("").str.split(";").map(lambda fl: {x.split(":")[0].strip() for x in fl if x})
    d = d[(d["status"] == "ok") & (d["subsidiary"].fillna("") == "") & ~flag_names.map(lambda s: bool(s & BAD_FLAGS))]
    v = P.load_values()
    v = v[v["rcept_no"].isin(set(d["rcept_no"])) & (v["basis"] == "당해") & v["item"].isin(ITEMS)].copy()
    span = (pd.to_datetime(v["cur_end"], errors="coerce") - pd.to_datetime(v["cur_start"], errors="coerce")).dt.days
    v = v[span.between(80, 100)]
    if v.empty:
        return pd.DataFrame(columns=COLS)
    w = v.pivot_table(index="rcept_no", columns="item", values=["cur", "yoy"], aggfunc="first")
    w.columns = [f"{a}_{b}" for a, b in w.columns]
    head = v.drop_duplicates("rcept_no").set_index("rcept_no")[["stock_code", "rcept_dt", "fs", "cur_end", "unit_won"]]
    out = head.join(w).reset_index()
    for c in COLS:
        if c not in out:
            out[c] = np.nan
    out["rcept_dt"] = pd.to_datetime(out["rcept_dt"])
    out["cur_end"] = pd.to_datetime(out["cur_end"])
    out["unit_won"] = pd.to_numeric(out["unit_won"], errors="coerce")
    return out[COLS]


def panels(tbl: pd.DataFrame, days: pd.DatetimeIndex, cols) -> dict[str, pd.DataFrame]:
    """반환: cur_*/yoy_*(원), cur_end, age(아는 날부터 지난 거래일 수). 당기 끝이 STALE_DAYS 넘게 지난 날은 결측."""
    t = tbl[tbl["stock_code"].isin(set(cols))].copy()
    t["k"] = days.searchsorted(t["rcept_dt"].to_numpy(), side="right")  # 접수일 다음 거래일의 위치
    t = t[t["k"] < len(days)]
    t["fs_rank"] = (t["fs"] == "연결").astype(int)
    t = t.sort_values(["k", "rcept_no"])
    names = [f"{k}_{i}" for i in ITEMS for k in ("cur", "yoy")]
    out = {n: pd.DataFrame(np.nan, index=days, columns=list(cols)) for n in names + ["age", "end"]}
    for code, g in t.groupby("stock_code"):
        best, rows = None, []
        for r in g.itertuples(index=False):
            key = (r.cur_end, r.fs_rank, r.rcept_dt, r.rcept_no)
            if best is None or key > best[0]:
                best = (key, r)
                rows.append((r.k, r))
        for (k, r), nxt in zip(rows, [x[0] for x in rows[1:]] + [len(days)]):
            sl = slice(k, nxt)
            for n in names:
                out[n].iloc[sl, out[n].columns.get_loc(code)] = getattr(r, n) * r.unit_won
            out["age"].iloc[sl, out["age"].columns.get_loc(code)] = np.arange(nxt - k)
            out["end"].iloc[sl, out["end"].columns.get_loc(code)] = r.cur_end.toordinal()
    end = out.pop("end")
    stale = end.rsub(pd.Series([d.toordinal() for d in days], index=days), axis=0) > STALE_DAYS
    return {n: x.mask(stale) for n, x in out.items()}


def fields(tbl: pd.DataFrame, days: pd.DatetimeIndex, cap: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """등록 문서의 필드: sur_rev·sur_op·sur_ni·op_q (÷ t 시가총액), pe_age."""
    p = panels(tbl, days, cap.columns)
    c = cap.where(cap > 0)
    f = {f"sur_{n}": (p[f"cur_{i}"] - p[f"yoy_{i}"]) / c for i, n in zip(ITEMS, ("rev", "op", "ni"))}
    f["op_q"] = p["cur_op"] / c
    f["pe_age"] = p["age"]
    return f
