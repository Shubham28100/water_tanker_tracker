"""Tests for the bulk fleet importer (scripts/import_fleet.py)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import func, select, text

from backend.app.database import SessionLocal
from backend.app.models import Geofence, RouteAssignment, Vehicle, ZoneType
from scripts.import_fleet import (
    load_input_rows,
    normalize_vehicle_number,
    run_import,
    validate_rows,
)

SAMPLE_CSV = Path(__file__).resolve().parents[1] / "scripts" / "sample_500_fleet.csv"


def _seed_sample_geofences(session) -> None:
    """Insert Sangola START/END geofences inside the active test transaction."""
    polygon_wkt = "SRID=4326;POLYGON((75.18 17.43, 75.19 17.43, 75.19 17.44, 75.18 17.44, 75.18 17.43))"
    geofences = [
        ("Sangola Fill Station A", ZoneType.START, 17.435, 75.185),
        ("Sangola Fill Station B", ZoneType.START, 17.438, 75.190),
        ("Sangola Ward 1", ZoneType.END, 17.440, 75.195),
        ("Sangola Ward 2", ZoneType.END, 17.442, 75.198),
        ("Sangola Ward 3", ZoneType.END, 17.445, 75.202),
    ]
    for name, zone_type, lat, lon in geofences:
        existing = session.execute(
            select(Geofence.id).where(Geofence.name == name)
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                Geofence(
                    name=name,
                    zone_type=zone_type,
                    geometry=polygon_wkt,
                    center_lat=lat,
                    center_lon=lon,
                    radius_meters=250.0,
                    active=True,
                )
            )
    session.flush()


def test_validation_rejects_duplicates_bad_ints_and_bad_dates(tmp_path: Path) -> None:
    """Validate normalization, in-file/DB duplicate checks, positive ints, and ISO dates."""
    raw_rows = [
        {
            "vehicle_number": "  mh-13-ab-1001 ",
            "imei": "111111111111111",
            "capacity_liters": "10000",
            "start_location_name": "Start A",
            "end_location_name": "End 1",
            "expected_trips_per_day": "4",
            "effective_from": "2026-12-01",
        },
        {
            "vehicle_number": "MH-13-AB-1001",  # duplicate normalized vehicle_number in file
            "imei": "222222222222222",
            "capacity_liters": "10000",
            "start_location_name": "Start A",
            "end_location_name": "End 1",
            "expected_trips_per_day": "3",
            "effective_from": "2026-12-01",
        },
        {
            "vehicle_number": "MH-13-AB-1002",
            "imei": "111111111111111",  # duplicate imei in file
            "capacity_liters": "10000",
            "start_location_name": "Start A",
            "end_location_name": "End 1",
            "expected_trips_per_day": "3",
            "effective_from": "2026-12-01",
        },
        {
            "vehicle_number": "MH-13-AB-9999",  # existing in DB
            "imei": "999999999999999",  # existing in DB
            "capacity_liters": "0",
            "start_location_name": "Start A",
            "end_location_name": "End 1",
            "expected_trips_per_day": "-2",
            "effective_from": "15-12-2026",
        },
    ]

    valid, rejected = validate_rows(
        raw_rows,
        existing_vehicles={"MH-13-AB-9999"},
        existing_imeis={"999999999999999"},
        start_geofences={"start a": 1},
        end_geofences={"end 1": 2},
    )

    assert len(valid) == 1
    assert valid[0].vehicle_number == "MH-13-AB-1001"
    assert valid[0].effective_from == date(2026, 12, 1)
    assert len(rejected) == 3
    assert "duplicate vehicle_number" in rejected[0].reason
    assert "duplicate imei" in rejected[1].reason
    assert "already exists in DB" in rejected[2].reason
    assert "must be > 0" in rejected[2].reason
    assert "valid ISO date" in rejected[2].reason


def test_load_xlsx_file(tmp_path: Path) -> None:
    """Verify .xlsx input loading with openpyxl."""
    xlsx_path = tmp_path / "fleet.xlsx"
    df = pd.DataFrame(
        [
            {
                "vehicle_number": "mh-13-xy-0001",
                "imei": "358901999999991",
                "capacity_liters": 12000,
                "start_location_name": "Start A",
                "end_location_name": "End 1",
                "expected_trips_per_day": 5,
                "effective_from": "2026-12-10",
            }
        ]
    )
    df.to_excel(xlsx_path, index=False, engine="openpyxl")
    rows = load_input_rows(xlsx_path)
    assert len(rows) == 1
    assert normalize_vehicle_number(rows[0]["vehicle_number"]) == "MH-13-XY-0001"


def test_500_row_dry_run_and_transactional_import_under_5s(tmp_path: Path) -> None:
    """Verify 500-row CSV imports cleanly in dry-run and rolled-back transaction < 5s."""
    assert SAMPLE_CSV.exists()
    # Generate a 500-row CSV with a dedicated test prefix so dev seed data never collides
    test_csv = tmp_path / "test_500_fleet.csv"
    sample_df = pd.read_csv(SAMPLE_CSV, dtype=str)
    sample_df["vehicle_number"] = [f"MH-13-TST-{i:04d}" for i in range(1, 501)]
    sample_df["imei"] = [f"99990100000{i:04d}" for i in range(1, 501)]
    sample_df.to_csv(test_csv, index=False)

    with SessionLocal() as session:
        before_vehicles = session.execute(select(func.count()).select_from(Vehicle)).scalar_one()
        before_routes = session.execute(select(func.count()).select_from(RouteAssignment)).scalar_one()
        before_tc = session.execute(
            text("SELECT count(*) FROM public.tc_devices WHERE uniqueid LIKE '99990100000%'")
        ).scalar_one()

        _seed_sample_geofences(session)

        dry_err = tmp_path / "dry_errors.csv"
        dry_summary = run_import(
            session,
            test_csv,
            dry_run=True,
            error_log=dry_err,
        )
        assert dry_summary.total_rows == 500
        assert dry_summary.inserted_count == 500
        assert dry_summary.skipped_count == 0
        assert dry_summary.elapsed_seconds < 5.0

        tx_err = tmp_path / "tx_errors.csv"
        tx_summary = run_import(
            session,
            test_csv,
            dry_run=False,
            rollback=True,
            error_log=tx_err,
            traccar_sync="db",
        )
        assert tx_summary.total_rows == 500
        assert tx_summary.inserted_count == 500
        assert tx_summary.skipped_count == 0
        assert tx_summary.rolled_back is True
        assert tx_summary.elapsed_seconds < 5.0
        print(
            f"\n[500-row benchmark] dry_run={dry_summary.elapsed_seconds:.3f}s, "
            f"tx_rollback={tx_summary.elapsed_seconds:.3f}s"
        )

        # Confirm rollback restored exact pre-test counts
        assert session.execute(select(func.count()).select_from(Vehicle)).scalar_one() == before_vehicles
        assert session.execute(select(func.count()).select_from(RouteAssignment)).scalar_one() == before_routes
        assert (
            session.execute(
                text("SELECT count(*) FROM public.tc_devices WHERE uniqueid LIKE '99990100000%'")
            ).scalar_one()
            == before_tc
        )
