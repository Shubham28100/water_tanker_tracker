"""Vehicle management CRUD and CSV/XLSX bulk upload endpoints."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Geofence, RouteAssignment, Vehicle, ZoneType
from .deps import get_current_user

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.import_fleet import (  # noqa: E402
    load_input_rows,
    normalize_vehicle_number,
    persist_validated_rows,
    validate_rows,
)

router = APIRouter(prefix="/api/vehicles", tags=["vehicles"])


class VehicleCreate(BaseModel):
    vehicle_number: str = Field(min_length=2, max_length=32)
    imei: str = Field(min_length=4, max_length=64)
    capacity_liters: int = Field(gt=0)
    active: bool = True


class VehicleUpdate(BaseModel):
    vehicle_number: str | None = Field(default=None, min_length=2, max_length=32)
    imei: str | None = Field(default=None, min_length=4, max_length=64)
    capacity_liters: int | None = Field(default=None, gt=0)
    active: bool | None = None


class VehicleOut(BaseModel):
    id: int
    vehicle_number: str
    traccar_device_id: int | None
    imei: str
    capacity_liters: int
    active: bool
    start_location: str | None = None
    end_location: str | None = None
    expected_trips_per_day: int | None = None


class VehicleListResponse(BaseModel):
    items: list[VehicleOut]
    total: int
    page: int
    page_size: int


def _sync_single_traccar_device(db: Session, vehicle_number: str, imei: str) -> int:
    row = db.execute(
        text(
            """
            INSERT INTO public.tc_devices (name, uniqueid, attributes, disabled)
            VALUES (:name, :uniqueid, '{}', false)
            ON CONFLICT (uniqueid) DO UPDATE SET name = EXCLUDED.name
            RETURNING id
            """
        ),
        {"name": vehicle_number, "uniqueid": imei},
    ).one()
    return int(row.id)


@router.get("", response_model=VehicleListResponse)
def list_vehicles(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
    search: str | None = Query(default=None),
    active_only: bool | None = Query(default=None),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> VehicleListResponse:
    """Paginated vehicle directory with optional search and active route summary."""
    base_filter = []
    if active_only is True:
        base_filter.append(Vehicle.active.is_(True))
    elif active_only is False:
        base_filter.append(Vehicle.active.is_(False))

    if search and search.strip():
        term = f"%{search.strip()}%"
        base_filter.append(
            or_(Vehicle.vehicle_number.ilike(term), Vehicle.imei.ilike(term))
        )

    total = int(
        db.execute(select(func.count(Vehicle.id)).where(*base_filter)).scalar_one()
    )

    offset = (page - 1) * page_size
    vehicles = (
        db.execute(
            select(Vehicle)
            .where(*base_filter)
            .order_by(Vehicle.vehicle_number.asc())
            .offset(offset)
            .limit(page_size)
        )
        .scalars()
        .all()
    )

    vehicle_ids = [v.id for v in vehicles]
    route_by_vid: dict[int, tuple[str, str, int]] = {}
    if vehicle_ids:
        start_gf = Geofence.__table__.alias("sg")
        end_gf = Geofence.__table__.alias("eg")
        route_rows = db.execute(
            select(
                RouteAssignment.vehicle_id,
                start_gf.c.name.label("start_name"),
                end_gf.c.name.label("end_name"),
                RouteAssignment.expected_trips_per_day,
            )
            .join(start_gf, start_gf.c.id == RouteAssignment.start_geofence_id)
            .join(end_gf, end_gf.c.id == RouteAssignment.end_geofence_id)
            .where(
                RouteAssignment.vehicle_id.in_(vehicle_ids),
                RouteAssignment.effective_to.is_(None),
            )
        ).all()
        for r in route_rows:
            route_by_vid[int(r.vehicle_id)] = (
                str(r.start_name),
                str(r.end_name),
                int(r.expected_trips_per_day),
            )

    items = []
    for v in vehicles:
        rt = route_by_vid.get(v.id)
        items.append(
            VehicleOut(
                id=v.id,
                vehicle_number=v.vehicle_number,
                traccar_device_id=v.traccar_device_id,
                imei=v.imei,
                capacity_liters=v.capacity_liters,
                active=v.active,
                start_location=rt[0] if rt else None,
                end_location=rt[1] if rt else None,
                expected_trips_per_day=rt[2] if rt else None,
            )
        )
    return VehicleListResponse(items=items, total=total, page=page, page_size=page_size)


@router.post("", response_model=VehicleOut, status_code=status.HTTP_201_CREATED)
def create_vehicle(
    body: VehicleCreate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> VehicleOut:
    """Register a vehicle and create its linked Traccar device."""
    norm_num = normalize_vehicle_number(body.vehicle_number)
    imei = body.imei.strip()

    existing = db.execute(
        select(Vehicle).where(
            or_(Vehicle.vehicle_number == norm_num, Vehicle.imei == imei)
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Vehicle number or IMEI already exists",
        )

    tc_id = _sync_single_traccar_device(db, norm_num, imei)
    vehicle = Vehicle(
        vehicle_number=norm_num,
        traccar_device_id=tc_id,
        imei=imei,
        capacity_liters=body.capacity_liters,
        active=body.active,
    )
    db.add(vehicle)
    db.commit()
    db.refresh(vehicle)
    return VehicleOut(
        id=vehicle.id,
        vehicle_number=vehicle.vehicle_number,
        traccar_device_id=vehicle.traccar_device_id,
        imei=vehicle.imei,
        capacity_liters=vehicle.capacity_liters,
        active=vehicle.active,
    )


@router.patch("/{vehicle_id}", response_model=VehicleOut)
def update_vehicle(
    vehicle_id: int,
    body: VehicleUpdate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> VehicleOut:
    """Update vehicle metadata or active flag."""
    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    if body.vehicle_number is not None:
        norm = normalize_vehicle_number(body.vehicle_number)
        dup = db.execute(
            select(Vehicle).where(Vehicle.vehicle_number == norm, Vehicle.id != vehicle_id)
        ).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(status_code=409, detail="vehicle_number already exists")
        vehicle.vehicle_number = norm

    if body.imei is not None:
        imei = body.imei.strip()
        dup = db.execute(
            select(Vehicle).where(Vehicle.imei == imei, Vehicle.id != vehicle_id)
        ).scalar_one_or_none()
        if dup is not None:
            raise HTTPException(status_code=409, detail="imei already exists")
        vehicle.imei = imei

    if body.capacity_liters is not None:
        vehicle.capacity_liters = body.capacity_liters
    if body.active is not None:
        vehicle.active = body.active

    if vehicle.traccar_device_id is not None:
        db.execute(
            text(
                "UPDATE public.tc_devices SET name = :name, uniqueid = :uid, disabled = :dis WHERE id = :id"
            ),
            {
                "name": vehicle.vehicle_number,
                "uid": vehicle.imei,
                "dis": not vehicle.active,
                "id": vehicle.traccar_device_id,
            },
        )

    db.commit()
    db.refresh(vehicle)
    return VehicleOut(
        id=vehicle.id,
        vehicle_number=vehicle.vehicle_number,
        traccar_device_id=vehicle.traccar_device_id,
        imei=vehicle.imei,
        capacity_liters=vehicle.capacity_liters,
        active=vehicle.active,
    )


@router.delete("/{vehicle_id}", response_model=VehicleOut)
def deactivate_vehicle(
    vehicle_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> VehicleOut:
    """Soft-deactivate a vehicle while preserving historical trips and reports."""
    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    vehicle.active = False
    if vehicle.traccar_device_id is not None:
        db.execute(
            text("UPDATE public.tc_devices SET disabled = true WHERE id = :id"),
            {"id": vehicle.traccar_device_id},
        )
    db.commit()
    db.refresh(vehicle)
    return VehicleOut(
        id=vehicle.id,
        vehicle_number=vehicle.vehicle_number,
        traccar_device_id=vehicle.traccar_device_id,
        imei=vehicle.imei,
        capacity_liters=vehicle.capacity_liters,
        active=vehicle.active,
    )


@router.post("/bulk-upload")
def bulk_upload_vehicles(
    file: UploadFile = File(...),
    dry_run: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Bulk upload vehicles and route assignments from .csv or .xlsx reusing Task 2.2."""
    suffix = Path(file.filename or "upload.csv").suffix.lower()
    if suffix not in (".csv", ".xlsx", ".xlsm"):
        raise HTTPException(status_code=400, detail="Only .csv and .xlsx files are supported")

    raw_bytes = file.file.read()
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(raw_bytes)
        tmp_path = Path(tmp.name)

    try:
        try:
            raw_rows = load_input_rows(tmp_path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        existing_vehicles = {
            normalize_vehicle_number(v)
            for (v,) in db.execute(select(Vehicle.vehicle_number)).all()
        }
        existing_imeis = {
            str(imei).strip() for (imei,) in db.execute(select(Vehicle.imei)).all()
        }

        start_geofences: dict[str, int] = {}
        end_geofences: dict[str, int] = {}
        for gf_id, name, zone_type in db.execute(
            select(Geofence.id, Geofence.name, Geofence.zone_type).where(
                Geofence.active.is_(True)
            )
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

        inserted = 0
        if not dry_run and valid_rows:
            inserted = persist_validated_rows(
                db,
                valid_rows,
                traccar_sync="db",
                traccar_url="",
                traccar_email="",
                traccar_password="",
            )
            db.commit()
        elif dry_run:
            inserted = len(valid_rows)

        return {
            "total_rows": len(raw_rows),
            "inserted_count": inserted,
            "skipped_count": len(rejected_rows),
            "dry_run": dry_run,
            "errors": [
                {
                    "row_number": item.row_number,
                    "vehicle_number": item.raw.get("vehicle_number", ""),
                    "reason": item.reason,
                }
                for item in rejected_rows
            ],
        }
    finally:
        tmp_path.unlink(missing_ok=True)
