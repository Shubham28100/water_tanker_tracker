#!/usr/bin/env python3
"""Repeatable development seed script for Sangola/Solapur geofences, vehicles, and routes.

Idempotently seeds:
  - 2 START geofences (water-filling stations, 150m circular PostGIS Geography SRID 4326)
  - 3 END geofences (village drop-off points, 200m circular PostGIS Geography SRID 4326)
  - 5 water tankers (MH-13-WT-0001 .. MH-13-WT-0005) synced to public.tc_devices
  - 5 active route assignments (2 to 4 expected trips per day)
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import get_settings  # noqa: E402
from backend.app.database import SessionLocal  # noqa: E402
from backend.app.models import RouteAssignment, Vehicle, ZoneType  # noqa: E402

SEED_GEOFENCES: list[dict[str, Any]] = [
    # 2 START water-filling stations around Sangola, Solapur (150m radius)
    {
        "name": "Sangola WTP Fill Station 1",
        "zone_type": ZoneType.START.value,
        "center_lat": 17.4378,
        "center_lon": 75.1939,
        "radius_meters": 150.0,
    },
    {
        "name": "Man River Borewell Station 2",
        "zone_type": ZoneType.START.value,
        "center_lat": 17.4465,
        "center_lon": 75.1825,
        "radius_meters": 150.0,
    },
    # 3 END village drop-off points in Sangola taluka, Solapur (200m radius)
    {
        "name": "Kadlas Village Drop-off",
        "zone_type": ZoneType.END.value,
        "center_lat": 17.4792,
        "center_lon": 75.2415,
        "radius_meters": 200.0,
    },
    {
        "name": "Waki Shivne Drop-off",
        "zone_type": ZoneType.END.value,
        "center_lat": 17.4125,
        "center_lon": 75.2360,
        "radius_meters": 200.0,
    },
    {
        "name": "Jawala Village Drop-off",
        "zone_type": ZoneType.END.value,
        "center_lat": 17.4540,
        "center_lon": 75.1345,
        "radius_meters": 200.0,
    },
]

SEED_VEHICLES: list[dict[str, Any]] = [
    {
        "vehicle_number": "MH-13-WT-0001",
        "imei": "358902000000001",
        "capacity_liters": 10000,
        "start_name": "Sangola WTP Fill Station 1",
        "end_name": "Kadlas Village Drop-off",
        "expected_trips_per_day": 3,
    },
    {
        "vehicle_number": "MH-13-WT-0002",
        "imei": "358902000000002",
        "capacity_liters": 12000,
        "start_name": "Sangola WTP Fill Station 1",
        "end_name": "Waki Shivne Drop-off",
        "expected_trips_per_day": 4,
    },
    {
        "vehicle_number": "MH-13-WT-0003",
        "imei": "358902000000003",
        "capacity_liters": 15000,
        "start_name": "Man River Borewell Station 2",
        "end_name": "Jawala Village Drop-off",
        "expected_trips_per_day": 2,
    },
    {
        "vehicle_number": "MH-13-WT-0004",
        "imei": "358902000000004",
        "capacity_liters": 10000,
        "start_name": "Man River Borewell Station 2",
        "end_name": "Kadlas Village Drop-off",
        "expected_trips_per_day": 3,
    },
    {
        "vehicle_number": "MH-13-WT-0005",
        "imei": "358902000000005",
        "capacity_liters": 20000,
        "start_name": "Sangola WTP Fill Station 1",
        "end_name": "Jawala Village Drop-off",
        "expected_trips_per_day": 2,
    },
]


def upsert_geofences(session: Session) -> dict[str, int]:
    """Idempotently upsert the 5 circular PostGIS Geography(POLYGON, 4326) geofences."""
    name_to_id: dict[str, int] = {}
    stmt = text(
        """
        INSERT INTO fleet.geofences (
            name, zone_type, geometry, center_lat, center_lon, radius_meters, active
        )
        VALUES (
            :name,
            CAST(:zone_type AS fleet.zone_type),
            ST_Buffer(
                ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography,
                :radius
            )::geography,
            :lat,
            :lon,
            :radius,
            true
        )
        ON CONFLICT (name) DO UPDATE SET
            zone_type = EXCLUDED.zone_type,
            geometry = EXCLUDED.geometry,
            center_lat = EXCLUDED.center_lat,
            center_lon = EXCLUDED.center_lon,
            radius_meters = EXCLUDED.radius_meters,
            active = true
        RETURNING id, name
        """
    )
    for gf in SEED_GEOFENCES:
        row = session.execute(
            stmt,
            {
                "name": gf["name"],
                "zone_type": gf["zone_type"],
                "lat": gf["center_lat"],
                "lon": gf["center_lon"],
                "radius": gf["radius_meters"],
            },
        ).one()
        name_to_id[str(row.name)] = int(row.id)
    return name_to_id


def _sync_traccar_via_api(api_url: str, email: str, password: str) -> dict[str, int] | None:
    """Register/fetch seed devices via Traccar REST API if Traccar is reachable."""
    base = api_url.rstrip("/")
    cookie_jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))
    try:
        form = urllib.parse.urlencode({"email": email, "password": password}).encode("utf-8")
        login_req = urllib.request.Request(
            f"{base}/api/session",
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        with opener.open(login_req, timeout=3) as resp:
            if resp.status != 200:
                return None

        list_req = urllib.request.Request(
            f"{base}/api/devices", headers={"Accept": "application/json"}
        )
        with opener.open(list_req, timeout=5) as resp:
            existing = {str(d["uniqueId"]): int(d["id"]) for d in json.loads(resp.read())}

        result: dict[str, int] = {}
        for item in SEED_VEHICLES:
            uid = item["imei"]
            if uid in existing:
                result[uid] = existing[uid]
                continue
            payload = json.dumps({"name": item["vehicle_number"], "uniqueId": uid}).encode("utf-8")
            create_req = urllib.request.Request(
                f"{base}/api/devices",
                data=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            with opener.open(create_req, timeout=5) as resp:
                created = json.loads(resp.read())
                result[uid] = int(created["id"])
        return result
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def upsert_traccar_devices(session: Session) -> dict[str, int]:
    """Ensure all 5 seed vehicles exist in public.tc_devices (API first, SQL fallback)."""
    settings = get_settings()
    api_url = os.getenv("TRACCAR_API_URL", settings.traccar_base_url)
    email = os.getenv("TRACCAR_ADMIN_EMAIL", "admin@local.dev")
    password = os.getenv("TRACCAR_ADMIN_PASSWORD", "local_dev_admin")

    api_map = _sync_traccar_via_api(api_url, email, password)
    if api_map is not None:
        return api_map

    sql = text(
        """
        INSERT INTO public.tc_devices (name, uniqueid, attributes, disabled)
        VALUES (:name, :uniqueid, '{}', false)
        ON CONFLICT (uniqueid) DO UPDATE SET name = EXCLUDED.name
        RETURNING id, uniqueid
        """
    )
    device_map: dict[str, int] = {}
    for item in SEED_VEHICLES:
        row = session.execute(
            sql, {"name": item["vehicle_number"], "uniqueid": item["imei"]}
        ).one()
        device_map[str(row.uniqueid)] = int(row.id)
    return device_map


def upsert_vehicles_and_routes(
    session: Session,
    geofence_ids: dict[str, int],
    device_ids: dict[str, int],
) -> None:
    """Idempotently upsert the 5 vehicles and their active route assignments."""
    effective_from = date(2026, 12, 1)

    for item in SEED_VEHICLES:
        stmt = (
            pg_insert(Vehicle)
            .values(
                vehicle_number=item["vehicle_number"],
                traccar_device_id=device_ids[item["imei"]],
                imei=item["imei"],
                capacity_liters=item["capacity_liters"],
                active=True,
            )
            .on_conflict_do_update(
                index_elements=["vehicle_number"],
                set_={
                    "traccar_device_id": device_ids[item["imei"]],
                    "imei": item["imei"],
                    "capacity_liters": item["capacity_liters"],
                    "active": True,
                },
            )
            .returning(Vehicle.id)
        )
        vehicle_id = int(session.execute(stmt).scalar_one())

        existing_route = session.execute(
            select(RouteAssignment).where(
                RouteAssignment.vehicle_id == vehicle_id,
                RouteAssignment.effective_to.is_(None),
            )
        ).scalar_one_or_none()

        start_id = geofence_ids[item["start_name"]]
        end_id = geofence_ids[item["end_name"]]

        if existing_route is not None:
            existing_route.start_geofence_id = start_id
            existing_route.end_geofence_id = end_id
            existing_route.expected_trips_per_day = item["expected_trips_per_day"]
            existing_route.effective_from = effective_from
        else:
            session.add(
                RouteAssignment(
                    vehicle_id=vehicle_id,
                    start_geofence_id=start_id,
                    end_geofence_id=end_id,
                    expected_trips_per_day=item["expected_trips_per_day"],
                    effective_from=effective_from,
                    effective_to=None,
                )
            )


def seed_all(session: Session) -> None:
    """Run the full idempotent development seed inside a single session."""
    geofence_ids = upsert_geofences(session)
    device_ids = upsert_traccar_devices(session)
    upsert_vehicles_and_routes(session, geofence_ids, device_ids)
    session.commit()


def main() -> int:
    with SessionLocal() as session:
        seed_all(session)
    print(
        f"Seeded {len(SEED_GEOFENCES)} geofences, {len(SEED_VEHICLES)} Traccar devices, "
        f"vehicles, and active route assignments."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
