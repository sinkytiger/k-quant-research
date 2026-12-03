"""DART 잠정실적 공시 원문 수집·파싱 (src/data/dart_prelim.py).

  python scripts/collect_prelim.py --since 2026-10-14             # 그날 이후 접수분 (원문은 캐시, 없는 것만 받는다)
  python scripts/collect_prelim.py --since 2026-10-14 --until 2026-10-28 --show 20
  python scripts/collect_prelim.py --since 2016-01-01 --refresh   # 원문을 다시 받아 파싱 (보통은 캐시를 다시 파싱)
  python scripts/collect_prelim.py --status
  python scripts/collect_prelim.py --lists                        # 유니버스 이력 종목 중 유가증권 목록이 2016-06 까지 덮지 못하는 회사의 공정공시 목록 (2016~)
  python scripts/collect_prelim.py --since 2016-01-01 --universe  # 유니버스 이력 종목(시총 상위 200 이력)의 공시만 원문을 받는다

공시 목록은 scripts/collect_dart.py --update (유가증권 월별)·collect_corp_filings.py (회사별)가 먼저 받아 둔 것을 쓴다.
"""
from __future__ import annotations

import argparse
import sys

import _boot  # noqa: F401
import pandas as pd

from src import cli
from src.data import dart_fin as f
from src.data import dart_prelim as P


def show(log, docs: pd.DataFrame, vals: pd.DataFrame, n: int) -> None:
    """최근 공시 n건: 당해 매출·영업이익·순이익(원문 단위)과 전년동기 대비 증감률(원문/계산)."""
    v = P.latest_values(vals, docs)
    v = v[v["basis"] == "당해"]
    if v.empty:
        return
    rows = []
    for rc, g in v.groupby("rcept_no", sort=False):
        g = g.set_index("item")
        h = g.iloc[0]
        r = {"접수일": h["rcept_dt"], "회사": h["corp_name"], "구분": h["fs"], "기간": f"{h['cur_start']}~{h['cur_end']}", "단위": h["unit"]}
        for it, nm in (("revenue", "매출"), ("op", "영업이익"), ("ni", "순이익")):
            if it in g.index:
                x = g.loc[it]
                r[nm] = f"{x['cur']:,.0f}"
                r[f"{nm} YoY"] = f"{x['yoy_rate']:.1f}/{x['yoy_rate_calc']:.1f}" if x["yoy_rate"] == x["yoy_rate"] else (x["yoy_turn"] or "-")
        r["플래그"] = ";".join(sorted({fl for s in g["flags"].fillna("") for fl in s.split(";") if fl}))
        rows.append(r)
    t = pd.DataFrame(rows).sort_values("접수일").tail(n)
    with pd.option_context("display.width", 250, "display.max_columns", 30, "display.max_colwidth", 30):
        log.info("최근 %d건 (YoY = 원문/계산, %%)\n%s", len(t), t.to_string(index=False))


def status(log) -> None:
    d = P.load_docs()
    if d.empty:
        log.info("파싱 결과 없음")
        return
    log.info("공시 %d건 (%s ~ %s), 값 %d줄", len(d), d["rcept_dt"].min(), d["rcept_dt"].max(), len(P.load_values()))
    log.info("상태: %s", d["status"].value_counts().to_dict())
    log.info("기간: %s", d["period"].replace("", "(모름)").value_counts().to_dict())
    log.info("정정 %d건, 자회사 %d건", int(d["correction"].astype(str).str.lower().eq("true").sum()), int((d["subsidiary"] != "").sum()))
    fl = d["flags"].fillna("").str.split(";").explode()
    fl = fl[(fl != "") & ~fl.str.contains("원문 없음")]
    log.info("플래그(공시 수): %s", fl.value_counts().to_dict())


LIST_START = "2016-01-01"


def fill_lists(log) -> None:
    """KOSDAQ 기간이 있는 유니버스 종목(유가증권 목록에 없거나 2016-07 이후에야 나오는 회사)의 공정공시(I002) 목록을 받는다.
    회사별 파일을 통째로 다시 쓴다(공시 몇 쪽이라 이어 받기보다 단순)."""
    from src.data import dart
    from src.universe import membership

    first = dart.load_all(LIST_START).groupby("stock_code")["rcept_dt"].min()
    cc = f.corp_codes().set_index("stock_code")["corp_code"]
    codes = [c for c in sorted(membership.all_members())
             if c in cc.index and (c not in first.index or first[c] > pd.Timestamp("2016-06-30"))]
    d = P.i002_dir()
    d.mkdir(parents=True, exist_ok=True)
    today = pd.Timestamp.today().normalize()
    n = 0
    for c in codes:
        try:
            df = dart.fetch_corp(cc[c], LIST_START.replace("-", ""), f"{today:%Y%m%d}", detail="I002")
        except dart.DartError as e:
            log.error("%s: %s — 받은 회사까지 저장했다. 다시 돌리면 처음부터 다시 받는다", c, e)
            sys.exit(2)
        df.to_csv(d / f"{cc[c]}.csv", index=False, encoding="utf-8-sig")
        n += len(df)
    log.info("공정공시 목록: 회사 %d곳, 공시 %d건 → %s", len(codes), n, d)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", help="접수일 시작 YYYY-MM-DD")
    ap.add_argument("--until", help="접수일 끝 YYYY-MM-DD (기본 오늘)")
    ap.add_argument("--refresh", action="store_true", help="원문을 다시 받는다")
    ap.add_argument("--show", type=int, default=0, help="최근 n건 표 출력")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--lists", action="store_true", help="유니버스 종목의 KOSDAQ 기간 공정공시 목록 받기")
    ap.add_argument("--universe", action="store_true", help="유니버스 이력 종목의 공시만")
    a = ap.parse_args()
    log = cli.setup("collect_prelim")
    if a.status:
        status(log)
        return
    if a.lists:
        fill_lists(log)
        return
    if not a.since:
        ap.error("--since, --lists 또는 --status")
    t = P.targets(a.since, a.until)
    if a.universe:
        from src.universe import membership

        t = t[t["stock_code"].isin(set(membership.all_members()))].reset_index(drop=True)
    cached = sum(P.doc_path(r).exists() for r in t["rcept_no"])
    log.info("대상 %d건 (%s ~ %s, 원문 캐시 %d건): %s", len(t), a.since, a.until or "오늘", cached,
             t["report_nm"].str.strip().value_counts().to_dict())
    try:
        docs, vals = P.collect(t, refresh=a.refresh, log=log)
    except f.DartFinError as e:
        log.error("%s — 받은 데까지 저장했다. 다시 돌리면 캐시에서 이어 간다", e)
        sys.exit(2)
    P.save(docs, vals)
    log.info("저장: %s (%d건), %s (%d줄)", P.docs_path(), len(docs), P.values_path(), len(vals))
    log.info("상태: %s", docs["status"].value_counts().to_dict())
    bad = docs[docs["flags"].fillna("") != ""]
    if len(bad):
        log.info("플래그 공시 %d건:\n%s", len(bad), bad[["rcept_no", "corp_name", "status", "flags"]].to_string(index=False))
    if a.show:
        show(log, P.load_docs(), P.load_values(), a.show)


if __name__ == "__main__":
    main()
