#!/usr/bin/env python3
"""Synthetic 3-day GPS replay simulator into Traccar's `public.tc_positions` table.

Generates realistic tracks (plus edge cases) for the 5 seeded tankers:
  - MH-13-WT-0001: Normal (3 valid trips/day, 15 min START/END dwell, ~12 km leg)
  - MH-13-WT-0002: Parked Drift (ignition=false, 15-25m random jitter every 30s)
  - MH-13-WT-0003: Drive-By (2 min START / 3 min END pass-through + 1 valid trip/day)
  - MH-13-WT-0004: Offline Dead Zone (2 valid trips/day; 1.5h shuffled + 2h delayed servertime)
  - MH-13-WT-0005: Edge Cases (1 midnight-crossing trip 23:40->00:35 IST + 2x 50km/30s spikes)
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.database import SessionLocal  # noqa: E402
from backend.app.models import Geofence, RouteAssignment, Vehicle  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")
KMH_TO_KNOTS = 1.0 / 1.852
EARTH_RADIUS_M = 6_371_000.0


def offset_lat_lon(lat: float, lon: float, north_m: float, east_m: float) -> tuple[float, float]:
    """Offset a WGS84 lat/lon coordinate by meters north and east."""
    d_lat = north_m / EARTH_RADIUS_M * (180.0 / math.pi)
    d_lon = east_m / (EARTH_RADIUS_M * math.cos(math.radians(lat))) * (180.0 / math.pi)
    return lat + d_lat, lon + d_lon


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two WGS84 points."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a)) / 1000.0


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute forward azimuth in degrees."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_lam = math.radians(lon2 - lon1)
    y = math.sin(d_lam) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lam)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def make_position(
    device_id: int,
    devicetime_ist: datetime,
    lat: float,
    lon: float,
    speed_kmh: float,
    ignition: bool,
    course: float = 0.0,
    servertime_delay: timedelta = timedelta(seconds=2),
) -> dict[str, Any]:
    """Build a Traccar `tc_positions` row dict with UTC naive timestamps."""
    dt_utc = devicetime_ist.astimezone(timezone.utc).replace(tzinfo=None)
    srv_utc = (devicetime_ist + servertime_delay).astimezone(timezone.utc).replace(tzinfo=None)
    return {
        "protocol": "osmand",
        "deviceid": device_id,
        "servertime": srv_utc,
        "devicetime": dt_utc,
        "fixtime": dt_utc,
        "valid": True,
        "latitude": round(lat, 6),
        "longitude": round(lon, 6),
        "altitude": 550.0,
        "speed": round(speed_kmh * KMH_TO_KNOTS, 4),
        "course": round(course, 2),
        "attributes": json.dumps({"ignition": ignition}),
        "accuracy": 5.0,
    }


def build_curved_route(
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    target_km: float = 12.0,
) -> list[tuple[float, float]]:
    """Build a 3-point polyline (start -> curved midpoint -> end) totaling ~target_km."""
    direct_km = haversine_km(start_lat, start_lon, end_lat, end_lon)
    mid_lat = (start_lat + end_lat) / 2.0
    mid_lon = (start_lon + end_lon) / 2.0
    if direct_km >= target_km:
        return [(start_lat, start_lon), (mid_lat, mid_lon), (end_lat, end_lon)]

    # Perpendicular offset distance to achieve desired ~target_km road length
    half_leg = target_km / 2.0
    half_direct = direct_km / 2.0
    perp_km = math.sqrt(max(0.0, half_leg**2 - half_direct**2))
    d_lat = end_lat - start_lat
    d_lon = end_lon - start_lon
    norm = math.hypot(d_lat, d_lon) or 1.0
    # Perpendicular unit vector in approx degree space
    perp_north_m = (-d_lon / norm) * perp_km * 1000.0
    perp_east_m = (d_lat / norm) * perp_km * 1000.0
    wp_lat, wp_lon = offset_lat_lon(mid_lat, mid_lon, perp_north_m, perp_east_m)
    return [(start_lat, start_lon), (wp_lat, wp_lon), (end_lat, end_lon)]


def interpolate_polyline(
    points: list[tuple[float, float]],
    fraction: float,
) -> tuple[float, float, float]:
    """Interpolate (lat, lon, course) along a polyline for fraction in [0, 1]."""
    seg_lengths = [
        haversine_km(points[i][0], points[i][1], points[i + 1][0], points[i + 1][1])
        for i in range(len(points) - 1)
    ]
    total = sum(seg_lengths) or 1.0
    target = max(0.0, min(1.0, fraction)) * total
    acc = 0.0
    for i, seg_len in enumerate(seg_lengths):
        if acc + seg_len >= target or i == len(seg_lengths) - 1:
            local_f = (target - acc) / (seg_len or 1.0)
            local_f = max(0.0, min(1.0, local_f))
            lat1, lon1 = points[i]
            lat2, lon2 = points[i + 1]
            lat = lat1 + (lat2 - lat1) * local_f
            lon = lon1 + (lon2 - lon1) * local_f
            return lat, lon, bearing_deg(lat1, lon1, lat2, lon2)
        acc += seg_len
    return points[-1][0], points[-1][1], 0.0


def generate_dwell(
    device_id: int,
    start_ist: datetime,
    duration_min: int,
    center_lat: float,
    center_lon: float,
    step_seconds: int = 60,
    ignition: bool = False,
) -> list[dict[str, Any]]:
    """Generate stationary GPS pings inside a geofence."""
    rows: list[dict[str, Any]] = []
    steps = (duration_min * 60) // step_seconds
    for i in range(steps + 1):
        jitter_n = ((i % 3) - 1) * 4.0
        jitter_e = (((i + 1) % 3) - 1) * 4.0
        lat, lon = offset_lat_lon(center_lat, center_lon, jitter_n, jitter_e)
        rows.append(
            make_position(
                device_id,
                start_ist + timedelta(seconds=i * step_seconds),
                lat,
                lon,
                speed_kmh=0.0,
                ignition=ignition,
            )
        )
    return rows


def generate_drive(
    device_id: int,
    start_ist: datetime,
    duration_min: int,
    waypoints: list[tuple[float, float]],
    step_seconds: int = 30,
    speed_kmh: float = 36.0,
) -> list[dict[str, Any]]:
    """Generate moving GPS pings along waypoints (excluding exact endpoints inside dwell)."""
    rows: list[dict[str, Any]] = []
    total_steps = (duration_min * 60) // step_seconds
    for i in range(1, total_steps):
        frac = i / total_steps
        lat, lon, crs = interpolate_polyline(waypoints, frac)
        rows.append(
            make_position(
                device_id,
                start_ist + timedelta(seconds=i * step_seconds),
                lat,
                lon,
                speed_kmh=speed_kmh,
                ignition=True,
                course=crs,
            )
        )
    return rows


def generate_full_trip(
    device_id: int,
    start_ist: datetime,
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    start_dwell_min: int = 15,
    drive_min: int = 20,
    end_dwell_min: int = 15,
    return_drive_min: int = 15,
    target_km: float = 12.0,
) -> list[dict[str, Any]]:
    """Generate 1 complete START dwell -> 12km drive -> END dwell -> return leg."""
    rows: list[dict[str, Any]] = []
    fwd_route = build_curved_route(start_lat, start_lon, end_lat, end_lon, target_km=target_km)
    rev_route = list(reversed(fwd_route))

    t0 = start_ist
    rows.extend(generate_dwell(device_id, t0, start_dwell_min, start_lat, start_lon, step_seconds=60))
    t1 = t0 + timedelta(minutes=start_dwell_min)
    rows.extend(generate_drive(device_id, t1, drive_min, fwd_route, step_seconds=30, speed_kmh=36.0))
    t2 = t1 + timedelta(minutes=drive_min)
    rows.extend(generate_dwell(device_id, t2, end_dwell_min, end_lat, end_lon, step_seconds=60))
    t3 = t2 + timedelta(minutes=end_dwell_min)
    rows.extend(generate_drive(device_id, t3, return_drive_min, rev_route, step_seconds=30, speed_kmh=42.0))
    return rows


def generate_drive_by(
    device_id: int,
    start_ist: datetime,
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
) -> list[dict[str, Any]]:
    """Pass straight through START (2 min) and END (3 min) without stopping."""
    rows: list[dict[str, Any]] = []
    # 2 min inside START moving at 25 km/h (pings at 0s, 30s, 60s, 90s, 120s)
    for sec in (0, 30, 60, 90, 120):
        lat, lon = offset_lat_lon(start_lat, start_lon, (sec - 60) * 1.2, 0.0)
        rows.append(make_position(device_id, start_ist + timedelta(seconds=sec), lat, lon, 25.0, True))
    t_mid = start_ist + timedelta(minutes=2)
    route = build_curved_route(start_lat, start_lon, end_lat, end_lon, target_km=10.0)
    rows.extend(generate_drive(device_id, t_mid, 16, route, step_seconds=30, speed_kmh=38.0))
    t_end = t_mid + timedelta(minutes=16)
    # 3 min inside END moving at 22 km/h
    for sec in (0, 30, 60, 90, 120, 150, 180):
        lat, lon = offset_lat_lon(end_lat, end_lon, (sec - 90) * 1.0, 0.0)
        rows.append(make_position(device_id, t_end + timedelta(seconds=sec), lat, lon, 22.0, True))
    # Exit END cleanly so state machine sees exit
    exit_lat, exit_lon = offset_lat_lon(end_lat, end_lon, 600.0, 0.0)
    rows.append(make_position(device_id, t_end + timedelta(minutes=4), exit_lat, exit_lon, 35.0, True))
    return rows


def simulate_3_days(base_date_ist: date) -> dict[str, int]:
    """Generate and insert 3 consecutive days of synthetic GPS tracks for the 5 tankers."""
    rng = random.Random(42)
    days = [base_date_ist + timedelta(days=offset) for offset in range(3)]
    window_start_utc = datetime.combine(days[0], time(0, 0), tzinfo=IST).astimezone(timezone.utc).replace(tzinfo=None)
    window_end_utc = (
        datetime.combine(days[-1] + timedelta(days=1), time(3, 0), tzinfo=IST)
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )

    with SessionLocal() as session:
        rows = session.execute(
            select(
                Vehicle.vehicle_number,
                Vehicle.traccar_device_id,
                RouteAssignment.start_geofence_id,
                RouteAssignment.end_geofence_id,
            )
            .join(RouteAssignment, RouteAssignment.vehicle_id == Vehicle.id)
            .where(
                Vehicle.vehicle_number.in_(
                    [
                        "MH-13-WT-0001",
                        "MH-13-WT-0002",
                        "MH-13-WT-0003",
                        "MH-13-WT-0004",
                        "MH-13-WT-0005",
                    ]
                ),
                RouteAssignment.effective_to.is_(None),
            )
            .order_by(Vehicle.vehicle_number)
        ).all()

        if len(rows) != 5:
            raise RuntimeError(
                f"Expected 5 seeded tankers with active routes, found {len(rows)}. "
                "Run scripts/seed_dev_data.py first."
            )

        geofences = {
            gf.id: gf for gf in session.execute(select(Geofence)).scalars().all()
        }

        device_ids = [int(r.traccar_device_id) for r in rows]
        # Clean previous simulated osmand tracks for these 5 devices in this window
        session.execute(
            text(
                """
                DELETE FROM public.tc_positions
                WHERE deviceid = ANY(:device_ids)
                  AND devicetime >= :start_utc
                  AND devicetime <= :end_utc
                """
            ),
            {"device_ids": device_ids, "start_utc": window_start_utc, "end_utc": window_end_utc},
        )

        all_positions: list[dict[str, Any]] = []
        counts_by_vehicle: dict[str, int] = {}

        for r in rows:
            vnum = str(r.vehicle_number)
            dev_id = int(r.traccar_device_id)
            s_gf = geofences[int(r.start_geofence_id)]
            e_gf = geofences[int(r.end_geofence_id)]
            v_positions: list[dict[str, Any]] = []

            if vnum == "MH-13-WT-0001":
                # Tanker 1 (Normal): 3 valid trips/day
                for d in days:
                    for hour in (7, 11, 16):
                        t0 = datetime.combine(d, time(hour, 0), tzinfo=IST)
                        v_positions.extend(
                            generate_full_trip(
                                dev_id,
                                t0,
                                s_gf.center_lat,
                                s_gf.center_lon,
                                e_gf.center_lat,
                                e_gf.center_lon,
                            )
                        )

            elif vnum == "MH-13-WT-0002":
                # Tanker 2 (Parked Drift): ignition=false, 15-25m random jitter every 30s
                park_lat, park_lon = offset_lat_lon(s_gf.center_lat, s_gf.center_lon, -650.0, -400.0)
                for d in days:
                    t0 = datetime.combine(d, time(0, 0), tzinfo=IST)
                    # 2880 pings/day (every 30s for 24h)
                    for step in range(2880):
                        angle = rng.uniform(0, 2 * math.pi)
                        dist_m = rng.uniform(15.0, 25.0)
                        lat, lon = offset_lat_lon(
                            park_lat, park_lon, math.sin(angle) * dist_m, math.cos(angle) * dist_m
                        )
                        v_positions.append(
                            make_position(
                                dev_id,
                                t0 + timedelta(seconds=step * 30),
                                lat,
                                lon,
                                speed_kmh=0.0,
                                ignition=False,
                            )
                        )

            elif vnum == "MH-13-WT-0003":
                # Tanker 3 (Drive-By): 2 min START + 3 min END drive-by, plus 1 valid trip/day
                for d in days:
                    t_pass = datetime.combine(d, time(8, 0), tzinfo=IST)
                    v_positions.extend(
                        generate_drive_by(
                            dev_id,
                            t_pass,
                            s_gf.center_lat,
                            s_gf.center_lon,
                            e_gf.center_lat,
                            e_gf.center_lon,
                        )
                    )
                    t_valid = datetime.combine(d, time(13, 0), tzinfo=IST)
                    v_positions.extend(
                        generate_full_trip(
                            dev_id,
                            t_valid,
                            s_gf.center_lat,
                            s_gf.center_lon,
                            e_gf.center_lat,
                            e_gf.center_lon,
                        )
                    )

            elif vnum == "MH-13-WT-0004":
                # Tanker 4 (Offline Dead Zone): 2 valid trips/day; 1.5h batch arrives out-of-order +2h servertime
                for d in days:
                    trip1 = generate_full_trip(
                        dev_id,
                        datetime.combine(d, time(9, 0), tzinfo=IST),
                        s_gf.center_lat,
                        s_gf.center_lon,
                        e_gf.center_lat,
                        e_gf.center_lon,
                    )
                    # Mark full 1.5h dead-zone batch (09:00..10:30 IST) with +2h servertime and shuffle order
                    delayed_batch: list[dict[str, Any]] = []
                    for pos in trip1:
                        pos["servertime"] = pos["devicetime"] + timedelta(hours=2)
                        delayed_batch.append(pos)
                    rng.shuffle(delayed_batch)
                    v_positions.extend(delayed_batch)

                    trip2 = generate_full_trip(
                        dev_id,
                        datetime.combine(d, time(15, 0), tzinfo=IST),
                        s_gf.center_lat,
                        s_gf.center_lon,
                        e_gf.center_lat,
                        e_gf.center_lon,
                    )
                    v_positions.extend(trip2)

            elif vnum == "MH-13-WT-0005":
                # Tanker 5 (Edge Cases): 1 trip crossing midnight (23:40 -> 00:35 IST) + 2x 50km/30s spikes
                # Day 2 23:40 IST -> Day 3 00:35 IST
                t_mid_trip = datetime.combine(days[1], time(23, 40), tzinfo=IST)
                # 12 min START dwell (23:40..23:52), 26 min drive (23:52..00:18), 17 min END dwell (00:18..00:35)
                v_positions.extend(
                    generate_full_trip(
                        dev_id,
                        t_mid_trip,
                        s_gf.center_lat,
                        s_gf.center_lon,
                        e_gf.center_lat,
                        e_gf.center_lon,
                        start_dwell_min=12,
                        drive_min=26,
                        end_dwell_min=17,
                        return_drive_min=15,
                    )
                )
                # Add 2 bogus 50 km/30s GPS teleportation spikes on Day 1 (10:00 and 14:00 IST)
                base_lat, base_lon = offset_lat_lon(s_gf.center_lat, s_gf.center_lon, -500.0, 500.0)
                for spike_hour in (10, 14):
                    t_s = datetime.combine(days[0], time(spike_hour, 0), tzinfo=IST)
                    v_positions.append(make_position(dev_id, t_s, base_lat, base_lon, 0.0, True))
                    spike_lat, spike_lon = offset_lat_lon(base_lat, base_lon, 50_000.0, 0.0)
                    v_positions.append(
                        make_position(
                            dev_id, t_s + timedelta(seconds=30), spike_lat, spike_lon, 0.0, True
                        )
                    )
                    v_positions.append(
                        make_position(
                            dev_id, t_s + timedelta(seconds=60), base_lat, base_lon, 0.0, True
                        )
                    )

            counts_by_vehicle[vnum] = len(v_positions)
            all_positions.extend(v_positions)

        insert_sql = text(
            """
            INSERT INTO public.tc_positions (
                protocol, deviceid, servertime, devicetime, fixtime,
                valid, latitude, longitude, altitude, speed, course,
                attributes, accuracy
            )
            VALUES (
                :protocol, :deviceid, :servertime, :devicetime, :fixtime,
                :valid, :latitude, :longitude, :altitude, :speed, :course,
                :attributes, :accuracy
            )
            """
        )
        # Insert in chunks of 2000 for fast execution
        for i in range(0, len(all_positions), 2000):
            session.execute(insert_sql, all_positions[i : i + 2000])
        session.commit()

    return counts_by_vehicle


def main() -> int:
    default_start = (datetime.now(IST).date() - timedelta(days=3)).isoformat()
    parser = argparse.ArgumentParser(description="Simulate 3 days of synthetic GPS tracks.")
    parser.add_argument(
        "--start-date",
        default=default_start,
        help=f"First IST date of 3-day simulation (YYYY-MM-DD, default {default_start})",
    )
    args = parser.parse_args()
    base_date = date.fromisoformat(args.start_date)

    counts = simulate_3_days(base_date)
    total = sum(counts.values())
    print(f"Simulated 3 days starting {base_date.isoformat()} (IST) -> {total} rows inserted:")
    for vnum, cnt in sorted(counts.items()):
        print(f"  {vnum}: {cnt} positions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
