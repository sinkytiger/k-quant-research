"""알파 공장 (docs/prereg/2026-12-03_alpha_factory.md). 결과는 개인 연구 메모이고 투자 권유가 아니다.

  python scripts/alpha.py try "rank(ts_sum(flow_foreign, 20))" "<식2>" ...   # 발굴 구간만. 모든 시도가 alphas/attempts.jsonl 에 남는다
  python scripts/alpha.py submit "<식>"                                       # 제출 조건을 넘으면 검증 구간을 한 번 계산 (상한 20)
  python scripts/alpha.py status
  python scripts/alpha.py combo     # 단계 3: 검증 통과 알파 묶음 → 검증 구간 롱온리 A·B 진행 조건 (홀드아웃은 계산하지 않음)
  python scripts/alpha.py keep      # 판정과 별개인 관심 목록: 발굴 구간 IC·롱숏·롱온리 중 하나라도 |t| ≥ 2 → alphas/keep.md

재료: close ret volume value cap ep bp roe dy flow_inst flow_corp flow_indiv flow_foreign  (업종: sector)
      v2 잠정실적: sur_rev sur_op sur_ni op_q pe_age
연산자: rank zscore group_neutralize(x, sector) group_rank(x, sector) log abs sign
        ts_mean ts_sum ts_std ts_min ts_max ts_rank ts_delta delay decay_linear (x, d)  ts_corr(x, y, d)
창 d: 5 10 20 60 120 250
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

import _boot  # noqa: F401

from src import cli, config
from src.alpha import engine
from src.alpha import ops as aops

LOG_DIR = config.ROOT / "alphas"
ATTEMPTS, SUBMISSIONS = LOG_DIR / "attempts.jsonl", LOG_DIR / "submissions.jsonl"


def _read(p) -> list[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def _append(p, rec: dict) -> None:
    LOG_DIR.mkdir(exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, default=float) + "\n")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _line(m: dict) -> str:
    return (f"IC {m['ic_mean']:+.4f} t {m['ic_t']:+.2f} | 롱숏 연 {m['ls_ann']:+.3f} 샤프 {m['ls_sharpe']:+.2f} "
            f"회전 {m['ls_turnover_ann']:.1f} MDD {m['ls_mdd']:+.2f} | 롱온리 초과 {m['lo_excess_ann']:+.3f} t {m['lo_excess_t']:+.2f}"
            f" | 가장 닮은 기존 피처 {m['nearest_known']} ρ {m['known_rho']:+.2f} | 커버리지 {m['coverage']:.0%}")


def _prev(disc, subs) -> dict:
    return {s["expr"]: engine.evaluate(disc, s["expr"])[1] for s in subs}


def cmd_try(exprs: list[str]) -> int:
    disc = engine.load("discovery")
    prev = _prev(disc, _read(SUBMISSIONS))
    for e in exprs:
        try:
            canon = aops.canonical(e, disc.fields)
            m, lr = engine.evaluate(disc, canon)
        except ValueError as err:
            print(f"✗ {e}\n  {err}")
            continue
        g, corr = engine.submit_gates(m, lr, prev)
        _append(ATTEMPTS, {"ts": _now(), "expr": canon, "phase": "discovery", **m, "gates": g,
                           "max_corr_submitted": max(corr.values(), default=None)})
        print(f"{'○' if all(g.values()) else '·'} {canon}\n  {_line(m)}\n  제출 조건: {g}")
    print(f"시도 기록 {len(_read(ATTEMPTS))}건 (alphas/attempts.jsonl)")
    return 0


def cmd_submit(expr: str) -> int:
    subs = _read(SUBMISSIONS)
    if len(subs) >= engine.MAX_SUBMIT:
        print(f"제출 상한 {engine.MAX_SUBMIT}개를 다 썼다.")
        return 1
    disc = engine.load("discovery")
    canon = aops.canonical(expr, disc.fields)
    if canon in {s["expr"] for s in subs}:
        print("이미 제출한 식이다.")
        return 1
    m, lr = engine.evaluate(disc, canon)
    g, corr = engine.submit_gates(m, lr, _prev(disc, subs))
    _append(ATTEMPTS, {"ts": _now(), "expr": canon, "phase": "discovery", **m, "gates": g,
                       "max_corr_submitted": max(corr.values(), default=None), "submit_request": True})
    print(f"{canon}\n  발굴: {_line(m)}\n  제출 조건: {g}")
    if not all(g.values()):
        print("제출 조건 불충족 → 검증 구간을 열지 않는다(제출 수에 세지 않음).")
        return 1
    vm, _ = engine.evaluate(engine.load("validation"), canon)
    rec = {"n": len(subs) + 1, "ts": _now(), "expr": canon, "discovery": m, "gates": g,
           "corr_submitted": corr, "validation": vm, "passed": engine.validation_pass(vm)}
    _append(SUBMISSIONS, rec)  # 결과를 보여 주기 전에 먼저 기록
    print(f"  검증: {_line(vm)}\n  제출 #{rec['n']} 검증 통과: {rec['passed']}  (IC>0·t≥{engine.IC_T}·롱숏 누적>0)")
    print("제출 기록을 시도 기록과 함께 커밋한다 (등록 문서 단계 2).")
    return 0


def cmd_status() -> int:
    att, subs = _read(ATTEMPTS), _read(SUBMISSIONS)
    print(f"발굴 시도 {len(att)}건, 제출 {len(subs)}/{engine.MAX_SUBMIT}, 검증 통과 {sum(s['passed'] for s in subs)}개 "
          f"(우연 기대 {len(subs) * 0.023:.1f}개)")
    for s in subs:
        print(f"  #{s['n']} {'통과' if s['passed'] else '불통과'} {s['expr']}\n     검증: {_line(s['validation'])}")
    return 0


def cmd_combo() -> int:
    passed = [s["expr"] for s in _read(SUBMISSIONS) if s["passed"]]
    if not passed:
        print("검증 통과 알파 0개 → 멈춘다(홀드아웃을 쓰지 않는다).")
        return 1
    val = engine.load("validation")
    val.fields["combo"] = engine.combo_score(val, passed)
    m, _ = engine.evaluate(val, "combo")
    chk = engine.combo_check(val, val.fields["combo"])
    _append(LOG_DIR / "combo.jsonl", {"ts": _now(), "alphas": passed, "validation": m, "long_only": chk})  # 보여 주기 전에 기록
    print(f"묶음 ({len(passed)}개, 순위 같은 비중 평균): " + " | ".join(passed))
    print(f"  검증: {_line(m)}")
    for k, c in chk.items():
        print(f"  롱온리 {k}({'동일' if k == 'A' else '시총'}가중) 누적 {c['cum']:+.1%} vs 유니버스 {c['universe_cum']:+.1%} "
              f"→ 초과 {c['cum_excess']:+.1%} (연 {c['excess_ann']:+.3f}, t {c['excess_t']:+.2f}) 홀드아웃 진행 조건: {'충족' if c['go'] else '불충족'}")
    print("홀드아웃은 사용자가 명시적으로 허락할 때 한 번만 연다.")
    return 0


def cmd_keep() -> int:
    """관심 목록(판정 무관). 제출 조건·통과 기준은 바꾸지 않는다. 롱숏 t 는 샤프 × √연수 근사."""
    rows = {}
    for r in _read(ATTEMPTS):
        yrs = (datetime.fromisoformat(r["window"][1]) - datetime.fromisoformat(r["window"][0])).days / 365.25
        t = {"IC": r["ic_t"], "롱숏": r["ls_sharpe"] * yrs ** 0.5, "롱온리": r["lo_excess_t"]}
        hit = {k: v for k, v in t.items() if abs(v) >= 2}
        if hit:
            rows[r["expr"]] = (r, hit)  # 같은 식은 마지막 기록
    lines = ["# 관심 알파 목록 (판정 무관, 발굴 구간)", "",
             "`python scripts/alpha.py keep` 이 alphas/attempts.jsonl 에서 만든다. IC·롱숏·롱온리 초과 중 하나라도 |t| ≥ 2.",
             "IC 의 음수 t 는 반대 방향 순위가 의미 있다는 뜻이다. 롱숏·롱온리는 비용을 뺀 값이라 음수를 뒤집어도 그만큼 벌지 못한다(비용은 양쪽 다 낸다).",
             "제출은 등록 문서의 제출 조건을 따로 넘어야 한다.", "",
             "| 식 | 유의한 것 (t) | IC t | 롱숏 샤프 | 롱온리 초과 연 | 제출 조건 |", "|---|---|---:|---:|---:|---|"]
    for e, (r, hit) in sorted(rows.items(), key=lambda x: -max(abs(v) for v in x[1][1].values())):
        hs = ", ".join(f"{k} {v:+.2f}" for k, v in hit.items())
        lines.append(f"| `{e}` | {hs} | {r['ic_t']:+.2f} | {r['ls_sharpe']:+.2f} | {r['lo_excess_ann']:+.3f} | "
                     f"{'충족' if all(r['gates'].values()) else '불충족'} |")
    text = "\n".join(lines) + "\n"
    (LOG_DIR / "keep.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("try").add_argument("exprs", nargs="+")
    sub.add_parser("submit").add_argument("expr")
    sub.add_parser("status")
    sub.add_parser("keep")
    sub.add_parser("combo")
    a = ap.parse_args(argv)
    cli.setup("alpha")
    if a.cmd == "try":
        return cmd_try(a.exprs)
    if a.cmd == "submit":
        return cmd_submit(a.expr)
    if a.cmd == "keep":
        return cmd_keep()
    if a.cmd == "combo":
        return cmd_combo()
    return cmd_status()


if __name__ == "__main__":
    sys.exit(main())
