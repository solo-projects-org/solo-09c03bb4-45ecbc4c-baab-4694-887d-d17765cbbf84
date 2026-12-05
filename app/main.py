"""FastAPI 应用：泥沙公报主输沙期核对接口。

启动（本地试跑）：
    DB_PATH=./data/sediment.db python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
容器内由 Dockerfile 的 CMD 先播种再启动；Docker Compose 见仓库根目录。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import db, errata_service, seed, service
from .config import API_PREFIX, SERVICE_TITLE, SERVICE_VERSION
from .schemas import (CorrectionIn, ErrataConfirmIn, ErrataTrialIn, ReportIn,
                      VerifyIn)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动即确保表结构与试跑种子账面就绪；种子幂等，已有数据不会被覆盖。
    db.init_db()
    seeded = seed.ensure_seed()
    app.state.seeded = seeded
    yield


app = FastAPI(
    title=SERVICE_TITLE,
    version=SERVICE_VERSION,
    description=(
        "按测站与自然年管理逐日输沙量整吨闭区间和独立复核年总量区间；"
        "填入拟写起止日，核对同一套日量能否满足日区间、年总量区间以及 "
        "5%/95% 累计首次跨越条件，并返回可复算的完整日量。"
    ),
    lifespan=lifespan,
)


@app.exception_handler(service.ServiceError)
async def service_error_handler(request: Request, exc: service.ServiceError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"ok": False, "error": exc.error_code,
                 "message": exc.message, "details": exc.details},
    )


@app.exception_handler(errata_service.ErrataError)
async def errata_error_handler(request: Request, exc: errata_service.ErrataError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"ok": False, "error": exc.error_code,
                 "message": exc.message, "details": exc.details},
    )


@app.get("/", tags=["meta"])
def root() -> dict[str, Any]:
    return {
        "service": SERVICE_TITLE,
        "version": SERVICE_VERSION,
        "api_prefix": API_PREFIX,
        "docs": "/docs",
        "endpoints": [
            "GET  /healthz",
            f"GET  {API_PREFIX}/stations",
            f"GET  {API_PREFIX}/ledger/{{station_code}}/{{year}}",
            f"POST {API_PREFIX}/reports",
            f"POST {API_PREFIX}/corrections",
            f"POST {API_PREFIX}/verify-main-period",
            f"GET  {API_PREFIX}/versions",
            f"POST {API_PREFIX}/errata/trials",
            f"POST {API_PREFIX}/errata/confirmations",
            f"GET  {API_PREFIX}/errata/{{errata_code}}",
            f"GET  {API_PREFIX}/errata",
        ],
    }


@app.get("/healthz", tags=["meta"])
def healthz() -> dict[str, Any]:
    return service.health()


@app.get(f"{API_PREFIX}/stations", tags=["ledger"])
def get_stations() -> dict[str, Any]:
    return service.list_stations()


@app.get(f"{API_PREFIX}/ledger/{{station_code}}/{{year}}", tags=["ledger"])
def get_ledger(station_code: str, year: int) -> dict[str, Any]:
    return {"ok": True, "book": service.read_book(station_code, year)}


@app.get(f"{API_PREFIX}/versions", tags=["ledger"])
def get_versions(station_code: str | None = None, year: int | None = None,
                 limit: int = 50) -> dict[str, Any]:
    return service.list_versions(station_code, year, min(max(limit, 1), 200))


@app.post(f"{API_PREFIX}/reports", status_code=201, tags=["write"])
def post_report(req: ReportIn) -> dict[str, Any]:
    return service.submit_report(req)


@app.post(f"{API_PREFIX}/corrections", tags=["write"])
def post_correction(req: CorrectionIn) -> dict[str, Any]:
    return service.apply_correction(req)


@app.post(f"{API_PREFIX}/verify-main-period", tags=["verify"])
def post_verify(req: VerifyIn) -> dict[str, Any]:
    return service.verify_period(req)


# ---------------------------------------------------------------------------
# 月合计勘误：试算 / 确认 / 查询
# ---------------------------------------------------------------------------

@app.post(f"{API_PREFIX}/errata/trials", tags=["errata"])
def post_errata_trial(req: ErrataTrialIn) -> JSONResponse:
    # 新建草稿 201；同方案复用或试算不可行（一种核对结论）为 200。
    result = errata_service.trial_errata(req)
    status = 200 if (result.get("reused") or result.get("feasible") is False) else 201
    return JSONResponse(status_code=status, content=result)


@app.post(f"{API_PREFIX}/errata/confirmations", tags=["errata"])
def post_errata_confirm(req: ErrataConfirmIn) -> dict[str, Any]:
    return errata_service.confirm_errata(req)


@app.get(f"{API_PREFIX}/errata", tags=["errata"])
def get_errata_list(station_code: str | None = None, year: int | None = None,
                    limit: int = 50) -> dict[str, Any]:
    return errata_service.list_errata(station_code, year, limit)


@app.get(f"{API_PREFIX}/errata/{{errata_code}}", tags=["errata"])
def get_errata_detail(errata_code: str) -> dict[str, Any]:
    return errata_service.get_errata(errata_code)
