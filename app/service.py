"""业务编排：把 SQLite 账面、批次事务与求解器串成 API 用例。

所有写操作都在 ``db.WRITE_LOCK`` 内、以 ``BEGIN IMMEDIATE`` 事务完成；
批次可行性不通过时整批不落账。读操作使用独立的快照事务，保证每次查询
都基于同一份已提交账面。
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from . import db, solver
from .dates import day_index_of, year_dates
from .schemas import CorrectionIn, ReportIn, VerifyIn


class ServiceError(Exception):
    status_code = 400
    error_code = "service_error"

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class BookNotFoundError(ServiceError):
    status_code = 404
    error_code = "book_not_found"


class InvalidBookDataError(ServiceError):
    status_code = 422
    error_code = "invalid_book_data"


class InvalidRequestError(ServiceError):
    status_code = 422
    error_code = "invalid_request"


class ConflictError(ServiceError):
    status_code = 409
    error_code = "conflict"


class BatchRejectedError(ServiceError):
    """整批更正/首报因找不到符合年总量的日量组合而被退回。"""

    status_code = 422
    error_code = "batch_rejected"


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------

def read_book(station_code: str, year: int) -> dict[str, Any]:
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        book = db.fetch_book(conn, station_code, year)
        conn.execute("COMMIT")
    finally:
        conn.close()
    if book is None:
        raise BookNotFoundError(
            f"未找到测站 {station_code} 在 {year} 自然年的已提交账面，请先提交首报。",
            {"station_code": station_code, "year": year})
    return book


def list_stations() -> dict[str, Any]:
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        items = db.list_station_books(conn)
        version = db.current_version(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()
    return {"ok": True, "ledger_version": version, "stations": items}


def list_versions(station_code: str | None, year: int | None, limit: int = 50) -> dict[str, Any]:
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        items = db.list_versions(conn, station_code, year, limit)
        version = db.current_version(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()
    return {"ok": True, "current_version": version, "versions": items}


def health() -> dict[str, Any]:
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        version = db.current_version(conn)
        n_stations = conn.execute("SELECT COUNT(*) AS n FROM stations").fetchone()["n"]
        conn.execute("COMMIT")
    finally:
        conn.close()
    return {"status": "ok", "ledger_version": version, "station_count": int(n_stations)}


# ---------------------------------------------------------------------------
# 首报
# ---------------------------------------------------------------------------

def _index_report_dates(req: ReportIn) -> tuple[list[date], dict[str, int], dict[str, Any]]:
    """校验首报日期恰好列全该自然年，并返回 日期->(1基序号) 与条目映射。"""
    dates = year_dates(req.year)
    expected = {d.isoformat(): i + 1 for i, d in enumerate(dates)}
    by_key: dict[str, Any] = {}
    for item in req.daily:
        key = item.date.isoformat()
        if key not in expected:
            raise InvalidBookDataError(
                f"日期 {key} 不属于 {req.year} 自然年（含闰年规则）。",
                {"date": key, "year": req.year})
        if key in by_key:
            raise InvalidBookDataError(f"日期 {key} 重复报送，首报每个日期只能出现一次。",
                                       {"date": key})
        by_key[key] = item
    missing = sorted(set(expected) - set(by_key))
    extra_count = len(req.daily) - len(by_key)
    if missing or extra_count:
        raise InvalidBookDataError(
            f"首报必须列全 {req.year} 年全部 {len(dates)} 个日期；"
            f"缺报 {len(missing)} 天，重复/越界 {extra_count} 条。",
            {"year": req.year, "days_in_year": len(dates),
             "missing_dates": missing[:20], "missing_count": len(missing),
             "submitted_count": len(req.daily)})
    return dates, expected, by_key


def submit_report(req: ReportIn) -> dict[str, Any]:
    dates, expected_index, by_key = _index_report_dates(req)
    ordered_intervals = [(by_key[d.isoformat()].min, by_key[d.isoformat()].max)
                         for d in dates]

    # 首报同样执行“日量组合必须能符合年总量区间”的整批闸门。
    if not solver.sum_can_fit_annual(ordered_intervals,
                                    req.annual_total.min, req.annual_total.max):
        slo, shi = solver.interval_sum_bounds(ordered_intervals)
        reason = (f"首报日量区间之和 [{slo}, {shi}] 吨与年总量区间 "
                  f"[{req.annual_total.min}, {req.annual_total.max}] 无交集，"
                  "找不到符合年总量的日量组合，整批退回。")
        _audit_only(req.station_code, req.year, "initial_report", "rejected",
                    reason, req.model_dump_json())
        raise BatchRejectedError(reason, {
            "daily_sum_range": [slo, shi],
            "annual_interval": [req.annual_total.min, req.annual_total.max]})

    request_json = req.model_dump_json()
    with db.WRITE_LOCK:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if db.book_exists(conn, req.station_code, req.year):
                raise ConflictError(
                    f"测站 {req.station_code} 的 {req.year} 年账面已存在；"
                    "首次报送请用首报，后续更正请调用 /api/v1/corrections。",
                    {"station_code": req.station_code, "year": req.year})
            db.upsert_station(conn, req.station_code, req.name, req.region or "")
            version = db.next_version(
                conn, req.station_code, req.year, "initial_report",
                note=f"首报：{req.name} {req.year} 年全{len(dates)}日",
                detail=json.dumps({"daily_count": len(dates),
                                   "missing_count": sum(1 for d in dates
                                                        if by_key[d.isoformat()].is_missing)},
                                  ensure_ascii=False))
            db.upsert_annual(conn, req.station_code, req.year,
                             req.annual_total.min, req.annual_total.max, version)
            for d in dates:
                item = by_key[d.isoformat()]
                db.upsert_daily(conn, req.station_code, req.year, d.isoformat(),
                                expected_index[d.isoformat()], item.is_missing,
                                item.min, item.max, version)
            batch_id = db.insert_batch_audit(
                conn, station_code=req.station_code, year=req.year,
                kind="initial_report", status="committed", reason="",
                request_json=request_json)
            conn.commit()
        except BatchRejectedError:
            raise
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    book = read_book(req.station_code, req.year)
    return {"ok": True, "committed": True, "batch_id": batch_id,
            "ledger_version": book["ledger_version"], "book": book}


def _audit_only(station_code: str, year: int, kind: str, status: str,
                reason: str, request_json: str) -> None:
    """仅写一条批次审计记录（用于被退回的批次），不触碰账面。"""
    with db.WRITE_LOCK:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            db.insert_batch_audit(conn, station_code=station_code, year=year,
                                  kind=kind, status=status, reason=reason,
                                  request_json=request_json)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 同批更正
# ---------------------------------------------------------------------------

def apply_correction(req: CorrectionIn) -> dict[str, Any]:
    # 整批在进程写锁 + SQLite IMMEDIATE 事务内完成：合并所依据的账面是
    # 取得写锁后事务内读到的最新已提交版本，杜绝并发批次的丢失更新。
    request_json = req.model_dump_json()
    with db.WRITE_LOCK:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            book = db.fetch_book(conn, req.station_code, req.year)
            if book is None:
                raise BookNotFoundError(
                    f"测站 {req.station_code} 的 {req.year} 年账面不存在，"
                    "请先通过 /api/v1/reports 提交首报。",
                    {"station_code": req.station_code, "year": req.year})

            dates = year_dates(req.year)
            date_keys = [d.isoformat() for d in dates]
            current = {d["date"]: dict(d) for d in book["daily"]}

            annual_lo = (req.annual_total.min if req.annual_total
                         else book["annual_total"]["min"])
            annual_hi = (req.annual_total.max if req.annual_total
                         else book["annual_total"]["max"])

            changed_dates: list[str] = []
            merged_missing: dict[str, bool] = {
                k: bool(v["is_missing"]) for k, v in current.items()}
            merged_min: dict[str, int] = {k: int(v["value_min"]) for k, v in current.items()}
            merged_max: dict[str, int] = {k: int(v["value_max"]) for k, v in current.items()}

            for item in req.daily or []:
                key = item.date.isoformat()
                if key not in current:
                    raise InvalidBookDataError(
                        f"更正日期 {key} 不在 {req.station_code} {req.year} 年"
                        "已提交账面的全年日期中。",
                        {"date": key, "year": req.year})
                if item.min > item.max:  # pydantic 已拦，双保险
                    raise InvalidBookDataError(f"日期 {key} 区间上下限倒置。")
                merged_min[key] = item.min
                merged_max[key] = item.max
                if item.is_missing is not None:
                    merged_missing[key] = item.is_missing
                changed_dates.append(key)

            ordered_intervals = [(merged_min[k], merged_max[k]) for k in date_keys]

            # 整批可行性闸门：合并后的新日区间 + 新年总量区间必须存在组合。
            if not solver.sum_can_fit_annual(ordered_intervals, annual_lo, annual_hi):
                slo, shi = solver.interval_sum_bounds(ordered_intervals)
                reason = (f"更正后日量区间之和 [{slo}, {shi}] 吨与年总量区间 "
                          f"[{annual_lo}, {annual_hi}] 找不到符合年总量的日量组合，"
                          "本批更正整批退回，已提交账面保持不变。")
                db.insert_batch_audit(
                    conn, station_code=req.station_code, year=req.year,
                    kind="correction", status="rejected", reason=reason,
                    request_json=request_json)
                conn.commit()  # 仅持久化退回审计；账面行未做任何改动
                raise BatchRejectedError(reason, {
                    "daily_sum_range": [slo, shi],
                    "annual_interval": [annual_lo, annual_hi],
                    "changed_dates": changed_dates})

            version = db.next_version(
                conn, req.station_code, req.year, "correction",
                note=req.note or "同批更正",
                detail=json.dumps({"changed_daily_count": len(changed_dates),
                                   "annual_changed": req.annual_total is not None,
                                   "changed_dates": changed_dates[:50]},
                                  ensure_ascii=False))
            db.upsert_annual(conn, req.station_code, req.year,
                             annual_lo, annual_hi, version)
            # 全量重写该年逐日行并统一盖本批版本，保证整份账面同属一个已提交版本。
            for i, key in enumerate(date_keys, start=1):
                db.upsert_daily(conn, req.station_code, req.year, key, i,
                                merged_missing[key], merged_min[key], merged_max[key],
                                version)
            batch_id = db.insert_batch_audit(
                conn, station_code=req.station_code, year=req.year,
                kind="correction", status="committed",
                reason=req.note or "", request_json=request_json)
            conn.commit()
        except BatchRejectedError:
            raise
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    new_book = read_book(req.station_code, req.year)
    return {"ok": True, "committed": True, "batch_id": batch_id,
            "ledger_version": version,
            "applied": {"annual_changed": req.annual_total is not None,
                        "changed_daily_count": len(changed_dates),
                        "changed_dates": changed_dates},
            "book": new_book}


# ---------------------------------------------------------------------------
# 主输沙期核对
# ---------------------------------------------------------------------------

def _checkpoint(point: str, date_str: str, day_index_1based: int,
                cum_before: int, cum_at: int, total: int, ratio: float,
                threshold_tons: int) -> dict[str, Any]:
    return {
        "point": point,
        "date": date_str,
        "day_index": day_index_1based,
        "cumulative_before_day": cum_before,
        "cumulative_at_day": cum_at,
        "ratio_at_day": round(cum_at / total, 6) if total else None,
        "required_ratio": ratio,
        "threshold_ceil_tons": threshold_tons,
        "first_crossing_confirmed": True,
    }


def verify_period(req: VerifyIn) -> dict[str, Any]:
    dates = year_dates(req.year)
    try:
        p = day_index_of(dates, req.start_date)
        q = day_index_of(dates, req.end_date)
    except ValueError as exc:
        # day_index_of 只在日期不属于该年时抛
        raise InvalidRequestError(str(exc)) from exc
    if p > q:
        raise InvalidRequestError("拟写起日不能晚于止日，请重核起止日期。",
                                  {"start_date": req.start_date.isoformat(),
                                   "end_date": req.end_date.isoformat()})

    book = read_book(req.station_code, req.year)
    intervals = [(d["value_min"], d["value_max"]) for d in book["daily"]]
    sol = solver.solve_main_period(
        intervals, p, q,
        book["annual_total"]["min"], book["annual_total"]["max"])

    base = {
        "station_code": req.station_code,
        "station_name": book["name"],
        "year": req.year,
        "start_date": req.start_date.isoformat(),
        "end_date": req.end_date.isoformat(),
        "start_day_index": p + 1,
        "end_day_index": q + 1,
        "ledger_version": book["ledger_version"],
        "committed_at": book["committed_at"],
        "annual_interval": [book["annual_total"]["min"], book["annual_total"]["max"]],
    }

    if not sol.feasible:
        return {
            **base,
            "feasible": False,
            "reason_code": sol.reason_code,
            "message": sol.message,
            "suggestion": ("请核对起止日是否落在 5% 与 95% 首次跨越附近；"
                            "若日期无误仍不成立，请通过 /api/v1/corrections "
                            "同批更正相关日量区间与年总量区间。"),
            "diagnostics": sol.diagnostics,
        }

    recompute = sol.diagnostics["recompute"]
    cumulative = recompute["cumulative"]
    daily_out = []
    for d, value, cum in zip(book["daily"], sol.values, cumulative):
        daily_out.append({
            "date": d["date"],
            "day_index": d["day_index"],
            "is_missing": d["is_missing"],
            "interval": [d["value_min"], d["value_max"]],
            "value": int(value),
            "cumulative": int(cum),
            "ratio_of_annual": round(cum / sol.total, 6),
            "unit": "t",
        })

    checkpoints = [
        _checkpoint("start_5pct", req.start_date.isoformat(), p + 1,
                    recompute["c_before_start"], recompute["c_at_start"],
                    sol.total, 0.05, recompute["p5_threshold"]),
        _checkpoint("end_95pct", req.end_date.isoformat(), q + 1,
                    recompute["c_before_end"], recompute["c_at_end"],
                    sol.total, 0.95, recompute["p95_threshold"]),
    ]

    return {
        **base,
        "feasible": True,
        "reason_code": "ok",
        "message": sol.message,
        "solution": {
            "annual_total": int(sol.total),
            "unit": "t",
            "thresholds": {
                "ratio_5pct": 0.05,
                "ratio_95pct": 0.95,
                "ceil_5pct_tons": recompute["p5_threshold"],
                "ceil_95pct_tons": recompute["p95_threshold"],
            },
            "checkpoints": checkpoints,
            "daily": daily_out,
        },
        "recompute": {
            "daily_count": len(daily_out),
            "sum_of_daily_values": int(sol.total),
            "all_daily_within_intervals": recompute["checks"][0]["ok"],
            "annual_interval_satisfied": recompute["checks"][1]["ok"],
            "crossing_checks": recompute["checks"][2:],
            "all_checks_passed": recompute["ok"],
        },
    }
