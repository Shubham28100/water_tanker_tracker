"""Geofence state machine for idempotent water tanker trip detection."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, select, text
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import (
    CompletedTrip,
    TripSource,
    TripStateStatus,
    Vehicle,
    VehicleTripState,
    ZoneType,
)

IST = ZoneInfo("Asia/Kolkata")
KNOTS_TO_KMH = 1.852
EARTH_RADIUS_M = 6_371_000.0


@dataclass(slots=True)
class ClassifiedPoint:
    """Single Traccar GPS position classified against active fleet geofences."""

    position_id: int
    device_id: int
    devicetime: datetime  # timezone-aware UTC
    latitude: float
    longitude: float
    speed_knots: float
    ignition: bool | None
    geofence_id: int | None
    zone_type: ZoneType | None


@dataclass(slots=True)
class DetectedTrip:
    """Completed GPS trip output from the state machine."""

    vehicle_id: int
    start_geofence_id: int
    end_geofence_id: int
    trip_date: date
    start_enter_time: datetime
    start_exit_time: datetime
    end_enter_time: datetime
    end_exit_time: datetime
    distance_km: Decimal


@dataclass(slots=True)
class StateSnapshot:
    """Final state machine snapshot to persist in fleet.vehicle_trip_state."""

    status: TripStateStatus
    current_start_geofence_id: int | None = None
    start_enter_time: datetime | None = None
    start_exit_time: datetime | None = None
    current_end_geofence_id: int | None = None
    end_enter_time: datetime | None = None


@dataclass(slots=True)
class DetectionResult:
    """Result of running the state machine across an ordered point sequence."""

    trips: list[DetectedTrip] = field(default_factory=list)
    final_state: StateSnapshot = field(default_factory=lambda: StateSnapshot(status=TripStateStatus.IDLE))
    last_position_id: int | None = None
    last_device_time: datetime | None = None


def parse_ignition(raw_attributes: str | None) -> bool | None:
    """Extract boolean `ignition` from Traccar's JSON attributes string."""
    if not raw_attributes:
        return None
    try:
        parsed = json.loads(raw_attributes)
    except (json.JSONDecodeError, TypeError):
        return None
    val = parsed.get("ignition")
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        lowered = val.strip().lower()
        if lowered in ("true", "1", "on"):
            return True
        if lowered in ("false", "0", "off"):
            return False
    if isinstance(val, (int, float)):
        return bool(val)
    return None


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1 - a)) / 1000.0


def _compute_basic_leg_distance_km(points: list[ClassifiedPoint]) -> Decimal:
    """Fallback geodesic distance (overridden by drift-filtered distance in Task 3.3)."""
    if len(points) < 2:
        return Decimal("0.00")
    total_km = 0.0
    for idx in range(1, len(points)):
        p1, p2 = points[idx - 1], points[idx]
        dt_h = (p2.devicetime - p1.devicetime).total_seconds() / 3600.0
        if dt_h <= 0:
            continue
        seg_km = _haversine_km(p1.latitude, p1.longitude, p2.latitude, p2.longitude)
        implied_kmh = seg_km / dt_h
        if implied_kmh > 100.0:
            continue
        if p2.ignition is False or (p2.speed_knots * KNOTS_TO_KMH <= 3.0 and implied_kmh <= 3.0):
            continue
        total_km += seg_km
    return Decimal(f"{total_km:.2f}")


def detect_trips_for_points(
    vehicle_id: int,
    points: list[ClassifiedPoint],
    *,
    min_start_dwell_minutes: int = 10,
    min_end_dwell_minutes: int = 10,
    bounce_tolerance_seconds: int = 120,
    tz: ZoneInfo = IST,
    distance_fn: Any = None,
) -> DetectionResult:
    """Run the geofence dwell state machine over points ordered by devicetime ASC."""
    if not points:
        return DetectionResult()

    min_start_dwell = timedelta(minutes=min_start_dwell_minutes)
    min_end_dwell = timedelta(minutes=min_end_dwell_minutes)
    bounce_tol = timedelta(seconds=bounce_tolerance_seconds)
    calc_dist = distance_fn or _compute_basic_leg_distance_km

    phase = TripStateStatus.IDLE
    start_gf_id: int | None = None
    start_enter_time: datetime | None = None
    start_last_in_time: datetime | None = None
    start_exit_time: datetime | None = None
    start_out_since: datetime | None = None

    end_gf_id: int | None = None
    end_enter_time: datetime | None = None
    end_last_in_time: datetime | None = None
    end_out_since: datetime | None = None

    trip_points: list[ClassifiedPoint] = []
    trips: list[DetectedTrip] = []
    # Track last completed trip while vehicle lingers inside its END zone
    active_completed_end_gf_id: int | None = None

    def _reset_to_idle() -> None:
        nonlocal phase, start_gf_id, start_enter_time, start_last_in_time
        nonlocal start_exit_time, start_out_since, end_gf_id, end_enter_time
        nonlocal end_last_in_time, end_out_since, trip_points
        phase = TripStateStatus.IDLE
        start_gf_id = None
        start_enter_time = None
        start_last_in_time = None
        start_exit_time = None
        start_out_since = None
        end_gf_id = None
        end_enter_time = None
        end_last_in_time = None
        end_out_since = None
        trip_points = []

    for pt in points:
        t = pt.devicetime
        zt = pt.zone_type
        gf = pt.geofence_id

        if phase == TripStateStatus.IDLE:
            # While parked at END right after completing a trip, extend end_exit_time until it leaves
            if active_completed_end_gf_id is not None:
                if zt == ZoneType.END and gf == active_completed_end_gf_id and trips:
                    trips[-1].end_exit_time = t
                    continue
                active_completed_end_gf_id = None

            if zt == ZoneType.START and gf is not None:
                phase = TripStateStatus.AT_START
                start_gf_id = gf
                start_enter_time = t
                start_last_in_time = t
                start_exit_time = None
                start_out_since = None
                trip_points = [pt]

        elif phase == TripStateStatus.AT_START:
            trip_points.append(pt)
            if zt == ZoneType.START and gf == start_gf_id:
                start_last_in_time = t
                start_out_since = None
                assert start_enter_time is not None
                if (start_last_in_time - start_enter_time) >= min_start_dwell:
                    phase = TripStateStatus.LOADED
            elif zt == ZoneType.START and gf is not None:
                # Entered a different START geofence before finishing dwell
                start_gf_id = gf
                start_enter_time = t
                start_last_in_time = t
                start_exit_time = None
                start_out_since = None
                trip_points = [pt]
            elif zt == ZoneType.END:
                # Directly entered END without completing START dwell -> abort START
                _reset_to_idle()
            else:
                if start_out_since is None:
                    start_out_since = t
                if (t - start_out_since) > bounce_tol:
                    _reset_to_idle()

        elif phase == TripStateStatus.LOADED:
            trip_points.append(pt)
            if zt == ZoneType.START and gf == start_gf_id:
                start_last_in_time = t
                start_out_since = None
            elif zt == ZoneType.END and gf is not None:
                if start_exit_time is None:
                    start_exit_time = start_out_since or start_last_in_time or t
                phase = TripStateStatus.AT_END
                end_gf_id = gf
                end_enter_time = t
                end_last_in_time = t
                end_out_since = None
                if min_end_dwell.total_seconds() == 0:
                    assert start_gf_id is not None
                    assert start_enter_time is not None
                    trips.append(
                        DetectedTrip(
                            vehicle_id=vehicle_id,
                            start_geofence_id=start_gf_id,
                            end_geofence_id=end_gf_id,
                            trip_date=end_enter_time.astimezone(tz).date(),
                            start_enter_time=start_enter_time,
                            start_exit_time=start_exit_time,
                            end_enter_time=end_enter_time,
                            end_exit_time=end_last_in_time,
                            distance_km=calc_dist(trip_points),
                        )
                    )
                    active_completed_end_gf_id = end_gf_id
                    _reset_to_idle()
            else:
                if start_exit_time is None:
                    if start_out_since is None:
                        start_out_since = t
                    if (t - start_out_since) > bounce_tol:
                        start_exit_time = start_out_since

        elif phase == TripStateStatus.AT_END:
            trip_points.append(pt)
            if zt == ZoneType.END and gf == end_gf_id:
                end_last_in_time = t
                end_out_since = None
                assert end_enter_time is not None
                if (end_last_in_time - end_enter_time) >= min_end_dwell:
                    assert start_gf_id is not None
                    assert start_enter_time is not None
                    assert end_gf_id is not None
                    trips.append(
                        DetectedTrip(
                            vehicle_id=vehicle_id,
                            start_geofence_id=start_gf_id,
                            end_geofence_id=end_gf_id,
                            trip_date=end_enter_time.astimezone(tz).date(),
                            start_enter_time=start_enter_time,
                            start_exit_time=start_exit_time or start_last_in_time or start_enter_time,
                            end_enter_time=end_enter_time,
                            end_exit_time=end_last_in_time,
                            distance_km=calc_dist(trip_points),
                        )
                    )
                    completed_gf = end_gf_id
                    _reset_to_idle()
                    active_completed_end_gf_id = completed_gf
            elif zt == ZoneType.START and gf is not None:
                # Left END prematurely and entered START -> start new AT_START
                _reset_to_idle()
                phase = TripStateStatus.AT_START
                start_gf_id = gf
                start_enter_time = t
                start_last_in_time = t
                trip_points = [pt]
            else:
                if end_out_since is None:
                    end_out_since = t
                if (t - end_out_since) > bounce_tol:
                    # Premature END exit (drive-by): remain LOADED
                    phase = TripStateStatus.LOADED
                    end_gf_id = None
                    end_enter_time = None
                    end_last_in_time = None
                    end_out_since = None

    last_pt = points[-1]
    final_state = StateSnapshot(
        status=phase,
        current_start_geofence_id=start_gf_id,
        start_enter_time=start_enter_time,
        start_exit_time=start_exit_time,
        current_end_geofence_id=end_gf_id,
        end_enter_time=end_enter_time,
    )
    return DetectionResult(
        trips=trips,
        final_state=final_state,
        last_position_id=last_pt.position_id,
        last_device_time=last_pt.devicetime,
    )


def fetch_classified_positions(
    session: Session,
    device_id: int,
    since_utc_naive: datetime | None = None,
) -> list[ClassifiedPoint]:
    """Load and PostGIS-classify positions for one device ordered by devicetime ASC."""
    time_filter = "AND p.devicetime >= :since_utc" if since_utc_naive is not None else ""
    sql = text(
        f"""
        SELECT DISTINCT ON (p.devicetime, p.id)
            p.id,
            p.deviceid,
            p.devicetime,
            p.latitude,
            p.longitude,
            p.speed,
            p.attributes,
            g.id AS geofence_id,
            g.zone_type::text AS zone_type
        FROM public.tc_positions p
        LEFT JOIN fleet.geofences g
          ON g.active = true
         AND ST_Intersects(
             g.geometry,
             ST_SetSRID(ST_MakePoint(p.longitude, p.latitude), 4326)::geography
         )
        WHERE p.deviceid = :device_id
          AND p.valid = true
          {time_filter}
        ORDER BY p.devicetime ASC, p.id ASC, g.id ASC
        """
    )
    params: dict[str, Any] = {"device_id": device_id}
    if since_utc_naive is not None:
        params["since_utc"] = since_utc_naive
    rows = session.execute(sql, params).all()
    classified: list[ClassifiedPoint] = []
    for row in rows:
        dt = row.devicetime
        dt_utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        zt = ZoneType(row.zone_type) if row.zone_type else None
        classified.append(
            ClassifiedPoint(
                position_id=int(row.id),
                device_id=int(row.deviceid),
                devicetime=dt_utc,
                latitude=float(row.latitude),
                longitude=float(row.longitude),
                speed_knots=float(row.speed),
                ignition=parse_ignition(row.attributes),
                geofence_id=int(row.geofence_id) if row.geofence_id is not None else None,
                zone_type=zt,
            )
        )
    return classified


def _determine_replay_since_utc(
    session: Session,
    device_id: int,
    state: VehicleTripState | None,
    lookback_hours: int,
) -> datetime | None:
    """Compute a safe UTC naive lower bound covering lookback and delayed uploads."""
    if state is None or state.last_device_time is None:
        return None

    lookback_delta = timedelta(hours=lookback_hours)
    anchor_utc = state.last_device_time.astimezone(timezone.utc) - lookback_delta

    if state.last_position_id is not None:
        earliest_new = session.execute(
            text(
                """
                SELECT MIN(devicetime)
                FROM public.tc_positions
                WHERE deviceid = :device_id AND id > :last_pos_id
                """
            ),
            {"device_id": device_id, "last_pos_id": state.last_position_id},
        ).scalar_one_or_none()
        if earliest_new is not None:
            earliest_new_utc = (
                earliest_new.replace(tzinfo=timezone.utc)
                if earliest_new.tzinfo is None
                else earliest_new.astimezone(timezone.utc)
            )
            anchor_utc = min(anchor_utc, earliest_new_utc - timedelta(hours=2))

    if state.status != TripStateStatus.IDLE and state.start_enter_time is not None:
        anchor_utc = min(anchor_utc, state.start_enter_time.astimezone(timezone.utc))

    # Avoid slicing mid-trip if a completed GPS trip spans the lookback boundary
    spanning_trip = session.execute(
        select(CompletedTrip)
        .where(
            CompletedTrip.vehicle_id == state.vehicle_id,
            CompletedTrip.source == TripSource.GPS,
            CompletedTrip.start_enter_time <= anchor_utc,
            CompletedTrip.end_exit_time >= anchor_utc,
        )
        .order_by(CompletedTrip.start_enter_time.asc())
        .limit(1)
    ).scalar_one_or_none()
    if spanning_trip is not None and spanning_trip.start_enter_time is not None:
        anchor_utc = min(anchor_utc, spanning_trip.start_enter_time.astimezone(timezone.utc))

    return anchor_utc.replace(tzinfo=None)


def _upsert_completed_trips(session: Session, trips: list[DetectedTrip]) -> int:
    """Insert newly detected GPS trips idempotently without duplicating existing rows."""
    inserted = 0
    for trip in trips:
        existing = session.execute(
            select(CompletedTrip).where(
                and_(
                    CompletedTrip.vehicle_id == trip.vehicle_id,
                    CompletedTrip.source == TripSource.GPS,
                    CompletedTrip.start_geofence_id == trip.start_geofence_id,
                    CompletedTrip.end_geofence_id == trip.end_geofence_id,
                    CompletedTrip.start_enter_time <= trip.end_enter_time,
                    CompletedTrip.end_enter_time >= trip.start_enter_time,
                )
            )
        ).scalar_one_or_none()

        if existing is not None:
            if trip.end_exit_time and (
                existing.end_exit_time is None or trip.end_exit_time > existing.end_exit_time
            ):
                existing.end_exit_time = trip.end_exit_time
            if trip.distance_km > existing.distance_km:
                existing.distance_km = trip.distance_km
            continue

        session.add(
            CompletedTrip(
                vehicle_id=trip.vehicle_id,
                start_geofence_id=trip.start_geofence_id,
                end_geofence_id=trip.end_geofence_id,
                trip_date=trip.trip_date,
                start_enter_time=trip.start_enter_time,
                start_exit_time=trip.start_exit_time,
                end_enter_time=trip.end_enter_time,
                end_exit_time=trip.end_exit_time,
                distance_km=trip.distance_km,
                source=TripSource.GPS,
                override_id=None,
            )
        )
        inserted += 1
    return inserted


def process_vehicle_trips(
    session: Session,
    vehicle: Vehicle,
    *,
    min_start_dwell_minutes: int | None = None,
    min_end_dwell_minutes: int | None = None,
    lookback_window_hours: int | None = None,
    bounce_tolerance_seconds: int | None = None,
    distance_fn: Any = None,
) -> tuple[int, DetectionResult]:
    """Run incremental trip detection for a single active vehicle."""
    if vehicle.traccar_device_id is None:
        return 0, DetectionResult()

    settings = get_settings()
    min_start = (
        min_start_dwell_minutes
        if min_start_dwell_minutes is not None
        else settings.min_start_dwell_minutes
    )
    min_end = (
        min_end_dwell_minutes
        if min_end_dwell_minutes is not None
        else settings.min_end_dwell_minutes
    )
    lookback = (
        lookback_window_hours
        if lookback_window_hours is not None
        else settings.lookback_window_hours
    )
    bounce = (
        bounce_tolerance_seconds
        if bounce_tolerance_seconds is not None
        else settings.bounce_tolerance_seconds
    )
    tz = ZoneInfo(settings.fleet_timezone)

    state = session.execute(
        select(VehicleTripState).where(VehicleTripState.vehicle_id == vehicle.id)
    ).scalar_one_or_none()

    since_utc = _determine_replay_since_utc(session, vehicle.traccar_device_id, state, lookback)
    points = fetch_classified_positions(session, vehicle.traccar_device_id, since_utc)
    if not points:
        return 0, DetectionResult()

    result = detect_trips_for_points(
        vehicle.id,
        points,
        min_start_dwell_minutes=min_start,
        min_end_dwell_minutes=min_end,
        bounce_tolerance_seconds=bounce,
        tz=tz,
        distance_fn=distance_fn,
    )
    new_trips = _upsert_completed_trips(session, result.trips)

    max_pos_id = max(pt.position_id for pt in points)
    max_dev_time = points[-1].devicetime
    if state is None:
        state = VehicleTripState(vehicle_id=vehicle.id)
        session.add(state)

    state.last_position_id = max(state.last_position_id or 0, max_pos_id)
    state.last_device_time = (
        max_dev_time
        if state.last_device_time is None
        else max(state.last_device_time.astimezone(timezone.utc), max_dev_time)
    )
    state.status = result.final_state.status
    state.current_start_geofence_id = result.final_state.current_start_geofence_id
    state.start_enter_time = result.final_state.start_enter_time
    state.start_exit_time = result.final_state.start_exit_time
    state.current_end_geofence_id = result.final_state.current_end_geofence_id
    state.end_enter_time = result.final_state.end_enter_time

    return new_trips, result


def run_trip_worker_once(session: Session) -> dict[str, int]:
    """Run one incremental trip-detection pass over all active linked vehicles."""
    vehicles = (
        session.execute(
            select(Vehicle)
            .where(Vehicle.active.is_(True), Vehicle.traccar_device_id.is_not(None))
            .order_by(Vehicle.id)
        )
        .scalars()
        .all()
    )

    total_new_trips = 0
    for vehicle in vehicles:
        inserted, _ = process_vehicle_trips(session, vehicle)
        total_new_trips += inserted

    return {"vehicles_processed": len(vehicles), "new_trips_inserted": total_new_trips}
