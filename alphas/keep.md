# 관심 알파 목록 (판정 무관, 발굴 구간)

`python scripts/alpha.py keep` 이 alphas/attempts.jsonl 에서 만든다. IC·롱숏·롱온리 초과 중 하나라도 |t| ≥ 2.
IC 의 음수 t 는 반대 방향 순위가 의미 있다는 뜻이다. 롱숏·롱온리는 비용을 뺀 값이라 음수를 뒤집어도 그만큼 벌지 못한다(비용은 양쪽 다 낸다).
제출은 등록 문서의 제출 조건을 따로 넘어야 한다.

| 식 | 유의한 것 (t) | IC t | 롱숏 샤프 | 롱온리 초과 연 | 제출 조건 |
|---|---|---:|---:|---:|---|
| `rank(pe_age) - rank(ts_max(ret, 20))` | IC +5.10 | +5.10 | -0.33 | -0.005 | 불충족 |
| `rank(pe_age) - rank(ts_std(ret, 60))` | IC +3.72 | +3.72 | -0.01 | -0.023 | 불충족 |
| `rank(pe_age)` | IC +3.58 | +3.58 | +0.28 | +0.003 | 불충족 |
| `-rank(ts_max(ret, 20))` | IC +3.31 | +3.31 | -0.61 | -0.020 | 불충족 |
| `-rank(ts_sum(flow_inst + flow_foreign, 60)) - rank(ts_max(ret, 20))` | IC +3.28 | +3.28 | -0.06 | +0.008 | 불충족 |
| `group_neutralize(-ts_std(ret, 60), sector)` | IC +3.27 | +3.27 | +0.01 | +0.006 | 불충족 |
| `rank(pe_age) + rank(ep)` | IC +3.21 | +3.21 | +0.24 | +0.009 | 불충족 |
| `group_rank(ep, sector) - group_rank(ts_std(ret, 120), sector)` | IC +3.07 | +3.07 | +0.02 | +0.010 | 불충족 |
| `-ts_corr(close, volume, 20)` | IC +2.89 | +2.89 | -0.36 | -0.008 | 불충족 |
| `-rank(close / ts_min(close, 250))` | IC +2.86 | +2.86 | -0.24 | -0.029 | 불충족 |
| `group_neutralize(-ts_delta(close, 5) / delay(close, 5), sector)` | IC +2.34, 롱온리 -2.70 | +2.34 | -0.87 | -0.068 | 불충족 |
| `rank(ts_min(sur_op, 250))` | 롱온리 -2.67 | -0.85 | -0.66 | -0.074 | 불충족 |
| `-rank(ts_max(ret, 20)) + rank(ep)` | IC +2.65 | +2.65 | -0.26 | -0.028 | 불충족 |
| `rank(ts_sum(flow_foreign, 20))` | 롱숏 -2.63 | -1.33 | -1.16 | -0.046 | 불충족 |
| `rank(ts_mean(sign(flow_foreign), 20))` | 롱숏 -2.43 | -1.63 | -1.07 | -0.045 | 불충족 |
| `group_rank(delay(close, 20) / delay(close, 250), sector)` | IC -2.34 | -2.34 | -0.54 | -0.009 | 불충족 |
| `group_rank(ts_delta(ep * cap, 250) / cap, sector) - group_rank(ts_max(ret, 20), sector)` | IC +2.33 | +2.33 | -0.10 | +0.012 | 불충족 |
| `group_rank(ts_delta(ep * cap, 250) / cap, sector) + group_rank(ep, sector) - group_rank(ts_max(ret, 20), sector)` | IC +2.33 | +2.33 | -0.02 | +0.021 | 불충족 |
| `rank(dy) - rank(ts_std(ret, 120))` | IC +2.32 | +2.32 | +0.00 | -0.001 | 불충족 |
| `group_neutralize(rank(ep) + rank(dy), sector)` | IC +2.24 | +2.24 | +0.12 | +0.029 | 불충족 |
| `rank(ts_delta(ep * cap, 250) / cap) + rank(ts_mean(abs(ret) / value, 20))` | IC -2.11 | -2.11 | +0.48 | +0.045 | 불충족 |
| `rank(ts_delta(ep * cap, 250) / cap) - rank(ts_max(ret, 20))` | IC +2.10 | +2.10 | -0.16 | -0.032 | 불충족 |
| `rank(ts_sum(flow_inst, 20)) - rank(ts_sum(flow_indiv, 20))` | 롱온리 -2.09 | -1.60 | -0.62 | -0.050 | 불충족 |
