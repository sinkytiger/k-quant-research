"""공식 알파 식: 연산자와 안전한 해석기 (docs/prereg/2026-12-03_alpha_factory.md "연산자").

- 시계열 연산은 t 를 포함한 과거 창만 쓴다(인과적, tests/test_alpha.py 로 고정).
- 횡단면 연산은 그날 유니버스 안 종목만 본다.
- 식은 파이썬 문법의 좁은 부분집합이다: 필드 이름, 연산자 호출, + − × ÷, 음수.
  상수는 시계열 연산의 창 자리에만, WINDOWS 값만 쓸 수 있다. eval 을 쓰지 않고 AST 를 직접 계산한다.
"""
from __future__ import annotations

import ast

import numpy as np
import pandas as pd

WINDOWS = (5, 10, 20, 60, 120, 250)
TS_OPS = {"ts_mean": 2, "ts_sum": 2, "ts_std": 2, "ts_min": 2, "ts_max": 2, "ts_rank": 2,
          "ts_delta": 2, "delay": 2, "decay_linear": 2, "ts_corr": 3}
GROUP_OPS = {"group_neutralize": 2, "group_rank": 2}
CS_OPS = {"rank": 1, "zscore": 1, "log": 1, "abs": 1, "sign": 1}
ARITY = {**TS_OPS, **GROUP_OPS, **CS_OPS}
GROUP = "sector"
BINOPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
          ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b}


def _clean(x: pd.DataFrame) -> pd.DataFrame:
    return x.replace([np.inf, -np.inf], np.nan)


def _minp(d: int) -> int:
    return max(2, d // 2)


class Ops:
    def __init__(self, uni: pd.DataFrame, sector: pd.Series):
        self.uni = uni.astype(bool)
        self.sector = sector

    def _cs(self, x):
        return x.where(self.uni.reindex(index=x.index, columns=x.columns, fill_value=False))

    def _groups(self, x, g):
        return self._cs(x).T.groupby(g.reindex(x.columns).fillna("기타").to_numpy())

    # 횡단면
    def rank(self, x):
        return self._cs(x).rank(axis=1, pct=True)

    def zscore(self, x):
        x = self._cs(x)
        return x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1), axis=0)

    def group_neutralize(self, x, g):
        return self._cs(x) - self._groups(x, g).transform("mean").T

    def group_rank(self, x, g):
        return self._groups(x, g).rank(pct=True).T

    # 원소
    def log(self, x):
        return np.log(x.where(x > 0))

    def abs(self, x):
        return x.abs()

    def sign(self, x):
        return np.sign(x)

    # 시계열 (t 포함 과거 d 일)
    def ts_mean(self, x, d):
        return x.rolling(d, min_periods=_minp(d)).mean()

    def ts_sum(self, x, d):
        return x.rolling(d, min_periods=_minp(d)).sum()

    def ts_std(self, x, d):
        return x.rolling(d, min_periods=_minp(d)).std()

    def ts_min(self, x, d):
        return x.rolling(d, min_periods=_minp(d)).min()

    def ts_max(self, x, d):
        return x.rolling(d, min_periods=_minp(d)).max()

    def ts_rank(self, x, d):
        return x.rolling(d, min_periods=_minp(d)).rank(pct=True)

    def ts_delta(self, x, d):
        return x - x.shift(d)

    def delay(self, x, d):
        return x.shift(d)

    def ts_corr(self, x, y, d):
        return x.rolling(d, min_periods=_minp(d)).corr(y)

    def decay_linear(self, x, d):
        """가중 이동평균, 가중치 d(오늘)…1(d−1일 전). 빈 값은 빼고 남은 가중치로 나눈다(남은 가중치가 전체의 절반 미만이면 결측)."""
        num = sum(x.shift(k).fillna(0) * (d - k) for k in range(d))
        den = sum(x.shift(k).notna() * (d - k) for k in range(d))
        return num / den.where(den >= sum(range(1, d + 1)) / 2)


def parse(expr: str, fields) -> ast.Expression:
    """허용된 문법만 통과. 어기면 ValueError (메시지에 이유)."""
    tree = ast.parse(expr, mode="eval")
    window_consts, group_names, func_names = set(), set(), set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            if not isinstance(n.func, ast.Name) or n.func.id not in ARITY:
                raise ValueError(f"모르는 연산자: {ast.unparse(n.func)}")
            name = n.func.id
            func_names.add(id(n.func))
            if n.keywords or len(n.args) != ARITY[name]:
                raise ValueError(f"{name} 인자는 {ARITY[name]}개 (이름 붙인 인자 금지)")
            if name in TS_OPS:
                d = n.args[-1]
                if not (isinstance(d, ast.Constant) and type(d.value) is int and d.value in WINDOWS):
                    raise ValueError(f"{name} 의 창은 {WINDOWS} 중 하나: {ast.unparse(d)}")
                window_consts.add(id(d))
            if name in GROUP_OPS:
                g = n.args[-1]
                if not (isinstance(g, ast.Name) and g.id == GROUP):
                    raise ValueError(f"{name} 의 두 번째 인자는 {GROUP}")
                group_names.add(id(g))
    for n in ast.walk(tree):
        if isinstance(n, (ast.Expression, ast.Call, ast.Load)):
            continue
        if isinstance(n, ast.Constant):
            if id(n) not in window_consts:
                raise ValueError(f"상수는 시계열 창 자리에만: {ast.unparse(n)}")
        elif isinstance(n, ast.Name):
            if n.id == GROUP and id(n) not in group_names:
                raise ValueError(f"{GROUP} 은 그룹 연산의 두 번째 인자로만")
            if n.id in ARITY and id(n) not in func_names:
                raise ValueError(f"{n.id} 는 연산자라 값으로 쓸 수 없다")
            if n.id != GROUP and n.id not in fields and n.id not in ARITY:
                raise ValueError(f"모르는 이름: {n.id}")
        elif isinstance(n, ast.BinOp):
            if type(n.op) not in BINOPS:
                raise ValueError(f"허용 안 된 연산: {type(n.op).__name__}")
        elif isinstance(n, ast.UnaryOp):
            if not isinstance(n.op, ast.USub):
                raise ValueError(f"허용 안 된 연산: {type(n.op).__name__}")
        elif not isinstance(n, (ast.operator, ast.unaryop)):
            raise ValueError(f"허용 안 된 문법: {type(n).__name__}")
    return tree


def canonical(expr: str, fields) -> str:
    """띄어쓰기와 무관한 같은 식 판정용."""
    return ast.unparse(parse(expr, fields))


def evaluate(expr: str, fields: dict[str, pd.DataFrame], ops: Ops) -> pd.DataFrame:
    tree = parse(expr, fields)

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Name):
            return ops.sector if n.id == GROUP else fields[n.id]
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.UnaryOp):
            return -ev(n.operand)
        if isinstance(n, ast.BinOp):
            return _clean(BINOPS[type(n.op)](ev(n.left), ev(n.right)))
        return _clean(getattr(ops, n.func.id)(*[ev(a) for a in n.args]))

    out = ev(tree)
    if not isinstance(out, pd.DataFrame):
        raise ValueError("식의 결과가 날짜×종목 표가 아니다")
    return out
