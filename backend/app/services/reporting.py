"""Parameterized PostgreSQL reporting service with Daily/Weekly/Monthly reconciliation."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.orm import Session

IST = ZoneInfo("Asia/Kolkata")


class PeriodType(str, Enum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    CUSTOM = "custom"


@dataclass(slots=True)
class ReportRow:
    """Single row of the fleet performance report grouped by vehicle and route segment."""

    vehicle_id: int
    vehicle_number: str
    start_location: str
    end_location: str
    trips_expected: int
    trips_completed: int
    distance_travelled_km: float
    completion_pct: float
    manual_override_count: int


@dataclass(slots=True)
class ReportSummary:
    """Complete report payload with period bounds and summary totals."""

    period_type: PeriodType
    start_date: date
    end_date: date
    generated_at_ist: str
    rows: list[ReportRow]
    total_trips_expected: int
    total_trips_completed: int
    total_distance_km: float
    total_manual_overrides: int
    overall_completion_pct: float


def resolve_period_dates(
    period_type: PeriodType,
    start_date: date | None,
    end_date: date | None,
) -> tuple[date, date]:
    """Normalize period_type and optional dates into inclusive IST date bounds."""
    today_ist = datetime.now(IST).date()
    s = start_date or today_ist

    if end_date is not None:
        if end_date < s:
            raise ValueError("end_date must be >= start_date")
        return s, end_date

    if period_type == PeriodType.DAILY:
        return s, s
    if period_type == PeriodType.WEEKLY:
        return s, s + timedelta(days=6)
    if period_type == PeriodType.MONTHLY:
        last_day = calendar.monthrange(s.year, s.month)[1]
        return date(s.year, s.month, 1), date(s.year, s.month, last_day)
    return s, s


def get_fleet_report_summary(
    session: Session,
    *,
    period_type: PeriodType = PeriodType.DAILY,
    start_date: date | None = None,
    end_date: date | None = None,
    vehicle_number: str | None = None,
    only_underperforming: bool = False,
) -> ReportSummary:
    """Query PostgreSQL generate_series rollup grouped by (vehicle, start_location, end_location).

    Daily, Weekly, and Monthly totals strictly reconcile across mid-period route changes.
    """
    resolved_start, resolved_end = resolve_period_dates(period_type, start_date, end_date)

    vehicle_filter = ""
    params: dict[str, object] = {
        "start_date": resolved_start,
        "end_date": resolved_end,
    }
    if vehicle_number and vehicle_number.strip():
        vehicle_filter = "AND UPPER(v.vehicle_number) LIKE UPPER(:vehicle_filter)"
        params["vehicle_filter"] = f"%{vehicle_number.strip()}%"

    having_filter = "HAVING SUM(ds.trips_completed) < SUM(ds.trips_expected)" if only_underperforming else ""

    sql = text(
        f"""
        WITH date_spine AS (
            SELECT gs::date AS day_date
            FROM generate_series(
                CAST(:start_date AS date),
                CAST(:end_date AS date),
                INTERVAL '1 day'
            ) AS gs
        ),
        active_vehicles AS (
            SELECT v.id, v.vehicle_number
            FROM fleet.vehicles v
            WHERE v.active = true
            {vehicle_filter}
        ),
        filtered_vehicles AS (
            SELECT v.id, v.vehicle_number
            FROM fleet.vehicles v
            WHERE 1=1
            {vehicle_filter}
        ),
        daily_expected AS (
            SELECT
                av.id AS vehicle_id,
                av.vehicle_number,
                ds.day_date,
                ra.start_geofence_id,
                ra.end_geofence_id,
                ra.expected_trips_per_day AS trips_expected
            FROM active_vehicles av
            CROSS JOIN date_spine ds
            JOIN fleet.route_assignments ra
              ON ra.vehicle_id = av.id
             AND ra.effective_from <= ds.day_date
             AND (ra.effective_to IS NULL OR ra.effective_to >= ds.day_date)
        ),
        daily_trips AS (
            SELECT
                ct.vehicle_id,
                fv.vehicle_number,
                ct.trip_date AS day_date,
                ct.start_geofence_id,
                ct.end_geofence_id,
                COUNT(*)::int AS trips_completed,
                COUNT(*) FILTER (WHERE ct.source = 'MANUAL_OVERRIDE')::int AS manual_override_count,
                COALESCE(SUM(ct.distance_km) FILTER (WHERE ct.source = 'MANUAL_OVERRIDE'), 0)::numeric(10, 2) AS override_distance_km
            FROM fleet.completed_trips ct
            JOIN filtered_vehicles fv ON fv.id = ct.vehicle_id
            WHERE ct.trip_date BETWEEN :start_date AND :end_date
            GROUP BY ct.vehicle_id, fv.vehicle_number, ct.trip_date, ct.start_geofence_id, ct.end_geofence_id
        ),
        combined_daily AS (
            SELECT
                COALESCE(de.vehicle_id, dt.vehicle_id) AS vehicle_id,
                COALESCE(de.vehicle_number, dt.vehicle_number) AS vehicle_number,
                COALESCE(de.day_date, dt.day_date) AS day_date,
                COALESCE(de.start_geofence_id, dt.start_geofence_id) AS start_geofence_id,
                COALESCE(de.end_geofence_id, dt.end_geofence_id) AS end_geofence_id,
                COALESCE(de.trips_expected, 0)::int AS trips_expected,
                COALESCE(dt.trips_completed, 0)::int AS trips_completed,
                COALESCE(dt.manual_override_count, 0)::int AS manual_override_count,
                COALESCE(dt.override_distance_km, 0)::numeric(10, 2) AS override_distance_km,
                (de.vehicle_id IS NOT NULL) AS is_assigned_route,
                ROW_NUMBER() OVER (
                    PARTITION BY COALESCE(de.vehicle_id, dt.vehicle_id), COALESCE(de.day_date, dt.day_date)
                    ORDER BY (de.vehicle_id IS NOT NULL) DESC, COALESCE(dt.trips_completed, 0) DESC,
                             COALESCE(de.start_geofence_id, dt.start_geofence_id) ASC
                ) AS day_rank
            FROM daily_expected de
            FULL OUTER JOIN daily_trips dt
              ON dt.vehicle_id = de.vehicle_id
             AND dt.day_date = de.day_date
             AND dt.start_geofence_id = de.start_geofence_id
             AND dt.end_geofence_id = de.end_geofence_id
        ),
        daily_stats_joined AS (
            SELECT
                cd.vehicle_id,
                cd.vehicle_number,
                cd.start_geofence_id,
                cd.end_geofence_id,
                cd.trips_expected,
                cd.trips_completed,
                cd.manual_override_count,
                (
                    CASE
                        WHEN cd.day_rank = 1 THEN COALESCE(dvs.distance_km, 0)
                        ELSE 0
                    END
                    + cd.override_distance_km
                )::numeric(10, 2) AS distance_km
            FROM combined_daily cd
            LEFT JOIN fleet.daily_vehicle_stats dvs
              ON dvs.vehicle_id = cd.vehicle_id
             AND dvs.stat_date = cd.day_date
        )
        SELECT
            ds.vehicle_id,
            ds.vehicle_number,
            sg.name AS start_location,
            eg.name AS end_location,
            SUM(ds.trips_expected)::int AS trips_expected,
            SUM(ds.trips_completed)::int AS trips_completed,
            SUM(ds.distance_km)::numeric(10, 2) AS distance_travelled_km,
            SUM(ds.manual_override_count)::int AS manual_override_count
        FROM daily_stats_joined ds
        JOIN fleet.geofences sg ON sg.id = ds.start_geofence_id
        JOIN fleet.geofences eg ON eg.id = ds.end_geofence_id
        GROUP BY ds.vehicle_id, ds.vehicle_number, sg.name, eg.name
        {having_filter}
        ORDER BY ds.vehicle_number ASC, sg.name ASC, eg.name ASC
        """
    )

    records = session.execute(sql, params).all()
    rows: list[ReportRow] = []
    tot_exp = 0
    tot_comp = 0
    tot_dist = 0.0
    tot_ov = 0

    for r in records:
        exp = int(r.trips_expected)
        comp = int(r.trips_completed)
        dist = float(r.distance_travelled_km)
        ov = int(r.manual_override_count)
        pct = round((comp / exp) * 100.0, 1) if exp > 0 else (100.0 if comp > 0 else 0.0)
        rows.append(
            ReportRow(
                vehicle_id=int(r.vehicle_id),
                vehicle_number=str(r.vehicle_number),
                start_location=str(r.start_location),
                end_location=str(r.end_location),
                trips_expected=exp,
                trips_completed=comp,
                distance_travelled_km=round(dist, 2),
                completion_pct=pct,
                manual_override_count=ov,
            )
        )
        tot_exp += exp
        tot_comp += comp
        tot_dist += dist
        tot_ov += ov

    overall_pct = round((tot_comp / tot_exp) * 100.0, 1) if tot_exp > 0 else 0.0
    return ReportSummary(
        period_type=period_type,
        start_date=resolved_start,
        end_date=resolved_end,
        generated_at_ist=datetime.now(IST).isoformat(),
        rows=rows,
        total_trips_expected=tot_exp,
        total_trips_completed=tot_comp,
        total_distance_km=round(tot_dist, 2),
        total_manual_overrides=tot_ov,
        overall_completion_pct=overall_pct,
    )
