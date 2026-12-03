"""DART 잠정실적 공시 원문 → 실적 숫자 (OpenDART document.xml, zip 안의 HTML 표).

- 대상: 「영업(잠정)실적(공정공시)」, 「연결재무제표기준영업(잠정)실적(공정공시)」과 그 [기재정정].
  「(자회사의 주요경영사항)」은 자회사 실적이라 subsidiary 에 자회사명을 적어 따로 표시한다(지우지는 않는다).
  「…영업실적등에대한전망」은 실적이 아니라 전망이라 고르지 않는다.
- 목록: src/data/dart.py 의 유가증권 월별 목록(raw/dart/list/) + 회사별 목록(load_corps()) +
  유니버스 이력 종목 중 유가증권 목록으로 다 덮이지 않는 회사의 공정공시(I002) 목록(raw/dart/list_corp_i002/, collect_prelim.py --lists).
- 원문 캐시: raw/dart/prelim/<접수번호>.zip. 파싱 결과: raw/dart/prelim_values.csv(값), raw/dart/prelim_docs.csv(공시별 상태).
- 표 구조(거래소 서식): 실적기간 표(당기·전기·전년동기·당기누계·전년동기누적 시작~끝) +
  실적내용 표(항목마다 당해실적·누계실적 두 줄, 열은 당기·전기·전기대비 증감율·전환·전년동기·전년동기대비 증감율·전환).
  누계 줄의 전년동기 = 전년동기누적. 값은 원문 단위 그대로 저장하고 unit_won(원 환산 배수)을 같이 둔다.
- 검증 플래그(flags, ';' 로 이어 씀):
  rate_prev / rate_yoy  원문 증감률이 직접 계산한 값과 어긋남 (원문 금액 반올림 ±0.5 와 증감률 표시 자릿수 한 칸까지 허용)
  turn_prev / turn_yoy  흑자·적자 전환 표시가 부호와 맞지 않음
  unit_missing          단위 칸을 못 읽음
  unit_big / unit_small 시총 대비 이익이 지나치게 큼(|이익| > 시총 5배, |매출| > 시총 100배) / 매출이 시총의 백만분의 1 미만
  unit_fin              전년동기누적 값이 정기보고서(raw/dart/fin) 같은 기간 누적값과 50배 넘게 다름
  period_label          머리글·실적기간의 당기가 전년동기 + 1년과 다름 (예전 서식에서 전기·전년동기가 맞으면 당기를 고친다)
  period_future         당기 끝이 접수일보다 뒤
  bad_number            숫자 칸을 못 읽음
"""
from __future__ import annotations

import io
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd

from src import config
from src.data import dart
from src.data import dart_fin as f

ITEMS = ["revenue", "op", "pretax", "ni", "ni_owner"]
UNITS = {"원": 1.0, "천원": 1e3, "백만원": 1e6, "억원": 1e8, "십억원": 1e9, "조원": 1e12}
VALUE_COLS = ["rcept_no", "rcept_dt", "corp_code", "corp_name", "stock_code", "report_nm", "fs", "correction", "subsidiary",
              "unit", "unit_won", "period", "period_src", "cur_start", "cur_end", "item", "label", "basis",
              "cur", "prev", "prev_rate", "prev_turn", "yoy", "yoy_rate", "yoy_turn", "prev_rate_calc", "yoy_rate_calc", "flags"]
DOC_COLS = ["rcept_no", "rcept_dt", "corp_code", "corp_name", "stock_code", "report_nm", "fs", "correction", "subsidiary",
            "status", "unit", "period", "period_src", "cur_start", "cur_end", "n_values", "mcap", "fin_ratio", "flags", "latest",
            "orig_dt"]
PERIOD_ROWS = {"당기실적": "cur", "전기실적": "prev", "전년동기실적": "yoy", "당기누계실적": "cum", "전년동기누적실적": "yoy_cum"}

_TARGET = re.compile(r"^(\[기재정정\])?(연결재무제표기준)?영업\(잠정\)실적\(공정공시\)(\(자회사의주요경영사항\))?$")


class PrelimError(RuntimeError):
    pass


# ---------------- 경로 ----------------
def doc_dir() -> Path:
    return config.DATA / "raw" / "dart" / "prelim"


def i002_dir() -> Path:
    """회사별 공정공시(I002) 목록. 발굴 탭이 쓰는 list_corp(전 유형) 과 섞지 않으려고 따로 둔다."""
    return config.DATA / "raw" / "dart" / "list_corp_i002"


def doc_path(rcept_no: str) -> Path:
    return doc_dir() / f"{rcept_no}.zip"


def values_path() -> Path:
    return config.DATA / "raw" / "dart" / "prelim_values.csv"


def docs_path() -> Path:
    return config.DATA / "raw" / "dart" / "prelim_docs.csv"


# ---------------- 공시 고르기 ----------------
def kind(report_nm: str) -> dict | None:
    """보고서명 → {fs, correction, subsidiary} (대상 아니면 None). 공백은 무시한다."""
    s = re.sub(r"\s+", "", str(report_nm))
    m = _TARGET.match(s)
    if not m:
        return None
    return {"fs": "연결" if m.group(2) else "별도", "correction": bool(m.group(1)), "subsidiary": bool(m.group(3))}


def select(listing: pd.DataFrame) -> pd.DataFrame:
    if listing.empty:
        return listing.assign(fs=[], correction=[], subsidiary=[])
    k = listing["report_nm"].map(kind)
    out = listing[k.notna()].copy()
    for c in ("fs", "correction", "subsidiary"):
        out[c] = [d[c] for d in k[k.notna()]]
    return out


def targets(since, until=None) -> pd.DataFrame:
    """since~until 접수 잠정실적 공시 (유가증권 월별 목록 + 회사별 목록)."""
    a = dart.load_all(since, until)
    c = pd.concat([dart.load_corps(), dart.load_corps(i002_dir())], ignore_index=True)
    if not c.empty:
        c = c[c["rcept_dt"] >= pd.Timestamp(since)]
        if until is not None:
            c = c[c["rcept_dt"] <= pd.Timestamp(until)]
    both = pd.concat([a, c], ignore_index=True).drop_duplicates("rcept_no")
    return select(both).sort_values(["rcept_dt", "rcept_no"]).reset_index(drop=True)


# ---------------- 원문 받기 ----------------
def fetch_doc(rcept_no: str, refresh: bool = False) -> bytes:
    """document.xml zip (캐시 우선). zip 이 아니면 DART 오류 응답 → 한도·점검은 그대로 올리고 나머지는 PrelimError."""
    p = doc_path(rcept_no)
    if p.exists() and not refresh:
        return p.read_bytes()
    b = f._get("document.xml", {"rcept_no": rcept_no}, binary=True)
    if not b.startswith(b"PK"):
        head = b[:2000].decode("utf-8", "replace")
        st = re.search(r"<status>\s*(\d+)\s*</status>", head)
        msg = re.search(r"<message>(.*?)</message>", head, re.S)
        if st and st.group(1) == "020":
            raise f.DartFinError(f"DART 호출 한도 초과: {msg.group(1) if msg else ''}")
        if (st and st.group(1) == "800") or "<html" in head.lower():
            raise f.DartFinError("DART 점검 중 (zip 대신 안내 응답)")
        raise PrelimError(f"{rcept_no}: 원문 없음 ({st.group(1) if st else '?'} {msg.group(1).strip() if msg else ''})")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b)
    return b


def doc_html(b: bytes) -> str:
    """zip 안 파일 중 실적 표가 있는 것 (보통 1개). 내용은 UTF-8, 아니면 CP949."""
    z = zipfile.ZipFile(io.BytesIO(b))
    texts = []
    for n in z.namelist():
        raw = z.read(n)
        try:
            texts.append(raw.decode("utf-8"))
        except UnicodeDecodeError:
            texts.append(raw.decode("cp949", "replace"))
    hit = [t for t in texts if "실적기간" in t or "실적내용" in t]
    return (hit or texts or [""])[0]


# ---------------- 표 읽기 ----------------
class _Tables(HTMLParser):
    """<table> → 행 목록, 행 = 칸 텍스트 목록(공백 정리). 표 안의 표는 따로 센다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self._stack: list[list[list[str]]] = []
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            t: list[list[str]] = []
            self.tables.append(t)
            self._stack.append(t)
        elif tag == "tr" and self._stack:
            self._stack[-1].append([])
        elif tag in ("td", "th") and self._stack:
            if not self._stack[-1]:
                self._stack[-1].append([])
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._stack:
            self._stack[-1][-1].append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "table" and self._stack:
            self._stack.pop()

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def tables(html: str) -> list[list[list[str]]]:
    p = _Tables()
    p.feed(html)
    return p.tables


def num(s: str) -> float:
    """'1,234' '-973' '△973' '(973)' '+17.11' '12.5%' → float, '-'·빈칸 → nan. 못 읽으면 ValueError."""
    t = str(s).strip().replace(",", "").replace("%", "").replace(" ", "")
    if t in ("", "-", "–", "—", "N/A", "n/a", "해당없음"):
        return float("nan")
    neg = False
    if t[0] in "△▲":
        neg, t = True, t[1:]
    if t.startswith("(") and t.endswith(")"):
        neg, t = True, t[1:-1]
    v = float(t)
    return -v if neg else v


def item_of(label: str) -> str | None:
    s = re.sub(r"\s+", "", label)
    if "지배" in s:
        return "ni_owner"
    if "법인세" in s or "세전" in s:
        return "pretax"
    if "영업이익" in s or "영업손익" in s or "영업손실" in s:
        return "op"
    if "순이익" in s or "순손익" in s or "순손실" in s:
        return "ni"
    if "매출" in s or "수익" in s:
        return "revenue"
    return None


def unit_of(rows: list[list[str]]) -> str | None:
    for r in rows:
        if len(r) > 1 and r[1].replace(" ", "") == "당해실적":
            break
        for c in r:
            m = re.search(r"단위\s*[:：]?\s*(조원|십억원|억원|백만원|천원|원)", c)
            if m:
                return m.group(1)
    return None


def periods(tbls) -> dict[str, tuple[str, str]]:
    """실적기간 표(2026년 서식부터) → {'cur': (시작, 끝), 'prev': …, 'yoy': …, 'cum': …, 'yoy_cum': …}."""
    out = {}
    for t in tbls:
        if not any(r and r[0].replace(" ", "") == "실적기간" for r in t):
            continue
        for r in t:
            k = PERIOD_ROWS.get(r[0].replace(" ", "")) if r else None
            if k and len(r) >= 4 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r[1]) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", r[3]):
                out[k] = (r[1], r[3])
        if out:
            break
    return out


def _year(y: str) -> int:
    return int(y) + 2000 if len(y) == 2 else int(y)


def _ymd(y, m, d=None) -> pd.Timestamp | None:
    """연·월(·일) → 날짜. 일이 없으면 그달 말일. 잘못된 값이면 None."""
    try:
        t = pd.Timestamp(_year(str(y)), int(m), 1)
        return t + pd.offsets.MonthEnd(0) if d is None else pd.Timestamp(t.year, t.month, int(d))
    except ValueError:
        return None


def _span(a: pd.Timestamp | None, b: pd.Timestamp | None) -> tuple[str, str] | None:
    return (f"{a:%Y-%m-%d}", f"{b:%Y-%m-%d}") if a is not None and b is not None and a <= b else None


def label_period(s: str) -> tuple[str, str] | None:
    """머리글 기간 표기 → (시작, 끝). 예전 서식은 실적기간 표가 없어 이것으로 기간을 잡는다. 모르면 None.
    날짜 범위 '(2024.7.1~ 2024.9.30)' '(2016.4.1 ~ 6.30)' '(16.1.1~16.3)' '(2015.07~09)',
    분기 '(2015년 3분기)' '(15년도2분기)' "('22.2Q)" '(2017-3Q)' "('20.Q2)" '3Q25' "(Q1.'25)",
    반기 '(18년 반기)' '(2021 상반기)', 월 '(26.09)' '(2026.9월)', 연간 '(2025년)'."""
    t = re.sub(r"[()'’‘\s]", "", str(s))
    sep = r"[.\-/년]"
    for pat, mk in (
        (rf"(\d{{2,4}}){sep}(\d{{1,2}})[.\-/월](\d{{1,2}})일?~(\d{{2,4}}){sep}(\d{{1,2}})[.\-/월](\d{{1,2}})",
         lambda g: (_ymd(g[0], g[1], g[2]), _ymd(g[3], g[4], g[5]))),
        (rf"(\d{{2,4}}){sep}(\d{{1,2}})[.\-/월](\d{{1,2}})일?~(\d{{2,4}}){sep}(\d{{1,2}})월?$",
         lambda g: (_ymd(g[0], g[1], g[2]), _ymd(g[3], g[4]))),
        (rf"(\d{{2,4}}){sep}(\d{{1,2}})[.\-/월](\d{{1,2}})일?~(\d{{1,2}})[.\-/월](\d{{1,2}})일?$",
         lambda g: (_ymd(g[0], g[1], g[2]), _ymd(g[0], g[3], g[4]))),
        (rf"(\d{{4}}|\d{{2}}){sep}(\d{{1,2}})월?~(\d{{1,2}})월?$",
         lambda g: (_ymd(g[0], g[1], 1), _ymd(g[0], g[2]))),
    ):
        m = re.search(pat, t)
        got = _span(*mk(m.groups())) if m else None
        if got:
            return got
    yq = None
    for pat, order in ((r"(\d{4}|\d{2})(?:년도|[.년\-])?([1-4])(?:분기|Q)", (1, 2)), (r"(\d{4}|\d{2})[.\-]?Q([1-4])", (1, 2)),
                       (r"([1-4])Q[.,\-]?(\d{4}|\d{2})$", (2, 1)), (r"Q([1-4])[.,\-]?(\d{4}|\d{2})$", (2, 1))):
        m = re.search(pat, t)
        if m:
            yq = (m.group(order[0]), int(m.group(order[1])))
            break
    if yq:
        return _span(_ymd(yq[0], 3 * yq[1] - 2, 1), _ymd(yq[0], 3 * yq[1]))
    m = re.search(r"(\d{4}|\d{2})(?:년도|[.년])?(상반기|하반기|반기|1H|2H|H1|H2)", t)
    if m:
        first = m.group(2) in ("상반기", "반기", "1H", "H1")
        return _span(_ymd(m.group(1), 1 if first else 7, 1), _ymd(m.group(1), 6 if first else 12))
    m = re.fullmatch(r"(\d{4}|\d{2})[.년](\d{1,2})월?", t)
    if m:
        return _span(_ymd(m.group(1), m.group(2), 1), _ymd(m.group(1), m.group(2)))
    m = re.fullmatch(r"(\d{4})년?(?:연간)?", t)
    if m:
        return (f"{m.group(1)}-01-01", f"{m.group(1)}-12-31")
    return None


def check_periods(per: dict, rcept_dt=None) -> set[str]:
    """머리글·실적기간이 서로 맞는지. 당기 = 전년동기 + 1년이어야 하고, 당기가 접수일보다 뒤에 끝날 수 없다.
    머리글(예전 서식)에서 당기만 어긋나고 전기·전년동기가 서로 맞으면 당기를 전년동기 + 1년으로 고친다(LG이노텍 2023.7 '23.3Q 오기)."""
    out = set()
    if "cur" not in per:
        return out
    cur = tuple(pd.Timestamp(x) for x in per["cur"])
    fixed = None
    if "yoy" in per:
        y = tuple(pd.Timestamp(x) for x in per["yoy"])
        shifted = (y[0] + pd.DateOffset(years=1), y[1] + pd.DateOffset(years=1) + pd.offsets.MonthEnd(0))
        if shifted != cur:
            out.add("period_label")
            prev_ok = "prev" in per and pd.Timestamp(per["prev"][1]) + pd.Timedelta(days=1) == shifted[0]
            if per.get("src", ("",))[0] == "머리글" and prev_ok:
                fixed = shifted
    if fixed:
        per["cur"] = (f"{fixed[0]:%Y-%m-%d}", f"{fixed[1]:%Y-%m-%d}")
        cur = fixed
    if rcept_dt is not None and cur[1] > pd.Timestamp(rcept_dt):
        out.add("period_future")
    return out


def period_kind(start: str, end: str) -> str:
    if not start or not end:
        return ""
    try:
        d = (pd.Timestamp(end) - pd.Timestamp(start)).days + 1
    except (ValueError, TypeError):
        return ""
    for name, lo, hi in (("월", 27, 32), ("분기", 88, 93), ("반기", 180, 185), ("3분기누계", 271, 276), ("연간", 364, 367)):
        if lo <= d <= hi:
            return name
    return "기타"


def result_rows(tbls) -> tuple[str | None, list[dict], list[str]]:
    """실적내용 표 → (단위, [{item, label, basis, cells(7칸)}], 머리글 기간 [당기, 전기, 전년동기]).

    항목 줄(당해실적) 다음 줄이 누계실적. 칸 수로 서식을 가른다:
      7칸(2026년 서식~) 당기·전기·전기대비 증감율·전환·전년동기·전년동기대비 증감율·전환
      5칸(그전)        당기·전기·전기대비 증감율·전년동기·전년동기대비 증감율 → 전환 칸은 빈칸으로 맞춘다.
    예전 서식의 누계 줄 전기 칸은 전기 누계, 2026년 서식은 '-'."""
    for t in tbls:
        if not any(len(r) > 1 and r[1].replace(" ", "") == "당해실적" for r in t):
            continue
        unit, out, cur_item, labels = unit_of(t), [], None, []
        for i, r in enumerate(t):
            if not labels and r and any(c.replace(" ", "") == "당기실적" for c in r) and i + 1 < len(t):
                labels = [c for c in t[i + 1] if "증감" not in c and "전환" not in c][:3]
            if len(r) >= 7 and r[1].replace(" ", "") == "당해실적":
                cur_item = (item_of(r[0]), r[0])
                out.append({"item": cur_item[0], "label": r[0], "basis": "당해", "cells": _norm(r[2:])})
            elif len(r) >= 6 and r[0].replace(" ", "") == "누계실적" and cur_item:
                out.append({"item": cur_item[0], "label": cur_item[1], "basis": "누계", "cells": _norm(r[1:])})
                cur_item = None
            else:
                cur_item = None
        return unit, out, labels
    return None, [], []


def _norm(c: list[str]) -> list[str]:
    if len(c) >= 7:
        return c[:7]
    c = (c + ["-"] * 5)[:5]
    return [c[0], c[1], c[2], "-", c[3], c[4], "-"]


def subsidiary_name(tbls) -> str:
    for t in tbls:
        for r in t:
            if len(r) >= 2 and r[0].replace(" ", "") == "자회사인":
                return r[1]
    return ""


# ---------------- 검증 ----------------
def calc_rate(a: float, b: float) -> float:
    if a != a or b != b or b == 0:
        return float("nan")
    return (a - b) / abs(b) * 100


def _decimals(s: str) -> int:
    m = re.search(r"\.(\d+)", str(s))
    return len(m.group(1)) if m else 0


def rate_ok(rate_txt: str, a: float, b: float) -> bool | None:
    """원문 증감률이 a(당기)·b(비교) 로 설명되는가. 원문 금액 반올림(±0.5)과 증감률 표시 자릿수 한 칸을 허용한다.
    둘 다 음수면 (a-b)/b 로 쓰는 회사도 있어 그 방식도 받는다. 판단할 수 없으면 None."""
    try:
        r = num(rate_txt)
    except ValueError:
        return None
    if r != r or a != a or b != b or abs(b) <= 0.5:
        return None
    tol = 10 ** -_decimals(rate_txt) + 1e-9  # 표시 자릿수 한 칸 (두 번 반올림한 회사가 있다)
    corners_abs, corners_raw = [], []
    for da in (-0.5, 0.5):
        for db in (-0.5, 0.5):
            aa, bb = a + da, b + db
            corners_abs.append((aa - bb) / abs(bb) * 100)
            corners_raw.append((aa - bb) / bb * 100)
    ok = min(corners_abs) - tol <= r <= max(corners_abs) + tol
    if not ok and a < 0 and b < 0:
        ok = min(corners_raw) - tol <= r <= max(corners_raw) + tol
    return ok


def turn_ok(turn: str, a: float, b: float) -> bool | None:
    t = str(turn).replace(" ", "")
    if a != a or b != b or t in ("", "-"):
        return None
    if "흑자전환" in t:
        return b <= 0 < a
    if "적자전환" in t:
        return a < 0 <= b
    return None


# ---------------- 한 공시 파싱 ----------------
def parse_html(html: str) -> dict:
    """원문 HTML → {'status', 'unit', 'periods', 'subsidiary', 'rows'(값 dict 목록), 'flags'}.
    status: ok(값 1개 이상) / empty(표는 있는데 표준 항목 칸이 다 '-', 예: 판매량만 적은 월별 공시) / no_table."""
    tbls = tables(html)
    per = periods(tbls)
    unit, raw, labels = result_rows(tbls)
    flags: set[str] = set()
    if not per and labels:  # 예전 서식: 머리글 기간 표기 → 당기·전기·전년동기
        for k, lab in zip(("cur", "prev", "yoy"), labels):
            got = label_period(lab)
            if got:
                per[k] = got
        if per:
            per["src"] = ("머리글", "")
    elif per:
        per["src"] = ("표", "")
    if not raw:
        return {"status": "no_table", "unit": unit, "periods": per, "subsidiary": subsidiary_name(tbls), "rows": [], "flags": flags}
    if unit is None:
        flags.add("unit_missing")
    rows = []
    for r in raw:
        c = list(r["cells"])
        for ri, ti in ((2, 3), (5, 6)):  # 예전 서식은 증감율 칸에 '흑자전환'·'적자지속' 등을 적는다 → 전환 칸으로
            if re.search(r"흑자|적자", c[ri]) and c[ti] in ("", "-"):
                c[ri], c[ti] = "-", c[ri]
        try:
            cur, prev, yoy = num(c[0]), num(c[1]), num(c[4])
        except ValueError:
            flags.add("bad_number")
            continue
        if cur != cur and prev != prev and yoy != yoy:
            continue
        rf = []
        for name, rate_txt, turn, base in (("prev", c[2], c[3], prev), ("yoy", c[5], c[6], yoy)):
            if rate_ok(rate_txt, cur, base) is False:
                rf.append(f"rate_{name}")
            if turn_ok(turn, cur, base) is False:
                rf.append(f"turn_{name}")
        flags.update(rf)

        def rate(s):
            try:
                return num(s)
            except ValueError:
                return float("nan")

        rows.append({"item": r["item"] or "other", "label": r["label"], "basis": r["basis"],
                     "cur": cur, "prev": prev, "prev_rate": rate(c[2]), "prev_turn": c[3] if c[3] != "-" else "",
                     "yoy": yoy, "yoy_rate": rate(c[5]), "yoy_turn": c[6] if c[6] != "-" else "",
                     "prev_rate_calc": calc_rate(cur, prev), "yoy_rate_calc": calc_rate(cur, yoy), "flags": ";".join(rf)})
    return {"status": "ok" if rows else "empty", "unit": unit, "periods": per, "subsidiary": subsidiary_name(tbls),
            "rows": rows, "flags": flags}


def unit_flags(rows: list[dict], mult: float, mcap: float | None) -> set[str]:
    """시총 대비 단위 착오 의심. 당해 줄만 본다."""
    if not mcap or mcap <= 0 or not mult:
        return set()
    out = set()
    cur = {r["item"]: r["cur"] * mult for r in rows if r["basis"] == "당해" and r["cur"] == r["cur"]}
    profits = [abs(cur[k]) for k in ("op", "pretax", "ni", "ni_owner") if k in cur]
    if profits and max(profits) > 5 * mcap:
        out.add("unit_big")
    if "revenue" in cur and abs(cur["revenue"]) > 100 * mcap:
        out.add("unit_big")
    if "revenue" in cur and 0 < abs(cur["revenue"]) < mcap * 1e-6:
        out.add("unit_small")
    return out


FIN_REPORT = {3: "11013", 6: "11012", 9: "11014", 12: "11011"}


def fin_ratio(rows: list[dict], mult: float, fs: str, stock: str, per: dict, fin: pd.DataFrame | None) -> float:
    """누계 줄 전년동기(=전년동기누적) ÷ 정기보고서 같은 기간 누적값 (매출·영업이익·순이익 중앙값). 1월 시작 누계만."""
    if fin is None or fin.empty or not mult or ("cum" not in per and "cur" not in per):
        return float("nan")
    try:
        if "cum" in per:
            s, e = pd.Timestamp(per["cum"][0]), pd.Timestamp(per["cum"][1])
        else:  # 예전 서식은 누계 기간이 없다 → 당기 끝까지 1월부터 누계로 본다(12월 결산 가정, 아니면 비율이 어긋나 50배 기준엔 안 걸림)
            e = pd.Timestamp(per["cur"][1])
            s = pd.Timestamp(e.year, 1, 1)
    except (ValueError, TypeError):
        return float("nan")
    if s.month != 1 or s.day != 1 or e.month not in FIN_REPORT:
        return float("nan")
    g = fin[(fin["year"] == e.year - 1) & (fin["reprt"] == FIN_REPORT[e.month]) & (fin["stock_code"] == stock)
            & (fin["fs"] == ("CFS" if fs == "연결" else "OFS"))].set_index("item")["value"]
    ratios = []
    for r in rows:
        if r["basis"] == "누계" and r["item"] in ("revenue", "op", "ni") and r["item"] in g.index:
            a, b = r["yoy"] * mult, float(g[r["item"]])
            if a == a and b == b and b != 0 and a != 0 and (a > 0) == (b > 0):
                ratios.append(a / b)
    return float(pd.Series(ratios).median()) if ratios else float("nan")


def load_fin(years: list[int]) -> pd.DataFrame:
    parts = []
    for y in years:
        for r in FIN_REPORT.values():
            p = f.path(y, r)
            if p.exists():
                d = pd.read_csv(p, dtype={"corp_code": str, "stock_code": str, "rcept_no": str}, encoding="utf-8-sig")
                if not d.empty:
                    parts.append(d.assign(year=y, reprt=r))
    if not parts:
        return pd.DataFrame(columns=["corp_code", "stock_code", "rcept_no", "fs", "item", "value", "year", "reprt"])
    d = pd.concat(parts, ignore_index=True)
    d["stock_code"] = d["stock_code"].str.zfill(6)
    return d


class Caps:
    """접수일 직전 거래일(접수일 포함) 시총. 날짜별 파일은 한 번만 읽는다."""

    def __init__(self):
        d = config.MARKETCAP_DIR
        self.days = sorted(pd.Timestamp(p.stem) for p in d.glob("*.csv")) if d.exists() else []
        self._cache: dict[pd.Timestamp, pd.Series] = {}

    def get(self, stock: str, day) -> float | None:
        day = pd.Timestamp(day)
        for d in reversed([x for x in self.days if x <= day][-5:]):  # 시총이 0 인 무효 파일이면 하루 전으로
            if d not in self._cache:
                try:
                    s = pd.read_csv(config.MARKETCAP_DIR / f"{d:%Y%m%d}.csv", dtype={"code": str}, index_col="code")["market_cap"]
                    self._cache[d] = pd.to_numeric(s, errors="coerce")
                except (OSError, KeyError, ValueError):
                    self._cache[d] = pd.Series(dtype=float)
            s = self._cache[d]
            if (s > 0).any():
                v = s.get(str(stock).zfill(6))
                return float(v) if v is not None and v == v and v > 0 else None
        return None


def parse_doc(meta: dict, b: bytes, caps: Caps | None = None, fin: pd.DataFrame | None = None) -> tuple[dict, list[dict]]:
    """공시 하나 → (공시 행, 값 행 목록). meta = 목록 한 줄(rcept_no, rcept_dt, corp_code, corp_name, stock_code, report_nm, fs, correction, subsidiary)."""
    k = kind(meta["report_nm"]) or {"fs": "", "correction": False, "subsidiary": False}
    base = {c: meta.get(c, "") for c in ("rcept_no", "corp_code", "corp_name", "stock_code", "report_nm")}
    base["stock_code"] = str(base["stock_code"]).zfill(6) if str(base["stock_code"]).strip() else ""
    base["rcept_dt"] = pd.Timestamp(meta.get("rcept_dt") or str(meta["rcept_no"])[:8]).strftime("%Y-%m-%d")
    base.update(fs=k["fs"], correction=k["correction"], subsidiary="", orig_dt="")
    try:
        html = doc_html(b)
        p = parse_html(html)
    except (zipfile.BadZipFile, ValueError) as e:
        doc = {**base, "status": "error", "unit": "", "period": "", "cur_start": "", "cur_end": "", "n_values": 0,
               "mcap": float("nan"), "fin_ratio": float("nan"), "flags": f"error:{type(e).__name__}", "latest": False}
        return doc, []
    if k["subsidiary"]:
        base["subsidiary"] = p["subsidiary"] or "자회사"
    if k["correction"]:
        base["orig_dt"] = orig_date(html)
    p["flags"] |= check_periods(p["periods"], base["rcept_dt"])
    cs, ce = p["periods"].get("cur", ("", ""))
    mult = UNITS.get(p["unit"] or "", float("nan"))
    mcap = caps.get(base["stock_code"], base["rcept_dt"]) if (caps and base["stock_code"] and not base["subsidiary"]) else None
    flags = set(p["flags"])
    if p["rows"] and not base["subsidiary"]:
        flags |= unit_flags(p["rows"], mult, mcap)
        fr = fin_ratio(p["rows"], mult, k["fs"], base["stock_code"], p["periods"], fin)
        if fr == fr and (fr > 50 or fr < 0.02):
            flags.add("unit_fin")
    else:
        fr = float("nan")
    head = {**base, "unit": p["unit"] or "", "period": period_kind(cs, ce), "period_src": p["periods"].get("src", ("",))[0],
            "cur_start": cs, "cur_end": ce}
    doc = {**head, "status": p["status"], "n_values": len(p["rows"]), "mcap": mcap if mcap else float("nan"),
           "fin_ratio": fr, "flags": ";".join(sorted(flags)), "latest": False}
    doc_level = sorted(flags - {fl for r in p["rows"] for fl in r["flags"].split(";")})
    vals = []
    for r in p["rows"]:
        fl = sorted(set(filter(None, r["flags"].split(";"))) | set(doc_level))
        vals.append({**head, "unit_won": mult, **{c: r[c] for c in r if c != "flags"}, "flags": ";".join(fl)})
    return doc, vals


def orig_date(html: str) -> str:
    """기재정정 공시가 고친 원공시의 제출일 (「정정관련 공시서류제출일」), 못 읽으면 ''"""
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    m = re.search(r"정정관련\s*공시서류\s*제출일\s*(\d{4})\s*[년.-]\s*(\d{1,2})\s*[월.-]\s*(\d{1,2})", t)
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


def mark_latest(docs: pd.DataFrame) -> pd.DataFrame:
    """같은 회사·연결/별도·자회사·당기 기간에서 가장 늦은 공시(정정 반영본)만 latest=True.
    정정 공시는 고친 원공시의 제출일(orig_dt)에 놓고 순서를 매긴다: 원공시보다 늦게 나온 새 공시가 있으면
    옛 공시의 정정이 그 새 공시를 밀어내지 않는다 (예: 삼성전자 2026-10-29 확정 공시 뒤에 10-08 잠정치 정정)."""
    d = docs.copy()
    if d.empty:
        return d
    key = ["corp_code", "fs", "subsidiary", "cur_start", "cur_end"]
    d["latest"] = False
    ok = d["status"].isin(["ok", "empty"])
    orig = d["orig_dt"].fillna("").astype(str) if "orig_dt" in d else pd.Series("", index=d.index)
    rdt = d["rcept_dt"].astype(str).str[:10] if "rcept_dt" in d else d["rcept_no"].astype(str).str[:8].map(lambda x: f"{x[:4]}-{x[4:6]}-{x[6:]}")
    d["_chain"] = orig.where(orig != "", rdt)
    last = d[ok].sort_values(["_chain", "rcept_no"]).groupby(key, dropna=False).tail(1).index
    d = d.drop(columns="_chain")
    d.loc[last, "latest"] = True
    return d


# ---------------- 저장 ----------------
def load_values() -> pd.DataFrame:
    p = values_path()
    if not p.exists():
        return pd.DataFrame(columns=VALUE_COLS)
    v = pd.read_csv(p, dtype={"rcept_no": str, "corp_code": str, "stock_code": str}, encoding="utf-8-sig",
                    keep_default_na=False, na_values=[""])
    for c in ("subsidiary", "flags", "prev_turn", "yoy_turn", "unit", "period", "period_src", "cur_start", "cur_end"):
        v[c] = v[c].fillna("")
    return v


def load_docs() -> pd.DataFrame:
    p = docs_path()
    if not p.exists():
        return pd.DataFrame(columns=DOC_COLS)
    d = pd.read_csv(p, dtype={"rcept_no": str, "corp_code": str, "stock_code": str}, encoding="utf-8-sig",
                    keep_default_na=False, na_values=[""])
    if "orig_dt" not in d:
        d["orig_dt"] = ""
    for c in ("subsidiary", "flags", "unit", "period", "period_src", "cur_start", "cur_end", "orig_dt"):
        d[c] = d[c].fillna("")
    return d


def save(docs: pd.DataFrame, vals: pd.DataFrame) -> None:
    """새로 파싱한 공시만 바꿔 끼워 저장한다(다른 기간 공시는 그대로)."""
    old_d, old_v = load_docs(), load_values()
    redo = set(docs["rcept_no"])
    d = pd.concat([x for x in (old_d[~old_d["rcept_no"].isin(redo)], docs) if len(x)] or [docs], ignore_index=True)
    v = pd.concat([x for x in (old_v[~old_v["rcept_no"].isin(redo)], vals) if len(x)] or [vals], ignore_index=True)
    for c in ("subsidiary", "flags", "unit", "period", "period_src", "cur_start", "cur_end", "orig_dt"):
        d[c] = d[c].fillna("") if c in d else ""
    d = mark_latest(d).sort_values(["rcept_dt", "rcept_no"])[DOC_COLS]
    v = v.reindex(columns=VALUE_COLS).sort_values(["rcept_dt", "rcept_no", "item", "basis"])
    values_path().parent.mkdir(parents=True, exist_ok=True)
    d.to_csv(docs_path(), index=False, encoding="utf-8-sig")
    v.to_csv(values_path(), index=False, encoding="utf-8-sig")


def collect(listing: pd.DataFrame, refresh: bool = False, log=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """목록(select 결과) → 원문 받기(캐시) → 파싱. 한도·점검이면 그때까지 파싱한 것만 돌려준다(DartFinError 를 다시 올림)."""
    caps = Caps()
    years = sorted({pd.Timestamp(d).year - 1 for d in listing["rcept_dt"]}) if len(listing) else []
    fin = load_fin(sorted(set(years) | {y - 1 for y in years}))
    docs, vals = [], []
    err = None
    for i, m in enumerate(listing.to_dict("records"), 1):
        try:
            b = fetch_doc(m["rcept_no"], refresh=refresh)
        except PrelimError as e:
            docs.append({**{c: m.get(c, "") for c in ("rcept_no", "corp_code", "corp_name", "stock_code", "report_nm", "fs", "correction")},
                         "rcept_dt": pd.Timestamp(m["rcept_dt"]).strftime("%Y-%m-%d"), "subsidiary": "자회사" if m.get("subsidiary") else "",
                         "status": "nodoc", "n_values": 0, "flags": str(e)[:200], "latest": False})
            continue
        except f.DartFinError as e:
            err = e
            break
        d, v = parse_doc(m, b, caps, fin)
        docs.append(d)
        vals += v
        if log and i % 50 == 0:
            log.info("%d/%d", i, len(listing))
    D = pd.DataFrame(docs, columns=DOC_COLS)
    V = pd.DataFrame(vals, columns=VALUE_COLS)
    if err is not None:
        if len(D):
            save(D, V)
        raise err
    return D, V


def latest_values(vals: pd.DataFrame | None = None, docs: pd.DataFrame | None = None, include_subsidiary: bool = False) -> pd.DataFrame:
    """정정 반영본(latest)만 남긴 값. 기본은 자회사 공시 제외."""
    vals = load_values() if vals is None else vals
    docs = load_docs() if docs is None else docs
    keep = docs[docs["latest"].astype(str).str.lower() == "true"]
    if not include_subsidiary:
        keep = keep[keep["subsidiary"].fillna("") == ""]
    return vals[vals["rcept_no"].isin(set(keep["rcept_no"]))].reset_index(drop=True)


def wide(vals: pd.DataFrame, basis: str = "당해") -> pd.DataFrame:
    """공시 × 항목 표 (원 단위): 당기·전년동기·전년동기 증감률(원문)."""
    v = vals[vals["basis"] == basis].copy()
    if v.empty:
        return pd.DataFrame()
    v["cur_won"] = v["cur"] * v["unit_won"]
    v["yoy_won"] = v["yoy"] * v["unit_won"]
    idx = ["rcept_no", "rcept_dt", "corp_name", "stock_code", "fs", "period", "cur_end"]
    w = v.pivot_table(index=idx, columns="item", values=["cur_won", "yoy_won", "yoy_rate"], aggfunc="first")
    w.columns = [f"{a.replace('_won', '')}_{b}" for a, b in w.columns]
    return w.reset_index()

