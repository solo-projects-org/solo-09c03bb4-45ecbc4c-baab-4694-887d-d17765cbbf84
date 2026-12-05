#!/usr/bin/env python3
"""对已启动的服务跑端到端冒烟（HTTP 真实请求 + 独立复算断言）。

用法：
    BASE_URL=http://127.0.0.1:8000 python3 scripts/smoke_api.py
退出码 0 表示全部断言通过。需要 httpx（requirements-dev.txt）。
"""
from __future__ import annotations

import os
import sys
from datetime import date

import httpx

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
API = f"{BASE_URL}/api/v1"
failures: list[str] = []
checks = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global checks
    checks += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


def post(client: httpx.Client, path: str, payload: dict):
    r = client.post(f"{API}{path}", json=payload, timeout=30)
    return r


def main() -> int:
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        # 0. 健康检查（等待启动）
        try:
            h = client.get("/healthz", timeout=5)
            check("healthz 200", h.status_code == 200, h.text)
            print("    health:", h.json())
        except Exception as exc:  # noqa: BLE001
            print(f"无法连接 {BASE_URL}：{exc}\n请先启动服务（docker compose up 或 uvicorn）。")
            return 2

        # 1. 种子账面齐全
        st = client.get(f"{API}/stations").json()
        codes = {s["station_code"] for s in st["stations"]}
        check("种子站 SX01/SX02 存在", {"SX01", "SX02"} <= codes, str(codes))

        book = client.get(f"{API}/ledger/SX01/2025").json()["book"]
        check("SX01/2025 列全 365 日", len(book["daily"]) == 365, str(len(book["daily"])))
        check("年总量下限为正", book["annual_total"]["min"] > 0)
        version0 = book["ledger_version"]

        # 2. 成功核对：种子构造的跨越日
        r = post(client, "/verify-main-period", {
            "station_code": "SX01", "year": 2025,
            "start_date": "2025-06-05", "end_date": "2025-09-20"})
        check("成功核对 HTTP 200", r.status_code == 200, r.text)
        body = r.json()
        check("拟写日期可成立", body.get("feasible") is True, body.get("message", ""))
        if body.get("feasible"):
            daily = body["solution"]["daily"]
            total = sum(d["value"] for d in daily)
            check("返回 365 套日量", len(daily) == 365)
            check("日量合计=返回年总量", total == body["solution"]["annual_total"])
            iv = {d["date"]: (d["value_min"], d["value_max"]) for d in book["daily"]}
            cum, ok_daily = 0, True
            series = []
            for d in daily:
                lo, hi = iv[d["date"]]
                ok_daily &= lo <= d["value"] <= hi
                cum += d["value"]
                series.append(cum)
            check("每套日量落在日区间内", ok_daily)
            p = next(i for i, d in enumerate(daily) if d["date"] == "2025-06-05")
            q = next(i for i, d in enumerate(daily) if d["date"] == "2025-09-20")
            cbp = series[p - 1] if p else 0
            check("起日首次过 5%", 20 * cbp < total <= 20 * series[p],
                  f"prev={cbp} at={series[p]} S={total}")
            cbq = series[q - 1]
            check("止日首次过 95%", 20 * cbq < 19 * total <= 20 * series[q],
                  f"prev={cbq} at={series[q]} S={total}")
            check("复算标志全部通过", body["recompute"]["all_checks_passed"] is True)
            print(f"    见证年总量 S={total} t；"
                  f"起日累计 {series[p]}（{series[p]/total:.3%}），"
                  f"止日累计 {series[q]}（{series[q]/total:.3%}）")

        # 3. 失败核对：1 月窗口不可能承载 5%→95%
        r = post(client, "/verify-main-period", {
            "station_code": "SX01", "year": 2025,
            "start_date": "2025-01-10", "end_date": "2025-01-20"})
        bad = r.json()
        check("错误日期返回 feasible=false", r.status_code == 200 and bad.get("feasible") is False)
        check("提示重核日期", "重核" in bad.get("message", "") or "重核" in bad.get("suggestion", ""))

        # 4. 自建 SMOKE 站：首报 + 坏批次整批退回 + 好批次提交
        code = "SMOKE"
        dates = [date(2025, 1, 1).toordinal() + i for i in range(365)]
        iso = [date.fromordinal(o).isoformat() for o in dates]
        report = {
            "station_code": code, "name": "冒烟测试站", "region": "selfcheck",
            "year": 2025,
            "annual_total": {"min": 36000, "max": 40000},
            "daily": [{"date": d, "min": 100, "max": 100} for d in iso],
        }
        r = client.post(f"{API}/reports", json=report)
        if r.status_code == 201:
            check("SMOKE 首报 201", True)
        elif r.status_code == 409:
            check("SMOKE 首报（已存在，跳过）", True, r.text)
        else:
            check("SMOKE 首报 201/409", False, r.text)

        v_before = client.get(f"{API}/ledger/{code}/2025").json()["book"]["ledger_version"]
        bad_corr = {"station_code": code, "year": 2025,
                    "annual_total": {"min": 999_000_000, "max": 999_000_000},
                    "daily": [{"date": "2025-07-01", "min": 500, "max": 500}]}
        r = post(client, "/corrections", bad_corr)
        check("矛盾更正批次被拒 422", r.status_code == 422 and r.json().get("error") == "batch_rejected",
              r.text)
        v_after_reject = client.get(f"{API}/ledger/{code}/2025").json()["book"]["ledger_version"]
        check("退回后账面版本不变", v_after_reject == v_before,
              f"{v_before} -> {v_after_reject}")

        good_corr = {"station_code": code, "year": 2025, "note": "冒烟合法更正",
                     "annual_total": {"min": 36000, "max": 37000},
                     "daily": [{"date": "2025-01-01", "min": 150, "max": 150}]}
        r = post(client, "/corrections", good_corr)
        check("合法同批更正 200", r.status_code == 200 and r.json().get("committed") is True, r.text)
        v_after = client.get(f"{API}/ledger/{code}/2025").json()["book"]["ledger_version"]
        check("提交后版本 +1", v_after == v_before + 1, f"{v_before} -> {v_after}")

        # 5. 更正后的新跨越日可核对通过
        r = post(client, "/verify-main-period", {
            "station_code": code, "year": 2025,
            "start_date": "2025-01-18", "end_date": "2025-12-13"})
        check("更正后新日期核对通过", r.status_code == 200 and r.json().get("feasible") is True,
              r.text)

        # 6. 审计版本流
        r = client.get(f"{API}/versions", params={"limit": 10})
        check("版本审计可查", r.status_code == 200 and len(r.json()["versions"]) >= 1)

    print(f"\n共 {checks} 项检查，失败 {len(failures)} 项。")
    if failures:
        print("失败项：" + ", ".join(failures))
        return 1
    print("SMOKE OK：服务端到端全部断言通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
