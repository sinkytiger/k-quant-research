"""아침 임시 값(한국투자증권)과 확정 값(공공데이터포털·KRX) 바꿔 끼우기, 두 출처 대조.

흐름 (collect_universe --update):
  1. refresh(): 임시 날(provisional.json 표시 + PROVISIONAL 열이 있는 최근 파일)을 확정 출처에 다시 묻고,
     나왔으면 바꿔 끼운 뒤 차이를 기록한다. 확정 값이 직전 거래일보다 10% 넘게 적으면 바꾸지 않는다.
  2. 평소처럼 확정 값을 받는다 (krx_daily.collect_day).
  3. fill(): 확정 출처가 KRX 가 아닐 때만, 마지막 확정 날 뒤의 거래일(오늘 제외)을 한국투자증권 값으로 채운다.
     주식(stk, ksq)은 전 종목, 지수는 벤치마크 4개. ETF 는 채우지 않는다 (확정 값이 오면 받는다).
기록: raw/krx/source_log.jsonl (한 줄에 한 번의 대조).
"""
from __future__ import annotations

import json
from datetime import datetime

import pandas as pd

from src import krx_api
from src.universe import krx_daily, price_source

STALE_DAYS = 7  # 임시 날이 이만큼 지나도 확정 값이 없으면 경고하고 실패로 센다


def log_path():
    return krx_daily.root() / "source_log.jsonl"


def _record(entry: dict) -> None:
    p = log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **entry}, ensure_ascii=False) + "\n")


def _brief(res: dict) -> str:
    bad = {k: v for k, v in res["mismatch"].items() if v}
    return (f"양쪽 {res['both']}줄 (한쪽만 {res['only_a']}/{res['only_b']}), "
            + (f"다른 칸 {bad}" if bad else "다른 칸 없음"))


def refresh(log) -> dict:
    """임시 날 → 확정 값. 확정 값이 아직 없거나 덜 왔으면 그대로 둔다.
    stats: replaced 바꿈 / waiting 아직 없음 / stale 그중 STALE_DAYS 넘은 것 / refused 덜 와서 안 바꿈."""
    stats = {"replaced": 0, "waiting": 0, "stale": 0, "refused": 0}
    today = pd.Timestamp.today().normalize()
    for ds, days in sorted(krx_daily.provisional_days().items()):
        for d in days:
            rows = price_source.official_rows(ds, d)
            if not krx_daily.has_prices(ds, rows):
                stats["waiting"] += 1
                if (today - pd.Timestamp(d)).days > STALE_DAYS:
                    stats["stale"] += 1
                    log.warning("[%s] %s 임시 값이 %d일 넘게 확정되지 않았다", ds, d, STALE_DAYS)
                continue
            short = krx_daily.short_of_previous(ds, d, rows)
            if short:
                stats["refused"] += 1
                log.error("임시 값을 그대로 둔다: %s", short)
                continue
            p = krx_daily.snap_path(ds, d)
            old = krx_daily.read_rows(ds, d) if p.exists() else []
            res = price_source.compare(ds, rows, old)
            krx_daily.write_rows(p, rows)
            krx_daily.unmark_provisional(ds, d)
            _record({"kind": "provisional_vs_official", "source": price_source.official(), "ds": ds, "day": d, **res})
            log.info("[%s] %s 임시 값을 확정 값으로 바꿈: %s", ds, d, _brief(res))
            stats["replaced"] += 1
    return stats


def _last_before(ds: str, day: pd.Timestamp) -> pd.Timestamp | None:
    before = [d for d in krx_daily.saved_days(ds) if d < day]
    return before[-1] if before else None


def fill(log, end=None) -> list[str]:
    """마지막 확정 날 뒤의 거래일(어제까지)을 임시 값으로 채운다. 채운 날 목록."""
    if price_source.official() == "krx":
        return []
    today = pd.Timestamp.today().normalize()
    end = min(pd.Timestamp(end).normalize() if end is not None else today, today - pd.Timedelta(days=1))
    marks = krx_daily.provisional_days()
    official = [d for d in krx_daily.saved_days(krx_daily.CALENDAR_DS)
                if f"{d:%Y%m%d}" not in marks.get(krx_daily.CALENDAR_DS, [])]
    if not official:
        log.warning("확정 스냅샷이 없어 임시 값을 채우지 않는다 (--backfill 먼저)")
        return []
    done = []
    for d in krx_daily.candidate_days(official[-1] + pd.Timedelta(days=1), end):
        bas = f"{d:%Y%m%d}"
        if not price_source.is_trading_day(bas):
            log.info("%s 한국투자증권에 봉이 없다 (휴장 또는 아직 없음): 임시 값 없음", bas)
            continue
        # 그날 데이터셋을 모두 만든 뒤에 쓴다: 하나라도 실패하면 아무것도 쓰지 않는다 (코스피만 있는 날을 남기지 않게)
        todo = {}
        for ds in price_source.PROVISIONAL_DS:
            if krx_daily.snap_path(ds, d).exists():
                continue
            if ds in price_source.MARKET:
                base = _last_before(ds, d)
                if base is None:
                    raise krx_api.KrxApiError(f"[{ds}] {bas} 앞 스냅샷이 없어 임시 값을 만들 수 없다")
                todo[ds] = price_source.provisional_stock_rows(krx_daily.read_rows(ds, base), bas, log)
            else:
                todo[ds] = price_source.provisional_index_rows(ds, bas)
        for ds, rows in todo.items():
            krx_daily.mark_provisional(ds, d)       # 표시 먼저: 쓰다 멈춰도 임시 파일이 확정처럼 남지 않게
            krx_daily.write_rows(krx_daily.snap_path(ds, d), rows)
            log.info("[%s] %s 임시 값 %d줄 (한국투자증권)", ds, bas, len(rows))
        if todo:
            done.append(bas)
    return done


def source_check(log, n: int, with_kis: bool = False) -> int:
    """저장된 최근 n 거래일 파일을 공공데이터포털과 대조한다 (파일은 바꾸지 않는다).

    with_kis: 마지막 날의 주식·벤치마크 지수를 한국투자증권 임시 값으로도 만들어 대조한다 (주식 약 2,770건 호출).
    병행 기간(KRX 가 아직 될 때) 확인용. 결과는 source_log.jsonl 과 로그에 남는다.
    """
    marks = krx_daily.provisional_days()
    days = [d for d in krx_daily.saved_days(krx_daily.CALENDAR_DS)
            if f"{d:%Y%m%d}" not in marks.get(krx_daily.CALENDAR_DS, [])][-n:]
    if not days:
        log.error("대조할 확정 스냅샷이 없다")
        return 1
    checked = 0
    for d in days:
        bas = f"{d:%Y%m%d}"
        for ds in krx_daily.DATASETS:
            if not krx_daily.snap_path(ds, d).exists() or bas in marks.get(ds, []):
                continue
            other = price_source.official_rows(ds, bas, source="datagokr")
            if not krx_daily.has_prices(ds, other):
                log.info("[%s] %s 공공데이터포털에 아직 없다", ds, bas)
                continue
            res = price_source.compare(ds, krx_daily.read_rows(ds, d), other)
            _record({"kind": "saved_vs_datagokr", "ds": ds, "day": bas, **res})
            log.info("[%s] %s 저장 파일 vs 공공데이터포털: %s", ds, bas, _brief(res))
            checked += 1
    if with_kis:
        d = days[-1]
        bas = f"{d:%Y%m%d}"
        for ds in price_source.PROVISIONAL_DS:
            if ds in price_source.MARKET:
                base = _last_before(ds, d)
                if base is None:
                    continue
                other = price_source.provisional_stock_rows(krx_daily.read_rows(ds, base), bas, log)
            else:
                other = price_source.provisional_index_rows(ds, bas)
            res = price_source.compare(ds, krx_daily.read_rows(ds, d), other)
            _record({"kind": "saved_vs_kis", "ds": ds, "day": bas, **res})
            log.info("[%s] %s 저장 파일 vs 한국투자증권 임시 값: %s", ds, bas, _brief(res))
            checked += 1
    if not checked:
        log.error("대조한 것이 0건이다")
        return 1
    return 0
