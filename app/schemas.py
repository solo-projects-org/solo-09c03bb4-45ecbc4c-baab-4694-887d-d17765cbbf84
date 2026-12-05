"""Pydantic 请求/响应模型：所有吨值均为严格整数，拒绝小数与布尔冒充。"""
from __future__ import annotations

from datetime import date
from typing import Annotated

from pydantic import BaseModel, Field, StrictInt, model_validator

NonNegInt = Annotated[int, Field(ge=0)]
PositiveInt = Annotated[int, Field(ge=1)]


class IntervalIn(BaseModel):
    """整吨闭区间 [min, max]，min/max 都是整数吨。"""

    min: StrictInt
    max: StrictInt

    @model_validator(mode="after")
    def _check_order(self) -> "IntervalIn":
        if isinstance(self.min, bool) or isinstance(self.max, bool):
            raise ValueError("吨值必须是整数，不能是布尔值")
        if self.min < 0:
            raise ValueError("区间下限不能为负")
        if self.max < self.min:
            raise ValueError("区间上限不能小于下限")
        return self


class AnnualIntervalIn(IntervalIn):
    """复核年总量区间：下限为正。"""

    min: StrictInt = Field(ge=1)
    max: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def _check_positive(self) -> "AnnualIntervalIn":
        if self.min <= 0:
            raise ValueError("年总量区间下限必须为正整数")
        if self.max < self.min:
            raise ValueError("年总量区间上限不能小于下限")
        return self


class DailyReportItemIn(IntervalIn):
    """首报中的某一天：日期必须属于所报自然年。"""

    date: date
    is_missing: bool = False


class CorrectionDailyItemIn(IntervalIn):
    """更正批次中的某一天；is_missing 缺省表示保持原标记不变。"""

    date: date
    is_missing: bool | None = None


class ReportIn(BaseModel):
    """首报：按测站 + 自然年列全全年日期（缺测日也要给范围）。"""

    station_code: str = Field(min_length=1, max_length=32,
                              pattern=r"^[A-Za-z0-9_\-]+$")
    name: str = Field(min_length=1, max_length=64)
    region: str | None = Field(default=None, max_length=64)
    year: StrictInt = Field(ge=1900, le=2100)
    annual_total: AnnualIntervalIn
    daily: list[DailyReportItemIn] = Field(min_length=355, max_length=367)


class CorrectionIn(BaseModel):
    """同批更正：可同时更正年总量区间与若干逐日区间；至少改一项。"""

    station_code: str = Field(min_length=1, max_length=32,
                              pattern=r"^[A-Za-z0-9_\-]+$")
    year: StrictInt = Field(ge=1900, le=2100)
    note: str | None = Field(default=None, max_length=200)
    annual_total: AnnualIntervalIn | None = None
    daily: list[CorrectionDailyItemIn] | None = Field(default=None, max_length=366)

    @model_validator(mode="after")
    def _at_least_one_change(self) -> "CorrectionIn":
        if self.annual_total is None and not self.daily:
            raise ValueError("更正批次至少要包含 annual_total 或一条 daily 更正")
        return self


class VerifyIn(BaseModel):
    """主输沙期核对：填入拟写的起止日（ISO 日期）。"""

    station_code: str = Field(min_length=1, max_length=32)
    year: StrictInt = Field(ge=1900, le=2100)
    start_date: date
    end_date: date


class ErrataTrialIn(BaseModel):
    """月合计勘误试算：测站 + 自然年 + 已刊的 12 个整吨月合计（1~12 月顺序）。"""

    station_code: str = Field(min_length=1, max_length=32,
                              pattern=r"^[A-Za-z0-9_\-]+$")
    year: StrictInt = Field(ge=1900, le=2100)
    published_monthly_totals: list[StrictInt] = Field(min_length=12, max_length=12)

    @model_validator(mode="after")
    def _check_monthly_totals(self) -> "ErrataTrialIn":
        vals = self.published_monthly_totals
        if any(isinstance(v, bool) for v in vals):
            raise ValueError("月合计必须是整数，不能是布尔值")
        if any(v < 0 for v in vals):
            raise ValueError("已刊月合计不能为负整吨")
        return self


class ErrataConfirmIn(BaseModel):
    """勘误确认：凭试算返回的勘误号确认；确认时再校验所据账面是否仍为现行版。"""

    errata_code: str = Field(min_length=4, max_length=40,
                             pattern=r"^[A-Za-z0-9_\-]+$")
