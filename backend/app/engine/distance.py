"""Drift-filtered geodesic mileage calculation and daily vehicle telemetry stats."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Protocol, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models import DailyVehicleStat

IST = ZoneInfo("Asia/Kolkata")
KNOTS_TO_KMH = 1.852
MIN_SPEED_KMH = 3.0
MAX_IMPLIED_KMH = 100.0
OFFLINE_GAP_SECONDS = 900  # 15 minutes without GPS pings counts as an offline gap
EARTH_RADIUS_KM = 6371.0088


class PositionLike(Protocol):
    """Minimal telemetry interface needed for distance and daily stats calculation."""

    @property
    def devicetime(self) -> datetime: ...

    @property
    def latitude(self) -> float: ...

    @property
    def longitude(self) -> float: ...

    @property
    def speed_knots(self) -> float: ...

    @property
    def ignition(self) -> bool | None: ...


@dataclass(slots=True)
class DistanceStats:
    """Aggregated drift-filtered telemetry metrics for a point sequence."""

    distance_km: Decimal
    gps_points_count: int
    offline_gaps_count: int


def geodesic_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute WGS84 geodesic surface distance in km (Vincenty inverse, Haversine fallback)."""
    if lat1 == lat2 and lon1 == lon2:
        return 0.0

    # WGS84 ellipsoid constants
    a = 6378137.0
    f = 1.0 / 298.257223563
    b = (1.0 - f) * a

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    u1 = math.atan((1.0 - f) * math.tan(phi1))
    u2 = math.atan((1.0 - f) * math.tan(phi2))
    l_diff = math.radians(lon2 - lon1)

    sin_u1, cos_u1 = math.sin(u1), math.cos(u1)
    sin_u2, cos_u2 = math.sin(u2), math.cos(u2)

    lam = l_diff
    for _ in range(100):
        sin_lam = math.sin(lam)
        cos_lam = math.cos(lam)
        sin_sigma = math.hypot(
            cos_u2 * sin_lam,
            cos_u1 * sin_u2 - sin_u1 * cos_u2 * cos_lam,
        )
        if sin_sigma == 0.0:
            return 0.0
        cos_sigma = sin_u1 * sin_u2 + cos_u1 * cos_u2 * cos_lam
        sigma = math.atan2(sin_sigma, cos_sigma)
        sin_alpha = (cos_u1 * cos_u2 * sin_lam) / sin_sigma
        cos2_alpha = 1.0 - sin_alpha * sin_alpha
        cos_2sigma_m = (
            cos_sigma - (2.0 * sin_u1 * sin_u2) / cos2_alpha if cos2_alpha != 0.0 else 0.0
        )
        c_val = (f / 16.0) * cos2_alpha * (4.0 + f * (4.0 - 3.0 * cos2_alpha))
        lam_prev = lam
        lam = l_diff + (1.0 - c_val) * f * sin_alpha * (
            sigma
            + c_val * sin_sigma * (cos_2sigma_m + c_val * cos_sigma * (-1.0 + 2.0 * cos_2sigma_m**2))
        )
        if abs(lam - lam_prev) < 1e-12:
            break
    else:
        # Fallback to Haversine for near-antipodal edge cases
        d_phi = phi2 - phi1
        d_lam = l_diff
        h = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
        return 2.0 * EARTH_RADIUS_KM * math.atan2(math.sqrt(h), math.sqrt(1.0 - h))

    u_sq = cos2_alpha * (a * a - b * b) / (b * b)
    a_coef = 1.0 + (u_sq / 16384.0) * (4096.0 + u_sq * (-768.0 + u_sq * (320.0 - 175.0 * u_sq)))
    b_coef = (u_sq / 1024.0) * (256.0 + u_sq * (-128.0 + u_sq * (74.0 - 47.0 * u_sq)))
    delta_sigma = b_coef * sin_sigma * (
        cos_2sigma_m
        + (b_coef / 4.0)
        * (
            cos_sigma * (-1.0 + 2.0 * cos_2sigma_m**2)
            - (b_coef / 6.0)
            * cos_2sigma_m
            * (-3.0 + 4.0 * sin_sigma**2)
            * (-3.0 + 4.0 * cos_2sigma_m**2)
        )
    )
    return (b * a_coef * (sigma - delta_sigma)) / 1000.0


def compute_distance_and_stats(
    points: Sequence[PositionLike],
    *,
    min_speed_kmh: float = MIN_SPEED_KMH,
    max_implied_kmh: float = MAX_IMPLIED_KMH,
    offline_gap_seconds: int = OFFLINE_GAP_SECONDS,
) -> DistanceStats:
    """Compute drift- and spike-filtered distance across devicetime-ordered points.

    Ignores segments where:
      - `ignition` is explicitly `False`
      - both reported `speed_kmh <= 3.0` and implied segment speed `<= 3.0`
      - implied jump speed `> 100.0` km/h (teleportation spikes)
    """
    if not points:
        return DistanceStats(distance_km=Decimal("0.00"), gps_points_count=0, offline_gaps_count=0)

    total_km = 0.0
    offline_gaps = 0

    for idx in range(1, len(points)):
        p1 = points[idx - 1]
        p2 = points[idx]
        dt_seconds = (p2.devicetime - p1.devicetime).total_seconds()
        if dt_seconds <= 0:
            continue

        if dt_seconds > offline_gap_seconds:
            offline_gaps += 1

        seg_km = geodesic_km(p1.latitude, p1.longitude, p2.latitude, p2.longitude)
        implied_kmh = seg_km / (dt_seconds / 3600.0)
        reported_kmh = p2.speed_knots * KNOTS_TO_KMH

        # Filter parked/ignition-off drift and impossible teleport jumps
        if p2.ignition is False:
            continue
        if implied_kmh > max_implied_kmh:
            continue
        if reported_kmh <= min_speed_kmh and implied_kmh <= min_speed_kmh:
            continue

        total_km += seg_km

    return DistanceStats(
        distance_km=Decimal(f"{total_km:.2f}"),
        gps_points_count=len(points),
        offline_gaps_count=offline_gaps,
    )


def compute_drift_filtered_distance_km(points: Sequence[PositionLike]) -> Decimal:
    """Convenience helper returning only drift-filtered distance in km."""
    return compute_distance_and_stats(points).distance_km


def recompute_daily_stats_for_dates(
    session: Session,
    vehicle_id: int,
    device_id: int,
    ist_dates: set[date],
    *,
    tz: ZoneInfo = IST,
) -> int:
    """Recompute and upsert `fleet.daily_vehicle_stats` for the given IST dates."""
    if not ist_dates:
        return 0

    from .trip_detector import ClassifiedPoint, parse_ignition  # avoid circular import at module load

    min_date = min(ist_dates)
    max_date = max(ist_dates)
    window_start_utc = datetime.combine(min_date, time(0, 0), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    window_end_utc = (
        datetime.combine(max_date + timedelta(days=1), time(0, 0), tzinfo=tz)
        .astimezone(timezone.utc)
        .replace(tzinfo=None)
    )

    rows = session.execute(
        text(
            """
            SELECT id, deviceid, devicetime, latitude, longitude, speed, attributes
            FROM public.tc_positions
            WHERE deviceid = :device_id
              AND valid = true
              AND devicetime >= :start_utc
              AND devicetime < :end_utc
            ORDER BY devicetime ASC, id ASC
            """
        ),
        {"device_id": device_id, "start_utc": window_start_utc, "end_utc": window_end_utc},
    ).all()

    points_by_day: dict[date, list[ClassifiedPoint]] = {d: [] for d in ist_dates}
    for row in rows:
        dt = row.devicetime
        dt_utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        stat_day = dt_utc.astimezone(tz).date()
        if stat_day not in points_by_day:
            continue
        points_by_day[stat_day].append(
            ClassifiedPoint(
                position_id=int(row.id),
                device_id=int(row.deviceid),
                devicetime=dt_utc,
                latitude=float(row.latitude),
                longitude=float(row.longitude),
                speed_knots=float(row.speed),
                ignition=parse_ignition(row.attributes),
                geofence_id=None,
                zone_type=None,
            )
        )

    upserted = 0
    for stat_day in sorted(ist_dates):
        day_points = points_by_day.get(stat_day, [])
        if not day_points:
            continue
        stats = compute_distance_and_stats(day_points)
        stmt = (
            pg_insert(DailyVehicleStat)
            .values(
                vehicle_id=vehicle_id,
                stat_date=stat_day,
                distance_km=stats.distance_km,
                gps_points_count=stats.gps_points_count,
                offline_gaps_count=stats.offline_gaps_count,
            )
            .on_conflict_do_update(
                constraint="uq_daily_vehicle_stats_vehicle_date",
                set_={
                    "distance_km": stats.distance_km,
                    "gps_points_count": stats.gps_points_count,
                    "offline_gaps_count": stats.offline_gaps_count,
                    "updated_at": text("now()"),
                },
            )
        )
        session.execute(stmt)
        upserted += 1

    return upserted
