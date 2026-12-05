"""月合计勘误的字典序整数优化（纯标准库，精确整数算法）。

业务问题
--------
某测站某自然年的现行账面给出：

* 逐日输沙量整吨闭区间 ``[l_i, u_i]``（``l_i >= 0``，全年 n=365/366 天）；
* 独立核定的年总量整吨闭区间 ``[A, B]``（``A > 0``）；
* 已刊公报的 12 个整吨月合计 ``p_k``（``k = 0..11``，均为非负整数）。

要找一套整数日量 ``x_i ∈ [l_i, u_i]``，其全年之和 ``S ∈ [A, B]``，
令新月合计 ``m_k = Σ_{i∈月k} x_i``，目标按字典序：

1. **改动的月份最少**：最小化 ``|{k : m_k ≠ p_k}|``；
2. 改动月份数相同时，**各月改动吨数的绝对值之和最小**：
   最小化 ``Σ_k |m_k - p_k|``。

关键事实与算法
--------------
每个月的可达月合计是整数闭区间 ``[L_k, U_k]``（月内日区间之和，且区间内
每个整数都可由月内日量组合得到，见 ``solver.assign_slice``）。于是：

* 第 k 月能“保持已刊值不改”当且仅当 ``p_k ∈ [L_k, U_k]``。记这些月份的
  集合为 F；F 之外的月**必然**要改。
* 选定一组保持不改的月份 T ⊆ F（令 m_k=p_k），其余月份 C 可在各自闭区间
  内自由取值。由于整数区间之和仍覆盖其中每一个整数，存在可行月表当且仅当
  可调月份的总量区间与年总量区间相交：

  ``[ Σ_{k∈T} p_k + Σ_{k∈C} L_k , Σ_{k∈T} p_k + Σ_{k∈C} U_k ] ∩ [A, B] ≠ ∅``。

  这是 O(12) 的区间判断。F 至多 12 个月，枚举全部 ``2^|F| ≤ 4096`` 个子集，
  取 |T| 最大者，即精确得到“最少改动月份数”（完备枚举，无启发式）。

二级目标在固定 T 后是可分离凸整数分配。令
``base_k = clamp(p_k, L_k, U_k)``（可调月的无约束最优点）、
``Q0 = Σ_{k∈C} base_k``、固定月贡献 ``F0 = Σ_{k∈T} p_k``。可调月份总量 Q
的可行域为 ``[Qlo, Qhi] = [max(A-F0, ΣL), min(B-F0, ΣU)]``。由于 |m-p| 的
整数边际成本恒为 ±1，且 clamp 后不存在“朝 p 方向还有余量”的变量，最小
绝对值之和有闭式结论：

    ``min Σ_{k∈C} |m_k - p_k| = Σ|base_k - p_k| + |clamp(Q0, Qlo, Qhi) - Q0|``

枚举所有达到最大 |T| 的可行子集并取该值最小者，即得到字典序全局最优；
同级再按“改动月份下标集合更小”做确定性裁决。最后把月合计用
``solver.assign_slice`` 分配回逐日，并对完整日量独立复算。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from . import solver

Interval = tuple[int, int]

MONTHS = 12


@dataclass
class ErrataSolution:
    feasible: bool
    # 可行时的结果
    new_months: list[int] | None = None          # 12 个新月合计（整吨）
    published_months: list[int] | None = None    # 12 个已刊月合计
    month_deltas: list[int] | None = None        # m_k - p_k
    changed_month_indexes: list[int] | None = None  # 0 基月份下标
    changed_count: int | None = None
    total_abs_delta: int | None = None           # Σ |m_k - p_k|
    annual_total: int | None = None              # 选中的全年总量 S
    annual_interval: tuple[int, int] | None = None
    month_bounds: list[Interval] | None = None   # 每月可达闭区间
    daily: list[dict] | None = None              # 逐日 {value, interval, month_index}
    # 不可行时的诊断
    reason_code: str | None = None
    message: str | None = None
    diagnostics: dict = field(default_factory=dict)


def _clamp(v: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, v))


def allocate_closest_to_published(intervals: Sequence[Interval],
                                  published: Sequence[int],
                                  target_total: int) -> list[int]:
    """在各月闭区间内选整数、使总和恰为 target_total，并最小化 Σ|m_k - p_k|。

    从各月离已刊值最近的可行点 ``base_k = clamp(p_k, L_k, U_k)`` 出发：
    需要增量就只在尚未到上限的月份 +1，需要减量就只在尚未到下限的月份 -1，
    每一步的边际成本都是 1，故总成本恰为 ``Σ|base-p| + |target - Σbase|``，
    即该总量下的最小绝对值之和。前置条件：``ΣL <= target <= ΣU``。
    """
    values = [_clamp(p, lo, hi) for p, (lo, hi) in zip(published, intervals)]
    diff = target_total - sum(values)
    if diff > 0:
        # 批量把增量填入仍有上行空间的月份（每单位边际成本恒为 1）。
        for k, (lo, hi) in enumerate(intervals):
            if diff == 0:
                break
            room = hi - values[k]
            add = room if room < diff else diff
            values[k] += add
            diff -= add
        if diff != 0:  # pragma: no cover - 前置条件保证不会耗尽
            raise ValueError("目标月总量超出各月上限之和")
    elif diff < 0:
        need = -diff
        for k, (lo, hi) in enumerate(intervals):
            if need == 0:
                break
            room = values[k] - lo
            sub = room if room < need else need
            values[k] -= sub
            need -= sub
        if need != 0:  # pragma: no cover
            raise ValueError("目标月总量低于各月下限之和")
    return values


def _month_slice_ranges(daily_intervals: Sequence[Sequence[Interval]],
                        ) -> list[Interval]:
    """12 个月各自的可达月合计闭区间 (L_k, U_k)。"""
    return [solver.interval_sum_bounds(month_iv) for month_iv in daily_intervals]


def _phase2_cost(keep: frozenset[int], month_bounds: Sequence[Interval],
                 published: Sequence[int], annual_lo: int, annual_hi: int
                 ) -> tuple[int, int, list[int], int, int] | None:
    """对给定“保持不改”子集 keep 求二级最优；不可行返回 None。

    返回 (二级目标值, 可调月总量 Q*, 各可调月 base_k 列表, Qlo, Qhi)。
    """
    adjustable = [k for k in range(MONTHS) if k not in keep]
    fixed_sum = sum(published[k] for k in keep)
    adj_lo = sum(month_bounds[k][0] for k in adjustable)
    adj_hi = sum(month_bounds[k][1] for k in adjustable)

    qlo = max(annual_lo - fixed_sum, adj_lo)
    qhi = min(annual_hi - fixed_sum, adj_hi)
    if qlo > qhi:
        return None  # 可调月总量凑不进年总量区间

    base = [_clamp(published[k], *month_bounds[k]) for k in adjustable]
    q0 = sum(base)
    q_star = _clamp(q0, qlo, qhi)
    unavoidable = sum(abs(base[i] - published[k])
                      for i, k in enumerate(adjustable))
    cost = unavoidable + abs(q_star - q0)
    return cost, q_star, base, qlo, qhi


def solve_errata(daily_by_month: Sequence[Sequence[Interval]],
                 published_months: Sequence[int],
                 annual_lo: int, annual_hi: int) -> ErrataSolution:
    """求字典序最优勘误月表与一套见证日量。

    参数
    ----
    daily_by_month: 长度 12，每项是该月逐日整吨闭区间（顺序即日历顺序）。
    published_months: 长度 12 的已刊整吨月合计（非负）。
    annual_lo, annual_hi: 独立核定年总量闭区间。
    """
    if len(daily_by_month) != MONTHS or len(published_months) != MONTHS:
        raise ValueError("必须恰好给出 12 个月的日区间与 12 个已刊月合计")
    if any(p < 0 for p in published_months):
        raise ValueError("已刊月合计必须为非负整吨")
    if annual_lo <= 0 or annual_hi < annual_lo:
        return ErrataSolution(
            feasible=False, reason_code="bad_annual_interval",
            message="年总量区间非法：下限须为正整数且不大于上限。",
            diagnostics={"annual_interval": [annual_lo, annual_hi]})

    month_bounds = _month_slice_ranges(daily_by_month)
    total_lo = sum(lo for lo, _ in month_bounds)
    total_hi = sum(hi for _, hi in month_bounds)

    # 第一道闸门：逐日区间之和必须能覆盖年总量区间。
    if not solver.sum_can_fit_annual(
            [iv for month in daily_by_month for iv in month],
            annual_lo, annual_hi):
        return ErrataSolution(
            feasible=False, reason_code="annual_sum_mismatch",
            message=(f"现行账面逐日区间之和为 [{total_lo}, {total_hi}] 吨，"
                     f"与独立核定年总量区间 [{annual_lo}, {annual_hi}] 无交集，"
                     "不存在符合年总量的日量组合，无法生成勘误月表；"
                     "请先通过 /api/v1/corrections 复核账面后重算。"),
            diagnostics={"daily_sum_range": [total_lo, total_hi],
                         "annual_interval": [annual_lo, annual_hi],
                         "month_bounds": [list(b) for b in month_bounds]})

    # 能保持不改的候选月：已刊值落在该月可达闭区间内。
    fixable = [k for k in range(MONTHS)
               if month_bounds[k][0] <= published_months[k] <= month_bounds[k][1]]

    # 枚举 fixable 的全部子集（≤4096），字典序比较 (改动月数, 二级成本, 裁决键)。
    best: tuple[int, int, tuple[int, ...], frozenset[int], int, list[int]] | None = None
    for mask in range(1 << len(fixable)):
        keep = frozenset(fixable[i] for i in range(len(fixable))
                         if (mask >> i) & 1)
        result = _phase2_cost(keep, month_bounds, published_months,
                              annual_lo, annual_hi)
        if result is None:
            continue
        cost, _q_star, _base, _qlo, _qhi = result
        changed_tuple = tuple(k for k in range(MONTHS) if k not in keep)
        key = (len(changed_tuple), cost, changed_tuple)
        if best is None or key < (best[0], best[1], best[2]):
            best = (len(changed_tuple), cost, changed_tuple, keep,
                    result[1], result[2])

    if best is None:
        # 闸门已过却无解：只可能是所有子集都凑不进年总量（与闸门矛盾时不会走到）。
        return ErrataSolution(
            feasible=False, reason_code="infeasible_with_published_months",
            message=("在保持月合计可达域与年总量区间的前提下，"
                     "不存在满足全年总量的勘误月表。请重核已刊月合计，"
                     "或先同批更正账面后再试算。"),
            diagnostics={"month_bounds": [list(b) for b in month_bounds],
                         "published_months": list(published_months),
                         "annual_interval": [annual_lo, annual_hi]})

    changed_count, min_cost, changed_tuple, keep, q_star, base = best
    adjustable = [k for k in range(MONTHS) if k not in keep]

    # 把最优可调月总量 q_star 分配到各可调月，最小化 Σ|m-p|（月级闭区间）。
    adj_intervals = [month_bounds[k] for k in adjustable]
    adj_published = [published_months[k] for k in adjustable]
    adj_month_values = allocate_closest_to_published(
        adj_intervals, adj_published, q_star)

    new_months = list(published_months)
    for k, v in zip(adjustable, adj_month_values):
        new_months[k] = v
    deltas = [new_months[k] - published_months[k] for k in range(MONTHS)]
    changed = [k for k in range(MONTHS) if deltas[k] != 0]
    annual_total = sum(new_months)
    total_abs = sum(abs(d) for d in deltas)

    assert len(changed) == changed_count
    assert total_abs == min_cost, (total_abs, min_cost)
    assert annual_lo <= annual_total <= annual_hi

    # 月合计 -> 逐日整吨日量（每月独立分配，区间内每个整数可达）。
    daily_out: list[dict] = []
    for k, (month_iv, target) in enumerate(zip(daily_by_month, new_months)):
        values = solver.assign_slice(month_iv, target)
        for (lo, hi), v in zip(month_iv, values):
            daily_out.append({"value": int(v), "interval": (int(lo), int(hi)),
                              "month_index": k})

    verify = verify_errata(daily_out, daily_by_month, published_months,
                           new_months, annual_lo, annual_hi)
    if not verify["ok"]:  # 理论上不会发生；发生即求解器缺陷，不返回伪解。
        return ErrataSolution(
            feasible=False, reason_code="internal_verification_failed",
            message="勘误解未通过独立复算，请重试或联系维护者。",
            diagnostics={"checks": verify["checks"]})

    return ErrataSolution(
        feasible=True,
        new_months=new_months,
        published_months=list(published_months),
        month_deltas=deltas,
        changed_month_indexes=changed,
        changed_count=changed_count,
        total_abs_delta=total_abs,
        annual_total=annual_total,
        annual_interval=(annual_lo, annual_hi),
        month_bounds=month_bounds,
        daily=daily_out,
        reason_code="ok",
        message=(f"勘误试算可行：最少改动 {changed_count} 个月份"
                 + (f"（{', '.join(str(k + 1) + '月' for k in changed)}）" if changed else "（无需改动）")
                 + f"，各月改动绝对值之和 {total_abs} 吨，"
                 f"全年合计 {annual_total} 吨落在核定区间 [{annual_lo}, {annual_hi}] 内。"),
        diagnostics={"recompute": verify,
                     "min_changed_months": changed_count,
                     "min_total_abs_delta": total_abs,
                     "enumerated_subsets": 1 << len(fixable)})


def verify_errata(daily_out: Sequence[dict],
                  daily_by_month: Sequence[Sequence[Interval]],
                  published_months: Sequence[int],
                  new_months: Sequence[int],
                  annual_lo: int, annual_hi: int) -> dict:
    """对勘误结果做独立复算：逐日区间、月合计加总、年总量区间。"""
    checks: list[dict] = []

    # 1. 逐日落在账面区间内，并按月加总。
    idx = 0
    month_sums: list[int] = []
    daily_ok = True
    for month_iv in daily_by_month:
        run = 0
        for (lo, hi) in month_iv:
            item = daily_out[idx]
            v = item["value"]
            ok = isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi
            daily_ok &= ok
            run += v
            idx += 1
        month_sums.append(run)
    checks.append({"name": "daily_within_interval", "ok": daily_ok,
                   "detail": "每个整吨日量均落在所据账面的逐日闭区间内"})

    # 2. 新月表可由同一套日量按月加总得出。
    month_ok = month_sums == list(new_months)
    checks.append({"name": "monthly_sums_match_daily", "ok": month_ok,
                   "detail": f"日量按月加总 {month_sums} == 新月表 {list(new_months)}"})

    # 3. 年总量区间。
    total = sum(new_months)
    annual_ok = annual_lo <= total <= annual_hi
    checks.append({"name": "annual_total_within_interval", "ok": annual_ok,
                   "detail": f"全年之和 {total} ∈ [{annual_lo}, {annual_hi}]"})

    # 4. 月合计落在各月可达闭区间内（由 1+2 可推出，显式再查一遍）。
    bounds_ok = True
    for k, month_iv in enumerate(daily_by_month):
        mlo, mhi = solver.interval_sum_bounds(month_iv)
        bounds_ok &= mlo <= new_months[k] <= mhi
    checks.append({"name": "monthly_within_reachable_bounds", "ok": bounds_ok,
                   "detail": "每个新月合计落在该月逐日区间之和的可达闭区间内"})

    return {
        "ok": all(c["ok"] for c in checks),
        "month_sums": month_sums,
        "annual_total": total,
        "published_sum": sum(published_months),
        "checks": checks,
    }
