"""공공데이터포털 금융위원회 시세 API 클라이언트 (KRX Open API 대신. KRX Open API 는 2027-01-29 종료).

- 키: 환경변수 DATA_GO_KR_KEY (일반 인증키 Decoding). Encoding 키(% 가 든 것)를 넣었으면 풀어서 쓴다.
- 호출 이름에 _V2 가 붙는다 (getStockPriceInfo_V2 등). 2026-12-15 실제 응답으로 확인.
- 기준일 다음 영업일 13시 이후에 올라온다 (금요일 자료는 월요일). 아직 없으면 빈 목록.
- 한도: 개발 계정 하루 10,000건 → 호출 수를 파일에 세고 DAILY_BUDGET 에서 멈춘다.
- 인증키가 URL 에 들어가므로 오류 메시지에서 키를 가린다.
- 공공누리 4유형(출처표시, 상업적 이용금지, 변경금지, 제3자 제공 금지): 개인용으로만 쓴다.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import date
from urllib.parse import quote, quote_plus, unquote

import requests

from src import config
from src.krx_api import KrxApiError, QuotaExceeded as KrxQuotaExceeded

BASE = "https://apis.data.go.kr/1160100"
OPS = {
    "stock": "GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2",
    "index": "GetMarketIndexInfoService_V2/getStockMarketIndex_V2",
    "etf": "GetSecuritiesProductInfoService_V2/getETFPriceInfo_V2",
}
ROWS = 5000            # 한 쪽에 받는 줄 수 (주식 하루 약 2,900줄)
DAILY_BUDGET = 9_000   # 10,000 한도에서 여유분
MIN_INTERVAL = 0.2

_last = 0.0


class DgkError(KrxApiError):
    """수집 쪽(collect_snapshots)이 KRX 오류와 같은 자리에서 잡도록 KrxApiError 를 잇는다."""
    fatal = False


class AuthError(DgkError):
    fatal = True       # 키 오류·서비스 미신청: 다시 해도 안 된다


class QuotaExceeded(DgkError, KrxQuotaExceeded):
    pass


def _key() -> str:
    k = (os.environ.get("DATA_GO_KR_KEY") or "").strip()
    if not k:
        raise AuthError("DATA_GO_KR_KEY 가 없다 (공공데이터포털 인증키, 사용자 환경변수)")
    return unquote(k) if "%" in k else k


def _hide(text, key: str) -> str:
    s = str(text)
    for v in (key, quote(key, safe=""), quote_plus(key)):
        if v:
            s = s.replace(v, "***")
    return s


def _quota_path():
    return config.DATA / "raw" / "dgk_api_quota.json"


def used_today() -> int:
    """호출 수 기록이 깨졌으면 0 으로 본다 (실제 한도는 포털이 22번 오류로 알려 주고, 그때 멈춘다)."""
    p = _quota_path()
    if not p.exists():
        return 0
    try:
        return int(json.loads(p.read_text(encoding="utf-8")).get(date.today().isoformat(), 0))
    except (ValueError, AttributeError, TypeError):
        return 0


def _count_call() -> None:
    p = _quota_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({date.today().isoformat(): used_today() + 1}), encoding="utf-8")
    tmp.replace(p)


def _gateway_error(kind: str, bas_dd: str, h: dict, key: str) -> DgkError:
    """포털 게이트웨이 오류 (키·서비스·호출 이름·한도). 2026-12-15 확인: resultType=json 이면 JSON(HTTP 403)으로 온다."""
    msg = _hide(f"{kind} {bas_dd}: {h.get('errMsg')} ({h.get('returnAuthMsg')}, {h.get('returnReasonCode')})", key)
    code = str(h.get("returnReasonCode"))
    if code == "22":
        return QuotaExceeded(msg)          # 포털이 센 하루 한도 초과
    if code in ("12", "20", "30", "31", "32", "33"):
        return AuthError(msg)              # 서비스 없음·접근 거부·키 미등록·기한 만료·IP 미등록
    return DgkError(msg)


def _get(url: str, params: dict) -> tuple[int, str]:
    """실제 HTTP 호출. 테스트는 이 함수를 바꿔 끼운다. raise_for_status 를 쓰지 않는다 (예외 문구에 키가 든 URL 이 들어간다)."""
    r = requests.get(url, params=params, timeout=60)
    return r.status_code, r.text


def _page(kind: str, bas_dd: str, page: int, key: str, retries: int) -> tuple[int, list[dict]]:
    global _last
    err = None
    for attempt in range(retries):
        if used_today() >= DAILY_BUDGET:
            raise QuotaExceeded(f"오늘 공공데이터포털 호출 {used_today()}건: 한도 보호로 멈춤. 내일 이어서")
        wait = MIN_INTERVAL - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
        _count_call()
        try:
            status, text = _get(f"{BASE}/{OPS[kind]}",
                                {"serviceKey": key, "numOfRows": ROWS, "pageNo": page, "resultType": "json",
                                 "basDt": bas_dd})
        except Exception as e:  # noqa: BLE001  연결 오류뿐 아니라 무엇이든: 키가 든 URL 이 메시지에 실릴 수 있어 가린다
            err = DgkError(f"{kind} {bas_dd}: 연결 오류 {type(e).__name__} {_hide(e, key)}")
            time.sleep(2.0 * (attempt + 1))
            continue
        try:
            j = json.loads(text)
        except ValueError:
            if "returnReasonCode" in text:       # XML 로 온 게이트웨이 오류
                h = {t: (re.search(f"<{t}>(.*?)</{t}>", text, re.S) or [None, None])[1]
                     for t in ("errMsg", "returnAuthMsg", "returnReasonCode")}
                e = _gateway_error(kind, bas_dd, h, key)
                if isinstance(e, (QuotaExceeded, AuthError)):
                    raise e
                err = e
            else:
                err = DgkError(f"{kind} {bas_dd}: HTTP {status}, JSON 아님: {_hide(text, key)[:200]}")
            time.sleep(2.0 * (attempt + 1))
            continue
        if isinstance(j, dict) and "OpenAPI_ServiceResponse" in j:
            e = _gateway_error(kind, bas_dd, (j["OpenAPI_ServiceResponse"] or {}).get("cmmMsgHeader") or {}, key)
            if isinstance(e, (QuotaExceeded, AuthError)):
                raise e
            err = e
            time.sleep(2.0 * (attempt + 1))
            continue
        try:
            head, body = j["response"]["header"], j["response"]["body"]
        except (KeyError, TypeError):
            err = DgkError(f"{kind} {bas_dd}: 응답 모양이 다르다: {_hide(text, key)[:200]}")
            time.sleep(2.0 * (attempt + 1))
            continue
        if str(head.get("resultCode")) != "00":
            err = DgkError(_hide(f"{kind} {bas_dd}: {head.get('resultCode')} {head.get('resultMsg')}", key))
            time.sleep(2.0 * (attempt + 1))
            continue
        items = (body.get("items") or {}).get("item") or []
        if isinstance(items, dict):
            items = [items]
        return int(body.get("totalCount") or 0), list(items)
    raise err or DgkError(f"{kind} {bas_dd} 실패")


def fetch(kind: str, bas_dd: str, retries: int = 3) -> list[dict]:
    """하루치 전 종목. 아직 안 올라왔거나 휴장이면 []. 받은 줄 수가 전체 수와 다르면 멈춘다."""
    key = _key()
    total, items = _page(kind, bas_dd, 1, key, retries)
    page = 1
    while len(items) < total:
        page += 1
        _, more = _page(kind, bas_dd, page, key, retries)
        if not more:
            break
        items += more
    if len(items) != total:
        raise DgkError(f"{kind} {bas_dd}: 전체 {total}줄인데 {len(items)}줄만 받았다")
    return items
