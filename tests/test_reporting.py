"""Tests for Daily/Weekly/Monthly report rollup and mid-period route reconciliation."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Generator
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.database import engine, get_db
from backend.app.main import create_app
from backend.app.models import (
    CompletedTrip,
    DailyVehicleStat,
    ManualOverride,
    RouteAssignment,
    TripSource,
    Vehicle,
)
from backend.app.services.reporting import PeriodType, get_fleet_report_summary

IST = ZoneInfo("Asia/Kolkata")


@pytest.fixture()
def report_db() -> Generator[tuple[TestClient, Session], None, None]:
    connection = engine.connect()
    outer_tx = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    app = create_app()
    app.dependency_overrides[get_db] = lambda: session
    try:
        with TestClient(app) as client:
            yield client, session
    finally:
        app.dependency_overrides.clear()
        session.close()
        outer_tx.rollback()
        connection.close()


def test_daily_weekly_monthly_reconciliation_across_route_change(
    report_db: tuple[TestClient, Session],
) -> None:
    """Weekly & Monthly totals per (vehicle, start, end) strictly equal sum of Daily rows."""
    client, session = report_db

    # Isolate from pre-existing dev vehicles so totals reflect our test scenario cleanly
    session.execute(text("UPDATE fleet.vehicles SET active = false"))

    gf_rows = session.execute(
        text(
            """
            INSERT INTO fleet.geofences (name, zone_type, geometry, center_lat, center_lon, radius_meters, active)
            VALUES
              ('Rpt Start A', 'START', ST_Buffer(ST_SetSRID(ST_MakePoint(75.50, 17.70), 4326)::geography, 150)::geography, 17.70, 75.50, 150, true),
              ('Rpt End 1', 'END', ST_Buffer(ST_SetSRID(ST_MakePoint(75.55, 17.72), 4326)::geography, 200)::geography, 17.72, 75.55, 200, true),
              ('Rpt End 2', 'END', ST_Buffer(ST_SetSRID(ST_MakePoint(75.58, 17.74), 4326)::geography, 200)::geography, 17.74, 75.58, 200, true)
            RETURNING id, name
            """
        )
    ).all()
    gf = {r.name: int(r.id) for r in gf_rows}

    v1 = Vehicle(
        vehicle_number="MH-13-RPT-0001",
        traccar_device_id=None,
        imei="777000111222331",
        capacity_liters=10000,
        active=True,
    )
    v2 = Vehicle(
        vehicle_number="MH-13-RPT-0002",
        traccar_device_id=None,
        imei="777000111222332",
        capacity_liters=12000,
        active=True,
    )
    session.add_all([v1, v2])
    session.flush()

    # v1 changes route mid-week: Dec 01..Dec 03 -> Rpt End 1 (exp 2/day), Dec 04..Dec 07 -> Rpt End 2 (exp 3/day)
    session.add_all(
        [
            RouteAssignment(
                vehicle_id=v1.id,
                start_geofence_id=gf["Rpt Start A"],
                end_geofence_id=gf["Rpt End 1"],
                expected_trips_per_day=2,
                effective_from=date(2026, 12, 1),
                effective_to=date(2026, 12, 3),
            ),
            RouteAssignment(
                vehicle_id=v1.id,
                start_geofence_id=gf["Rpt Start A"],
                end_geofence_id=gf["Rpt End 2"],
                expected_trips_per_day=3,
                effective_from=date(2026, 12, 4),
                effective_to=None,
            ),
            # v2 stays on Rpt End 1 (exp 2/day) but completes 0 trips on Dec 01..07 (underperforming)
            RouteAssignment(
                vehicle_id=v2.id,
                start_geofence_id=gf["Rpt Start A"],
                end_geofence_id=gf["Rpt End 1"],
                expected_trips_per_day=2,
                effective_from=date(2026, 12, 1),
                effective_to=None,
            ),
        ]
    )
    session.flush()

    # Seed GPS trips and daily distance for v1 across Dec 01..07
    for day_offset in range(7):
        d = date(2026, 12, 1) + timedelta(days=day_offset)
        is_first_route = d <= date(2026, 12, 3)
        end_id = gf["Rpt End 1"] if is_first_route else gf["Rpt End 2"]
        trips_today = 2 if is_first_route else 3
        dist_today = Decimal("24.50") if is_first_route else Decimal("36.75")

        session.add(
            DailyVehicleStat(
                vehicle_id=v1.id,
                stat_date=d,
                distance_km=dist_today,
                gps_points_count=100,
                offline_gaps_count=0,
            )
        )
        t_ref = datetime(d.year, d.month, d.day, 10, 0, tzinfo=IST)
        for _ in range(trips_today):
            session.add(
                CompletedTrip(
                    vehicle_id=v1.id,
                    start_geofence_id=gf["Rpt Start A"],
                    end_geofence_id=end_id,
                    trip_date=d,
                    start_enter_time=t_ref,
                    start_exit_time=t_ref,
                    end_enter_time=t_ref,
                    end_exit_time=t_ref,
                    distance_km=Decimal("12.00"),
                    source=TripSource.GPS,
                )
            )

    # Add 1 manual override for v2 on Dec 02 (+1 trip, +10.00 km)
    ov = ManualOverride(
        vehicle_id=v2.id,
        trip_date=date(2026, 12, 2),
        start_geofence_id=gf["Rpt Start A"],
        end_geofence_id=gf["Rpt End 1"],
        trips_delta=1,
        distance_km=Decimal("10.00"),
        operator_name="admin",
        reason="Test reconciliation override",
    )
    session.add(ov)
    session.flush()
    t_ov = datetime(2026, 12, 2, 12, 0, tzinfo=IST)
    session.add(
        CompletedTrip(
            vehicle_id=v2.id,
            start_geofence_id=gf["Rpt Start A"],
            end_geofence_id=gf["Rpt End 1"],
            trip_date=date(2026, 12, 2),
            start_enter_time=t_ov,
            start_exit_time=t_ov,
            end_enter_time=t_ov,
            end_exit_time=t_ov,
            distance_km=Decimal("10.00"),
            source=TripSource.MANUAL_OVERRIDE,
            override_id=ov.id,
        )
    )
    session.flush()

    # Sum 7 Daily reports for Dec 01..Dec 07
    daily_agg: dict[tuple[str, str, str], dict[str, float]] = defaultdict(
        lambda: {"exp": 0, "comp": 0, "dist": 0.0, "ov": 0}
    )
    for day_offset in range(7):
        d = date(2026, 12, 1) + timedelta(days=day_offset)
        daily = get_fleet_report_summary(session, period_type=PeriodType.DAILY, start_date=d)
        for row in daily.rows:
            key = (row.vehicle_number, row.start_location, row.end_location)
            daily_agg[key]["exp"] += row.trips_expected
            daily_agg[key]["comp"] += row.trips_completed
            daily_agg[key]["dist"] = round(daily_agg[key]["dist"] + row.distance_travelled_km, 2)
            daily_agg[key]["ov"] += row.manual_override_count

    weekly = get_fleet_report_summary(
        session, period_type=PeriodType.WEEKLY, start_date=date(2026, 12, 1)
    )
    assert len(weekly.rows) == 3  # v1 split into 2 route segments + v2 = 3 rows

    for row in weekly.rows:
        key = (row.vehicle_number, row.start_location, row.end_location)
        assert row.trips_expected == daily_agg[key]["exp"]
        assert row.trips_completed == daily_agg[key]["comp"]
        assert row.distance_travelled_km == pytest.approx(daily_agg[key]["dist"], abs=0.01)
        assert row.manual_override_count == daily_agg[key]["ov"]

    # Monthly (Dec 01..Dec 31) also reconciles with sum of all 31 Daily reports
    monthly_daily_exp = 0
    monthly_daily_comp = 0
    monthly_daily_dist = 0.0
    for day_num in range(1, 32):
        d = date(2026, 12, day_num)
        rep = get_fleet_report_summary(session, period_type=PeriodType.DAILY, start_date=d)
        monthly_daily_exp += rep.total_trips_expected
        monthly_daily_comp += rep.total_trips_completed
        monthly_daily_dist = round(monthly_daily_dist + rep.total_distance_km, 2)

    monthly = get_fleet_report_summary(
        session, period_type=PeriodType.MONTHLY, start_date=date(2026, 12, 1)
    )
    assert monthly.total_trips_expected == monthly_daily_exp
    assert monthly.total_trips_completed == monthly_daily_comp
    assert monthly.total_distance_km == pytest.approx(monthly_daily_dist, abs=0.01)

    # Check API endpoint with filters
    settings = get_settings()
    token = client.post(
        "/api/auth/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    under_res = client.get(
        "/api/reports/summary?period_type=weekly&start_date=2026-12-01&only_underperforming=true",
        headers=headers,
    )
    assert under_res.status_code == 200
    under_data = under_res.json()
    assert len(under_data["rows"]) == 1
    assert under_data["rows"][0]["vehicle_number"] == "MH-13-RPT-0002"
    assert under_data["rows"][0]["manual_override_count"] == 1
