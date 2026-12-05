"""月合计勘误业务编排：试算落草稿、按现行版确认、凭号查询与方案幂等。

规则（对应需求）
----------------
1. 试算 ``POST /api/v1/errata/trials``：输入测站、自然年和已刊 12 个整吨
   月合计，读取该站年**现行账面**（逐日区间 + 独立核定年总量区间），用
   ``errata_solver`` 求字典序最优新月表（先最少改动月份，再最小改动绝对
   值之和），并落一张 ``draft`` 勘误单，记录所据账面版号、原数、新数与
   同一套见证日量。
2. 确认 ``POST /api/v1/errata/confirmations``：只有勘误单所据版号仍是该站
   年现行账面版号才能确认；账面已换版则 409 提示按新版重算。草稿在 SQLite
   中持久化，**服务重启后规则不变**。
3. 幂等：同站同年 + 同所据版号 + 同已刊月表（规范化哈希）视为同一方案，
   重送（无论草稿还是已确认）返回原勘误号，不重复建单。
4. 查询 ``GET /api/v1/errata/{code}``：返回当时的原数、新数、依据版号、
   状态与见证日量。

勘误不改动账面本身（不递增 ledger_version），只固化勘误单据。
"""
from __future__ import annotations

import calendar
import hashlib
import json
import secrets
from typing import Any

from . import db, errata_solver
from .dates import year_dates
from .schemas import ErrataConfirmIn, ErrataTrialIn


class ErrataError(Exception):
    status_code = 400
    error_code = "errata_error"

    def __init__(self, message: str, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ErrataNotFoundError(ErrataError):
    status_code = 404
    error_code = "errata_not_found"


class LedgerVersionConflictError(ErrataError):
    """确认时所据账面已不是现行版，需要按新版重新试算。"""

    status_code = 409
    error_code = "ledger_version_conflict"


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def month_date_groups(year: int) -> list[list[str]]:
    """返回该自然年 12 个月各自的 ISO 日期列表（按日历顺序）。"""
    groups: list[list[str]] = []
    for month in range(1, 13):
        last_day = calendar.monthrange(year, month)[1]
        groups.append([f"{year:04d}-{month:02d}-{day:02d}"
                       for day in range(1, last_day + 1)])
    return groups


def _group_book_by_month(book: dict[str, Any]) -> tuple[list[list[tuple[int, int]]],
                                                        dict[str, dict[str, Any]]]:
    """把账面逐日区间按 12 个月分组，并保留 日期->行 的索引。"""
    by_date = {d["date"]: d for d in book["daily"]}
    groups_iv: list[list[tuple[int, int]]] = []
    for dates in month_date_groups(book["year"]):
        groups_iv.append([(by_date[d]["value_min"], by_date[d]["value_max"])
                          for d in dates])
    return groups_iv, by_date


def scheme_hash(station_code: str, year: int, ledger_version: int,
                published: list[int]) -> str:
    """同一方案的规范化指纹：站、年、所据版号、已刊 12 月合计。"""
    canonical = json.dumps(
        {"station_code": station_code, "year": year,
         "ledger_version": ledger_version,
         "published_monthly_totals": list(published)},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _new_errata_code(conn) -> str:
    """生成勘误号并在库内确认主键唯一（极小概率碰撞则重试）。"""
    for _ in range(5):
        code = f"ER-{secrets.token_hex(4).upper()}"
        if conn.execute("SELECT 1 FROM errata WHERE errata_code=?",
                        (code,)).fetchone() is None:
            return code
    raise RuntimeError("勘误号连续碰撞，无法生成唯一编号")


def _month_rows(sol: errata_solver.ErrataSolution) -> list[dict[str, Any]]:
    rows = []
    for k in range(12):
        lo, hi = sol.month_bounds[k]
        rows.append({
            "month": k + 1,
            "published_total": sol.published_months[k],
            "new_total": sol.new_months[k],
            "delta": sol.month_deltas[k],
            "changed": sol.month_deltas[k] != 0,
            "reachable_interval": [lo, hi],
            "unit": "t",
        })
    return rows


def _errata_detail(record: dict[str, Any],
                   current_station_version: int | None = None,
                   book_name: str | None = None) -> dict[str, Any]:
    """把持久化勘误单行组装成对外详情（原数/新数/依据版号/状态）。

    ``current_station_version`` 是该勘误单所属站年账面的**现行版号**
    （不是跨站共享的全局自增版本），用于判断所据版是否仍现行。
    """
    months = []
    for k in range(12):
        months.append({
            "month": k + 1,
            "published_total": record["published_months"][k],
            "new_total": record["new_months"][k],
            "delta": record["month_deltas"][k],
            "changed": k in record["changed_months"],
            "unit": "t",
        })
    out = {
        "ok": True,
        "errata_code": record["errata_code"],
        "status": record["status"],
        "station_code": record["station_code"],
        "station_name": book_name,
        "year": record["year"],
        "ledger_version": record["ledger_version"],
        "current_ledger_version": current_station_version,
        "ledger_still_current": (None if current_station_version is None
                                 else current_station_version == record["ledger_version"]),
        "global_ledger_version_at_trial": record["current_version_at_trial"],
        "global_ledger_version_at_confirm": record["current_version_at_confirm"],
        "changed_count": record["changed_count"],
        "total_abs_delta": record["total_abs_delta"],
        "annual_total": record["annual_total"],
        "annual_interval": [record["annual_min"], record["annual_max"]],
        "published_monthly_totals": record["published_months"],
        "new_monthly_totals": record["new_months"],
        "month_deltas": record["month_deltas"],
        "changed_months": [k + 1 for k in record["changed_months"]],
        "months": months,
        "daily_witness": record["daily_values"],
        "created_at": record["created_at"],
        "confirmed_at": record["confirmed_at"],
    }
    return out


# ---------------------------------------------------------------------------
# 试算
# ---------------------------------------------------------------------------

def trial_errata(req: ErrataTrialIn) -> dict[str, Any]:
    published = list(req.published_monthly_totals)
    request_json = req.model_dump_json()

    with db.WRITE_LOCK:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            book = db.fetch_book(conn, req.station_code, req.year)
            if book is None:
                raise ErrataNotFoundError(
                    f"测站 {req.station_code} 的 {req.year} 年账面不存在，"
                    "请先通过 /api/v1/reports 提交首报。",
                    {"station_code": req.station_code, "year": req.year})
            basis_version = book["ledger_version"]
            global_version = db.current_version(conn)
            fingerprint = scheme_hash(req.station_code, req.year,
                                      basis_version, published)

            # 幂等：同方案（含已确认单）重送直接返回原勘误号。
            existing = db.find_errata_by_scheme(
                conn, req.station_code, req.year, basis_version, fingerprint)
            if existing is not None:
                conn.commit()
                detail = _errata_detail(existing, basis_version, book["name"])
                detail.update({
                    "feasible": True,
                    "reused": True,
                    "message": ("同一试算方案已存在，返回原勘误号（不重复建单）；"
                                + ("该勘误单已确认。" if existing["status"] == "confirmed"
                                   else "仍为草稿，可调用确认接口。")),
                })
                return detail

            groups_iv, by_date = _group_book_by_month(book)
            sol = errata_solver.solve_errata(
                groups_iv, published,
                book["annual_total"]["min"], book["annual_total"]["max"])

            if not sol.feasible:
                conn.commit()  # 不落勘误单；只读了账面
                return {
                    "ok": True,
                    "feasible": False,
                    "station_code": req.station_code,
                    "station_name": book["name"],
                    "year": req.year,
                    "ledger_version": basis_version,
                    "current_ledger_version": basis_version,
                    "global_ledger_version": global_version,
                    "published_monthly_totals": published,
                    "reason_code": sol.reason_code,
                    "message": sol.message,
                    "diagnostics": sol.diagnostics,
                }

            # 组装与月表同源的逐日见证（日期来自该年日历，值由月合计分配）。
            dates = year_dates(req.year)
            daily_values = []
            for item, d in zip(sol.daily, dates):
                lo, hi = item["interval"]
                daily_values.append({
                    "date": d.isoformat(),
                    "day_index": len(daily_values) + 1,
                    "interval": [lo, hi],
                    "value": item["value"],
                    "is_missing": bool(by_date[d.isoformat()]["is_missing"]),
                    "unit": "t",
                })

            payload = {
                "published_months": sol.published_months,
                "new_months": sol.new_months,
                "month_deltas": sol.month_deltas,
                "changed_months": sol.changed_month_indexes,
                "daily_values": daily_values,
                "annual_total": sol.annual_total,
                "annual_min": book["annual_total"]["min"],
                "annual_max": book["annual_total"]["max"],
                "changed_count": sol.changed_count,
                "total_abs_delta": sol.total_abs_delta,
            }
            code = _new_errata_code(conn)
            db.insert_errata(
                conn, errata_code=code, station_code=req.station_code,
                year=req.year, ledger_version=basis_version,
                current_version_at_trial=global_version,
                scheme_hash=fingerprint, payload=payload,
                request_json=request_json)
            record = db.fetch_errata(conn, code)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    detail = _errata_detail(record, basis_version, book["name"])
    detail.update({
        "feasible": True,
        "reused": False,
        "objective": {
            "primary": "minimize_changed_month_count",
            "secondary": "minimize_sum_of_absolute_monthly_deltas",
            "changed_month_count": sol.changed_count,
            "sum_abs_delta_tons": sol.total_abs_delta,
        },
        "months": _month_rows(sol),
        "recompute": sol.diagnostics["recompute"],
        "confirm_hint": (
            "试算单已持久化为 draft；请在账面未换版前调用 "
            "POST /api/v1/errata/confirmations 凭勘误号确认。"
            "若期间该站年账面出现新版，确认将返回 409，需按新版重新试算。"),
        "message": sol.message,
    })
    return detail


# ---------------------------------------------------------------------------
# 确认
# ---------------------------------------------------------------------------

def confirm_errata(req: ErrataConfirmIn) -> dict[str, Any]:
    with db.WRITE_LOCK:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            record = db.fetch_errata(conn, req.errata_code)
            if record is None:
                raise ErrataNotFoundError(
                    f"勘误号 {req.errata_code} 不存在，请先调用试算接口。",
                    {"errata_code": req.errata_code})

            book = db.fetch_book(conn, record["station_code"], record["year"])
            if book is None:
                raise ErrataNotFoundError(
                    f"勘误单所据的 {record['station_code']} {record['year']} 年"
                    "账面已不存在，无法确认。",
                    {"errata_code": req.errata_code})
            global_version = db.current_version(conn)
            station_current = book["ledger_version"]

            # 幂等：已确认的同一方案重送，返回原勘误号。
            if record["status"] == "confirmed":
                conn.commit()
                detail = _errata_detail(record, station_current, book["name"])
                detail.update({
                    "reused": True,
                    "already_confirmed": True,
                    "message": "该勘误单此前已确认，重复确认返回原勘误号。",
                })
                return detail

            # 关键规则：只有所据账面仍是该站年现行版才能确认。
            if book["ledger_version"] != record["ledger_version"]:
                conn.commit()  # 保持草稿不动，供查询与对照
                raise LedgerVersionConflictError(
                    f"勘误单 {req.errata_code} 试算时所据账面为第 "
                    f"{record['ledger_version']} 版，该站年现行账面已换至第 "
                    f"{book['ledger_version']} 版；按规则不能依据旧版生成勘误单，"
                    "请用当前已刊月合计对新版重新试算后再确认。",
                    {"errata_code": req.errata_code,
                     "trial_ledger_version": record["ledger_version"],
                     "current_ledger_version": book["ledger_version"],
                     "action": "retry_trial_on_current_ledger"})

            db.mark_errata_confirmed(conn, req.errata_code, global_version)
            confirmed = db.fetch_errata(conn, req.errata_code)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    detail = _errata_detail(confirmed, station_current, book["name"])
    detail.update({
        "reused": False,
        "already_confirmed": False,
        "message": (f"勘误单 {req.errata_code} 已确认：所据第 "
                    f"{record['ledger_version']} 版账面仍为现行版，"
                    f"共改动 {record['changed_count']} 个月份。"),
    })
    return detail


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------

def get_errata(errata_code: str) -> dict[str, Any]:
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        record = db.fetch_errata(conn, errata_code)
        if record is None:
            raise ErrataNotFoundError(
                f"勘误号 {errata_code} 不存在。",
                {"errata_code": errata_code})
        # 现行版号取该勘误单所属站年账面的版本（可能已换版）。
        current_book = db.fetch_book(conn, record["station_code"], record["year"])
        station_current = (current_book["ledger_version"] if current_book else None)
        station = conn.execute(
            "SELECT name FROM stations WHERE station_code=?",
            (record["station_code"],)).fetchone()
        conn.execute("COMMIT")
    finally:
        conn.close()
    return _errata_detail(record, station_current,
                          station["name"] if station else record["station_code"])


def list_errata(station_code: str | None, year: int | None, limit: int) -> dict[str, Any]:
    conn = db.connect()
    try:
        conn.execute("BEGIN")
        items = db.list_errata(conn, station_code, year,
                               min(max(limit, 1), 200))
        conn.execute("COMMIT")
    finally:
        conn.close()
    # 列表只回摘要，逐日见证走详情接口。
    summary = [{
        "errata_code": r["errata_code"],
        "station_code": r["station_code"],
        "year": r["year"],
        "status": r["status"],
        "ledger_version": r["ledger_version"],
        "changed_count": r["changed_count"],
        "total_abs_delta": r["total_abs_delta"],
        "annual_total": r["annual_total"],
        "changed_months": [k + 1 for k in r["changed_months"]],
        "created_at": r["created_at"],
        "confirmed_at": r["confirmed_at"],
    } for r in items]
    return {"ok": True, "errata": summary, "count": len(summary)}
