"""勘误求解器测试：小规模穷举 oracle 对照 + 手算字典序用例 + 全年规模。"""
from __future__ import annotations

import calendar
import itertools
import random

import pytest

from app import errata_solver as es
from app import solver


def brute_opt(groups, published, alo, ahi):
    """穷举每月可达月合计，返回字典序最优 ((changed, absd), months, total)。"""
    month_ranges = [range(sum(l for l, _ in g), sum(h for _, h in g) + 1) for g in groups]
    best = None
    for combo in itertools.product(*month_ranges):
        total = sum(combo)
        if not (alo <= total <= ahi):
            continue
        key = (sum(1 for k in range(12) if combo[k] != published[k]),
               sum(abs(combo[k] - published[k]) for k in range(12)))
        if best is None or key < best[0]:
            best = (key, list(combo), total)
    return best


def assert_witness(sol, groups, published, alo, ahi):
    assert sol.feasible
    idx = 0
    msums = []
    for g in groups:
        run = 0
        for (l, h) in g:
            v = sol.daily[idx]["value"]
            assert isinstance(v, int) and not isinstance(v, bool)
            assert l <= v <= h
            run += v
            idx += 1
        msums.append(run)
    assert msums == sol.new_months
    assert alo <= sum(msums) <= ahi
    assert sol.annual_total == sum(sol.new_months)
    assert sol.diagnostics["recompute"]["ok"]
    assert sol.month_deltas == [sol.new_months[k] - published[k] for k in range(12)]
    assert sol.changed_month_indexes == [k for k in range(12)
                                         if sol.new_months[k] != published[k]]


def test_handcrafted_lexicographic_case():
    """手算：3 个月份偏离，最优恰好改 3 个月且最小绝对值之和。"""
    groups = [[(0, 100)] for _ in range(12)]
    published = [0] * 12
    published[2] = 120   # 2 月（0 基下标）超出上限 100，必须改
    published[4] = 120   # 5 月
    published[6] = 120   # 7 月
    # 年总量 [200, 260]：可固定的零值月即便全开也凑不够，至少要动这三个月
    sol = es.solve_errata(groups, published, 200, 260)
    assert sol.feasible
    assert sol.changed_count == 3
    assert set(sol.changed_month_indexes) == {2, 4, 6}
    # 已刊 120 必须降到 ≤100；其余 9 个月固定 0。最小 |Δ|=100，
    # 在该成本下三个月取 100/100/60，年总量 260（区间内尽量贴近已刊的上界）。
    assert sol.total_abs_delta == 100
    assert sol.annual_total == 260
    for k in (2, 4, 6):
        assert 0 <= sol.new_months[k] <= 100
    assert sum(sol.new_months[k] for k in (2, 4, 6)) == 260
    assert_witness(sol, groups, published, 200, 260)


def test_no_change_when_published_itself_feasible():
    """已刊月表本身满足日区间与年总量时，零改动、零差额。"""
    groups = [[(10, 20)] for _ in range(12)]
    published = [15] * 12  # 全年 180 ∈ [120, 240]
    sol = es.solve_errata(groups, published, 120, 240)
    assert sol.feasible
    assert sol.changed_count == 0
    assert sol.total_abs_delta == 0
    assert sol.new_months == published
    assert sol.annual_total == 180
    assert_witness(sol, groups, published, 120, 240)


def test_secondary_objective_prefers_smaller_abs_delta():
    """同为改 1 个月时，选改动吨数更小的那个月。"""
    # 月 k 可达 [0,100]；已刊值让多个月可固定，只有一个月需要吸收年总量缺口。
    groups = [[(0, 100)] for _ in range(12)]
    published = [10] * 12  # 全年已刊 120
    # 年总量要求 [130, 130]：缺口 10，任一月 +10 即可，最优 |Δ|=10 且只改 1 月
    sol = es.solve_errata(groups, published, 130, 130)
    assert sol.feasible
    assert sol.changed_count == 1
    assert sol.total_abs_delta == 10
    k = sol.changed_month_indexes[0]
    assert sol.new_months[k] == 20
    assert_witness(sol, groups, published, 130, 130)


def test_annual_gate_rejects_when_ranges_disjoint():
    groups = [[(0, 10)] for _ in range(12)]  # 日区间总和至多 120
    sol = es.solve_errata(groups, [0] * 12, 1000, 2000)
    assert not sol.feasible
    assert sol.reason_code == "annual_sum_mismatch"


def test_bad_annual_interval():
    groups = [[(0, 10)] for _ in range(12)]
    sol = es.solve_errata(groups, [0] * 12, 0, 10)
    assert not sol.feasible and sol.reason_code == "bad_annual_interval"


def test_allocate_closest_to_published_minimizes_abs():
    intervals = [(0, 100), (0, 100), (0, 100)]
    published = [40, 40, 40]
    # 目标 150：base 和 120，缺 30，最小 |Δ|=30
    vals = es.allocate_closest_to_published(intervals, published, 150)
    assert sum(vals) == 150 and sum(abs(v - p) for v, p in zip(vals, published)) == 30
    # 目标 90：base 和 120，需减 30，最小 |Δ|=30
    vals = es.allocate_closest_to_published(intervals, published, 90)
    assert sum(vals) == 90 and sum(abs(v - p) for v, p in zip(vals, published)) == 30
    # 已刊越界时先 clamp
    vals = es.allocate_closest_to_published([(0, 10), (0, 10)], [50, 50], 15)
    assert sorted(vals) == [5, 10] and sum(vals) == 15


@pytest.mark.parametrize("seed", range(120))
def test_random_small_matches_bruteforce(seed):
    rng = random.Random(10_000 + seed)
    groups = []
    for _ in range(12):
        nd = rng.randint(1, 2)
        g = []
        for _ in range(nd):
            lo = rng.randint(0, 3)
            g.append((lo, lo + rng.randint(0, 2)))
        groups.append(g)
    mlo = [sum(l for l, _ in g) for g in groups]
    mhi = [sum(h for _, h in g) for g in groups]
    published = [
        rng.randint(mlo[k], mhi[k]) if rng.random() < 0.5
        else max(0, mlo[k] + rng.randint(-5, 5))
        for k in range(12)]
    alo = max(1, sum(mlo) + rng.randint(-6, 3))
    ahi = max(alo, sum(mhi) + rng.randint(0, 4))

    sol = es.solve_errata(groups, published, alo, ahi)
    bf = brute_opt(groups, published, alo, ahi)
    if bf is None:
        assert not sol.feasible
        return
    assert sol.feasible
    assert (sol.changed_count, sol.total_abs_delta) == bf[0]
    assert_witness(sol, groups, published, alo, ahi)


def test_full_year_real_month_calendar_and_performance():
    """365 天按真实月份切分，百万吨级区间，毫秒级返回且复算通过。"""
    import time
    rng = random.Random(20261205)
    year = 2025
    days_per_month = [calendar.monthrange(year, m)[1] for m in range(1, 13)]
    groups, published = [], []
    for dnum in days_per_month:
        g = []
        for _ in range(dnum):
            lo = rng.randint(0, 200_000)
            g.append((lo, lo + rng.randint(0, 800_000)))
        groups.append(g)
        mlo = sum(l for l, _ in g)
        mhi = sum(h for _, h in g)
        published.append(rng.randint(mlo, mhi) if rng.random() < 0.7
                         else max(0, mlo + rng.randint(-3_000_000, 3_000_000)))
    slo = sum(sum(l for l, _ in g) for g in groups)
    shi = sum(sum(h for _, h in g) for g in groups)
    alo, ahi = max(1, slo - 1_000_000), shi + 1_000_000

    t0 = time.perf_counter()
    sol = es.solve_errata(groups, published, alo, ahi)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    assert sol.feasible
    assert len(sol.daily) == 365
    assert_witness(sol, groups, published, alo, ahi)


def test_leap_year_366_days():
    year = 2024
    days_per_month = [calendar.monthrange(year, m)[1] for m in range(1, 13)]
    assert sum(days_per_month) == 366 and days_per_month[1] == 29
    groups = [[(5, 9) for _ in range(dnum)] for dnum in days_per_month]
    mlo = [sum(l for l, _ in g) for g in groups]
    published = [v + 2 for v in mlo]  # 每月略高于下限
    alo = sum(mlo)
    ahi = sum(sum(h for _, h in g) for g in groups)
    sol = es.solve_errata(groups, published, alo, ahi)
    assert sol.feasible
    assert len(sol.daily) == 366
    assert_witness(sol, groups, published, alo, ahi)
