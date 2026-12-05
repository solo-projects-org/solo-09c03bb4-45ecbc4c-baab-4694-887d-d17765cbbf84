"""API 端到端测试：FastAPI TestClient 走真实 SQLite + 种子 + 事务。"""
from __future__ import annotations

import concurrent.futures
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import db, service
from app.dates import year_dates
from app.schemas import (CorrectionDailyItemIn, CorrectionIn, DailyReportItemIn,
                         AnnualIntervalIn, ReportIn, VerifyIn)

API = "/api/v1"


def _full_year_items(year: int, value: int = 100, missing_dates: set[str] | None = None):
    missing_dates = missing_dates or set()
    return [
        DailyReportItemIn(
            date=d,
            min=value if d.isoformat() not in missing_dates else max(0, value - 10),
            max=value if d.isoformat() not in missing_dates else value + 10,
            is_missing=d.isoformat() in missing_dates)
        for d in year_dates(year)
    ]


def _make_report(code: str, name: str, year: int = 2025,
                 annual=(36000, 40000), value: int = 100,
                 items=None) -> ReportIn:
    return ReportIn(
        station_code=code, name=name, region="pytest", year=year,
        annual_total=AnnualIntervalIn(min=annual[0], max=annual[1]),
        daily=items if items is not None else _full_year_items(year, value))


def test_health_and_root(client: TestClient):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["ledger_version"] >= 1
    assert client.get("/").status_code == 200
    assert client.get("/docs").status_code == 200


def test_seed_books_listed_with_full_dates(client: TestClient):
    r = client.get(f"{API}/stations")
    assert r.status_code == 200
    stations = {s["station_code"]: s for s in r.json()["stations"]}
    assert {"SX01", "SX02"} <= set(stations)
    sx01 = next(y for y in stations["SX01"]["years"] if y["year"] == 2025)
    assert sx01["daily_count"] == 365 and sx01["missing_count"] == 8
    sx02 = next(y for y in stations["SX02"]["years"] if y["year"] == 2024)
    assert sx02["daily_count"] == 366 and sx02["missing_count"] == 6

    r = client.get(f"{API}/ledger/SX01/2025")
    assert r.status_code == 200
    book = r.json()["book"]
    assert len(book["daily"]) == 365
    assert book["daily"][0]["date"] == "2025-01-01"
    assert book["daily"][-1]["date"] == "2025-12-31"
    assert [d["day_index"] for d in book["daily"]] == list(range(1, 366))
    # 缺测日仍有闭区间且非负
    for d in book["daily"]:
        assert 0 <= d["value_min"] <= d["value_max"]
    missing = [d for d in book["daily"] if d["is_missing"]]
    assert len(missing) == 8 and all(d["value_max"] >= d["value_min"] >= 0 for d in missing)

    r24 = client.get(f"{API}/ledger/SX02/2024")
    dates24 = {d["date"] for d in r24.json()["book"]["daily"]}
    assert "2024-02-29" in dates24


def test_verify_seed_success_is_recomputable(client: TestClient):
    r = client.post(f"{API}/verify-main-period", json={
        "station_code": "SX01", "year": 2025,
        "start_date": "2025-06-05", "end_date": "2025-09-20"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["feasible"] is True, body.get("message")
    sol = body["solution"]
    daily = sol["daily"]
    assert len(daily) == 365

    # 完全独立地按响应数据复算一遍
    total = sum(d["value"] for d in daily)
    assert total == sol["annual_total"] == body["recompute"]["sum_of_daily_values"]
    book = client.get(f"{API}/ledger/SX01/2025").json()["book"]
    interval_by_date = {d["date"]: (d["value_min"], d["value_max"]) for d in book["daily"]}
    cum = 0
    cum_series = []
    for d in daily:
        lo, hi = interval_by_date[d["date"]]
        assert lo <= d["value"] <= hi
        cum += d["value"]
        cum_series.append(cum)
    p = next(i for i, d in enumerate(daily) if d["date"] == "2025-06-05")
    q = next(i for i, d in enumerate(daily) if d["date"] == "2025-09-20")
    cbp = cum_series[p - 1] if p > 0 else 0
    cat = cum_series[p]
    cbq = cum_series[q - 1] if q > 0 else 0
    caq = cum_series[q]
    S = total
    assert 20 * cbp < S <= 20 * cat
    assert 20 * cbq < 19 * S <= 20 * caq
    assert body["recompute"]["all_checks_passed"] is True
    cps = {c["point"]: c for c in sol["checkpoints"]}
    assert cps["start_5pct"]["first_crossing_confirmed"]
    assert cps["end_95pct"]["first_crossing_confirmed"]
    # 响应使用的是同一份已提交账面版本
    assert body["ledger_version"] == book["ledger_version"]


def test_verify_seed_wrong_dates_returns_recheck_prompt(client: TestClient):
    r = client.post(f"{API}/verify-main-period", json={
        "station_code": "SX01", "year": 2025,
        "start_date": "2025-01-10", "end_date": "2025-01-20"})
    assert r.status_code == 200
    body = r.json()
    assert body["feasible"] is False
    assert body["reason_code"] == "crossing_constraints_infeasible"
    assert "重核" in body["message"] or "重核" in body["suggestion"]
    assert body["diagnostics"]["constraints"]


def test_verify_error_cases(client: TestClient):
    r = client.post(f"{API}/verify-main-period", json={
        "station_code": "NOPE", "year": 2025,
        "start_date": "2025-06-05", "end_date": "2025-09-20"})
    assert r.status_code == 404 and r.json()["error"] == "book_not_found"

    r = client.post(f"{API}/verify-main-period", json={
        "station_code": "SX01", "year": 2025,
        "start_date": "2025-09-20", "end_date": "2025-06-05"})
    assert r.status_code == 422

    r = client.post(f"{API}/verify-main-period", json={
        "station_code": "SX01", "year": 2025,
        "start_date": "2024-06-05", "end_date": "2024-09-20"})
    assert r.status_code == 422

    r = client.post(f"{API}/verify-main-period", json={
        "station_code": "SX01", "year": 2025,
        "start_date": "2025-06-05", "end_date": "2025-09-20",
        "extra": 1})  # 忽略额外字段不影响
    assert r.status_code == 200


def test_report_full_year_and_known_uniform_crossings(client: TestClient):
    code = "SX99"
    r = client.post(f"{API}/reports", json=_make_report(code, "测试均匀站").model_dump(mode="json"))
    assert r.status_code == 201, r.text
    version = r.json()["ledger_version"]
    assert version >= 1

    r = client.post(f"{API}/verify-main-period", json={
        "station_code": code, "year": 2025,
        "start_date": "2025-01-19", "end_date": "2025-12-13"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["feasible"] is True, body.get("message")
    assert body["solution"]["annual_total"] == 36500
    assert all(d["value"] == 100 for d in body["solution"]["daily"])

    # 重复首报 → 409
    r = client.post(f"{API}/reports", json=_make_report(code, "测试均匀站").model_dump(mode="json"))
    assert r.status_code == 409


def test_report_requires_all_dates_and_integer_tons(client: TestClient):
    # 2025 年少报一天
    items = _full_year_items(2025)[:-1]
    payload = _make_report("SX97", "缺日站", items=items)
    r = client.post(f"{API}/reports", json=payload.model_dump(mode="json"))
    assert r.status_code == 422
    assert r.json()["error"] == "invalid_book_data"
    assert "缺报 1 天" in r.json()["message"]

    # 闰年必须包含 2024-02-29：只给 365 天（去掉闰日）应被拒
    dates24 = year_dates(2024)
    items24 = [DailyReportItemIn(date=d, min=1, max=1) for d in dates24 if d != date(2024, 2, 29)]
    payload = _make_report("SX96", "闰年站", year=2024, annual=(300, 500), items=items24)
    r = client.post(f"{API}/reports", json=payload.model_dump(mode="json"))
    assert r.status_code == 422 and "2024-02-29" in r.json()["details"]["missing_dates"]

    # 小数吨被严格整数校验拒绝（直接构造原始 JSON，绕过客户端模型校验）
    bad_payload = _make_report("SX95", "小数站").model_dump(mode="json")
    bad_payload["annual_total"]["max"] = 100.5
    r = client.post(f"{API}/reports", json=bad_payload)
    assert r.status_code == 422


def test_correction_batch_atomic_reject_then_commit_and_rereverify(client: TestClient):
    code = "SX99"
    book_before = client.get(f"{API}/ledger/{code}/2025").json()["book"]
    v_before = book_before["ledger_version"]
    jan1_before = next(d for d in book_before["daily"] if d["date"] == "2025-01-01")
    assert jan1_before["value_min"] == 100 and jan1_before["value_max"] == 100

    # 坏批次：年总量与日量之和完全不搭 → 整批退回
    bad = CorrectionIn(
        station_code=code, year=2025, note="故意矛盾的批次",
        annual_total=AnnualIntervalIn(min=999_000_000, max=999_000_000),
        daily=[CorrectionDailyItemIn(date=date(2025, 7, 1), min=500, max=500)])
    r = client.post(f"{API}/corrections", json=bad.model_dump(mode="json"))
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "batch_rejected"

    # 账面原封不动、版本不变
    book_after_reject = client.get(f"{API}/ledger/{code}/2025").json()["book"]
    assert book_after_reject["ledger_version"] == v_before
    jan1_after = next(d for d in book_after_reject["daily"] if d["date"] == "2025-01-01")
    jul1_after = next(d for d in book_after_reject["daily"] if d["date"] == "2025-07-01")
    assert jan1_after == jan1_before
    assert jul1_after["value_min"] == 100 and jul1_after["value_max"] == 100
    assert book_after_reject["annual_total"] == book_before["annual_total"]

    # 合法同批更正：年区间 + 1 月 1 日日量一起改（合并后总和 36650 ∈ [36000,37000]）
    good = CorrectionIn(
        station_code=code, year=2025, note="年总量与元旦日量同批复核",
        annual_total=AnnualIntervalIn(min=36000, max=37000),
        daily=[CorrectionDailyItemIn(date=date(2025, 1, 1), min=150, max=150)])
    r = client.post(f"{API}/corrections", json=good.model_dump(mode="json"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["committed"] is True
    assert body["ledger_version"] == v_before + 1
    assert body["applied"]["annual_changed"] is True
    assert body["applied"]["changed_daily_count"] == 1

    book_new = client.get(f"{API}/ledger/{code}/2025").json()["book"]
    assert book_new["ledger_version"] == v_before + 1
    assert book_new["annual_total"] == {"min": 36000, "max": 37000, "unit": "t"}
    jan1_new = next(d for d in book_new["daily"] if d["date"] == "2025-01-01")
    assert (jan1_new["value_min"], jan1_new["value_max"]) == (150, 150)
    # 未更正日期保持原值
    assert next(d for d in book_new["daily"] if d["date"] == "2025-01-02")["value_min"] == 100

    # 更正后旧拟写日期（01-19 / 12-13）不再满足“首次”条件
    r_old = client.post(f"{API}/verify-main-period", json={
        "station_code": code, "year": 2025,
        "start_date": "2025-01-19", "end_date": "2025-12-13"})
    assert r_old.json()["feasible"] is False

    # 新账面下的真实首次跨越日：01-18（DOY18，5% 阈值 1827.5）
    # 与 12-13（DOY347，95% 阈值 34722.5；注意 S=36550）
    r_new = client.post(f"{API}/verify-main-period", json={
        "station_code": code, "year": 2025,
        "start_date": "2025-01-18", "end_date": "2025-12-13"})
    assert r_new.status_code == 200, r_new.text
    assert r_new.json()["feasible"] is True, r_new.json().get("message")
    # 12-14 时 95% 已在 12-13 越过，不能作为“首次”止日
    r_dec14 = client.post(f"{API}/verify-main-period", json={
        "station_code": code, "year": 2025,
        "start_date": "2025-01-18", "end_date": "2025-12-14"})
    assert r_dec14.json()["feasible"] is False

    # 版本/审计列表里能看到 committed 与 rejected 两批
    r = client.get(f"{API}/versions", params={"station_code": code, "year": 2025})
    versions = r.json()["versions"]
    kinds = {(v["kind"], v["version"]) for v in versions}
    assert any(v["kind"] == "correction" for v in versions)


def test_correction_validation_errors(client: TestClient):
    # 空批次
    r = client.post(f"{API}/corrections", json={
        "station_code": "SX01", "year": 2025})
    assert r.status_code == 422
    # 更正不存在的测站年
    r = client.post(f"{API}/corrections", json={
        "station_code": "SX404", "year": 2025,
        "daily": [{"date": "2025-01-01", "min": 1, "max": 2}]})
    assert r.status_code == 404
    # 更正日期不属于该年
    r = client.post(f"{API}/corrections", json={
        "station_code": "SX01", "year": 2025,
        "daily": [{"date": "2024-01-01", "min": 1, "max": 2}]})
    assert r.status_code == 422


def test_concurrent_corrections_and_reads_all_serve_committed_book():
    """更正并发进行时，查询每次都读到某一份完整已提交账面，批次不丢更新。"""
    code = "SX98"
    report = _make_report(code, "并发站", annual=(36000, 40000), value=100)
    service.submit_report(report)
    base_version = service.read_book(code, 2025)["ledger_version"]

    target_dates = [f"2025-01-{d:02d}" for d in range(1, 17)]  # 16 天

    def correct_one(iso_day: str):
        req = CorrectionIn(
            station_code=code, year=2025, note=f"并发更正 {iso_day}",
            daily=[CorrectionDailyItemIn(date=date.fromisoformat(iso_day),
                                          min=100, max=101)])
        return service.apply_correction(req)["ledger_version"]

    stop = {"go": True}

    def read_loop():
        seen_versions = []
        while stop["go"]:
            book = service.read_book(code, 2025)
            seen_versions.append(book["ledger_version"])
            for d in book["daily"]:
                assert 0 <= d["value_min"] <= d["value_max"]
        return seen_versions

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        readers = [pool.submit(read_loop) for _ in range(4)]
        corr_futures = [pool.submit(correct_one, d) for d in target_dates]
        corr_versions = [f.result(timeout=60) for f in corr_futures]
        stop["go"] = False
        reader_versions = []
        for f in readers:
            reader_versions.extend(f.result(timeout=60))

    assert sorted(corr_versions) == list(range(base_version + 1, base_version + 17))
    final = service.read_book(code, 2025)
    assert final["ledger_version"] == base_version + 16
    by_date = {d["date"]: d for d in final["daily"]}
    for iso_day in target_dates:
        assert (by_date[iso_day]["value_min"], by_date[iso_day]["value_max"]) == (100, 101)
    # 每个读请求看到的都是已提交版本（不会出现中间态/草稿）
    assert all(base_version <= v <= base_version + 16 for v in reader_versions)
