"""Reporting API endpoints (/api/reports/summary, /export/xlsx, /export/pdf)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..services.exporters import export_summary_to_pdf, export_summary_to_xlsx
from ..services.reporting import PeriodType, get_fleet_report_summary
from .deps import get_current_user

router = APIRouter(prefix="/api/reports", tags=["reports"])


class ReportRowOut(BaseModel):
    vehicle_id: int
    vehicle_number: str
    start_location: str
    end_location: str
    trips_expected: int
    trips_completed: int
    distance_travelled_km: float
    completion_pct: float
    manual_override_count: int


class ReportSummaryOut(BaseModel):
    period_type: PeriodType
    start_date: date
    end_date: date
    generated_at_ist: str
    rows: list[ReportRowOut]
    total_trips_expected: int
    total_trips_completed: int
    total_distance_km: float
    total_manual_overrides: int
    overall_completion_pct: float


@router.get("/summary", response_model=ReportSummaryOut)
def get_report_summary(
    period_type: PeriodType = Query(default=PeriodType.DAILY),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    vehicle_number: str | None = Query(default=None),
    only_underperforming: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> ReportSummaryOut:
    """Return Daily, Weekly, Monthly, or Custom fleet trip/mileage rollup."""
    try:
        summary = get_fleet_report_summary(
            db,
            period_type=period_type,
            start_date=start_date,
            end_date=end_date,
            vehicle_number=vehicle_number,
            only_underperforming=only_underperforming,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return ReportSummaryOut(
        period_type=summary.period_type,
        start_date=summary.start_date,
        end_date=summary.end_date,
        generated_at_ist=summary.generated_at_ist,
        rows=[
            ReportRowOut(
                vehicle_id=r.vehicle_id,
                vehicle_number=r.vehicle_number,
                start_location=r.start_location,
                end_location=r.end_location,
                trips_expected=r.trips_expected,
                trips_completed=r.trips_completed,
                distance_travelled_km=r.distance_travelled_km,
                completion_pct=r.completion_pct,
                manual_override_count=r.manual_override_count,
            )
            for r in summary.rows
        ],
        total_trips_expected=summary.total_trips_expected,
        total_trips_completed=summary.total_trips_completed,
        total_distance_km=summary.total_distance_km,
        total_manual_overrides=summary.total_manual_overrides,
        overall_completion_pct=summary.overall_completion_pct,
    )


@router.get("/export/xlsx")
def export_report_xlsx(
    period_type: PeriodType = Query(default=PeriodType.DAILY),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    vehicle_number: str | None = Query(default=None),
    only_underperforming: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> Response:
    """Export fleet performance report as a formatted Excel (.xlsx) workbook."""
    try:
        summary = get_fleet_report_summary(
            db,
            period_type=period_type,
            start_date=start_date,
            end_date=end_date,
            vehicle_number=vehicle_number,
            only_underperforming=only_underperforming,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    payload = export_summary_to_xlsx(summary)
    filename = f"tanker_report_{summary.period_type.value}_{summary.start_date}_{summary.end_date}.xlsx"
    return Response(
        content=payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/pdf")
def export_report_pdf(
    period_type: PeriodType = Query(default=PeriodType.DAILY),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    vehicle_number: str | None = Query(default=None),
    only_underperforming: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> Response:
    """Export fleet performance report as a landscape A4 PDF."""
    try:
        summary = get_fleet_report_summary(
            db,
            period_type=period_type,
            start_date=start_date,
            end_date=end_date,
            vehicle_number=vehicle_number,
            only_underperforming=only_underperforming,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    payload = export_summary_to_pdf(summary)
    filename = f"tanker_report_{summary.period_type.value}_{summary.start_date}_{summary.end_date}.pdf"
    return Response(
        content=payload,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
