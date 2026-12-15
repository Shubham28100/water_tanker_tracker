"""Comprehensive pytest suite for the Phase 3 trip-detection and mileage engine."""

from __future__ import annotations

import json
import math
import random
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.app.database import SessionLocal
from backend.app.engine.distance import compute_distance_and_stats
from backend.app.engine.trip_detector import (
    ClassifiedPoint,
    detect_trips_for_points,
    process_vehicle_trips,
)
from backend.app.models import (
    CompletedTrip,
    DailyVehicleStat,
    Geofence,
    RouteAssignment,
    Vehicle,
    ZoneType,
)

IST = ZoneInfo("Asia/Kolkata")
KMH_TO_KNOTS = 1.0 / 1.852


def _pt(
    idx: int,
    dt_ist: datetime,
    lat: float,
    lon: float,
    *,
    speed_kmh: float = 0.0,
    ignition: bool | None = True,
    geofence_id: int | None = None,
    zone_type: ZoneType | None = None,
    device_id: int = 9001,
) -> ClassifiedPoint:
    return ClassifiedPoint(
        position_id=idx,
        device_id=device_id,
        devicetime=dt_ist.astimezone(timezone.utc),
        latitude=lat,
        longitude=lon,
        speed_knots=speed_kmh * KMH_TO_KNOTS,
        ignition=ignition,
        geofence_id=geofence_id,
        zone_type=zone_type,
    )


def test_exact_dwell_boundary_9min_vs_10min() -> None:
    """9-minute START dwell must yield 0 trips; 10-minute START + 10-minute END yields 1 trip."""
    base = datetime(2026, 12, 14, 9, 0, tzinfo=IST)

    # 9-minute dwell (09:00..09:09) then transit -> 09:13 exit confirmed (>120s bounce) -> END 15 min
    pts_9min: list[ClassifiedPoint] = []
    for m in range(10):  # 0..9 min = 9 min duration
        pts_9min.append(_pt(m + 1, base + timedelta(minutes=m), 17.4378, 75.1939, geofence_id=1, zone_type=ZoneType.START))
    for m in range(10, 15):
        pts_9min.append(_pt(m + 1, base + timedelta(minutes=m), 17.4500, 75.2100, speed_kmh=35.0))
    for m in range(15, 30):
        pts_9min.append(_pt(m + 1, base + timedelta(minutes=m), 17.4792, 75.2415, geofence_id=2, zone_type=ZoneType.END))

    res_9 = detect_trips_for_points(1, pts_9min)
    assert len(res_9.trips) == 0

    # Exact 10-minute START dwell (09:00..09:10) + 10-minute END dwell (09:20..09:30)
    pts_10min: list[ClassifiedPoint] = []
    for m in range(11):  # 0..10 min = 10 min duration
        pts_10min.append(_pt(m + 1, base + timedelta(minutes=m), 17.4378, 75.1939, geofence_id=1, zone_type=ZoneType.START))
    for m in range(11, 20):
        pts_10min.append(_pt(m + 1, base + timedelta(minutes=m), 17.4500 + (m - 10) * 0.003, 75.2100, speed_kmh=35.0))
    for m in range(20, 31):  # 20..30 min = 10 min duration
        pts_10min.append(_pt(m + 1, base + timedelta(minutes=m), 17.4792, 75.2415, geofence_id=2, zone_type=ZoneType.END))

    res_10 = detect_trips_for_points(1, pts_10min)
    assert len(res_10.trips) == 1
    assert res_10.trips[0].trip_date == date(2026, 12, 14)


def test_60s_gps_bounce_resilience() -> None:
    """A 60-second GPS bounce outside START and END must not reset dwell timers."""
    base = datetime(2026, 12, 14, 10, 0, tzinfo=IST)
    pts: list[ClassifiedPoint] = []
    seq = 1

    # START dwell 0..11 min with a 60s bounce outside at minute 5
    for m in range(12):
        if m == 5:
            pts.append(_pt(seq, base + timedelta(minutes=m), 17.4410, 75.1960, speed_kmh=5.0))
        else:
            pts.append(_pt(seq, base + timedelta(minutes=m), 17.4378, 75.1939, geofence_id=1, zone_type=ZoneType.START))
        seq += 1

    # Transit 12..25 min
    for m in range(12, 26):
        pts.append(_pt(seq, base + timedelta(minutes=m), 17.4550, 75.2150, speed_kmh=38.0))
        seq += 1

    # END dwell 26..37 min with a 60s bounce outside at minute 31
    for m in range(26, 38):
        if m == 31:
            pts.append(_pt(seq, base + timedelta(minutes=m), 17.4830, 75.2450, speed_kmh=5.0))
        else:
            pts.append(_pt(seq, base + timedelta(minutes=m), 17.4792, 75.2415, geofence_id=2, zone_type=ZoneType.END))
        seq += 1

    res = detect_trips_for_points(1, pts)
    assert len(res.trips) == 1


def test_parked_jitter_zero_trips_and_zero_distance() -> None:
    """Parked tanker with ignition=false and 15-25m jitter must log 0 trips and 0.00 km."""
    rng = random.Random(7)
    base = datetime(2026, 12, 14, 0, 0, tzinfo=IST)
    pts: list[ClassifiedPoint] = []
    for i in range(120):
        d_lat = (rng.uniform(15.0, 25.0) * math.sin(i)) / 6_371_000.0 * (180.0 / math.pi)
        d_lon = (rng.uniform(15.0, 25.0) * math.cos(i)) / 6_371_000.0 * (180.0 / math.pi)
        pts.append(
            _pt(
                i + 1,
                base + timedelta(seconds=i * 30),
                17.4320 + d_lat,
                75.1900 + d_lon,
                speed_kmh=0.0,
                ignition=False,
            )
        )

    res = detect_trips_for_points(2, pts)
    stats = compute_distance_and_stats(pts)
    assert len(res.trips) == 0
    assert stats.distance_km == Decimal("0.00")


def test_highway_drive_by_zero_trips() -> None:
    """Passing through START (2 min) and END (3 min) without stopping yields 0 trips."""
    base = datetime(2026, 12, 14, 8, 0, tzinfo=IST)
    pts: list[ClassifiedPoint] = []
    seq = 1
    for m in range(3):  # 2 min in START
        pts.append(_pt(seq, base + timedelta(minutes=m), 17.4378, 75.1939, speed_kmh=30.0, geofence_id=1, zone_type=ZoneType.START))
        seq += 1
    for m in range(3, 18):
        pts.append(_pt(seq, base + timedelta(minutes=m), 17.4580, 75.2180, speed_kmh=40.0))
        seq += 1
    for m in range(18, 22):  # 3 min in END
        pts.append(_pt(seq, base + timedelta(minutes=m), 17.4792, 75.2415, speed_kmh=25.0, geofence_id=2, zone_type=ZoneType.END))
        seq += 1
    pts.append(_pt(seq, base + timedelta(minutes=23), 17.4900, 75.2500, speed_kmh=40.0))

    res = detect_trips_for_points(3, pts)
    assert len(res.trips) == 0


def test_teleport_spike_rejection() -> None:
    """50 km / 30s GPS teleportation jumps (>100 km/h) must be excluded from distance."""
    base = datetime(2026, 12, 14, 12, 0, tzinfo=IST)
    pts = [
        _pt(1, base, 17.4378, 75.1939, speed_kmh=0.0, ignition=True),
        _pt(2, base + timedelta(seconds=30), 17.8878, 75.1939, speed_kmh=0.0, ignition=True),  # ~50 km north
        _pt(3, base + timedelta(seconds=60), 17.4378, 75.1939, speed_kmh=0.0, ignition=True),  # ~50 km back
    ]
    stats = compute_distance_and_stats(pts)
    assert stats.distance_km == Decimal("0.00")


def test_midnight_crossing_ist_date_attribution() -> None:
    """Trip entering START at 23:40 IST and END at 00:18 IST is attributed to next IST date."""
    start_ist = datetime(2026, 12, 13, 23, 40, tzinfo=IST)
    pts: list[ClassifiedPoint] = []
    seq = 1
    for m in range(0, 13):  # 23:40..23:52 START
        pts.append(_pt(seq, start_ist + timedelta(minutes=m), 17.4378, 75.1939, geofence_id=1, zone_type=ZoneType.START))
        seq += 1
    for m in range(13, 38):  # 23:53..00:17 TRANSIT
        pts.append(_pt(seq, start_ist + timedelta(minutes=m), 17.4500, 75.1650, speed_kmh=30.0))
        seq += 1
    for m in range(38, 56):  # 00:18..00:35 END
        pts.append(_pt(seq, start_ist + timedelta(minutes=m), 17.4540, 75.1345, geofence_id=3, zone_type=ZoneType.END))
        seq += 1

    res = detect_trips_for_points(5, pts)
    assert len(res.trips) == 1
    assert res.trips[0].trip_date == date(2026, 12, 14)


def test_out_of_order_bulk_upload_idempotent_and_midweek_route_reassignment() -> None:
    """Test real PostGIS classification, out-of-order delayed batch, idempotent re-run, and mid-week route change."""
    with SessionLocal() as session:
        try:
            # Create isolated test geofences, device, vehicle, and mid-week route reassignment
            gf_rows = session.execute(
                text(
                    """
                    INSERT INTO fleet.geofences (name, zone_type, geometry, center_lat, center_lon, radius_meters, active)
                    VALUES
                      ('Test Start Z1', 'START', ST_Buffer(ST_SetSRID(ST_MakePoint(75.30, 17.50), 4326)::geography, 150)::geography, 17.50, 75.30, 150, true),
                      ('Test End Z1', 'END', ST_Buffer(ST_SetSRID(ST_MakePoint(75.35, 17.52), 4326)::geography, 200)::geography, 17.52, 75.35, 200, true),
                      ('Test End Z2', 'END', ST_Buffer(ST_SetSRID(ST_MakePoint(75.38, 17.54), 4326)::geography, 200)::geography, 17.54, 75.38, 200, true)
                    RETURNING id, name
                    """
                )
            ).all()
            gf_map = {r.name: int(r.id) for r in gf_rows}

            dev_id = int(
                session.execute(
                    text(
                        "INSERT INTO public.tc_devices (name, uniqueid, attributes, disabled) "
                        "VALUES ('TEST_ENGINE_01', '999888777666555', '{}', false) RETURNING id"
                    )
                ).scalar_one()
            )
            vehicle = Vehicle(
                vehicle_number="MH-13-ENG-0001",
                traccar_device_id=dev_id,
                imei="999888777666555",
                capacity_liters=10000,
                active=True,
            )
            session.add(vehicle)
            session.flush()

            # Non-overlapping mid-week route reassignment: Dec 12..14 -> Z1, Dec 15+ -> Z2
            session.add(
                RouteAssignment(
                    vehicle_id=vehicle.id,
                    start_geofence_id=gf_map["Test Start Z1"],
                    end_geofence_id=gf_map["Test End Z1"],
                    expected_trips_per_day=2,
                    effective_from=date(2026, 12, 12),
                    effective_to=date(2026, 12, 14),
                )
            )
            session.add(
                RouteAssignment(
                    vehicle_id=vehicle.id,
                    start_geofence_id=gf_map["Test Start Z1"],
                    end_geofence_id=gf_map["Test End Z2"],
                    expected_trips_per_day=3,
                    effective_from=date(2026, 12, 15),
                    effective_to=None,
                )
            )
            session.flush()

            # Overlapping route assignment must be rejected by PostgreSQL EXCLUDE constraint
            with session.begin_nested():
                session.add(
                    RouteAssignment(
                        vehicle_id=vehicle.id,
                        start_geofence_id=gf_map["Test Start Z1"],
                        end_geofence_id=gf_map["Test End Z2"],
                        expected_trips_per_day=3,
                        effective_from=date(2026, 12, 14),
                        effective_to=date(2026, 12, 16),
                    )
                )
                with pytest.raises(IntegrityError):
                    session.flush()

            # Insert Trip 2 (Dec 15 -> End Z2) FIRST, then delayed out-of-order Trip 1 (Dec 14 -> End Z1)
            def _insert_trip_pings(day_ist: date, end_lat: float, end_lon: float, server_delay_h: int, reverse: bool) -> None:
                t0 = datetime(day_ist.year, day_ist.month, day_ist.day, 9, 0, tzinfo=IST)
                rows = []
                for m in range(0, 12):  # 11 min START dwell
                    rows.append((t0 + timedelta(minutes=m), 17.50, 75.30, 0.0, False))
                for m in range(12, 22):  # drive
                    frac = (m - 11) / 10.0
                    rows.append((t0 + timedelta(minutes=m), 17.50 + (end_lat - 17.50) * frac, 75.30 + (end_lon - 75.30) * frac, 35.0, True))
                for m in range(22, 34):  # 11 min END dwell
                    rows.append((t0 + timedelta(minutes=m), end_lat, end_lon, 0.0, False))
                if reverse:
                    rows.reverse()
                for dt_ist, lat, lon, spd, ign in rows:
                    dt_utc = dt_ist.astimezone(timezone.utc).replace(tzinfo=None)
                    srv_utc = (dt_ist + timedelta(hours=server_delay_h)).astimezone(timezone.utc).replace(tzinfo=None)
                    session.execute(
                        text(
                            """
                            INSERT INTO public.tc_positions
                            (protocol, deviceid, servertime, devicetime, fixtime, valid, latitude, longitude, altitude, speed, course, attributes, accuracy)
                            VALUES ('osmand', :dev, :srv, :dt, :dt, true, :lat, :lon, 550, :spd, 0, :attr, 5)
                            """
                        ),
                        {
                            "dev": dev_id,
                            "srv": srv_utc,
                            "dt": dt_utc,
                            "lat": lat,
                            "lon": lon,
                            "spd": spd * KMH_TO_KNOTS,
                            "attr": json.dumps({"ignition": ign}),
                        },
                    )

            # First arrive Dec 15 trip
            _insert_trip_pings(date(2026, 12, 15), 17.54, 75.38, server_delay_h=0, reverse=False)
            inserted_1, _ = process_vehicle_trips(session, vehicle)
            assert inserted_1 == 1

            # Next arrive delayed out-of-order Dec 14 trip (24h earlier + shuffled)
            _insert_trip_pings(date(2026, 12, 14), 17.52, 75.35, server_delay_h=2, reverse=True)
            inserted_2, _ = process_vehicle_trips(session, vehicle)
            assert inserted_2 == 1

            # Idempotent re-run must insert 0 new trips
            inserted_3, _ = process_vehicle_trips(session, vehicle)
            assert inserted_3 == 0

            trips = session.execute(
                select(CompletedTrip)
                .where(CompletedTrip.vehicle_id == vehicle.id)
                .order_by(CompletedTrip.trip_date.asc())
            ).scalars().all()
            assert len(trips) == 2
            assert trips[0].trip_date == date(2026, 12, 14)
            assert trips[0].end_geofence_id == gf_map["Test End Z1"]
            assert trips[1].trip_date == date(2026, 12, 15)
            assert trips[1].end_geofence_id == gf_map["Test End Z2"]

            daily_stats = session.execute(
                select(DailyVehicleStat)
                .where(DailyVehicleStat.vehicle_id == vehicle.id)
                .order_by(DailyVehicleStat.stat_date.asc())
            ).scalars().all()
            assert [s.stat_date for s in daily_stats] == [date(2026, 12, 14), date(2026, 12, 15)]
            assert all(s.distance_km > Decimal("0") for s in daily_stats)
        finally:
            session.rollback()
