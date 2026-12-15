#!/usr/bin/env python3
"""Bulk fleet importer for water tanker vehicles, Traccar devices, and route assignments.

Supports .csv and .xlsx files with pre-write row validation, duplicate detection
(both in-file and against existing database records), Traccar synchronization
(REST API or transactional DB sync helper), and CSV error reporting.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

if "app.models" in sys.modules:
    from app.config import get_settings  # noqa: E402
    from app.database import SessionLocal  # noqa: E402
    from app.models import Geofence, RouteAssignment, Vehicle, ZoneType  # noqa: E402
else:
    from backend.app.config import get_settings  # noqa: E402
    from backend.app.database import SessionLocal  # noqa: E402
    from backend.app.models import Geofence, RouteAssignment, Vehicle, ZoneType  # noqa: E402

REQUIRED_COLUMNS = (
    "vehicle_number",
    "imei",
    "capacity_liters",
    "start_location_name",
    "end_location_name",
    "expected_trips_per_day",
    "effective_from",
)

INT_PATTERN = re.compile(r"^[+-]?\d+$")


@dataclass(slots=True)
class ValidatedRow:
    """Normalized, validated import row ready for DB persistence."""

    row_number: int
    vehicle_number: str
    imei: str
    capacity_liters: int
    start_geofence_id: int
    end_geofence_id: int
    expected_trips_per_day: int
    effective_from: date


@dataclass(slots=True)
class RejectedRow:
    """Rejected input row with original values and failure reason."""

    row_number: int
    raw: dict[str, str]
    reason: str


@dataclass(slots=True)
class ImportSummary:
    """Outcome counters and timing for a bulk import run."""

    total_rows: int
    inserted_count: int
    skipped_count: int
    elapsed_seconds: float
    error_log_path: Path | None
    dry_run: bool
    rolled_back: bool


def normalize_vehicle_number(value: str) -> str:
    """Trim whitespace and uppercase a vehicle registration number."""
    return " ".join(value.strip().upper().split())


def parse_strict_positive_int(raw_value: str, field_name: str) -> int:
    """Parse a positive integer string, rejecting floats, blanks, or non-positive values."""
    cleaned = raw_value.strip()
    if not INT_PATTERN.match(cleaned):
        raise ValueError(f"{field_name} must be an integer, got {raw_value!r}")
    parsed = int(cleaned)
    if parsed <= 0:
        raise ValueError(f"{field_name} must be > 0, got {parsed}")
    return parsed


def parse_iso_date(raw_value: str, field_name: str) -> date:
    """Parse an ISO-8601 date (YYYY-MM-DD), tolerating Excel midnight timestamps."""
    cleaned = raw_value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} is required")
    if " " in cleaned and cleaned.endswith("00:00:00"):
        cleaned = cleaned.split(" ", 1)[0]
    elif "T" in cleaned and cleaned.endswith("T00:00:00"):
        cleaned = cleaned.split("T", 1)[0]
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid ISO date (YYYY-MM-DD), got {raw_value!r}") from exc


def load_input_rows(file_path: Path) -> list[dict[str, str]]:
    """Load rows as string dictionaries from a .csv or .xlsx file."""
    if not file_path.exists():
        raise FileNotFoundError(f"Input file not found: {file_path}")

    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        df = pd.read_csv(file_path, dtype=str, keep_default_na=False)
    elif suffix in (".xlsx", ".xlsm"):
        df = pd.read_excel(file_path, dtype=str, keep_default_na=False, engine="openpyxl")
    else:
        raise ValueError(f"Unsupported file format {suffix!r}; expected .csv or .xlsx")

    df.columns = [str(col).strip() for col in df.columns]
    missing = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required column(s): {', '.join(missing)}")

    rows: list[dict[str, str]] = []
    for record in df[list(REQUIRED_COLUMNS)].to_dict(orient="records"):
        rows.append({str(k): str(v) for k, v in record.items()})
    return rows


def validate_rows(
    raw_rows: list[dict[str, str]],
    existing_vehicles: set[str],
    existing_imeis: set[str],
    start_geofences: dict[str, int],
    end_geofences: dict[str, int],
) -> tuple[list[ValidatedRow], list[RejectedRow]]:
    """Validate and normalize every row before any database write."""
    valid_rows: list[ValidatedRow] = []
    rejected_rows: list[RejectedRow] = []

    seen_vehicles: set[str] = set()
    seen_imeis: set[str] = set()

    for idx, raw in enumerate(raw_rows, start=2):
        errors: list[str] = []

        vehicle_number = normalize_vehicle_number(raw.get("vehicle_number", ""))
        imei = raw.get("imei", "").strip()
        start_name = raw.get("start_location_name", "").strip()
        end_name = raw.get("end_location_name", "").strip()

        if not vehicle_number:
            errors.append("vehicle_number is required")
        elif vehicle_number in seen_vehicles:
            errors.append(f"duplicate vehicle_number in file: {vehicle_number}")
        elif vehicle_number in existing_vehicles:
            errors.append(f"vehicle_number already exists in DB: {vehicle_number}")

        if not imei:
            errors.append("imei is required")
        elif imei in seen_imeis:
            errors.append(f"duplicate imei in file: {imei}")
        elif imei in existing_imeis:
            errors.append(f"imei already exists in DB: {imei}")

        capacity_liters = 0
        try:
            capacity_liters = parse_strict_positive_int(
                raw.get("capacity_liters", ""), "capacity_liters"
            )
        except ValueError as exc:
            errors.append(str(exc))

        expected_trips = 0
        try:
            expected_trips = parse_strict_positive_int(
                raw.get("expected_trips_per_day", ""), "expected_trips_per_day"
            )
        except ValueError as exc:
            errors.append(str(exc))

        effective_from: date | None = None
        try:
            effective_from = parse_iso_date(raw.get("effective_from", ""), "effective_from")
        except ValueError as exc:
            errors.append(str(exc))

        start_geofence_id = start_geofences.get(start_name.lower())
        if not start_name:
            errors.append("start_location_name is required")
        elif start_geofence_id is None:
            errors.append(f"unknown or inactive START geofence: {start_name!r}")

        end_geofence_id = end_geofences.get(end_name.lower())
        if not end_name:
            errors.append("end_location_name is required")
        elif end_geofence_id is None:
            errors.append(f"unknown or inactive END geofence: {end_name!r}")

        if (
            start_geofence_id is not None
            and end_geofence_id is not None
            and start_geofence_id == end_geofence_id
        ):
            errors.append("start_location_name and end_location_name must differ")

        if errors:
            rejected_rows.append(
                RejectedRow(row_number=idx, raw=raw, reason="; ".join(errors))
            )
            continue

        seen_vehicles.add(vehicle_number)
        seen_imeis.add(imei)
        valid_rows.append(
            ValidatedRow(
                row_number=idx,
                vehicle_number=vehicle_number,
                imei=imei,
                capacity_liters=capacity_liters,
                start_geofence_id=start_geofence_id,  # type: ignore[arg-type]
                end_geofence_id=end_geofence_id,  # type: ignore[arg-type]
                expected_trips_per_day=expected_trips,
                effective_from=effective_from,  # type: ignore[arg-type]
            )
        )

    return valid_rows, rejected_rows


def sync_traccar_devices_db(session: Session, rows: list[ValidatedRow]) -> dict[str, int]:
    """Upsert devices in public.tc_devices inside the active SQL transaction."""
    if not rows:
        return {}

    chunk_size = 500
    uniqueid_to_id: dict[str, int] = {}

    for offset in range(0, len(rows), chunk_size):
        chunk = rows[offset : offset + chunk_size]
        placeholders = ", ".join(
            f"(:name_{i}, :uid_{i}, '{{}}', false)" for i in range(len(chunk))
        )
        params: dict[str, Any] = {}
        for i, row in enumerate(chunk):
            params[f"name_{i}"] = row.vehicle_number
            params[f"uid_{i}"] = row.imei

        stmt = text(
            f"""
            INSERT INTO public.tc_devices (name, uniqueid, attributes, disabled)
            VALUES {placeholders}
            ON CONFLICT (uniqueid) DO UPDATE SET name = EXCLUDED.name
            RETURNING id, uniqueid
            """
        )
        result = session.execute(stmt, params)
        for dev_id, uid in result.fetchall():
            uniqueid_to_id[uid] = int(dev_id)

    return uniqueid_to_id


def sync_traccar_devices_api(
    rows: list[ValidatedRow],
    api_url: str,
    email: str,
    password: str,
) -> dict[str, int]:
    """Create or fetch devices via Traccar REST API with bounded concurrency."""
    if not rows:
        return {}

    base = api_url.rstrip("/")
    cookie_jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))

    form = urllib.parse.urlencode({"email": email, "password": password}).encode("utf-8")
    login_req = urllib.request.Request(
        f"{base}/api/session",
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    with opener.open(login_req, timeout=10) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Traccar login failed with HTTP {resp.status}")

    list_req = urllib.request.Request(f"{base}/api/devices", headers={"Accept": "application/json"})
    with opener.open(list_req, timeout=15) as resp:
        existing_list = json.loads(resp.read().decode("utf-8"))
    uniqueid_to_id: dict[str, int] = {
        str(item["uniqueId"]): int(item["id"]) for item in existing_list
    }

    missing = [row for row in rows if row.imei not in uniqueid_to_id]

    def _create_one(row: ValidatedRow) -> tuple[str, int]:
        payload = json.dumps({"name": row.vehicle_number, "uniqueId": row.imei}).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/api/devices",
            data=payload,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=10) as resp:
            created = json.loads(resp.read().decode("utf-8"))
            return str(created["uniqueId"]), int(created["id"])

    if missing:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for uid, dev_id in pool.map(_create_one, missing):
                uniqueid_to_id[uid] = dev_id

    return uniqueid_to_id


def persist_validated_rows(
    session: Session,
    valid_rows: list[ValidatedRow],
    traccar_sync: str,
    traccar_url: str,
    traccar_email: str,
    traccar_password: str,
) -> int:
    """Persist Traccar devices, fleet.vehicles, and fleet.route_assignments."""
    if not valid_rows:
        return 0

    if traccar_sync == "api":
        device_map = sync_traccar_devices_api(
            valid_rows, traccar_url, traccar_email, traccar_password
        )
    else:
        device_map = sync_traccar_devices_db(session, valid_rows)

    vehicle_payload = [
        {
            "vehicle_number": row.vehicle_number,
            "traccar_device_id": device_map[row.imei],
            "imei": row.imei,
            "capacity_liters": row.capacity_liters,
            "active": True,
        }
        for row in valid_rows
    ]

    upsert_stmt = (
        pg_insert(Vehicle)
        .values(vehicle_payload)
        .on_conflict_do_update(
            index_elements=["vehicle_number"],
            set_={
                "traccar_device_id": pg_insert(Vehicle).excluded.traccar_device_id,
                "imei": pg_insert(Vehicle).excluded.imei,
                "capacity_liters": pg_insert(Vehicle).excluded.capacity_liters,
                "active": True,
            },
        )
        .returning(Vehicle.id, Vehicle.vehicle_number)
    )
    inserted_vehicles = session.execute(upsert_stmt).fetchall()
    number_to_vehicle_id = {v_num: int(v_id) for v_id, v_num in inserted_vehicles}

    route_payload = [
        {
            "vehicle_id": number_to_vehicle_id[row.vehicle_number],
            "start_geofence_id": row.start_geofence_id,
            "end_geofence_id": row.end_geofence_id,
            "expected_trips_per_day": row.expected_trips_per_day,
            "effective_from": row.effective_from,
            "effective_to": None,
        }
        for row in valid_rows
    ]
    session.execute(insert(RouteAssignment), route_payload)
    return len(valid_rows)


def write_error_csv(error_log_path: Path, rejected_rows: list[RejectedRow]) -> Path:
    """Write rejected rows and failure reasons to a CSV error log."""
    error_log_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["row_number", *REQUIRED_COLUMNS, "error_reason"]
    with error_log_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for item in rejected_rows:
            row_out = {"row_number": item.row_number, "error_reason": item.reason}
            for col in REQUIRED_COLUMNS:
                row_out[col] = item.raw.get(col, "")
            writer.writerow(row_out)
    return error_log_path


def run_import(
    session: Session,
    file_path: Path,
    *,
    dry_run: bool = False,
    rollback: bool = False,
    error_log: Path | None = None,
    traccar_sync: str = "db",
    traccar_url: str = "http://localhost:8082",
    traccar_email: str = "admin@local.dev",
    traccar_password: str = "local_dev_admin",
) -> ImportSummary:
    """Execute validation, error logging, and transactional import."""
    started = time.perf_counter()
    raw_rows = load_input_rows(file_path)

    existing_vehicles = {
        normalize_vehicle_number(v)
        for (v,) in session.execute(select(Vehicle.vehicle_number)).all()
    }
    existing_imeis = {
        str(imei).strip() for (imei,) in session.execute(select(Vehicle.imei)).all()
    }

    start_geofences: dict[str, int] = {}
    end_geofences: dict[str, int] = {}
    for gf_id, name, zone_type in session.execute(
        select(Geofence.id, Geofence.name, Geofence.zone_type).where(Geofence.active.is_(True))
    ).all():
        key = name.strip().lower()
        if zone_type == ZoneType.START:
            start_geofences[key] = int(gf_id)
        elif zone_type == ZoneType.END:
            end_geofences[key] = int(gf_id)

    valid_rows, rejected_rows = validate_rows(
        raw_rows,
        existing_vehicles=existing_vehicles,
        existing_imeis=existing_imeis,
        start_geofences=start_geofences,
        end_geofences=end_geofences,
    )

    written_error_log: Path | None = None
    if rejected_rows or error_log is not None:
        target_log = error_log or (
            REPO_ROOT / "data" / f"{file_path.stem}_import_errors_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        )
        written_error_log = write_error_csv(target_log, rejected_rows)

    inserted_count = 0
    if dry_run:
        inserted_count = len(valid_rows)
    else:
        inserted_count = persist_validated_rows(
            session,
            valid_rows,
            traccar_sync=traccar_sync,
            traccar_url=traccar_url,
            traccar_email=traccar_email,
            traccar_password=traccar_password,
        )
        if rollback:
            session.rollback()
        else:
            session.commit()

    elapsed = time.perf_counter() - started
    return ImportSummary(
        total_rows=len(raw_rows),
        inserted_count=inserted_count,
        skipped_count=len(rejected_rows),
        elapsed_seconds=elapsed,
        error_log_path=written_error_log,
        dry_run=dry_run,
        rolled_back=rollback and not dry_run,
    )


def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Bulk import water tanker vehicles and routes.")
    parser.add_argument("input_file", type=Path, help="Path to .csv or .xlsx fleet file")
    parser.add_argument("--dry-run", action="store_true", help="Validate only without writing to DB")
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="Execute writes inside a DB transaction and roll back at the end (test mode)",
    )
    parser.add_argument(
        "--error-log",
        type=Path,
        default=None,
        help="Optional CSV path for rejected rows",
    )
    parser.add_argument(
        "--traccar-sync",
        choices=("db", "api"),
        default="db",
        help="Sync Traccar devices via transactional SQL (db) or REST API (api)",
    )
    parser.add_argument(
        "--traccar-url",
        default=os.getenv("TRACCAR_API_URL", settings.traccar_base_url),
        help="Traccar REST API base URL (used when --traccar-sync api)",
    )
    parser.add_argument(
        "--traccar-email",
        default=os.getenv("TRACCAR_ADMIN_EMAIL", "admin@local.dev"),
    )
    parser.add_argument(
        "--traccar-password",
        default=os.getenv("TRACCAR_ADMIN_PASSWORD", "local_dev_admin"),
    )
    args = parser.parse_args()

    if args.rollback and args.traccar_sync == "api":
        raise SystemExit("--rollback is only supported with --traccar-sync db so Traccar stays clean.")

    with SessionLocal() as session:
        summary = run_import(
            session,
            args.input_file,
            dry_run=args.dry_run,
            rollback=args.rollback,
            error_log=args.error_log,
            traccar_sync=args.traccar_sync,
            traccar_url=args.traccar_url,
            traccar_email=args.traccar_email,
            traccar_password=args.traccar_password,
        )

    mode = "DRY-RUN" if summary.dry_run else ("TEST-ROLLBACK" if summary.rolled_back else "COMMITTED")
    print(f"=== Fleet Import Summary ({mode}) ===")
    print(f"Total rows   : {summary.total_rows}")
    print(f"Inserted     : {summary.inserted_count}" + (" (validated)" if summary.dry_run else ""))
    print(f"Skipped      : {summary.skipped_count}")
    print(f"Elapsed      : {summary.elapsed_seconds:.3f}s")
    if summary.error_log_path:
        print(f"Error CSV    : {summary.error_log_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
