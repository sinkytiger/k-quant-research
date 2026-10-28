"""아침 시황 브리핑 초안: 섹션 결과(가짜) → 문장. 숫자는 입력에 있는 값만, 없으면 '자료 없음'."""
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import build_brief as bb  # noqa: E402

TODAY = pd.Timestamp("2026-10-28")


def fake() -> dict:
    inv = {"개인": -150_000_000_000.0, "외국인": 123_400_000_000.0, "기관": 2_500_000_000_000.0}
    return {
        "home": {
            "cards": [{"name": "코스피", "asof": "2026-10-27", "last": 2612.346, "chg": 12.3, "pct": 0.00473, "big": True, "investor": inv},
                      {"name": "코스닥", "asof": "2026-10-27", "last": 801.0, "chg": -4.0, "pct": -0.00497,
                       "investor": {"개인": 1e10, "외국인": -2e10, "기관": 0.0}},
                      {"name": "나스닥", "asof": "2026-10-26", "last": 18000.5, "chg": 90.0, "pct": 0.005, "global": True}],
            "breadth": {"코스피": {"up": 512, "down": 380, "flat": 50}, "코스닥": {"up": 1001, "down": 600, "flat": 80}},
            "rows": [{"code": "005930", "name": "삼성전자", "market": "코스피", "value": 1.5e12, "pct": 0.012, "asof": "2026-10-27"},
                     {"code": "069500", "name": "KODEX 200", "market": "ETF", "value": 9e12, "pct": 0.004, "asof": "2026-10-27"},
                     {"code": "247540", "name": "에코프로비엠", "market": "코스닥", "value": 4.2e11, "pct": -0.031, "asof": "2026-10-27"}],
            "filings": [{"date": "2026-10-27", "code": "005930", "name": "삼성전자", "title": "자기주식취득결정", "cat": "자사주", "url": ""}],
        },
        "flowboard": {"asof": "2026-10-27", "rows": [
            {"name": "삼성전자", "f": {"frgn": [3e11, 0, 0, 0], "inst": [-1e11, 0, 0, 0]}},
            {"name": "SK하이닉스", "f": {"frgn": [-5e10, 0, 0, 0], "inst": [None, 0, 0, 0]}}]},
        "program": {"mkt": {"KOSPI": {"name": "코스피", "date": "2026-10-27", "net_1": 2.86e11, "arb_net_1": -3.8e9, "nonarb_net_1": 2.9e11}}},
        "map": {"코스피": {"asof": "2026-10-27", "rows": [
            {"sector": "반도체", "mcap": 600.0, "r1d": 0.02}, {"sector": "반도체", "mcap": 200.0, "r1d": -0.02},
            {"sector": "은행", "mcap": 150.0, "r1d": -0.01}, {"sector": "화학", "mcap": 45.0, "r1d": 0.005},
            {"sector": "기타", "mcap": 100.0, "r1d": 0.09}, {"sector": "소형업종", "mcap": 5.0, "r1d": 0.30}]}},
        "highlow": {"asof": "2026-10-27", "lookback": 250,
                    "counts": {"dates": ["2026-10-24", "2026-10-27"], "코스피": {"hi": [3, 12], "lo": [9, 4]}},
                    "hi": [{"name": "삼성전자", "pct": 0.012}], "lo": []},
        "shortcredit": {"short": [["2026-10-24", 4.1], ["2026-10-27", 4.56]], "rows": [
            {"name": "가나", "s5": 8.0, "s60": 2.0, "s_date": "2026-10-27", "lend_pct": 1.2, "lend_chg20": 0.35, "l_date": "2026-10-27"},
            {"name": "다라", "s5": 4.9, "s60": 1.0, "s_date": "2026-10-27", "lend_pct": 0.3, "lend_chg20": 0.9},
            {"name": "마바", "s5": 9.0, "s60": 6.0, "s_date": "2026-10-27", "lend_pct": 2.0, "lend_chg20": -0.1}]},
        "calendar": [{"date": "2026-11-12", "kind": "만기", "title": "옵션 만기", "note": ""},
                     {"date": "2026-11-05", "kind": "배당", "title": "삼성전자 분기 배당 기준일", "note": "주당 361원"},
                     {"date": "2026-11-30", "kind": "배당", "title": "먼회사 분기 배당 기준일", "note": "주당 100원"}],
    }


def md(S=None) -> str:
    return bb.to_md(bb.compose(fake() if S is None else S, TODAY))


def test_format_helpers_match_dashboard():
    assert bb.won(123_400_000_000) == "1,234억원"
    assert bb.won(-2_500_000_000_000) == "2.5조원"
    assert bb.won(1e12) == "1조원"
    assert bb.pct(0.00473) == "+0.47%" and bb.pct(-0.031, 1) == "−3.1%" and bb.pct(None) == "–"
    assert bb.kdate("2026-10-27", True) == "10월 27일(화)"


def test_index_breadth_and_flows_from_input_only():
    t = md()
    assert "# 시황 브리핑 초안 · 2026-10-28(수)" in t
    assert "기준: 10월 27일(화) 장 마감" in t
    assert "코스피 2,612.35 (전일 대비 +12.30, +0.47%)" in t
    assert "해외: 나스닥 18,000.50 (+0.50%, 10월 26일)" in t
    assert "코스피 오른 종목 512개 · 내린 종목 380개 · 보합 50개" in t
    assert "코스피: 외국인 1,234억원 순매수, 기관 2.5조원 순매수, 개인 1,500억원 순매도" in t
    assert "코스피 프로그램 매매: 전체 2,860억원 순매수 (차익 38억원 순매도 · 비차익 2,900억원 순매수)" in t
    assert "외국인 종목 상위 (유니버스): 순매수 삼성전자 3,000억원 / 순매도 SK하이닉스 500억원" in t
    assert "기관 종목 상위 (유니버스): 순매도 삼성전자 1,000억원" in t  # 결측(None)은 빼고, 순매수가 없으면 순매도만


def test_top_value_excludes_etf():
    t = md()
    assert "1위 삼성전자(코스피) 1.5조원, +1.20%" in t
    assert "2위 에코프로비엠(코스닥) 4,200억원, −3.10%" in t
    assert "KODEX 200" not in t


def test_sector_extremes_weighted_and_filtered():
    best, worst = bb.sector_extremes(fake()["map"]["코스피"]["rows"])
    # 반도체: (600*0.02 + 200*-0.02)/800 = +1%. 기타와 비중 1% 미만(소형업종 5/1100)은 제외
    names = [s for s, _ in best + worst]
    assert "기타" not in names and "소형업종" not in names
    assert best[0][0] == "반도체" and abs(best[0][1] - 0.01) < 1e-12
    assert worst[0][0] == "은행"
    assert "코스피 등락률 상위 업종: 반도체 +1.00%" in md() and "/ 하위 업종: 은행 −1.00%" in md()
    assert bb.sector_extremes([{"sector": "반도체", "mcap": 1.0, "r1d": 0.1}]) == ([], [])


def test_short_and_lend_rules():
    rows = fake()["shortcredit"]["rows"]
    assert [r["name"] for r in bb.short_surges(rows)] == ["가나"]  # 다라는 5% 미만, 마바는 60일의 2배 미만
    assert [r["name"] for r in bb.lend_surges(rows)] == ["가나"]   # 다라는 대차 비율 0.5% 미만, 마바는 감소
    t = md()
    assert "유니버스 공매도 거래 비중 4.56%" in t
    assert "가나 8.00% (60일 2.00%)" in t and "가나 +35.0% (상장주식 대비 1.20%)" in t


def test_highlow_calendar_filings():
    t = md()
    assert "52주 코스피 신고가 12개 · 신저가 4개" in t
    assert "신고가 종목 (시총 큰 순): 삼성전자 +1.20%" in t and "신저가 종목" not in t
    assert "11월 12일(목) 옵션 만기" in t
    assert "배당 기준일 (14일 안): 11월 5일 삼성전자 분기 주당 361원" in t
    assert "먼회사" not in t  # 14일 밖 배당은 빼고
    assert "10월 27일 삼성전자: 자기주식취득결정 [자사주]" in t


def test_missing_sections_say_no_data():
    t = md({k: None for k in bb.SECTIONS})
    assert t.count(bb.NONE) == 9  # 기준일 + 8개 항목
    assert not re.search(r"\d+(\.\d+)?%|억원|조원", t)  # 자료가 없으면 숫자를 만들지 않는다


def test_no_judgement_words():
    t = " ".join(x for _, L in bb.compose(fake(), TODAY)["sections"] for x in L)
    for w in ("전망", "기대", "우려", "예상", "가능성", "주목된다", "강세 지속", "반등"):
        assert w not in t


def test_html_has_same_lines_escaped():
    S = fake()
    S["home"]["filings"][0]["title"] = "<b>정정</b> & 결정"
    b = bb.compose(S, TODAY)
    h = bb.to_html(b)
    assert "&lt;b&gt;정정&lt;/b&gt; &amp; 결정" in h and "<b>" not in h
    for _, L in b["sections"]:
        for x in L:
            assert bb.html.escape(x) in h


def test_main_writes_md(tmp_path, monkeypatch):
    monkeypatch.setattr(bb.config, "OUTPUTS", tmp_path)
    monkeypatch.setattr(bb.cli, "setup", lambda name: __import__("logging").getLogger(name))
    monkeypatch.setattr(bb, "gather", lambda log: fake())
    assert bb.main(["--no-pdf"]) == 0
    out = list((tmp_path / "briefs").glob("*.md"))
    assert len(out) == 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}\.md", out[0].name)
    assert "## 주목할 공시" in out[0].read_text(encoding="utf-8")
