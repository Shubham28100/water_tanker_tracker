"""API integration tests for Phase 4 endpoints using rolled-back DB savepoints."""

from __future__ import annotations

import io
from collections.abc import Generator
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.database import engine, get_db
from backend.app.main import create_app
from backend.app.models import CompletedTrip, TripSource


@pytest.fixture()
def api_client() -> Generator[tuple[TestClient, Session], None, None]:
    """Yield a FastAPI TestClient and DB session wrapped in a rolled-back transaction."""
    connection = engine.connect()
    outer_tx = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")

    app = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as client:
            yield client, session
    finally:
        app.dependency_overrides.clear()
        session.close()
        outer_tx.rollback()
        connection.close()


def _auth_headers(client: TestClient) -> dict[str, str]:
    settings = get_settings()
    resp = client.post(
        "/api/auth/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_health_and_jwt_auth_flow(api_client: tuple[TestClient, Session]) -> None:
    client, _ = api_client
    assert client.get("/health").status_code == 200
    assert client.get("/api/vehicles").status_code == 401

    bad = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401

    settings = get_settings()
    login = client.post(
        "/api/auth/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    assert login.status_code == 200
    tokens = login.json()
    assert tokens["access_token"]
    assert tokens["refresh_token"]

    refreshed = client.post(
        "/api/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["access_token"]

    me = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {refreshed.json()['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["username"] == settings.admin_username


def test_register_push_token(api_client: tuple[TestClient, Session]) -> None:
    client, _ = api_client
    headers = _auth_headers(client)

    res1 = client.post(
        "/api/notifications/register-token",
        json={"expo_push_token": "ExponentPushToken[test-token-12345]", "platform": "android"},
        headers=headers,
    )
    assert res1.status_code == 200
    assert res1.json()["active"] is True

    res2 = client.post(
        "/api/notifications/register-token",
        json={"expo_push_token": "ExponentPushToken[test-token-12345]", "platform": "ios"},
        headers=headers,
    )
    assert res2.status_code == 200
    assert res2.json()["platform"] == "ios"


def test_vehicles_geofences_routes_overrides_and_live_positions(
    api_client: tuple[TestClient, Session],
) -> None:
    client, session = api_client
    headers = _auth_headers(client)

    # 1. Create START (circle) & END (GeoJSON polygon) geofences
    gf_start = client.post(
        "/api/geofences",
        json={
            "name": "API Test Start",
            "zone_type": "START",
            "center_lat": 17.610,
            "center_lon": 75.410,
            "radius_meters": 150,
        },
        headers=headers,
    )
    assert gf_start.status_code == 201
    start_id = gf_start.json()["id"]

    gf_end_1 = client.post(
        "/api/geofences",
        json={
            "name": "API Test End 1",
            "zone_type": "END",
            "geojson": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [75.450, 17.630],
                        [75.454, 17.630],
                        [75.454, 17.634],
                        [75.450, 17.634],
                        [75.450, 17.630],
                    ]
                ],
            },
        },
        headers=headers,
    )
    assert gf_end_1.status_code == 201
    end1_id = gf_end_1.json()["id"]

    gf_end_2 = client.post(
        "/api/geofences",
        json={
            "name": "API Test End 2",
            "zone_type": "END",
            "center_lat": 17.650,
            "center_lon": 75.470,
            "radius_meters": 200,
        },
        headers=headers,
    )
    assert gf_end_2.status_code == 201
    end2_id = gf_end_2.json()["id"]

    # 2. Create vehicle, update, search, bulk-upload CSV
    v_res = client.post(
        "/api/vehicles",
        json={
            "vehicle_number": "mh-13-api-0001",
            "imei": "888000111222331",
            "capacity_liters": 12000,
        },
        headers=headers,
    )
    assert v_res.status_code == 201
    vehicle = v_res.json()
    assert vehicle["vehicle_number"] == "MH-13-API-0001"
    vid = vehicle["id"]

    patch_res = client.patch(
        f"/api/vehicles/{vid}",
        json={"capacity_liters": 15000},
        headers=headers,
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["capacity_liters"] == 15000

    search_res = client.get("/api/vehicles?search=API-0001", headers=headers)
    assert search_res.status_code == 200
    assert search_res.json()["total"] == 1

    csv_body = (
        "vehicle_number,imei,capacity_liters,start_location_name,end_location_name,expected_trips_per_day,effective_from\n"
        "MH-13-API-0002,888000111222332,10000,API Test Start,API Test End 1,3,2026-12-10\n"
    )
    bulk_res = client.post(
        "/api/vehicles/bulk-upload",
        files={"file": ("fleet.csv", io.BytesIO(csv_body.encode("utf-8")), "text/csv")},
        headers=headers,
    )
    assert bulk_res.status_code == 200
    assert bulk_res.json()["inserted_count"] == 1
    assert bulk_res.json()["skipped_count"] == 0

    # 3. Route assignment creation & automatic closing of prior assignment
    ra1 = client.post(
        "/api/route-assignments",
        json={
            "vehicle_id": vid,
            "start_geofence_id": start_id,
            "end_geofence_id": end1_id,
            "expected_trips_per_day": 3,
            "effective_from": "2026-12-10",
        },
        headers=headers,
    )
    assert ra1.status_code == 201

    ra2 = client.post(
        "/api/route-assignments",
        json={
            "vehicle_id": vid,
            "start_geofence_id": start_id,
            "end_geofence_id": end2_id,
            "expected_trips_per_day": 4,
            "effective_from": "2026-12-15",
        },
        headers=headers,
    )
    assert ra2.status_code == 201

    history = client.get(f"/api/route-assignments?vehicle_id={vid}", headers=headers).json()
    assert len(history) == 2
    assert history[0]["effective_to"] is None
    assert history[1]["effective_to"] == "2026-12-14"

    # 4. Manual override writes manual_overrides + MANUAL_OVERRIDE completed_trips
    ov_res = client.post(
        "/api/overrides",
        json={
            "vehicle_id": vid,
            "trip_date": date.today().isoformat(),
            "start_geofence_id": start_id,
            "end_geofence_id": end2_id,
            "trips_delta": 2,
            "distance_km": 24.5,
            "reason": "GPS unit lost cellular signal",
        },
        headers=headers,
    )
    assert ov_res.status_code == 201
    ov_id = ov_res.json()["id"]

    ov_trips = (
        session.execute(
            select(CompletedTrip).where(
                CompletedTrip.override_id == ov_id,
                CompletedTrip.source == TripSource.MANUAL_OVERRIDE,
            )
        )
        .scalars()
        .all()
    )
    assert len(ov_trips) == 2

    ov_list = client.get(f"/api/overrides?vehicle_id={vid}", headers=headers)
    assert ov_list.status_code == 200
    assert len(ov_list.json()) == 1

    # 5. Insert fresh moving ping and verify /api/live-positions GeoJSON
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    session.execute(
        text(
            """
            INSERT INTO public.tc_positions
            (protocol, deviceid, servertime, devicetime, fixtime, valid, latitude, longitude, altitude, speed, course, attributes, accuracy)
            VALUES ('osmand', :dev, :now, :now, :now, true, 17.620, 75.420, 550, 20.0, 90, :attr, 5)
            """
        ),
        {"dev": vehicle["traccar_device_id"], "now": now_utc, "attr": '{"ignition": true}'},
    )
    session.flush()

    live = client.get("/api/live-positions", headers=headers)
    assert live.status_code == 200
    fc = live.json()
    assert fc["type"] == "FeatureCollection"
    api_feat = next(
        f for f in fc["features"] if f["properties"]["vehicle_number"] == "MH-13-API-0001"
    )
    assert api_feat["properties"]["status"] == "MOVING"
    assert api_feat["properties"]["speed_kmh"] == pytest.approx(37.0, abs=0.2)
    assert api_feat["properties"]["trips_completed_today"] == 2
    assert api_feat["properties"]["trips_expected_today"] == 4

    # 6. Deactivate vehicle & delete geofence
    del_v = client.delete(f"/api/vehicles/{vid}", headers=headers)
    assert del_v.status_code == 200
    assert del_v.json()["active"] is False

    del_gf = client.delete(f"/api/geofences/{start_id}", headers=headers)
    assert del_gf.status_code == 200
