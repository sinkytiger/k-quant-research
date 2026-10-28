"""아침 시황 브리핑 초안: outputs/briefs/YYYY-MM-DD.md + 같은 내용의 PDF (영상 대본 뼈대용 한 장).

  python scripts/build_brief.py            # 오늘 날짜 파일
  python scripts/build_brief.py --no-pdf   # md 만

숫자는 대시보드 섹션 함수(build_dashboard.py)가 계산한 값에서만 가져온다. 같은 계산을 여기서 다시 하지 않고,
고르는 규칙(업종 비중 1% 이상, 공매도 급증 = 5일 비중 5%+ 이고 60일의 2배+, 대차 비율 0.5%+)도 대시보드 화면과 같다.
판단·전망 문구는 넣지 않는다. 자료가 없거나 못 읽은 항목은 '자료 없음'으로 적는다.
PDF 는 설치된 Edge/Chrome 의 헤드리스 인쇄로 만든다 (없으면 md 만).
"""
from __future__ import annotations

import argparse
import html
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import _boot  # noqa: F401
import pandas as pd

import build_dashboard as bd
from src import cli, config

NONE = "자료 없음"
WEEK = "월화수목금토일"
SECTIONS = ("home", "flowboard", "program", "map", "highlow", "shortcredit", "calendar")


# ---- 표기 (대시보드 화면 표기와 같게: eokTxt · fmtPct · KDATE) ----

def won(v: float) -> str:
    a = abs(v)
    return f"{a / 1e12:.2f}".rstrip("0").rstrip(".") + "조원" if a >= 1e12 else f"{round(a / 1e8):,}억원"


def net(who: str, v: float) -> str:
    return f"{who} {won(v)} " + ("순매수" if v >= 0 else "순매도")


def pct(v, d: int = 2) -> str:
    return "–" if v is None or v != v else ("+" if v >= 0 else "−") + f"{abs(v * 100):.{d}f}%"


def kdate(s: str | None, wd: bool = False) -> str:
    if not s:
        return ""
    t = pd.Timestamp(s)
    return f"{t.month}월 {t.day}일" + (f"({WEEK[t.weekday()]})" if wd else "")


def josa(w: str, a: str, b: str) -> str:
    c = ord(w[-1]) if w else 0
    return a if 0xAC00 <= c <= 0xD7A3 and (c - 0xAC00) % 28 else b


# ---- 데이터 ----

def gather(log) -> dict:
    """대시보드 섹션 함수를 그대로 부른다. 하나가 실패해도 나머지로 브리핑을 만든다 (실패한 항목은 None)."""
    fns = {"home": bd.home_section, "flowboard": bd.flows_board_section, "program": bd.program_section,
           "map": bd.map_section, "highlow": bd.highlow_section, "shortcredit": bd.short_credit_section,
           "calendar": bd.calendar_section}
    out = {}
    for k in SECTIONS:
        try:
            out[k] = fns[k](log)
        except Exception as e:  # noqa: BLE001
            log.warning("브리핑: %s 못 읽음 (%s)", k, e)
            out[k] = None
    return out


def sector_extremes(rows: list[dict], n: int = 3, min_w: float = 0.01) -> tuple[list, list]:
    """업종 지도 행(시총 상위 보통주) → 시총 가중 1일 등락 상위·하위 n 업종. 대시보드 sectorExtremes 와 같은 규칙:
    '기타'와 비중 min_w 미만 업종은 한두 종목이 좌우하므로 뺀다."""
    g: dict[str, list[float]] = {}
    for r in rows:
        if r.get("r1d") is None or not r.get("mcap"):
            continue
        x = g.setdefault(r["sector"], [0.0, 0.0])
        x[0] += r["mcap"]
        x[1] += r["mcap"] * r["r1d"]
    tot = sum(w for w, _ in g.values())
    L = sorted(((s, x[1] / x[0]) for s, x in g.items() if s != "기타" and tot and x[0] / tot >= min_w),
               key=lambda t: -t[1])
    if len(L) < 2:
        return [], []
    k = min(n, len(L) // 2)
    return L[:k], L[::-1][:k]


def short_surges(rows: list[dict], n: int = 5) -> list[dict]:
    """공매도 급증: 최근 5일 평균 공매도 거래 비중 5% 이상이면서 60일 평균의 2배 이상 (대시보드 '소식'과 같은 기준)."""
    hit = [r for r in rows if r.get("s5") is not None and (r.get("s60") or 0) > 0 and r["s5"] >= 5 and r["s5"] >= 2 * r["s60"]]
    return sorted(hit, key=lambda r: -r["s5"] / r["s60"])[:n]


def lend_surges(rows: list[dict], n: int = 5) -> list[dict]:
    """대차잔고 20거래일 증가 상위 (대차 비율 0.5% 이상, 늘어난 종목만 — 대시보드 '대차잔고 20일 증가 순'과 같은 거름)."""
    hit = [r for r in rows if (r.get("lend_pct") or 0) >= 0.5 and (r.get("lend_chg20") or 0) > 0]
    return sorted(hit, key=lambda r: -r["lend_chg20"])[:n]


# ---- 문장 ----

def compose(S: dict, today: pd.Timestamp) -> dict:
    """섹션 결과 → {title, meta, sections: [(제목, [줄])], foot}. 숫자는 S 에 있는 값만 쓴다."""
    home = S.get("home") or {}
    cards = home.get("cards") or []
    kospi = next((c for c in cards if c.get("big")), None)
    base = kospi["asof"] if kospi else (S.get("highlow") or {}).get("asof")

    def when(d):
        return "" if not d or d == base else f" ({kdate(d)} 기준)"

    secs = []

    # 1. 지수와 등락 종목 수
    L = []
    for c in cards:
        if c.get("global"):
            continue
        L.append(f"{c['name']} {c['last']:,.2f} (전일 대비 {'+' if c['chg'] >= 0 else '−'}{abs(c['chg']):,.2f}, {pct(c['pct'])}){when(c['asof'])}")
    g = [f"{c['name']} {c['last']:,.2f} ({pct(c['pct'])}, {kdate(c['asof'])})" for c in cards if c.get("global")]
    if g:
        L.append("해외: " + " · ".join(g))
    snap_day = next((r["asof"] for r in home.get("rows") or [] if r.get("asof")), None)
    for mk, b in (home.get("breadth") or {}).items():
        L.append(f"{mk} 오른 종목 {b['up']:,}개 · 내린 종목 {b['down']:,}개 · 보합 {b['flat']:,}개{when(snap_day)}")
    secs.append(("지수와 등락 종목 수", L))

    # 2. 수급
    L = []
    for c in cards:
        inv = c.get("investor")
        if inv:
            L.append(f"{c['name']}: {net('외국인', inv['외국인'])}, {net('기관', inv['기관'])}, {net('개인', inv['개인'])}{when(c['asof'])}")
    for m in ((S.get("program") or {}).get("mkt") or {}).values():
        L.append(f"{m['name']} 프로그램 매매: 전체 {won(m['net_1'])} {'순매수' if m['net_1'] >= 0 else '순매도'} "
                 f"({net('차익', m['arb_net_1'])} · {net('비차익', m['nonarb_net_1'])}){when(m['date'])}")
    fb = S.get("flowboard") or {}
    for k, who in (("frgn", "외국인"), ("inst", "기관")):
        v = [(r["name"], r["f"][k][0]) for r in fb.get("rows") or [] if r["f"].get(k) and r["f"][k][0] is not None]
        if not v:
            continue
        buy = [x for x in sorted(v, key=lambda t: -t[1]) if x[1] > 0][:3]
        sell = [x for x in sorted(v, key=lambda t: t[1]) if x[1] < 0][:3]
        parts = []
        if buy:
            parts.append("순매수 " + ", ".join(f"{nm} {won(x)}" for nm, x in buy))
        if sell:
            parts.append("순매도 " + ", ".join(f"{nm} {won(x)}" for nm, x in sell))
        L.append(f"{who} 종목 상위 (유니버스): " + " / ".join(parts) + when(fb.get("asof")))
    secs.append(("외국인·기관·프로그램 수급", L))

    # 3. 업종
    L = []
    for mk, M in (S.get("map") or {}).items():
        best, worst = sector_extremes(M.get("rows") or [])
        if best:
            L.append(f"{mk} 등락률 상위 업종: " + ", ".join(f"{s} {pct(r)}" for s, r in best)
                     + " / 하위 업종: " + ", ".join(f"{s} {pct(r)}" for s, r in worst) + when(M.get("asof")))
    if L:
        L.append("기준: 시장별 시총 상위 300 보통주, 업종별 시총 가중 1일 등락률, 비중 1% 미만 업종·기타 제외")
    secs.append(("강한 업종과 약한 업종", L))

    # 4. 거래대금 상위 (주식, ETF 제외)
    stocks = sorted((r for r in home.get("rows") or [] if r.get("market") != "ETF" and r.get("value")), key=lambda r: -r["value"])[:5]
    L = [f"{i}위 {r['name']}({r['market']}) {won(r['value'])}, {pct(r['pct'])}" for i, r in enumerate(stocks, 1)]
    if L and snap_day != base:
        L.append(f"{kdate(snap_day)} 기준")
    secs.append(("거래대금 상위 (주식)", L))

    # 5. 52주 신고가·신저가
    hl = S.get("highlow") or {}
    counts = hl.get("counts") or {}
    cnt = [f"{mk} 신고가 {counts[mk]['hi'][-1]:,}개 · 신저가 {counts[mk]['lo'][-1]:,}개" for mk in ("코스피", "코스닥") if mk in counts]
    L = ["52주 " + " / ".join(cnt) + when(hl.get("asof"))] if cnt else []
    for kind, label in (("hi", "신고가"), ("lo", "신저가")):
        rs = (hl.get(kind) or [])[:5]
        if rs:
            L.append(f"{label} 종목 (시총 큰 순): " + ", ".join(f"{r['name']} {pct(r.get('pct'))}" for r in rs))
    if L:
        L.append(f"기준: 코스피·코스닥 보통주, 직전 {hl.get('lookback', 250)}거래일 수정 고가·저가 대비")
    secs.append(("52주 신고가·신저가", L))

    # 6. 공매도·대차
    sc = S.get("shortcredit") or {}
    rows = sc.get("rows") or []
    L = []
    if sc.get("short"):
        d, v = sc["short"][-1]
        L.append(f"유니버스 공매도 거래 비중 {v:.2f}%{when(d)}")
    if rows:
        ss = short_surges(rows)
        s_day = max((r["s_date"] for r in rows if r.get("s_date")), default=None)
        L.append("공매도 급증 (5일 평균 비중 5% 이상, 60일 평균의 2배 이상): "
                 + (", ".join(f"{r['name']} {r['s5']:.2f}% (60일 {r['s60']:.2f}%)" for r in ss) if ss else "해당 종목 없음")
                 + when(s_day))
        ls = lend_surges(rows)
        l_day = max((r["l_date"] for r in rows if r.get("l_date")), default=None)
        L.append("대차잔고 20거래일 증가 상위 (대차 비율 0.5% 이상): "
                 + (", ".join(f"{r['name']} {pct(r['lend_chg20'], 1)} (상장주식 대비 {r['lend_pct']:.2f}%)" for r in ls)
                    if ls else "해당 종목 없음") + when(l_day))
    secs.append(("공매도·대차 급증", L))

    # 7. 일정 (만기·휴장·공시 마감·지수 변경은 45일, 배당 기준일은 14일 안)
    ev = S.get("calendar") or []
    near = (today + pd.DateOffset(days=14)).strftime("%Y-%m-%d")
    main_ev = [e for e in ev if e["kind"] != "배당"][:8]
    div_ev = [e for e in ev if e["kind"] == "배당" and e["date"] <= near]
    L = [f"{kdate(e['date'], True)} {e['title']}" + (f" ({e['note']})" if e.get("note") else "") for e in main_ev]
    if div_ev:
        L.append("배당 기준일 (14일 안): " + ", ".join(f"{kdate(e['date'])} {e['title'].replace(' 배당 기준일', '')} {e['note']}"
                                               for e in div_ev[:6]) + (f" 외 {len(div_ev) - 6}건" if len(div_ev) > 6 else ""))
    secs.append(("다가오는 만기와 일정", L))

    # 8. 공시
    fl = home.get("filings") or []
    L = [f"{kdate(f['date'])} {f['name']}: {f['title']} [{f['cat']}]" for f in fl]
    if L:
        L.append("기준: 유니버스 종목, 최근 7일, 주요사항·자사주·자금조달·수주·리스크·M&A·투자 분류, 일상 신고 제외, 최신 10건")
    secs.append(("주목할 공시", L))

    return {"title": f"시황 브리핑 초안 · {today:%Y-%m-%d}({WEEK[today.weekday()]})",
            "meta": f"기준: {kdate(base, True)} 장 마감 (KRX·KIS 확정치, 실시간 시세 아님)" if base else "기준일: " + NONE,
            "sections": [(t, L or [NONE]) for t, L in secs],
            "foot": "자료: KRX Open API · KIS Open API · DART OpenAPI 수집분. 숫자는 K-quant 대시보드와 같은 계산이며 판단·전망은 담지 않았다."}


# ---- 출력 ----

def to_md(b: dict) -> str:
    out = [f"# {b['title']}", "", b["meta"], ""]
    for t, L in b["sections"]:
        out += [f"## {t}", "", *[f"- {x}" for x in L], ""]
    return "\n".join(out + [f"_{b['foot']}_", ""])


CSS = """@page { size: A4; margin: 10mm 12mm; }
body { font-family: "Malgun Gothic", "맑은 고딕", sans-serif; color: #1b2430; font-size: 8.4pt; line-height: 1.36; margin: 0; background: #fff; }
h1 { font-size: 13pt; margin: 0 0 1px; color: #1f3a5f; }
.meta { color: #5a6573; margin: 0 0 4px; }
h2 { font-size: 9.4pt; margin: 6px 0 2px; padding-bottom: 1px; border-bottom: 1px solid #d5dbe3; color: #1f3a5f; }
ul { margin: 0; padding-left: 15px; } li { margin: 0; }
.foot { margin-top: 6px; color: #5a6573; font-size: 8pt; }"""


def to_html(b: dict) -> str:
    e = html.escape
    body = [f"<h1>{e(b['title'])}</h1>", f"<p class=\"meta\">{e(b['meta'])}</p>"]
    for t, L in b["sections"]:
        body += [f"<h2>{e(t)}</h2>", "<ul>", *[f"<li>{e(x)}</li>" for x in L], "</ul>"]
    body.append(f"<p class=\"foot\">{e(b['foot'])}</p>")
    return (f"<!doctype html><html lang=\"ko\"><head><meta charset=\"utf-8\"><title>{e(b['title'])}</title>"
            f"<style>{CSS}</style></head><body>{''.join(body)}</body></html>")


def browser() -> Path | None:
    for env, rel in (("PROGRAMFILES(X86)", r"Microsoft\Edge\Application\msedge.exe"), ("PROGRAMFILES", r"Microsoft\Edge\Application\msedge.exe"),
                     ("PROGRAMFILES", r"Google\Chrome\Application\chrome.exe"), ("LOCALAPPDATA", r"Google\Chrome\Application\chrome.exe")):
        p = Path(os.environ.get(env, "")) / rel
        if os.environ.get(env) and p.exists():
            return p
    return None


def write_pdf(html_path: Path, pdf_path: Path, log) -> bool:
    exe = browser()
    if exe is None:
        log.warning("브리핑 PDF: Edge/Chrome 을 찾지 못해 md 만 만든다")
        return False
    with tempfile.TemporaryDirectory() as prof:
        cmd = [str(exe), "--headless", "--disable-gpu", "--no-pdf-header-footer", f"--user-data-dir={prof}",
               f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri()]
        subprocess.run(cmd, capture_output=True, timeout=120)
    return pdf_path.exists() and pdf_path.stat().st_size > 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-pdf", action="store_true")
    a = ap.parse_args(argv)
    log = cli.setup("build_brief")
    today = pd.Timestamp(datetime.now().date())
    b = compose(gather(log), today)
    d = config.OUTPUTS / "briefs"
    d.mkdir(parents=True, exist_ok=True)
    md = d / f"{today:%Y-%m-%d}.md"
    md.write_text(to_md(b), encoding="utf-8")
    log.info("브리핑 md: %s", md)
    if not a.no_pdf:
        h = d / f"{today:%Y-%m-%d}.html"
        h.write_text(to_html(b), encoding="utf-8")
        pdf = h.with_suffix(".pdf")
        if pdf.exists():
            pdf.unlink()
        ok = write_pdf(h, pdf, log)
        h.unlink()
        if ok:
            log.info("브리핑 PDF: %s", pdf)
        else:
            log.warning("브리핑 PDF 를 만들지 못함")
    return 0


if __name__ == "__main__":
    sys.exit(main())
