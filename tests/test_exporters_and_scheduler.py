"""Tests for Excel (.xlsx) and PDF (.pdf) report exporters and IST APScheduler."""

from __future__ import annotations

from collections.abc import Generator
from datetime import date
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.database import engine, get_db
from backend.app.main import create_app
from backend.app.models import DevicePushToken, RouteAssignment, Vehicle
from backend.app.scheduler import create_scheduler, run_daily_archive_and_alerts


@pytest.fixture()
def export_db() -> Generator[tuple[TestClient, Session], None, None]:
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


def _seed_export_fixture(session: Session) -> None:
    session.execute(text("UPDATE fleet.vehicles SET active = false"))
    gf_rows = session.execute(
        text(
            """
            INSERT INTO fleet.geofences (name, zone_type, geometry, center_lat, center_lon, radius_meters, active)
            VALUES
              ('Exp Start', 'START', ST_Buffer(ST_SetSRID(ST_MakePoint(75.60, 17.80), 4326)::geography, 150)::geography, 17.80, 75.60, 150, true),
              ('Exp End', 'END', ST_Buffer(ST_SetSRID(ST_MakePoint(75.65, 17.82), 4326)::geography, 200)::geography, 17.82, 75.65, 200, true)
            RETURNING id, name
            """
        )
    ).all()
    gf = {r.name: int(r.id) for r in gf_rows}

    v_zero = Vehicle(
        vehicle_number="MH-13-EXP-0001",
        traccar_device_id=None,
        imei="666000111222331",
        capacity_liters=10000,
        active=True,
    )
    session.add(v_zero)
    session.flush()

    session.add(
        RouteAssignment(
            vehicle_id=v_zero.id,
            start_geofence_id=gf["Exp Start"],
            end_geofence_id=gf["Exp End"],
            expected_trips_per_day=3,
            effective_from=date(2026, 11, 1),
            effective_to=None,
        )
    )
    session.add(
        DevicePushToken(
            user_id="admin",
            expo_push_token="ExponentPushToken[export-test-001]",
            platform="android",
            active=True,
        )
    )
    session.flush()


def test_export_xlsx_and_pdf_endpoints(export_db: tuple[TestClient, Session]) -> None:
    client, session = export_db
    _seed_export_fixture(session)

    settings = get_settings()
    token = client.post(
        "/api/auth/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    xlsx_resp = client.get(
        "/api/reports/export/xlsx?period_type=daily&start_date=2026-12-01",
        headers=headers,
    )
    assert xlsx_resp.status_code == 200
    assert (
        xlsx_resp.headers["content-type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    wb = load_workbook(BytesIO(xlsx_resp.content))
    ws = wb.active
    assert ws.freeze_panes == "A5"
    headers_row = [ws.cell(row=4, column=c).value for c in range(1, 7)]
    assert headers_row == [
        "Vehicle Number",
        "Start Location",
        "End Location",
        "Trips Expected",
        "Trips Completed",
        "Distance Travelled (km)",
    ]
    assert ws.cell(row=5, column=1).value == "MH-13-EXP-0001"
    # Zero completed trips vs 3 expected -> red highlight fill
    assert ws.cell(row=5, column=1).fill.start_color.rgb.endswith("FDE2E1")
    # Bold TOTAL row at row 6
    assert ws.cell(row=6, column=1).value == "TOTAL"
    assert ws.cell(row=6, column=1).font.bold is True
    assert ws.cell(row=6, column=4).value == 3

    pdf_resp = client.get(
        "/api/reports/export/pdf?period_type=daily&start_date=2026-12-01",
        headers=headers,
    )
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.content.startswith(b"%PDF-")
    assert len(pdf_resp.content) > 1000


def test_scheduler_daily_weekly_monthly_archive_and_expo_alerts(
    export_db: tuple[TestClient, Session],
    tmp_path: Path,
) -> None:
    _, session = export_db
    _seed_export_fixture(session)

    sent_payloads: list[dict] = []

    def _fake_post(url: str, json: list[dict], timeout: float) -> SimpleNamespace:
        sent_payloads.append({"url": url, "messages": json, "timeout": timeout})
        return SimpleNamespace(status_code=200)

    # 2026-12-07 is a Monday -> archives Daily (Dec 06) AND Weekly (Nov 30..Dec 06)
    res_mon = run_daily_archive_and_alerts(
        session,
        reference_date_ist=date(2026, 12, 7),
        output_dir=tmp_path,
        http_post=_fake_post,
    )
    assert len(res_mon["archived_files"]) == 4  # daily xlsx+pdf, weekly xlsx+pdf
    assert "MH-13-EXP-0001" in res_mon["zero_trip_vehicles"]
    assert res_mon["alerts_sent"] >= 1
    assert sent_payloads[0]["messages"][0]["to"] == "ExponentPushToken[export-test-001]"

    # 2026-12-01 is 1st of month -> archives Daily + Monthly (Nov)
    res_1st = run_daily_archive_and_alerts(
        session,
        reference_date_ist=date(2026, 12, 1),
        output_dir=tmp_path,
        http_post=_fake_post,
    )
    assert len(res_1st["archived_files"]) == 4

    for path_str in res_mon["archived_files"] + res_1st["archived_files"]:
        assert Path(path_str).exists()

    sched = create_scheduler()
    job_ids = {j.id for j in sched.get_jobs()}
    assert "incremental_trip_worker" in job_ids
    assert "daily_ist_archive_and_alerts" in job_ids
