"""유니버스 수집: 일별 스냅샷 → 종목별 수정주가·시가총액·벤치마크·시점별 유니버스.

공식 API 만 쓴다. 로그인 스크래핑(pykrx)은 쓰지 않는다.
확정 값 출처: KRX Open API (2027-01-29 종료) → 공공데이터포털 (src/universe/price_source.py, KQ_PRICE_SOURCE).
공공데이터포털일 때는 아직 안 올라온 전 거래일을 한국투자증권 값으로 임시로 채우고, 확정 값이 오면 바꿔 끼운다.

  python scripts/collect_universe.py --check
  python scripts/collect_universe.py --backfill --period 11y     # 재실행 안전, 하루 한도 넘으면 다음날 이어서
  python scripts/collect_universe.py --membership --start 2016-01-01   # 시총 상위 200 월초 스냅샷 (API 호출 없음)
  python scripts/collect_universe.py --status
  python scripts/collect_universe.py --source-check 5 [--source-check-kis]   # 저장 파일을 공공데이터포털(·한국투자증권)과 대조
일일 증분: --update   코스닥까지: --markets stk ksq

스냅샷에는 그날 상장된 전 종목이 들어 있어 상폐·합병 종목 시세가 자동으로 포함된다.
유니버스는 실제 KOSPI200 이 아니라 "직전 거래일 시총 상위 200 보통주(버퍼 220)"다 (membership.py).
"""
from __future__ import annotations

import argparse
import sys

import _boot  # noqa: F401
import pandas as pd

from src import cli, config, kis, krx_api
from src.universe import krx_daily, marketcap, membership, prices, price_source, provisional


def do_membership(log, start: str, end: str | None) -> int:
    built = membership.build(start, end)
    if not built:
        log.error("시가총액 스냅샷이 없다. --backfill 먼저. (survivorship_safe=False)")
        return 1
    m = membership.load_membership()
    log.info("유니버스 월초 스냅샷 %d개 (%s~%s), 누적 종목 %d개",
             len(built), f"{min(built):%Y-%m-%d}", f"{max(built):%Y-%m-%d}", len(membership.all_members(m)))
    return 0


def collect_snapshots(log, datasets: list[str], start, end) -> int:
    """평일마다 datasets 스냅샷. 이미 있는 날·휴장일은 건너뛴다. 한도에 걸리면 멈추고 2 반환."""
    # 휴장일 달력(stk)을 먼저 채워야 다른 데이터셋이 휴장일을 호출하지 않는다
    datasets = sorted(datasets, key=lambda d: d != krx_daily.CALENDAR_DS)
    failed = 0
    for ds in datasets:
        days = krx_daily.candidate_days(start, end)
        if ds != krx_daily.CALENDAR_DS:  # 거래일로 확인된 날만
            cal = set(krx_daily.saved_days(krx_daily.CALENDAR_DS))
            days = [d for d in days if d in cal] if cal else days
        have = set(krx_daily.saved_days(ds))
        todo = [d for d in days if d not in have]
        log.info("[%s] 대상 %d일, 있음 %d, 받을 것 %d (오늘 사용 %d건)",
                 ds, len(days), len(days) - len(todo), len(todo), krx_api.used_today())
        stats = {"saved": 0, "holiday": 0, "missing": 0, "exists": 0}
        for i, d in enumerate(todo, 1):
            try:
                stats[krx_daily.collect_day(ds, d)] += 1
            except krx_api.QuotaExceeded as e:
                log.warning("%s", e)
                return 2
            except krx_api.KrxApiError as e:
                log.error("%s", e)
                if "401" in str(e) or getattr(e, "fatal", False):
                    return 1
                failed += 1
                continue
            if i % 100 == 0 or i == len(todo):
                log.info("[%s] %d/%d %s  %s", ds, i, len(todo), f"{d:%Y-%m-%d}", stats)
    if failed:
        log.error("받지 못한 날 %d건 (위 오류). 다음 실행에서 다시 받는다", failed)
        return 1
    return 0


def rebuild(log, markets: list[str] | None = None) -> None:
    """스냅샷 → 종목별 수정주가·시총·종목명·벤치.

    markets 인자와 상관없이 받아 둔 시장(stk, ksq)을 **모두 합쳐** 종목별로 한 번에 만든다.
    코스닥→코스피 이전상장 종목(카카오, 셀트리온 등)은 같은 코드로 두 시장에 나타나므로,
    시장별로 따로 쓰면 뒤에 쓴 시장이 앞의 이력을 덮어쓴다.
    """
    parts = []
    for ds in krx_daily.MARKETS:
        tidy = krx_daily.tidy_stock(krx_daily.load_snapshots(ds))
        if tidy.empty:
            continue
        log.info("[%s] %d행 (%s~%s)", ds, len(tidy), f"{tidy['Date'].min():%Y-%m-%d}", f"{tidy['Date'].max():%Y-%m-%d}")
        if ds == "stk":
            log.info("[stk] 시가총액 스냅샷 %d일", krx_daily.build_marketcap(tidy))
        parts.append(tidy)
    if not parts:
        log.warning("스냅샷 없음")
        return
    tidy = pd.concat(parts, ignore_index=True)
    del parts
    built = krx_daily.build_prices(tidy)
    moved = krx_daily.transferred_codes(tidy)
    log.info("종목별 수정주가 %d종목 저장 (시장 이전 종목 %d개 이어 붙임)", len(built), len(moved))
    membership.save_names(krx_daily.names_from(tidy))
    b = krx_daily.build_bench()
    log.info("벤치마크: %s", b)


def provisional_step(log, step: str) -> int:
    """임시 값 바꿔 끼우기(refresh)·채우기(fill). 실패하면 로그에 남기고 나머지 수집은 계속한다."""
    try:
        if step == "refresh":
            s = provisional.refresh(log)
            if any(s.values()):
                log.info("임시 값: 확정으로 바꿈 %d, 아직 확정 없음 %d (%d일 넘은 것 %d), 덜 와서 안 바꿈 %d",
                         s["replaced"], s["waiting"], provisional.STALE_DAYS, s["stale"], s["refused"])
            if s["stale"] or s["refused"]:
                return 1
        else:
            done = provisional.fill(log)
            if done:
                log.info("한국투자증권 임시 값으로 채운 날: %s (확정 값이 오면 바꿔 끼운다)", " ".join(done))
    except krx_api.QuotaExceeded as e:
        log.warning("%s", e)
        return 2
    except (krx_api.KrxApiError, kis.KisError) as e:
        log.error("임시 값 %s 실패: %s", step, e)
        return 1
    return 0


def last_official_day() -> pd.Timestamp | None:
    marks = krx_daily.provisional_days().get(krx_daily.CALENDAR_DS, [])
    days = [d for d in krx_daily.saved_days(krx_daily.CALENDAR_DS) if f"{d:%Y%m%d}" not in marks]
    return days[-1] if days else None


def do_backfill(log, period: str, markets: list[str]) -> int:
    start = cli.parse_period(period)
    end = pd.Timestamp.today().normalize()
    rc = provisional_step(log, "refresh")
    rc |= collect_snapshots(log, markets + ["idx_kospi", "idx_kosdaq", "etf"], start, end)
    rc |= provisional_step(log, "fill") if not rc & 2 else 0
    rebuild(log, markets)
    do_membership(log, "2016-01-01", None)
    if rc & 2:
        log.info("KRX API 하루 한도 보호로 멈췄다. 내일 같은 명령을 다시 실행하면 이어서 받는다.")
    return rc


LOOKBACK_DAYS = 30


def do_update(log, markets: list[str]) -> int:
    log.info("시세 확정 값 출처: %s", price_source.official())
    rc = provisional_step(log, "refresh")
    # 마지막 '확정' 날 기준으로 30일 앞부터 다시 본다: 임시로 채운 날의 ETF, 늦게 올라온 데이터셋을 받기 위해.
    # 이미 있는 파일·휴장일은 호출하지 않는다.
    last = last_official_day()
    start = (last - pd.Timedelta(days=LOOKBACK_DAYS)) if last is not None else cli.parse_period("10y")
    end = pd.Timestamp.today().normalize()
    rc |= collect_snapshots(log, markets + ["idx_kospi", "idx_kosdaq", "etf"], start, end)
    rc |= provisional_step(log, "fill") if not rc & 2 else 0
    rebuild(log, markets)
    do_membership(log, "2016-01-01", None)
    return rc


def do_etf_refresh(log, days: int) -> int:
    """최근 days 거래일의 ETF 스냅샷을 전 종목으로 다시 받는다 (예전 파일은 벤치 4종목만 있었다)."""
    cal = krx_daily.saved_days(krx_daily.CALENDAR_DS)[-days:]
    stats = {"saved": 0, "holiday": 0, "missing": 0, "exists": 0}
    for i, d in enumerate(cal, 1):
        try:
            stats[krx_daily.collect_day("etf", d, force=True)] += 1
        except krx_api.QuotaExceeded as e:
            log.warning("%s", e)
            return 2
        except krx_api.KrxApiError as e:
            log.error("%s", e)
            return 1
        if i % 50 == 0 or i == len(cal):
            log.info("[etf 전 종목] %d/%d %s %s", i, len(cal), f"{d:%Y-%m-%d}", stats)
    return 0


def do_status(log) -> int:
    m = membership.load_membership()
    members = membership.all_members(m)
    print("=" * 60)
    print(f"데이터 폴더: {config.DATA}")
    for ds in krx_daily.DATASETS:
        days = krx_daily.saved_days(ds)
        if days:
            print(f"KRX 스냅샷 {ds}: {len(days)}일 ({days[0]:%Y-%m-%d} ~ {days[-1]:%Y-%m-%d})")
    print(f"확인된 휴장일: {len(krx_daily.load_holidays())}일, 오늘 API 사용 {krx_api.used_today()}건")
    from src import data_go_kr
    marks = krx_daily.provisional_days()
    print(f"확정 값 출처: {price_source.official()} (공공데이터포털 오늘 {data_go_kr.used_today()}건), "
          f"임시 값 날: {marks or '없음'}")
    if m:
        print(f"유니버스(시총 상위 200) 스냅샷: {len(m)}개 ({min(m):%Y-%m-%d} ~ {max(m):%Y-%m-%d}), 누적 종목 {len(members)}개")
    else:
        print("유니버스 스냅샷: 없음 (--membership) → survivorship_safe=False")
    files = sorted(p.stem for p in config.PRICES_DIR.glob("*.csv")) if config.PRICES_DIR.exists() else []
    print(f"종목별 일봉 파일: {len(files)}개")
    if members:
        missing = [c for c in members if c not in set(files)]
        print(f"  편입 이력 종목 중 일봉 없음: {len(missing)}개" +
              (f" ({' '.join(missing[:20])})" if missing else ""))
        dl = prices.delisted_guess(members)
        print(f"  편입 이력 종목 중 상장폐지/합병 추정: {len(dl)}개")
        span = (max(m) - min(m)).days / 365.25
        if span >= 5 and len(dl) == 0:
            print("  [경고] 10년 구간에서 상폐/합병 추정이 0이면 정상이 아니다. 생존편향이 남아 있다.")
    else:
        dl = prices.delisted_guess(files)
        print(f"  전 종목 중 상장폐지/합병 추정: {len(dl)}개")
    for name in krx_daily.BENCH_SOURCES:
        df = prices.load_bench(name)
        print(f"벤치 {name}: " + (f"{df.index.min():%Y-%m-%d} ~ {df.index.max():%Y-%m-%d} ({len(df)}행)" if len(df) else "없음"))
    caps = marketcap.saved_days()
    print(f"시가총액 스냅샷: {len(caps)}일" + (f" ({caps[0]:%Y-%m-%d} ~ {caps[-1]:%Y-%m-%d})" if caps else ""))
    print(f"종목명 캐시: {len(membership.load_names())}개")
    safe = bool(m) and bool(members) and all(c in set(files) for c in members)
    print(f"survivorship_safe={safe}")
    print("=" * 60)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="KRX Open API·KIS 접근 점검")
    ap.add_argument("--membership", action="store_true", help="시총 상위 200 월초 유니버스 재구성 (API 호출 없음)")
    ap.add_argument("--backfill", action="store_true", help="KRX 스냅샷 백필 + 재구성")
    ap.add_argument("--update", action="store_true", help="마지막 스냅샷 이후 증분 + 재구성")
    ap.add_argument("--bench", action="store_true", help="벤치마크만 재구성")
    ap.add_argument("--rebuild", action="store_true", help="API 호출 없이 스냅샷으로 재구성만")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--etf-refresh", type=int, default=0, metavar="N", help="최근 N 거래일 ETF 스냅샷을 전 종목으로 다시 받기")
    ap.add_argument("--source-check", type=int, default=0, metavar="N",
                    help="최근 N 거래일 저장 파일을 공공데이터포털과 대조 (파일은 바꾸지 않는다)")
    ap.add_argument("--source-check-kis", action="store_true",
                    help="--source-check 의 마지막 날을 한국투자증권 임시 값으로도 대조 (주식 약 2,770건 호출)")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--end", default=None)
    ap.add_argument("--period", default="10y")
    ap.add_argument("--markets", nargs="+", default=["stk"], choices=["stk", "ksq"])
    ap.add_argument("--only-missing", action="store_true", help="(호환용, 항상 적용)")
    ap.add_argument("--krx-only", action="store_true", help="(호환용, 항상 KRX)")
    a = ap.parse_args(argv)
    log = cli.setup("collect_universe")

    rc = 0
    if a.check:
        rc |= 0 if cli.check_all(log) else 1
    if a.membership:
        rc |= do_membership(log, a.start, a.end)
    if a.backfill:
        rc |= do_backfill(log, a.period, a.markets)
    if a.update:
        rc |= do_update(log, a.markets)
    if a.rebuild:
        rebuild(log, a.markets)
    elif a.bench and not (a.backfill or a.update):
        log.info("벤치마크: %s", krx_daily.build_bench())
    if a.etf_refresh:
        rc |= do_etf_refresh(log, a.etf_refresh)
    if a.source_check:
        try:
            rc |= provisional.source_check(log, a.source_check, a.source_check_kis)
        except (krx_api.KrxApiError, kis.KisError) as e:
            log.error("출처 대조 실패: %s", e)
            rc |= 1
    if a.status:
        rc |= do_status(log)
    if not any([a.check, a.membership, a.backfill, a.update, a.bench, a.rebuild, a.status, a.etf_refresh,
                a.source_check]):
        ap.print_help()
    return rc


if __name__ == "__main__":
    sys.exit(main())
