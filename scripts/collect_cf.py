"""DART 현금흐름 수집 (현재 KOSPI200·KOSDAQ150, 회사·보고서마다 1~2 호출).

  python scripts/collect_cf.py --backfill            # 사업보고서 2016~작년 + 최신 분기 보고서와 작년 같은 보고서 (약 4,500 호출)
  python scripts/collect_cf.py --update              # 최신 분기 보고서·작년 같은 보고서·작년 사업보고서 다시 (정정 반영), 빠진 회사 채움
  python scripts/collect_cf.py --repair             # 영업현금흐름은 있는데 설비투자·배당이 빈 회사만 다시 받아 바꾼다 (계정 인식 규칙을 고친 뒤)
  python scripts/collect_cf.py --refetch            # 모든 보고서를 다시 받는다 (약 4,900 호출, 읽는 규칙 dart_cf.RULES 가 바뀐 뒤)
                                                     # 끊기면 다시 돌린다: 같은 규칙으로 다 받은 보고서는 건너뛴다 (raw/dart/cf/refetch_done.json)
  python scripts/collect_cf.py --status

보고서 파일마다 빠진 회사만 받아 합치므로 끊겨도 다시 돌리면 이어서 받는다.
다시 받는 보고서(--update 의 최근 3개, --refetch 의 전부)는 끝까지 받은 뒤에만 파일을 바꾼다. 중간에 끊기면 옛 파일을 그대로 둔다.
다시 받았더니 자료가 없다고(_none) 나온 회사는 옛 값이 있으면 옛 값을 남기고 그 수를 로그에 적는다.
지금 지수에서 빠져 다시 받지 않은 옛 편입 회사의 줄도 그대로 남긴다(발굴 탭은 지금 편입 회사만 쓴다).
"""
from __future__ import annotations

import argparse
import json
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


def keep_old_when_none(new: pd.DataFrame, prev: pd.DataFrame, asked: set[str]) -> tuple[pd.DataFrame, int, int]:
    """새 표에 값이 없는데 옛 표에 값이 있는 회사는 옛 줄을 남긴다.
    → (표, 다시 물었는데 빈 응답이라 옛 값을 남긴 회사 수, 이번에 묻지 않은(지금 지수 밖) 회사 수)"""
    if prev is None or prev.empty:
        return new, 0, 0
    has_new = set(new.loc[new["item"] != "_none", "corp_code"].astype(str)) if len(new) else set()
    has_old = set(prev.loc[prev["item"] != "_none", "corp_code"].astype(str))
    lost = has_old - has_new
    if not lost:
        return new, 0, 0
    keep = new[~new["corp_code"].astype(str).isin(lost)] if len(new) else new
    back = prev[prev["corp_code"].astype(str).isin(lost) & (prev["item"] != "_none")]
    parts = [x for x in (keep, back) if len(x)]
    return pd.concat(parts, ignore_index=True), len(lost & asked), len(lost - asked)


def fill(log, y: int, r: str, tg: list[tuple[str, str]], refresh: bool) -> int:
    prev = cf.load(y, r) if refresh else None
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
                if not refresh:  # 다시 받는 중에는 옛 파일을 반쯤 받은 것으로 덮지 않는다
                    cf.save(y, r, pd.concat(parts, ignore_index=True))
                log.info("%d %s: %d/%d", y, r, n, len(todo))
    except f.DartFinError as e:
        if refresh:
            log.error("%d %s: %s — 다시 받기를 멈추고 옛 파일을 그대로 둔다 (%d개 받음)", y, r, e, n)
            return 2
        cf.save(y, r, pd.concat(parts, ignore_index=True))
        log.error("%d %s: %s — 받은 %d개까지 저장. 다시 돌리면 이어서 받는다", y, r, e, n)
        return 2
    df = pd.concat(parts, ignore_index=True)
    if refresh:
        df, empty, outside = keep_old_when_none(df, prev, {str(c) for c, _ in todo})
        if empty:
            log.warning("%d %s: 다시 받았더니 자료가 없다는 회사 %d개는 옛 값을 남김", y, r, empty)
        if outside:
            log.info("%d %s: 지금 지수 밖이라 다시 받지 않은 회사 %d개는 옛 줄을 그대로 둠", y, r, outside)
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


def refetch_done_path():
    return cf.cf_dir() / "refetch_done.json"


def refetch(log, sl: list[tuple[int, str]], tg: list[tuple[str, str]]) -> int:
    """모든 보고서를 지금 규칙(cf.RULES)으로 다시 받는다. 다 받은 보고서는 표시해 두고, 다시 돌리면 건너뛴다."""
    p = refetch_done_path()
    st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    done = set(st.get("done", [])) if st.get("rules") == cf.RULES else set()
    log.info("대상 %d개 회사, 규칙 %s, 이미 받은 보고서 %d/%d", len(tg), cf.RULES, len(done & {f"{y}_{r}" for y, r in sl}), len(sl))
    for y, r in sl:
        if f"{y}_{r}" in done:
            continue
        if fill(log, y, r, tg, refresh=True):
            return 2
        done.add(f"{y}_{r}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"rules": cf.RULES, "done": sorted(done)}, ensure_ascii=False), encoding="utf-8")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--backfill", action="store_true")
    g.add_argument("--update", action="store_true")
    g.add_argument("--repair", action="store_true")
    g.add_argument("--refetch", action="store_true")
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
    if a.refetch:
        sys.exit(refetch(log, slots(today), targets()))
    tg = targets()
    log.info("대상 %d개 회사 (KOSPI200·KOSDAQ150)", len(tg))
    sl = slots(today)
    redo = set(sl[-3:]) if a.update else set()  # 최신 분기·작년 같은 분기·작년 사업보고서는 정정 반영으로 다시
    for y, r in sl:
        if fill(log, y, r, tg, refresh=(y, r) in redo):
            sys.exit(2)


if __name__ == "__main__":
    main()
