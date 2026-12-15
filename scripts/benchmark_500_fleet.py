#!/usr/bin/env python3
"""500-vehicle load benchmark measuring worker, Monthly SQL report, and Excel export latencies.

Targets:
  - 5-min incremental trip/mileage worker across 500 vehicles: < 15.0s
  - Monthly report SQL rollup across 500 vehicles x 30 days:   <  2.0s
  - 500-row Excel (.xlsx) export generation:                   <  3.0s

Runs inside a rolled-back transaction so development data remains untouched.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.database import SessionLocal  # noqa: E402
from backend.app.engine.trip_detector import run_trip_worker_once  # noqa: E402
from backend.app.models import (  # noqa: E402
    CompletedTrip,
    DailyVehicleStat,
    RouteAssignment,
    TripSource,
    Vehicle,
    VehicleTripState,
)
from backend.app.services.exporters import export_summary_to_xlsx  # noqa: E402
from backend.app.services.reporting import PeriodType, get_fleet_report_summary  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
KMH_TO_KNOTS = 1.0 / 1.852


def run_benchmark(num_vehicles: int = 500) -> dict[str, float]:
    """Execute the 500-vehicle benchmark inside a rolled-back database transaction."""
    with SessionLocal() as session:
        try:
            t_setup0 = time.perf_counter()
            # Ensure clean benchmark geofences
            gf_rows = session.execute(
                text(
                    """
                    INSERT INTO fleet.geofences (name, zone_type, geometry, center_lat, center_lon, radius_meters, active)
                    VALUES
                      ('Bench Start', 'START', ST_Buffer(ST_SetSRID(ST_MakePoint(75.70, 17.90), 4326)::geography, 150)::geography, 17.90, 75.70, 150, true),
                      ('Bench End', 'END', ST_Buffer(ST_SetSRID(ST_MakePoint(75.75, 17.92), 4326)::geography, 200)::geography, 17.92, 75.75, 200, true)
                    RETURNING id
                    """
                )
            ).all()
            start_gf_id, end_gf_id = int(gf_rows[0].id), int(gf_rows[1].id)

            # Create 500 Traccar devices in one batch
            dev_rows = session.execute(
                text(
                    """
                    INSERT INTO public.tc_devices (name, uniqueid, attributes, disabled)
                    SELECT
                        'MH-13-BN-' || lpad(i::text, 4, '0'),
                        '99887766' || lpad(i::text, 7, '0'),
                        '{}',
                        false
                    FROM generate_series(1, :n) AS s(i)
                    RETURNING id, name, uniqueid
                    """
                ),
                {"n": num_vehicles},
            ).all()

            vehicles = [
                Vehicle(
                    vehicle_number=str(r.name),
                    traccar_device_id=int(r.id),
                    imei=str(r.uniqueid),
                    capacity_liters=12000,
                    active=True,
                )
                for r in dev_rows
            ]
            session.add_all(vehicles)
            session.flush()

            month_start = date(2026, 11, 1)
            session.add_all(
                [
                    RouteAssignment(
                        vehicle_id=v.id,
                        start_geofence_id=start_gf_id,
                        end_geofence_id=end_gf_id,
                        expected_trips_per_day=3,
                        effective_from=month_start,
                        effective_to=None,
                    )
                    for v in vehicles
                ]
            )

            # Seed existing watermark 5 minutes ago so run_trip_worker_once runs an incremental pass
            now_utc = datetime.now(timezone.utc)
            prev_utc = now_utc - timedelta(minutes=6)
            session.add_all(
                [
                    VehicleTripState(
                        vehicle_id=v.id,
                        last_position_id=0,
                        last_device_time=prev_utc,
                    )
                    for v in vehicles
                ]
            )

            # Seed 30 days of historical daily stats + 2 trips/day for Monthly SQL benchmark
            v_ids = [v.id for v in vehicles]
            session.execute(
                text(
                    """
                    INSERT INTO fleet.daily_vehicle_stats (vehicle_id, stat_date, distance_km, gps_points_count, offline_gaps_count)
                    SELECT v_id, d::date, 45.50, 120, 0
                    FROM unnest(CAST(:v_ids AS int[])) AS v_id
                    CROSS JOIN generate_series(CAST('2026-11-01' AS date), CAST('2026-11-30' AS date), INTERVAL '1 day') AS d
                    """
                ),
                {"v_ids": v_ids},
            )
            session.execute(
                text(
                    """
                    INSERT INTO fleet.completed_trips (
                        vehicle_id, start_geofence_id, end_geofence_id, trip_date,
                        start_enter_time, start_exit_time, end_enter_time, end_exit_time,
                        distance_km, source
                    )
                    SELECT
                        v_id, :sgf, :egf, d::date,
                        d + TIME '08:00', d + TIME '08:15', d + TIME '08:40', d + TIME '08:55',
                        12.50, 'GPS'
                    FROM unnest(CAST(:v_ids AS int[])) AS v_id
                    CROSS JOIN generate_series(CAST('2026-11-01' AS date), CAST('2026-11-30' AS date), INTERVAL '1 day') AS d
                    CROSS JOIN generate_series(1, 2) AS t(n)
                    """
                ),
                {"v_ids": v_ids, "sgf": start_gf_id, "egf": end_gf_id},
            )

            # Insert 5 minutes of incremental GPS pings across all 500 vehicles (10 pings each = 5,000 pings)
            dev_ids = [int(r.id) for r in dev_rows]
            t_base_naive = (now_utc - timedelta(minutes=5)).replace(tzinfo=None)
            session.execute(
                text(
                    """
                    INSERT INTO public.tc_positions (
                        protocol, deviceid, servertime, devicetime, fixtime,
                        valid, latitude, longitude, altitude, speed, course,
                        attributes, accuracy
                    )
                    SELECT
                        'osmand',
                        dev_id,
                        :t0 + (step * INTERVAL '30 seconds'),
                        :t0 + (step * INTERVAL '30 seconds'),
                        :t0 + (step * INTERVAL '30 seconds'),
                        true,
                        17.90 + (step * 0.002),
                        75.70 + (step * 0.002),
                        550.0,
                        18.0,
                        45.0,
                        '{"ignition": true}',
                        5.0
                    FROM unnest(CAST(:dev_ids AS int[])) AS dev_id
                    CROSS JOIN generate_series(0, 9) AS step
                    """
                ),
                {"dev_ids": dev_ids, "t0": t_base_naive},
            )
            session.flush()
            setup_s = time.perf_counter() - t_setup0

            # 1. Benchmark 5-min incremental worker across 500+ vehicles
            t_w0 = time.perf_counter()
            worker_summary = run_trip_worker_once(session)
            worker_s = time.perf_counter() - t_w0

            # 2. Benchmark Monthly report SQL query across 500+ vehicles x 30 days
            t_r0 = time.perf_counter()
            monthly = get_fleet_report_summary(
                session,
                period_type=PeriodType.MONTHLY,
                start_date=date(2026, 11, 1),
            )
            monthly_sql_s = time.perf_counter() - t_r0

            # 3. Benchmark 500-row Excel (.xlsx) export
            t_x0 = time.perf_counter()
            xlsx_bytes = export_summary_to_xlsx(monthly)
            excel_s = time.perf_counter() - t_x0

            print("=== 500-Fleet Load Benchmark Results ===")
            print(f"Fixture setup (500 vehicles, 30d history, 5k pings): {setup_s:.3f}s")
            print(
                f"1) 5-min Incremental Worker ({worker_summary['vehicles_processed']} vehicles): "
                f"{worker_s:.3f}s (target < 15.0s)"
            )
            print(
                f"2) Monthly Report SQL ({len(monthly.rows)} rows): "
                f"{monthly_sql_s:.3f}s (target < 2.0s)"
            )
            print(
                f"3) 500-Row Excel Export ({len(xlsx_bytes)} bytes): "
                f"{excel_s:.3f}s (target < 3.0s)"
            )

            return {
                "worker_seconds": worker_s,
                "monthly_sql_seconds": monthly_sql_s,
                "excel_export_seconds": excel_s,
                "report_rows": float(len(monthly.rows)),
            }
        finally:
            session.rollback()


def main() -> int:
    metrics = run_benchmark(500)
    assert metrics["worker_seconds"] < 15.0, f"Worker exceeded 15s: {metrics['worker_seconds']:.3f}s"
    assert metrics["monthly_sql_seconds"] < 2.0, f"Monthly SQL exceeded 2s: {metrics['monthly_sql_seconds']:.3f}s"
    assert metrics["excel_export_seconds"] < 3.0, f"Excel export exceeded 3s: {metrics['excel_export_seconds']:.3f}s"
    print("ALL BENCHMARK TARGETS PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
