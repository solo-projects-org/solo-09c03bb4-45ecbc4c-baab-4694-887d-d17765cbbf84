"""主输沙期可行性求解（纯标准库，精确整数算法）。

业务问题
--------
某测站某自然年有 n 个日期，逐日输沙量为整吨闭区间 ``[l_i, u_i]``（``l_i >= 0``），
独立复核的年总量为整吨闭区间 ``[A, B]``（``A > 0``）。拟写主输沙期起止日
``p``（起日，0 基下标）、``q``（止日），要求存在同一套整数日量 ``x_i`` 使得：

1. ``l_i <= x_i <= u_i``；
2. 年总量 ``S = Σ x_i`` 满足 ``A <= S <= B``；
3. 累计量在起日 *首次* 达到或超过 ``S`` 的 5%：
   ``C_{p-1} < S/20 <= C_p``（整数等价于 ``20*C_{p-1} < S <= 20*C_p``）；
4. 累计量在止日 *首次* 达到或超过 ``S`` 的 95%（19/20）：
   ``C_{q-1} < 19S/20 <= C_q``（即 ``20*C_{q-1} < 19S <= 20*C_q``）。

由于日量非负，累计序列单调不减，因此“首次”只需检查跨越日与其前一日两个点位。

算法
----
把全年按四个检查点切成 5 个（起日=止日时为 3 个）连续段，每段的段和仍是一个
整数闭区间（整数区间之和仍为整数区间，且区间内每个整数都可由段内各日区间
组合得到）。于是问题化为 5 个有界整数变量上的 6 条线性不等式可行性问题，
用“区间界传播（bound consistency）+ 定义域二分回溯”求精确解；
拿到段和后用贪心把段和分配回各日，最后再独立复算全部条件。
搜索的二分拆分对定义域是完备的，因此返回 None 即确无可行组合。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

# 区间统一用 (lo, hi) 整数元组表示，调用方保证 lo <= hi。
Interval = tuple[int, int]


class SolverLimit(RuntimeError):
    """搜索节点数超过自保上限（正常数据不会触发）。"""


@dataclass(frozen=True)
class Constraint:
    """线性不等式 ``Σ coeffs[j] * x[j] >= rhs``。"""

    coeffs: tuple[int, ...]
    rhs: int


@dataclass
class PeriodSolution:
    feasible: bool
    values: list[int] | None = None
    total: int | None = None
    start_index: int | None = None
    end_index: int | None = None
    reason_code: str | None = None
    message: str | None = None
    diagnostics: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 区间基本运算
# ---------------------------------------------------------------------------

def interval_sum_bounds(intervals: Sequence[Interval]) -> Interval:
    """若干整数闭区间之和的可达范围 ``(Σlo, Σhi)``。"""
    lo = hi = 0
    for l, h in intervals:
        lo += l
        hi += h
    return lo, hi


def sum_can_fit_annual(daily_intervals: Sequence[Interval],
                       annual_lo: int, annual_hi: int) -> bool:
    """是否存在一套日量，其总和落在年总量区间内。

    整数区间之和覆盖 ``[Σl_i, Σu_i]`` 中全部整数，故相交条件为
    ``Σl_i <= annual_hi 且 Σu_i >= annual_lo``。
    """
    slo, shi = interval_sum_bounds(daily_intervals)
    return slo <= annual_hi and shi >= annual_lo


def assign_slice(intervals: Sequence[Interval], target: int) -> list[int]:
    """把段目标和 ``target`` 分配到段内各日。

    前置条件：``Σl <= target <= Σu``。从各日取下限开始，逐日把可增量
    （``u_i - l_i``）填满，返回与 ``intervals`` 等长的整数日量。
    """
    values = [l for l, _ in intervals]
    remaining = target - sum(values)
    if remaining < 0:
        raise ValueError(f"目标段和 {target} 小于段下限之和 {sum(values)}")
    for i, (l, u) in enumerate(intervals):
        room = u - l
        add = remaining if remaining < room else room
        values[i] = l + add
        remaining -= add
        if remaining == 0:
            break
    if remaining != 0:
        raise ValueError(f"目标段和 {target} 超出段上限之和")
    return values


# ---------------------------------------------------------------------------
# 小型有界整数线性可行性求解器（界传播 + 二分回溯，完备）
# ---------------------------------------------------------------------------

def _ceil_div(a: int, b: int) -> int:
    """``ceil(a / b)``，要求 ``b > 0``。"""
    return -((-a) // b)


def propagate(domains: Sequence[Interval],
              constraints: Sequence[Constraint]) -> list[Interval] | None:
    """对定义域做界一致性传播。

    对每条不等式 ``Σ c_j x_j >= r`` 和变量 k，令
    ``max_other = Σ_{j≠k} max_{x_j∈[l_j,u_j]} c_j x_j``，则可行的 x_k 必须满足
    ``c_k x_k + max_other >= r``，据此收紧 x_k 的下界（c_k>0）或上界（c_k<0）。
    迭代至不动点；任一区间变空返回 None。传播只做可靠收紧，不会删掉可行解。
    """
    dom: list[list[int]] = [[lo, hi] for lo, hi in domains]
    for _round in range(2000):
        changed = False
        for con in constraints:
            coeffs, rhs = con.coeffs, con.rhs
            # 整条不等式在当前盒域上的最大左端都不够，则必无解。
            max_lhs = 0
            for cj, (lo, hi) in zip(coeffs, dom):
                if cj > 0:
                    max_lhs += cj * hi
                elif cj < 0:
                    max_lhs += cj * lo
            if max_lhs < rhs:
                return None

            for k, ck in enumerate(coeffs):
                if ck == 0:
                    continue
                max_other = 0
                for j, cj in enumerate(coeffs):
                    if j == k or cj == 0:
                        continue
                    lo, hi = dom[j]
                    if cj > 0:
                        max_other += cj * hi
                    else:  # cj < 0：c_j*x_j 在 x_j 取下限处最大
                        max_other += cj * lo

                lo, hi = dom[k]
                if ck > 0:
                    new_lo = max(lo, _ceil_div(rhs - max_other, ck))
                    if new_lo > hi:
                        return None
                    if new_lo > lo:
                        dom[k][0] = new_lo
                        changed = True
                else:  # ck < 0：除以负数翻转，取 floor((rhs-max_other)/ck)
                    new_hi = min(hi, (rhs - max_other) // ck)
                    if lo > new_hi:
                        return None
                    if new_hi < hi:
                        dom[k][1] = new_hi
                        changed = True
        if not changed:
            return [(lo, hi) for lo, hi in dom]
    # 理论上 5 变量系统不可能需要这么多轮；兜底视为传播失败。
    return None


def _vector_satisfies(vec: Sequence[int], constraints: Sequence[Constraint]) -> bool:
    return all(sum(c * x for c, x in zip(con.coeffs, vec)) >= con.rhs
               for con in constraints)


def solve_ilp(domains: Sequence[Interval],
              constraints: Sequence[Constraint],
              node_limit: int = 2_000_000) -> list[int] | None:
    """求一个满足全部不等式的整数向量；无解返回 None。

    递归过程：界传播 → 单点/若干候选直检 → 选最宽变量对半拆分递归。
    拆分覆盖原定义域的每个整数，故搜索完备。
    """
    n = len(domains)
    nodes = 0

    def dfs(current: Sequence[Interval]) -> list[int] | None:
        nonlocal nodes
        nodes += 1
        if nodes > node_limit:
            raise SolverLimit(f"ILP 搜索节点超过上限 {node_limit}")

        narrowed = propagate(current, constraints)
        if narrowed is None:
            return None

        # 全部固定：直接校验。
        if all(lo == hi for lo, hi in narrowed):
            vec = [lo for lo, hi in narrowed]
            return vec if _vector_satisfies(vec, constraints) else None

        # 几个确定性候选点：端点与中点。宽松实例通常在此直接命中。
        candidates = (
            [lo for lo, _ in narrowed],
            [hi for _, hi in narrowed],
            [(lo + hi) // 2 for lo, hi in narrowed],
        )
        for vec in candidates:
            if _vector_satisfies(vec, constraints):
                return vec

        # 选定义域最宽的变量对半拆分（完备枚举的二分形式）。
        k = max(range(n), key=lambda j: narrowed[j][1] - narrowed[j][0])
        lo, hi = narrowed[k]
        mid = (lo + hi) // 2

        left = list(narrowed)
        left[k] = (lo, mid)
        right = list(narrowed)
        right[k] = (mid + 1, hi)

        found = dfs(left)
        if found is not None:
            return found
        return dfs(right)

    return dfs(list(domains))


def constraint_diagnostics(domains: Sequence[Interval],
                           constraints: Sequence[Constraint]) -> list[dict]:
    """逐条不等式给出盒域内左端最小/最大值，供不可行时定位卡点。"""
    out = []
    for con in constraints:
        lo_lhs = hi_lhs = 0
        for c, (l, h) in zip(con.coeffs, domains):
            if c >= 0:
                lo_lhs += c * l
                hi_lhs += c * h
            else:
                lo_lhs += c * h
                hi_lhs += c * l
        out.append({
            "inequality": _format_inequality(con),
            "lhs_min": lo_lhs,
            "lhs_max": hi_lhs,
            "rhs": con.rhs,
            "individually_possible": hi_lhs >= con.rhs,
        })
    return out


def _format_inequality(con: Constraint) -> str:
    terms = []
    for i, c in enumerate(con.coeffs):
        if c == 0:
            continue
        if c == 1:
            terms.append(f"X{i}")
        elif c == -1:
            terms.append(f"-X{i}")
        else:
            terms.append(f"{c}*X{i}")
    return f"{' + '.join(terms)} >= {con.rhs}"


# ---------------------------------------------------------------------------
# 端到端：主输沙期可行性 + 可复算日量
# ---------------------------------------------------------------------------

def verify_assignment(values: Sequence[int],
                      start_index: int, end_index: int,
                      daily_intervals: Sequence[Interval],
                      annual_lo: int, annual_hi: int) -> dict:
    """对一套完整日量做独立复算，返回逐项检查结果（不依赖构造过程）。"""
    n = len(values)
    cumulative: list[int] = []
    run = 0
    for v in values:
        run += v
        cumulative.append(run)
    total = run

    p, q = start_index, end_index
    c_before_p = cumulative[p - 1] if p > 0 else 0
    c_at_p = cumulative[p]
    c_before_q = cumulative[q - 1] if q > 0 else 0
    c_at_q = cumulative[q]

    daily_ok = all(l <= v <= u for v, (l, u) in zip(values, daily_intervals))
    annual_ok = annual_lo <= total <= annual_hi

    checks = [
        {"name": "daily_within_interval", "ok": daily_ok,
         "detail": "每个日量均落在对应整吨闭区间内"},
        {"name": "annual_total_within_interval", "ok": annual_ok,
         "detail": f"年总量 S={total} ∈ [{annual_lo},{annual_hi}]"},
        {"name": "start_first_cross_5pct", "ok": 20 * c_before_p < total <= 20 * c_at_p,
         "detail": (f"起日之前累计 {c_before_p}：20*C_prev={20 * c_before_p} < S={total}；"
                    f"起日累计 {c_at_p}：20*C_at={20 * c_at_p} >= S")},
        {"name": "end_first_cross_95pct", "ok": 20 * c_before_q < 19 * total <= 20 * c_at_q,
         "detail": (f"止日之前累计 {c_before_q}：20*C_prev={20 * c_before_q} < 19S={19 * total}；"
                    f"止日累计 {c_at_q}：20*C_at={20 * c_at_q} >= 19S")},
    ]
    return {
        "ok": all(c["ok"] for c in checks),
        "total": total,
        "cumulative": cumulative,
        "checks": checks,
        "c_before_start": c_before_p,
        "c_at_start": c_at_p,
        "c_before_end": c_before_q,
        "c_at_end": c_at_q,
        "p5_threshold": (total + 19) // 20,
        "p95_threshold": (19 * total + 19) // 20,
    }


def solve_main_period(daily_intervals: Sequence[Interval],
                      start_index: int, end_index: int,
                      annual_lo: int, annual_hi: int) -> PeriodSolution:
    """判断拟写起止日能否被同一套日量满足；可行则返回完整日量。

    参数下标均为全年日期序列的 0 基下标，要求 ``0 <= start <= end < n``。
    """
    n = len(daily_intervals)
    if not (0 <= start_index <= end_index < n):
        return PeriodSolution(
            feasible=False, reason_code="bad_date_index",
            message="起止日下标越界或起日晚于止日，无法核对。")
    if annual_lo <= 0 or annual_hi < annual_lo:
        return PeriodSolution(
            feasible=False, reason_code="bad_annual_interval",
            message="年总量区间非法：下限须为正整数且不大于上限。")

    # 第一道闸门：日区间之和必须能覆盖年总量区间。
    if not sum_can_fit_annual(daily_intervals, annual_lo, annual_hi):
        slo, shi = interval_sum_bounds(daily_intervals)
        return PeriodSolution(
            feasible=False, reason_code="annual_sum_mismatch",
            message=("当前已提交账面中，全部日量区间之和为 "
                     f"[{slo}, {shi}] 吨，与复核年总量区间 "
                     f"[{annual_lo}, {annual_hi}] 无交集，不存在符合年总量的日量组合。"
                     "请先同批更正日量或年总量，再重核日期。"),
            diagnostics={"daily_sum_range": [slo, shi],
                         "annual_interval": [annual_lo, annual_hi]})

    p, q = start_index, end_index

    if p == q:
        # 起日即止日：3 段 —— 起日前 / 当日 / 起日后。
        slices: list[Sequence[Interval]] = [
            daily_intervals[0:p],
            [daily_intervals[p]],
            daily_intervals[p + 1:n],
        ]
        domains = [interval_sum_bounds(s) if s else (0, 0) for s in slices]
        constraints = [
            Constraint((1, 1, 1), annual_lo),                    # S >= A
            Constraint((-1, -1, -1), -annual_hi),                # S <= B
            Constraint((-19, 1, 1), 1),                           # S >= 20X0+1
            Constraint((19, 19, -1), 0),                          # 20(X0+X1) >= S
            Constraint((-1, 19, 19), 1),                         # 19S >= 20X0+1
            Constraint((1, 1, -19), 0),                           # 20(X0+X1) >= 19S
        ]
    else:
        # 5 段：起日前 / 起日当天 / 起止之间 / 止日当天 / 止日后。
        slices = [
            daily_intervals[0:p],
            [daily_intervals[p]],
            daily_intervals[p + 1:q],
            [daily_intervals[q]],
            daily_intervals[q + 1:n],
        ]
        domains = [interval_sum_bounds(s) if s else (0, 0) for s in slices]
        constraints = [
            Constraint((1, 1, 1, 1, 1), annual_lo),      # S >= A
            Constraint((-1, -1, -1, -1, -1), -annual_hi),  # S <= B
            Constraint((-19, 1, 1, 1, 1), 1),            # S >= 20X0+1（起日前未到5%）
            Constraint((19, 19, -1, -1, -1), 0),         # 20(X0+X1) >= S（起日达到5%）
            Constraint((-1, -1, -1, 19, 19), 1),        # 19S >= 20(X0+X1+X2)+1（止日前未到95%）
            Constraint((1, 1, 1, 1, -19), 0),            # 20(X0+X1+X2+X3) >= 19S（止日达到95%）
        ]

    try:
        seg_sums = solve_ilp(domains, constraints)
    except SolverLimit:
        return PeriodSolution(
            feasible=False, reason_code="solver_limit",
            message="求解规模超出自保上限，请收窄相关区间后重试。",
            diagnostics={"constraints": constraint_diagnostics(domains, constraints)})

    if seg_sums is None:
        return PeriodSolution(
            feasible=False, reason_code="crossing_constraints_infeasible",
            message=("按当前同一份已提交账面的日区间与年总量区间，不存在一套日量能使 "
                     f"累计量在起日首次达到年总量 5%、并在止日首次达到 95%。"
                     "请重核拟写的起止日（或先同批更正日量/年总量后再核对）。"),
            diagnostics={"segment_domains": [list(d) for d in domains],
                         "constraints": constraint_diagnostics(domains, constraints)})

    # 段和 -> 逐日整数日量。
    values: list[int] = []
    for seg, target in zip(slices, seg_sums):
        values.extend(assign_slice(seg, int(target)))

    # 独立复算，确保返回的每一套日量都真实满足全部条件。
    recompute = verify_assignment(values, p, q, daily_intervals, annual_lo, annual_hi)
    if not recompute["ok"]:  # 理论上不会发生；发生即视为求解器缺陷，不返回伪解。
        return PeriodSolution(
            feasible=False, reason_code="internal_verification_failed",
            message="求解结果未通过独立复算，请重试或联系维护者。",
            diagnostics={"checks": recompute["checks"]})

    return PeriodSolution(
        feasible=True,
        values=values,
        total=recompute["total"],
        start_index=p,
        end_index=q,
        reason_code="ok",
        message=("可成立：已找到一套同时满足日区间、年总量区间与 5%/95% 首次跨越"
                 "条件的整吨日量，随响应返回全部日期的取值与累计量，可直接复算。"),
        diagnostics={"recompute": recompute})
