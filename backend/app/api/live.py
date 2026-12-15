"""Live fleet positions GeoJSON FeatureCollection endpoint."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..database import get_db
from .deps import get_current_user

IST = ZoneInfo("Asia/Kolkata")
KNOTS_TO_KMH = 1.852
OFFLINE_THRESHOLD = timedelta(minutes=15)

router = APIRouter(prefix="/api", tags=["live"])


def _parse_ignition(raw: str | None) -> bool | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
        val = data.get("ignition")
        return bool(val) if isinstance(val, (bool, int)) else None
    except (json.JSONDecodeError, TypeError):
        return None


@router.get("/live-positions")
def get_live_positions(
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Return a compact GeoJSON FeatureCollection for all active fleet vehicles."""
    now_utc = datetime.now(timezone.utc)
    today_ist = now_utc.astimezone(IST).date()

    sql = text(
        """
        SELECT
            v.id AS vehicle_id,
            v.vehicle_number,
            lp.latitude,
            lp.longitude,
            lp.speed,
            lp.devicetime,
            lp.attributes,
            sg.name AS start_location,
            eg.name AS end_location,
            COALESCE(ra.expected_trips_per_day, 0) AS trips_expected_today,
            COALESCE(tc.trips_completed, 0) AS trips_completed_today
        FROM fleet.vehicles v
        LEFT JOIN LATERAL (
            SELECT p.latitude, p.longitude, p.speed, p.devicetime, p.attributes
            FROM public.tc_positions p
            WHERE p.deviceid = v.traccar_device_id
              AND p.valid = true
            ORDER BY p.devicetime DESC, p.id DESC
            LIMIT 1
        ) lp ON v.traccar_device_id IS NOT NULL
        LEFT JOIN fleet.route_assignments ra
          ON ra.vehicle_id = v.id
         AND ra.effective_from <= :today_ist
         AND (ra.effective_to IS NULL OR ra.effective_to >= :today_ist)
        LEFT JOIN fleet.geofences sg ON sg.id = ra.start_geofence_id
        LEFT JOIN fleet.geofences eg ON eg.id = ra.end_geofence_id
        LEFT JOIN (
            SELECT vehicle_id, COUNT(*)::int AS trips_completed
            FROM fleet.completed_trips
            WHERE trip_date = :today_ist
            GROUP BY vehicle_id
        ) tc ON tc.vehicle_id = v.id
        WHERE v.active = true
        ORDER BY v.vehicle_number ASC
        """
    )

    rows = db.execute(sql, {"today_ist": today_ist}).all()
    features: list[dict[str, Any]] = []

    for r in rows:
        lat = float(r.latitude) if r.latitude is not None else None
        lon = float(r.longitude) if r.longitude is not None else None
        speed_kmh = round(float(r.speed) * KNOTS_TO_KMH, 1) if r.speed is not None else 0.0
        ignition = _parse_ignition(r.attributes)

        last_seen_iso: str | None = None
        vehicle_status = "OFFLINE"
        if r.devicetime is not None:
            dt_utc = (
                r.devicetime.replace(tzinfo=timezone.utc)
                if r.devicetime.tzinfo is None
                else r.devicetime.astimezone(timezone.utc)
            )
            last_seen_iso = dt_utc.astimezone(IST).isoformat()
            if (now_utc - dt_utc) <= OFFLINE_THRESHOLD:
                vehicle_status = "MOVING" if speed_kmh > 3.0 else "IDLE"

        geometry = (
            {"type": "Point", "coordinates": [lon, lat]}
            if lat is not None and lon is not None
            else None
        )
        features.append(
            {
                "type": "Feature",
                "geometry": geometry,
                "properties": {
                    "vehicle_id": int(r.vehicle_id),
                    "vehicle_number": str(r.vehicle_number),
                    "lat": lat,
                    "lon": lon,
                    "speed_kmh": speed_kmh,
                    "ignition": ignition,
                    "last_seen": last_seen_iso,
                    "status": vehicle_status,
                    "start_location": r.start_location,
                    "end_location": r.end_location,
                    "trips_completed_today": int(r.trips_completed_today),
                    "trips_expected_today": int(r.trips_expected_today),
                },
            }
        )

    return {"type": "FeatureCollection", "features": features}
