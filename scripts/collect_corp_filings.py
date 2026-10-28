"""회사별 DART 공시 목록 — 월별 목록(유가증권만)에 없는 KOSDAQ150 종목 (발굴 탭의 자사주·IR 공시).

  python scripts/collect_corp_filings.py              # 최근 3년, 받은 회사는 마지막 접수일 이후만 이어 받는다
  python scripts/collect_corp_filings.py --refresh    # 처음부터 다시
"""
from __future__ import annotations

import argparse
import sys

import _boot  # noqa: F401
import pandas as pd

from src import cli
from src.data import dart
from src.data import dart_fin as f
from src.universe import kis_master

YEARS = 3


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args()
    log = cli.setup("collect_corp_filings")
    today = pd.Timestamp.today().normalize()
    cc = f.corp_codes().set_index("stock_code")["corp_code"]
    codes = [c for c in kis_master.current_members("KOSDAQ150") if c in cc.index]
    d = dart.corp_dir()
    d.mkdir(parents=True, exist_ok=True)
    n = 0
    for c in codes:
        p = d / f"{cc[c]}.csv"
        old = pd.read_csv(p, dtype=str, encoding="utf-8-sig") if p.exists() and not a.refresh else pd.DataFrame(columns=dart.COLS)
        bgn = (pd.Timestamp(old["rcept_dt"].max()) if len(old) else today - pd.DateOffset(years=YEARS))
        try:
            new = dart.fetch_corp(cc[c], f"{bgn:%Y%m%d}", f"{today:%Y%m%d}")
        except dart.DartError as e:
            log.error("%s: %s — 여기까지 저장. 다시 돌리면 이어 받는다", c, e)
            sys.exit(2)
        pd.concat([old, new.astype(str)], ignore_index=True).drop_duplicates("rcept_no").to_csv(p, index=False, encoding="utf-8-sig")
        n += 1
    log.info("KOSDAQ150 %d개 회사 공시 목록 갱신", n)


if __name__ == "__main__":
    main()
