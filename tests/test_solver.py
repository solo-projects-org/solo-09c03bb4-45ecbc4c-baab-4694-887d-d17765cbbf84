"""求解器正确性测试：小规模随机实例与穷举 oracle 对照，外加构造用例与压力计时。"""
from __future__ import annotations

import itertools
import random
import time

import pytest

from app import solver
from app.dates import year_dates


def brute_force_feasible(intervals, p, q, annual_lo, annual_hi):
    """独立穷举所有日量组合，判定业务条件是否存在解（仅用于小规模对照）。"""
    ranges = [range(l, h + 1) for l, h in intervals]
    for combo in itertools.product(*ranges):
        total = sum(combo)
        if not (annual_lo <= total <= annual_hi):
            continue
        cum = []
        run = 0
        for v in combo:
            run += v
            cum.append(run)
        cbp = cum[p - 1] if p > 0 else 0
        cat = cum[p]
        cbq = cum[q - 1] if q > 0 else 0
        caq = cum[q]
        if (20 * cbp < total <= 20 * cat
                and 20 * cbq < 19 * total <= 20 * caq):
            return True, list(combo)
    return False, None


def assert_solution_sound(sol, intervals, p, q, alo, ahi):
    assert sol.feasible, sol.message
    vals = sol.values
    assert len(vals) == len(intervals)
    for v, (l, h) in zip(vals, intervals):
        assert isinstance(v, int) and not isinstance(v, bool)
        assert l <= v <= h
    rc = solver.verify_assignment(vals, p, q, intervals, alo, ahi)
    assert rc["ok"], rc["checks"]
    assert sol.total == sum(vals)


@pytest.mark.parametrize("seed", range(300))
def test_random_small_matches_bruteforce(seed):
    rng = random.Random(seed)
    n = rng.randint(1, 6)
    intervals = []
    for _ in range(n):
        lo = rng.randint(0, 4)
        hi = lo + rng.randint(0, 3)
        intervals.append((lo, hi))
    alo = rng.randint(1, 12)
    ahi = alo + rng.randint(0, 25)
    p = rng.randrange(n)
    q = rng.randrange(p, n)  # 允许 p == q

    sol = solver.solve_main_period(intervals, p, q, alo, ahi)
    bf_ok, bf_witness = brute_force_feasible(intervals, p, q, alo, ahi)

    assert sol.feasible == bf_ok, (
        f"seed={seed} n={n} p={p} q={q} iv={intervals} A=[{alo},{ahi}] "
        f"solver={sol.feasible}({sol.reason_code}) brute={bf_ok}")
    if bf_ok:
        assert_solution_sound(sol, intervals, p, q, alo, ahi)
        # 穷举见证本身也必须通过复算
        rc = solver.verify_assignment(bf_witness, p, q, intervals, alo, ahi)
        assert rc["ok"]


def test_uniform_book_known_crossings():
    # 365 天每天 100 t，年总量固定 36500：5% 首次在 DOY19(2025-01-19)，
    # 95% 首次在 DOY347(2025-12-13)。
    dates = year_dates(2025)
    from datetime import date
    p = dates.index(date(2025, 1, 19))
    q = dates.index(date(2025, 12, 13))
    ivs = [(100, 100)] * 365
    sol = solver.solve_main_period(ivs, p, q, 36500, 36500)
    assert sol.feasible and sol.total == 36500
    assert sol.values == [100] * 365
    rc = sol.diagnostics["recompute"]
    assert rc["p5_threshold"] == 1825
    assert rc["p95_threshold"] == 34675


def test_same_day_jump_can_work():
    # 第 2 天一个巨量日从 0 直接跨过 5% 与 95%。
    ivs = [(0, 0), (100, 100), (0, 0)]
    sol = solver.solve_main_period(ivs, 1, 1, 100, 100)
    assert sol.feasible
    assert sol.values == [0, 100, 0]


def test_annual_sum_gate_rejects():
    ivs = [(0, 10), (0, 10)]  # 日量总和至多 20
    assert not solver.sum_can_fit_annual(ivs, 100, 200)
    sol = solver.solve_main_period(ivs, 0, 1, 100, 200)
    assert not sol.feasible and sol.reason_code == "annual_sum_mismatch"


def test_assign_slice_covers_every_target():
    ivs = [(0, 3), (1, 5), (2, 2)]
    lo, hi = solver.interval_sum_bounds(ivs)
    for target in range(lo, hi + 1):
        vals = solver.assign_slice(ivs, target)
        assert sum(vals) == target
        assert all(l <= v <= u for v, (l, u) in zip(vals, ivs))


def test_large_ranges_performance_and_soundness():
    rng = random.Random(20261205)
    for case in range(60):
        n = 365 if case % 2 == 0 else 366
        ivs = []
        for _ in range(n):
            lo = rng.randint(0, 500_000)
            hi = lo + rng.randint(0, 2_000_000)
            ivs.append((lo, hi))
        slo, shi = solver.interval_sum_bounds(ivs)
        alo = max(1, slo + rng.randint(-10**6, 10**6))
        ahi = shi + rng.randint(0, 10**6)
        if ahi < alo:
            alo, ahi = ahi, alo
        p = rng.randint(0, n - 2)
        q = rng.randint(p + 1, n - 1)
        t0 = time.perf_counter()
        sol = solver.solve_main_period(ivs, p, q, alo, ahi)
        elapsed = time.perf_counter() - t0
        assert elapsed < 5.0, f"case {case} 求解耗时 {elapsed:.2f}s"
        if sol.feasible:
            assert_solution_sound(sol, ivs, p, q, alo, ahi)


def test_seed_demo_dates_pass_and_january_fails():
    """端到端种子场景：文档中给出的成功/失败日期必须符合预期。"""
    from datetime import date
    from app.seed import build_seed_reports

    reports = {r.station_code: r for r in build_seed_reports()}
    sx01 = reports["SX01"]
    dates = year_dates(2025)
    ivs = [(d.min, d.max) for d in sx01.daily]

    p = dates.index(date(2025, 6, 5))
    q = dates.index(date(2025, 9, 20))
    sol = solver.solve_main_period(ivs, p, q,
                                   sx01.annual_total.min, sx01.annual_total.max)
    assert sol.feasible, sol.message
    assert_solution_sound(sol, ivs, p, q,
                           sx01.annual_total.min, sx01.annual_total.max)

    bad_p = dates.index(date(2025, 1, 10))
    bad_q = dates.index(date(2025, 1, 20))
    bad = solver.solve_main_period(ivs, bad_p, bad_q,
                                   sx01.annual_total.min, sx01.annual_total.max)
    assert not bad.feasible
    assert bad.reason_code == "crossing_constraints_infeasible"

    sx02 = reports["SX02"]
    dates24 = year_dates(2024)
    ivs24 = [(d.min, d.max) for d in sx02.daily]
    assert len(dates24) == 366
    assert any(d.date.isoformat() == "2024-02-29" and d.is_missing for d in sx02.daily)
    p2 = dates24.index(date(2024, 7, 2))
    q2 = dates24.index(date(2024, 9, 15))
    sol2 = solver.solve_main_period(ivs24, p2, q2,
                                    sx02.annual_total.min, sx02.annual_total.max)
    assert sol2.feasible, sol2.message
