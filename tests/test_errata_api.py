"""勘误 API 端到端测试：真实 SQLite + 种子账面，覆盖试算/确认/幂等/换版/重启。"""
from __future__ import annotations

import calendar
from datetime import date

from fastapi.testclient import TestClient

from app.schemas import (AnnualIntervalIn, CorrectionDailyItemIn, CorrectionIn,
                         DailyReportItemIn)
from app.dates import year_dates

API = "/api/v1"


def _seed_witness_months(client: TestClient, station: str = "SX01",
                         year: int = 2025) -> list[int]:
    """调用核对接口取一套见证日量，按月加总得到可实现的已刊月表。"""
    r = client.post(f"{API}/verify-main-period", json={
        "station_code": station, "year": year,
        "start_date": "2025-06-05", "end_date": "2025-09-20"})
    assert r.status_code == 200 and r.json()["feasible"], r.text
    monthly = [0] * 12
    for d in r.json()["solution"]["daily"]:
        monthly[int(d["date"][5:7]) - 1] += d["value"]
    return monthly


def _book_month_bounds(client: TestClient, station: str, year: int) -> list[tuple[int, int]]:
    book = client.get(f"{API}/ledger/{station}/{year}").json()["book"]
    by_date = {d["date"]: d for d in book["daily"]}
    bounds = []
    for m in range(1, 13):
        last = calendar.monthrange(year, m)[1]
        lo = hi = 0
        for day in range(1, last + 1):
            row = by_date[f"{year:04d}-{m:02d}-{day:02d}"]
            lo += row["value_min"]
            hi += row["value_max"]
        bounds.append((lo, hi))
    return bounds


def _uniform_report(code: str, year: int = 2025, value: int = 10,
                    annual=(3650, 3650)):
    items = [DailyReportItemIn(date=d, min=value, max=value)
             for d in year_dates(year)]
    return {
        "station_code": code, "name": f"均匀站{code}", "region": "pytest",
        "year": year,
        "annual_total": {"min": annual[0], "max": annual[1]},
        "daily": [i.model_dump(mode="json") for i in items],
    }


def test_trial_zero_change_then_confirm_and_get(client: TestClient):
    published = _seed_witness_months(client)
    r = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": published})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["feasible"] is True and body["reused"] is False
    code = body["errata_code"]
    assert code.startswith("ER-")
    assert body["status"] == "draft"
    assert body["changed_count"] == 0 and body["total_abs_delta"] == 0
    assert body["new_monthly_totals"] == published
    assert body["ledger_version"] == body["current_ledger_version"]
    assert body["ledger_still_current"] is True
    assert len(body["daily_witness"]) == 365

    # 独立复算：见证日量按月加总 == 新月表，逐日落在账面区间，年总量在区间内。
    book = client.get(f"{API}/ledger/SX01/2025").json()["book"]
    iv = {d["date"]: (d["value_min"], d["value_max"]) for d in book["daily"]}
    msums = [0] * 12
    for row in body["daily_witness"]:
        lo, hi = iv[row["date"]]
        assert lo <= row["value"] <= hi
        msums[int(row["date"][5:7]) - 1] += row["value"]
    assert msums == body["new_monthly_totals"]
    assert book["annual_total"]["min"] <= sum(msums) <= book["annual_total"]["max"]

    # 确认
    r = client.post(f"{API}/errata/confirmations", json={"errata_code": code})
    assert r.status_code == 200, r.text
    confirmed = r.json()
    assert confirmed["status"] == "confirmed"
    assert confirmed["ledger_version"] == body["ledger_version"]
    assert confirmed["confirmed_at"]

    # 凭勘误号查询：原数、新数、依据版号齐全
    detail = client.get(f"{API}/errata/{code}").json()
    assert detail["published_monthly_totals"] == published
    assert detail["new_monthly_totals"] == body["new_monthly_totals"]
    assert detail["ledger_version"] == body["ledger_version"]
    assert detail["status"] == "confirmed"

    # 列表接口
    r = client.get(f"{API}/errata", params={"station_code": "SX01", "year": 2025})
    assert r.status_code == 200 and r.json()["count"] >= 1
    assert any(e["errata_code"] == code for e in r.json()["errata"])


def test_trial_idempotent_returns_same_code(client: TestClient):
    published = _seed_witness_months(client)
    payload = {"station_code": "SX01", "year": 2025,
               "published_monthly_totals": published}
    r1 = client.post(f"{API}/errata/trials", json=payload)
    assert r1.status_code in (200, 201)
    code1 = r1.json()["errata_code"]
    r2 = client.post(f"{API}/errata/trials", json=payload)
    assert r2.status_code == 200 and r2.json()["reused"] is True
    assert r2.json()["errata_code"] == code1
    # 已确认后再重送同一方案仍返回原勘误号
    client.post(f"{API}/errata/confirmations", json={"errata_code": code1})
    r3 = client.post(f"{API}/errata/trials", json=payload)
    assert r3.status_code == 200 and r3.json()["errata_code"] == code1
    assert r3.json()["status"] == "confirmed"


def test_confirm_idempotent_after_confirmed(client: TestClient):
    published = _seed_witness_months(client)
    code = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": published}).json()["errata_code"]
    r1 = client.post(f"{API}/errata/confirmations", json={"errata_code": code})
    assert r1.status_code == 200 and r1.json()["status"] == "confirmed"
    r2 = client.post(f"{API}/errata/confirmations", json={"errata_code": code})
    assert r2.status_code == 200
    assert r2.json()["already_confirmed"] is True
    assert r2.json()["errata_code"] == code


def test_confirm_blocked_after_ledger_version_change_then_retrial(client: TestClient):
    # 用带唯一标记的已刊月表（12 月 +1），避免与其它测试在换版后撞到同一方案。
    published = list(_seed_witness_months(client))
    published[11] += 1
    trial = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": published}).json()
    code, basis = trial["errata_code"], trial["ledger_version"]

    # 账面换版：一次合法同批更正（放宽 3 月 1 日区间）
    corr = client.post(f"{API}/corrections", json=CorrectionIn(
        station_code="SX01", year=2025, note="勘误测试换版",
        daily=[CorrectionDailyItemIn(date=date(2025, 3, 1), min=0, max=50_000,
                                     is_missing=True)]).model_dump(mode="json"))
    assert corr.status_code == 200, corr.text
    new_book_version = corr.json()["ledger_version"]
    assert new_book_version > basis

    # 旧草稿确认被拒：409 提示重算，草稿仍保留
    r = client.post(f"{API}/errata/confirmations", json={"errata_code": code})
    assert r.status_code == 409
    err = r.json()
    assert err["error"] == "ledger_version_conflict"
    assert err["details"]["trial_ledger_version"] == basis
    assert err["details"]["current_ledger_version"] == new_book_version
    got = client.get(f"{API}/errata/{code}").json()
    assert got["status"] == "draft"
    assert got["ledger_still_current"] is False

    # 按新版重新试算 → 新勘误号，可确认
    r2 = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": published})
    assert r2.status_code == 201
    new_code = r2.json()["errata_code"]
    assert new_code != code
    assert r2.json()["ledger_version"] == new_book_version
    r3 = client.post(f"{API}/errata/confirmations", json={"errata_code": new_code})
    assert r3.status_code == 200 and r3.json()["status"] == "confirmed"


def test_draft_survives_process_restart(client: TestClient):
    """模拟服务重启：新建 TestClient（重跑 lifespan）后草稿仍在且可确认。"""
    published = _seed_witness_months(client)
    code = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": published}).json()["errata_code"]

    with TestClient(client.app) as restarted:
        r = restarted.get(f"{API}/errata/{code}")
        assert r.status_code == 200 and r.json()["status"] == "draft"
        r2 = restarted.post(f"{API}/errata/confirmations",
                            json={"errata_code": code})
        assert r2.status_code == 200 and r2.json()["status"] == "confirmed"


def test_trial_forces_change_when_published_outside_reachable(client: TestClient):
    bounds = _book_month_bounds(client, "SX01", 2025)
    published = list(_seed_witness_months(client))
    # 把 2 月已刊值改成超过该月可达上限，该月必须被改
    published[1] = bounds[1][1] + 100
    body = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": published}).json()
    assert body["feasible"] is True
    assert body["changed_count"] >= 1
    assert 2 in body["changed_months"]  # 1 基月份
    m2 = next(m for m in body["months"] if m["month"] == 2)
    assert m2["changed"] is True
    assert bounds[1][0] <= m2["new_total"] <= bounds[1][1]
    for m in body["months"]:
        if not m["changed"]:
            assert m["new_total"] == m["published_total"]


def test_fixed_book_unique_month_table_and_single_month_correction(client: TestClient):
    # 退化固定账面：每天恒 10，月合计唯一，全年 3650。
    code = "ERFX"
    assert client.post(f"{API}/reports", json=_uniform_report(code)).status_code == 201
    unique_month = [10 * calendar.monthrange(2025, m)[1] for m in range(1, 13)]
    assert sum(unique_month) == 3650

    # 已刊 1 月多报 7 吨：唯一可行勘误是把 1 月改回唯一值，只改 1 个月，|Δ|=7。
    published = list(unique_month)
    published[0] += 7
    body = client.post(f"{API}/errata/trials", json={
        "station_code": code, "year": 2025,
        "published_monthly_totals": published}).json()
    assert body["feasible"] is True
    assert body["new_monthly_totals"] == unique_month
    assert body["changed_months"] == [1]
    assert body["changed_count"] == 1 and body["total_abs_delta"] == 7


def test_trial_infeasible_reason_passthrough(client: TestClient, monkeypatch):
    """让求解器返回不可行，验证服务层透传 reason_code 且不落单（HTTP 200）。"""
    from app import errata_service, errata_solver

    class FakeSol:
        feasible = False
        reason_code = "infeasible_with_published_months"
        message = "模拟不可行"
        diagnostics = {"month_bounds": []}

    def fake_solve(*a, **k):
        return FakeSol()

    monkeypatch.setattr(errata_solver, "solve_errata", fake_solve)
    monkeypatch.setattr(errata_service.errata_solver, "solve_errata", fake_solve)

    before = client.get(f"{API}/errata",
                        params={"station_code": "SX01"}).json()["count"]
    r = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": [0] * 12})
    assert r.status_code == 200
    body = r.json()
    assert body["feasible"] is False
    assert body["reason_code"] == "infeasible_with_published_months"
    assert "errata_code" not in body
    after = client.get(f"{API}/errata",
                       params={"station_code": "SX01"}).json()["count"]
    assert after == before  # 不可行试算不落单


def test_trial_validation_and_not_found(client: TestClient):
    r = client.post(f"{API}/errata/trials", json={
        "station_code": "NOPE", "year": 2025,
        "published_monthly_totals": [0] * 12})
    assert r.status_code == 404 and r.json()["error"] == "errata_not_found"

    r = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": [0] * 11})
    assert r.status_code == 422

    r = client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": [-1] + [0] * 11})
    assert r.status_code == 422
    assert client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": [1.5] + [0] * 11}).status_code == 422
    assert client.post(f"{API}/errata/trials", json={
        "station_code": "SX01", "year": 2025,
        "published_monthly_totals": [True] + [0] * 11}).status_code == 422

    assert client.get(f"{API}/errata/ER-DOESNOTEXIST").status_code == 404
    r = client.post(f"{API}/errata/confirmations",
                    json={"errata_code": "ER-DOESNOTEXIST"})
    assert r.status_code == 404 and r.json()["error"] == "errata_not_found"


def test_service_layer_annual_mismatch_path():
    """求解器在日区间总和与年区间无交集时返回 annual_sum_mismatch。"""
    from app import errata_service
    sol = errata_service.errata_solver.solve_errata(
        [[(0, 1)] for _ in range(12)], [0] * 12, 1000, 2000)
    assert sol.feasible is False
    assert sol.reason_code == "annual_sum_mismatch"
    assert "month_bounds" in sol.diagnostics
