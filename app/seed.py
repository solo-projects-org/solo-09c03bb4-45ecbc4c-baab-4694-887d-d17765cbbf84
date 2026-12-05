"""试跑用合成账面种子（明确为虚构数据，非真实公报数据）。

构造方式是“先定跨越点、再反推分段总量、最后按确定性权重分摊到日”，
因此种子账面对两组拟写日期必然存在一套已知见证日量：

* SX01 / 2025（平年 365 日）：起日 2025-06-05（DOY156）首次过 5%，
  止日 2025-09-20（DOY263）首次过 95%，年总量基准 S=18,000,000 t。
* SX02 / 2024（闰年 366 日）：起日 2024-07-02（DOY184），
  止日 2024-09-15（DOY259），S=9,600,000 t；2024-02-29 设为缺测日。

多数日期为退化闭区间 [v, v]（视同实测值），少数日期给宽区间并标记缺测，
区间内包含构造时的基准日量，保证见证解仍可行。
"""
from __future__ import annotations

import math
from datetime import date

from . import db, service
from .dates import day_index_of, year_dates
from .schemas import AnnualIntervalIn, DailyReportItemIn, ReportIn

SEED_STATIONS = ("SX01", "SX02")


def _distribute(count: int, target: int, weights: list[float]) -> list[int]:
    """按权重把 target 个整吨分摊到 count 天，保证总和恰为 target。"""
    if count == 0:
        return []
    total_w = sum(weights)
    raw = [target * w / total_w for w in weights]
    vals = [int(x) for x in raw]
    remainder = target - sum(vals)
    order = sorted(range(count), key=lambda i: raw[i] - vals[i], reverse=True)
    for k in range(remainder):
        vals[order[k % count]] += 1
    assert sum(vals) == target
    return vals


def _block_weights(count: int, kind: str) -> list[float]:
    """生成确定性的日内形状权重（仅用于让合成序列看起来像水文过程）。"""
    weights = []
    for i in range(count):
        t = i / max(count - 1, 1)
        wobble = 1.0 + 0.12 * math.sin(i * 1.37) + 0.06 * math.sin(i * 0.41 + 1.7)
        if kind == "pre":
            w = 0.75 + 0.25 * math.sin(i / 17.0) + 0.05 * math.sin(i / 3.1)
        elif kind == "middle":
            # 汛期宽峰，峰值在段中偏后
            w = 0.35 + 2.6 * math.exp(-((t - 0.55) / 0.32) ** 2) \
                + 0.9 * math.exp(-((t - 0.18) / 0.10) ** 2)
        elif kind == "tail":
            w = 0.55 + 0.5 * math.exp(-((t - 0.0) / 0.25) ** 2) * 0.6 \
                + 0.1 * math.sin(i / 9.0)
        else:  # singleton 不会走到这里
            w = 1.0
        weights.append(max(0.05, w * wobble))
    return weights


def _build_report(*, code: str, name: str, region: str, year: int,
                  start: date, end: date, total: int,
                  pre_sum: int, start_day_value: int,
                  pre_end_sum: int, end_day_value: int,
                  annual_lo: int, annual_hi: int,
                  missing_doys: tuple[int, ...]) -> ReportIn:
    dates = year_dates(year)
    p = day_index_of(dates, start)
    q = day_index_of(dates, end)
    assert p < q, "种子的起止日必须不同"

    middle_sum = pre_end_sum - (pre_sum + start_day_value)
    tail_sum = total - (pre_end_sum + end_day_value)
    assert middle_sum >= 0 and tail_sum >= 0

    slices_spec = [
        ("pre", dates[0:p], pre_sum),
        ("start", [dates[p]], start_day_value),
        ("middle", dates[p + 1:q], middle_sum),
        ("end", [dates[q]], end_day_value),
        ("tail", dates[q + 1:], tail_sum),
    ]

    canonical: dict[str, int] = {}
    for kind, slice_dates, target in slices_spec:
        if len(slice_dates) == 1:
            canonical[slice_dates[0].isoformat()] = target
        else:
            vals = _distribute(len(slice_dates), target,
                                _block_weights(len(slice_dates), kind))
            for d, v in zip(slice_dates, vals):
                canonical[d.isoformat()] = v

    missing_index = {d - 1 for d in missing_doys}
    missing_set = {dates[i].isoformat() for i in missing_index if 0 <= i < len(dates)}

    items: list[DailyReportItemIn] = []
    for i, d in enumerate(dates):
        v = canonical[d.isoformat()]
        key = d.isoformat()
        if key in missing_set:
            lo = max(0, int(round(v * 0.55)))
            hi = max(v, int(round(v * 1.7)))
            items.append(DailyReportItemIn(date=d, min=lo, max=hi, is_missing=True))
        else:
            items.append(DailyReportItemIn(date=d, min=v, max=v, is_missing=False))

    return ReportIn(
        station_code=code, name=name, region=region, year=year,
        annual_total=AnnualIntervalIn(min=annual_lo, max=annual_hi),
        daily=items)


def build_seed_reports() -> list[ReportIn]:
    sx01 = _build_report(
        code="SX01", name="示例·临江站", region="合成示例流域（数据为虚构）",
        year=2025,
        start=date(2025, 6, 5), end=date(2025, 9, 20),
        total=18_000_000,
        pre_sum=880_000,            # C_{起日前} = 880,000 < 5%*S = 900,000
        start_day_value=40_000,     # C_起日 = 920,000 >= 900,000
        pre_end_sum=16_900_000,     # C_{止日前} = 16,900,000 < 95%*S = 17,100,000
        end_day_value=300_000,      # C_止日 = 17,200,000 >= 17,100,000
        annual_lo=17_550_000, annual_hi=18_450_000,
        missing_doys=(42, 88, 120, 170, 205, 235, 305, 340))

    sx02 = _build_report(
        code="SX02", name="示例·北岭站", region="合成示例流域（数据为虚构）",
        year=2024,
        start=date(2024, 7, 2), end=date(2024, 9, 15),
        total=9_600_000,
        pre_sum=460_000,            # < 5%*S = 480,000
        start_day_value=26_000,     # C = 486,000 >= 480,000
        pre_end_sum=9_050_000,      # < 95%*S = 9,120,000
        end_day_value=180_000,      # C = 9,230,000 >= 9,120,000
        annual_lo=9_300_000, annual_hi=9_900_000,
        missing_doys=(60, 110, 150, 200, 230, 320))  # DOY60 = 2024-02-29 闰年日

    return [sx01, sx02]


def ensure_seed(db_path: str | None = None) -> list[str]:
    """库为空（或缺种子站）时提交合成首报；已存在则跳过。返回本次播种的站号。"""
    db.init_db(db_path)
    conn = db.connect(db_path)
    try:
        existing = {r["station_code"] for r in
                    conn.execute("SELECT station_code FROM stations").fetchall()}
    finally:
        conn.close()

    seeded: list[str] = []
    for report in build_seed_reports():
        if report.station_code in existing:
            continue
        service.submit_report(report)
        seeded.append(report.station_code)
    return seeded


if __name__ == "__main__":
    done = ensure_seed()
    if done:
        print(f"seeded stations: {', '.join(done)}")
    else:
        print("seed data already present, skipped")
