"""Manual override endpoints writing audited completed_trips rows."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import CompletedTrip, Geofence, ManualOverride, TripSource, Vehicle, ZoneType
from .deps import get_current_user

IST = ZoneInfo("Asia/Kolkata")
router = APIRouter(prefix="/api/overrides", tags=["overrides"])


class OverrideCreate(BaseModel):
    vehicle_id: int
    trip_date: date
    start_geofence_id: int
    end_geofence_id: int
    trips_delta: int = Field(gt=0, le=50)
    distance_km: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    reason: str = Field(min_length=3, max_length=500)
    operator_name: str | None = Field(default=None, max_length=128)


class OverrideOut(BaseModel):
    id: int
    vehicle_id: int
    vehicle_number: str
    trip_date: date
    start_geofence_id: int
    start_location: str
    end_geofence_id: int
    end_location: str
    trips_delta: int
    distance_km: float
    operator_name: str
    reason: str
    created_at: datetime


@router.get("", response_model=list[OverrideOut])
def list_overrides(
    vehicle_id: int | None = Query(default=None),
    trip_date: date | None = Query(default=None),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> list[OverrideOut]:
    """List manual trip overrides ordered newest first."""
    start_gf = Geofence.__table__.alias("sg")
    end_gf = Geofence.__table__.alias("eg")
    filters = []
    if vehicle_id is not None:
        filters.append(ManualOverride.vehicle_id == vehicle_id)
    if trip_date is not None:
        filters.append(ManualOverride.trip_date == trip_date)

    rows = db.execute(
        select(
            ManualOverride,
            Vehicle.vehicle_number,
            start_gf.c.name.label("start_location"),
            end_gf.c.name.label("end_location"),
        )
        .join(Vehicle, Vehicle.id == ManualOverride.vehicle_id)
        .join(start_gf, start_gf.c.id == ManualOverride.start_geofence_id)
        .join(end_gf, end_gf.c.id == ManualOverride.end_geofence_id)
        .where(*filters)
        .order_by(ManualOverride.created_at.desc(), ManualOverride.id.desc())
    ).all()

    return [
        OverrideOut(
            id=mo.id,
            vehicle_id=mo.vehicle_id,
            vehicle_number=vnum,
            trip_date=mo.trip_date,
            start_geofence_id=mo.start_geofence_id,
            start_location=str(sloc),
            end_geofence_id=mo.end_geofence_id,
            end_location=str(eloc),
            trips_delta=mo.trips_delta,
            distance_km=float(mo.distance_km),
            operator_name=mo.operator_name,
            reason=mo.reason,
            created_at=mo.created_at,
        )
        for mo, vnum, sloc, eloc in rows
    ]


@router.post("", response_model=OverrideOut, status_code=status.HTTP_201_CREATED)
def create_override(
    body: OverrideCreate,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
) -> OverrideOut:
    """Create an audited manual override and matching MANUAL_OVERRIDE completed_trips rows."""
    vehicle = db.get(Vehicle, body.vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    start_gf = db.get(Geofence, body.start_geofence_id)
    end_gf = db.get(Geofence, body.end_geofence_id)
    if start_gf is None or start_gf.zone_type != ZoneType.START:
        raise HTTPException(status_code=400, detail="Invalid START geofence")
    if end_gf is None or end_gf.zone_type != ZoneType.END:
        raise HTTPException(status_code=400, detail="Invalid END geofence")

    operator = (body.operator_name or current_user).strip()
    override = ManualOverride(
        vehicle_id=body.vehicle_id,
        trip_date=body.trip_date,
        start_geofence_id=body.start_geofence_id,
        end_geofence_id=body.end_geofence_id,
        trips_delta=body.trips_delta,
        distance_km=body.distance_km,
        operator_name=operator,
        reason=body.reason.strip(),
    )
    db.add(override)
    db.flush()

    # Distribute distance_km across `trips_delta` rows so sum(distance_km) equals body.distance_km
    per_trip = (body.distance_km / Decimal(body.trips_delta)).quantize(Decimal("0.01"))
    remainder = body.distance_km - (per_trip * body.trips_delta)
    noon_ist = datetime.combine(body.trip_date, time(12, 0), tzinfo=IST)

    for idx in range(body.trips_delta):
        leg_dist = per_trip + (remainder if idx == body.trips_delta - 1 else Decimal("0.00"))
        db.add(
            CompletedTrip(
                vehicle_id=body.vehicle_id,
                start_geofence_id=body.start_geofence_id,
                end_geofence_id=body.end_geofence_id,
                trip_date=body.trip_date,
                start_enter_time=noon_ist,
                start_exit_time=noon_ist,
                end_enter_time=noon_ist,
                end_exit_time=noon_ist,
                distance_km=leg_dist,
                source=TripSource.MANUAL_OVERRIDE,
                override_id=override.id,
            )
        )

    db.commit()
    db.refresh(override)
    return OverrideOut(
        id=override.id,
        vehicle_id=override.vehicle_id,
        vehicle_number=vehicle.vehicle_number,
        trip_date=override.trip_date,
        start_geofence_id=override.start_geofence_id,
        start_location=start_gf.name,
        end_geofence_id=override.end_geofence_id,
        end_location=end_gf.name,
        trips_delta=override.trips_delta,
        distance_km=float(override.distance_km),
        operator_name=override.operator_name,
        reason=override.reason,
        created_at=override.created_at,
    )
