"""DART 현금흐름 수집 (현재 KOSPI200·KOSDAQ150, 회사·보고서마다 1~2 호출).

  python scripts/collect_cf.py --backfill            # 사업보고서 2016~작년 + 최신 분기 보고서와 작년 같은 보고서 (약 4,500 호출)
  python scripts/collect_cf.py --update              # 최신 분기 보고서·작년 같은 보고서·작년 사업보고서 다시 (정정 반영), 빠진 회사 채움
  python scripts/collect_cf.py --repair             # 영업현금흐름은 있는데 설비투자·배당이 빈 회사만 다시 받아 바꾼다 (계정 인식 규칙을 고친 뒤)
  python scripts/collect_cf.py --status

보고서 파일마다 빠진 회사만 받아 합치므로 끊겨도 다시 돌리면 이어서 받는다.
"""
from __future__ import annotations

import argparse
import sys

import _boot  # noqa: F401
import pandas as pd

from src import cli
from src.data import dart_cf as cf
from src.data import dart_fin as f
from src.universe import kis_master

START_YEAR = 2016


def targets() -> list[tuple[str, str]]:
    """(corp_code, stock_code) — 오늘 기준 KOSPI200·KOSDAQ150."""
    codes = set(kis_master.current_members("KOSPI200")) | set(kis_master.current_members("KOSDAQ150"))
    cc = f.corp_codes().set_index("stock_code")["corp_code"]
    return sorted((cc[c], c) for c in codes if c in cc.index)


def latest_interim(today: pd.Timestamp) -> tuple[int, str] | None:
    """분기 말에서 40일 지난 가장 최근 분기·반기 보고서 (사업보고서 제외)."""
    for y in (today.year, today.year - 1):
        for r, (m, d) in (("11014", (9, 30)), ("11012", (6, 30)), ("11013", (3, 31))):
            if pd.Timestamp(year=y, month=m, day=d) + pd.Timedelta(days=40) <= today:
                return y, r
    return None


def slots(today: pd.Timestamp) -> list[tuple[int, str]]:
    last_annual = today.year - 1 if pd.Timestamp(year=today.year, month=4, day=10) <= today else today.year - 2
    out = [(y, "11011") for y in range(START_YEAR, last_annual + 1)]
    li = latest_interim(today)
    if li and li[0] > last_annual:
        out += [li, (li[0] - 1, li[1])]
    return out


def fill(log, y: int, r: str, tg: list[tuple[str, str]], refresh: bool) -> int:
    old = pd.DataFrame(columns=cf.COLS) if refresh else cf.load(y, r)
    have = set(old["corp_code"].astype(str))
    todo = [(c, s) for c, s in tg if c not in have]
    if not todo:
        return 0
    parts, n = [old], 0
    try:
        for c, s in todo:
            parts.append(cf.fetch_one(c, s, y, r))
            n += 1
            if n % 50 == 0:
                cf.save(y, r, pd.concat(parts, ignore_index=True))
                log.info("%d %s: %d/%d", y, r, n, len(todo))
    except f.DartFinError as e:
        cf.save(y, r, pd.concat(parts, ignore_index=True))
        log.error("%d %s: %s — 받은 %d개까지 저장. 다시 돌리면 이어서 받는다", y, r, e, n)
        return 2
    df = pd.concat(parts, ignore_index=True)
    cf.save(y, r, df)
    none = int((df["item"] == "_none").sum())
    log.info("%d %s: %d개 회사 받음 (현금흐름 없음 %d)", y, r, n, none)
    return 0


def repair(log, y: int, r: str) -> int:
    """영업현금흐름은 있는데 유형자산 취득이나 배당금 지급이 빈 회사만 다시 받는다."""
    old = cf.load(y, r)
    if old.empty:
        return 0
    piv = old.pivot_table(index=["corp_code", "stock_code"], columns="item", values="value", aggfunc="first")
    for c in ("ocf", "capex_ppe", "div_paid"):
        if c not in piv:
            piv[c] = float("nan")
    bad = piv[piv["ocf"].notna() & (piv["capex_ppe"].isna() | piv["div_paid"].isna())].index.tolist()
    if not bad:
        return 0
    parts, fixed = [], 0
    try:
        for c, s in bad:
            new = cf.fetch_one(c, s, y, r)
            before = set(old.loc[old["corp_code"] == c, "item"])
            fixed += bool(set(new["item"]) - before)
            parts.append(new)
    except f.DartFinError as e:
        log.error("%d %s: %s — 고친 회사까지 저장하지 않고 멈춘다", y, r, e)
        return 2
    keep = old[~old["corp_code"].isin([c for c, _ in bad])]
    cf.save(y, r, pd.concat([keep, *parts], ignore_index=True))
    log.info("%d %s: %d개 회사 다시 받음, 항목이 늘어난 회사 %d", y, r, len(bad), fixed)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--backfill", action="store_true")
    g.add_argument("--update", action="store_true")
    g.add_argument("--repair", action="store_true")
    g.add_argument("--status", action="store_true")
    a = ap.parse_args()
    log = cli.setup("collect_cf")
    today = pd.Timestamp.today().normalize()
    if a.status:
        for y, r in slots(today):
            d = cf.load(y, r)
            log.info("%d %s: 회사 %d (자료 없음 %d)", y, r, d["corp_code"].nunique(), int((d["item"] == "_none").sum()))
        return
    if a.repair:
        for y, r in slots(today):
            if repair(log, y, r):
                sys.exit(2)
        return
    tg = targets()
    log.info("대상 %d개 회사 (KOSPI200·KOSDAQ150)", len(tg))
    sl = slots(today)
    redo = set(sl[-3:]) if a.update else set()  # 최신 분기·작년 같은 분기·작년 사업보고서는 정정 반영으로 다시
    for y, r in sl:
        if fill(log, y, r, tg, refresh=(y, r) in redo):
            sys.exit(2)


if __name__ == "__main__":
    main()
