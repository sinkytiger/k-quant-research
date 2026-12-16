"""지정한 종목들의 하루 시세를 한국투자증권 일봉으로 받아 KRX 열 이름 CSV 한 개로 쓴다 (임시 값, 조회만).

ecc-kr-stock-flow 의 장 전 갱신(08:10)이 부른다. 그 시각에는 공공데이터포털(다음 영업일 오전~13시)에도
K-quant 매일 배치(08:40)에도 전 거래일 값이 아직 없다.

- K-quant 데이터는 읽기만 한다: 이름·시장·상장주식수는 --day 바로 앞 stk·ksq 스냅샷에서 가져온다.
- 쓰는 것은 --out 파일 하나뿐 (임시 파일에 쓰고 바꿔 끼운다). 열은 KRX 일별매매 열 + PROVISIONAL.
- 못 받은 종목이 2% 를 넘거나 시간 한도를 넘기면 파일을 쓰지 않고 종료 코드 1 (price_source.provisional_stock_rows).
- --day 는 오늘보다 앞선 날만 받는다 (장 중에 오늘 봉을 받아 굳히지 않게).

  python scripts/kis_closes.py --day 20261216 --out C:/.../20261216.csv --codes 005930 000660 ...
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

import _boot  # noqa: F401

from src import cli, kis, krx_api
from src.universe import krx_daily, price_source

MARKET_DS = ("stk", "ksq")


def base_rows(day: date) -> dict[str, dict]:
    """종목코드 -> --day 바로 앞 stk·ksq 스냅샷 행. 두 시장 중 하나라도 앞 파일이 없으면 KrxApiError."""
    out = {}
    for ds in MARKET_DS:
        before = [d for d in krx_daily.saved_days(ds) if d.date() < day]
        if not before:
            raise krx_api.KrxApiError(f"{ds}: {day:%Y-%m-%d} 앞 스냅샷이 없다 (이름·시장을 가져올 곳이 없음)")
        for r in krx_daily.read_rows(ds, before[-1]):
            out[str(r["ISU_CD"]).zfill(6)] = r
    return out


def run(day: date, codes: list[str], out: Path, log) -> int:
    if day >= date.today():
        log.error("%s 는 오늘이거나 뒤다: 지난 거래일만 받는다", day)
        return 1
    if day.weekday() >= 5:
        log.error("%s 는 주말이다", day)
        return 1
    codes = list(dict.fromkeys(str(c).strip().zfill(6) for c in codes if str(c).strip()))
    if not codes:
        log.error("종목이 없다")
        return 1
    try:
        base = base_rows(day)
        unknown = [c for c in codes if c not in base]
        if len(unknown) > int(len(codes) * price_source.MISSING_OK):
            log.error("K-quant 직전 스냅샷에 없는 종목이 %d/%d개라 받지 않는다: %s", len(unknown), len(codes),
                      " ".join(unknown[:20]))
            return 1
        rows = price_source.provisional_stock_rows([base[c] for c in codes if c in base], f"{day:%Y%m%d}", log)
    except (krx_api.KrxApiError, kis.KisError) as e:
        log.error("임시 시세 실패: %s", e)
        return 1
    if unknown:
        log.warning("K-quant 직전 스냅샷에 없어 못 받은 종목 %d개: %s", len(unknown), " ".join(unknown[:20]))
    krx_daily.write_rows(out, rows)
    log.info("임시 시세 %s: %d/%d종목 -> %s", day, len(rows), len(codes), out)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--day", required=True, help="YYYYMMDD (지난 거래일)")
    ap.add_argument("--out", required=True, help="쓸 CSV 경로")
    ap.add_argument("--codes", nargs="+", required=True)
    a = ap.parse_args(argv)
    log = cli.setup("kis_closes")
    try:
        day = datetime.strptime(a.day, "%Y%m%d").date()
    except ValueError:
        log.error("--day 형식이 YYYYMMDD 가 아니다: %s", a.day)
        return 1
    return run(day, a.codes, Path(a.out), log)


if __name__ == "__main__":
    sys.exit(main())
