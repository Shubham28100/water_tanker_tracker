"""Route assignment CRUD endpoints with automatic date-range closing."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Geofence, RouteAssignment, Vehicle, ZoneType
from .deps import get_current_user

router = APIRouter(prefix="/api/route-assignments", tags=["route-assignments"])


class RouteAssignmentCreate(BaseModel):
    vehicle_id: int
    start_geofence_id: int
    end_geofence_id: int
    expected_trips_per_day: int = Field(gt=0)
    effective_from: date


class RouteAssignmentOut(BaseModel):
    id: int
    vehicle_id: int
    vehicle_number: str
    start_geofence_id: int
    start_location: str
    end_geofence_id: int
    end_location: str
    expected_trips_per_day: int
    effective_from: date
    effective_to: date | None


def _to_out(db: Session, row: RouteAssignment) -> RouteAssignmentOut:
    vehicle = db.get(Vehicle, row.vehicle_id)
    start_gf = db.get(Geofence, row.start_geofence_id)
    end_gf = db.get(Geofence, row.end_geofence_id)
    return RouteAssignmentOut(
        id=row.id,
        vehicle_id=row.vehicle_id,
        vehicle_number=vehicle.vehicle_number if vehicle else "",
        start_geofence_id=row.start_geofence_id,
        start_location=start_gf.name if start_gf else "",
        end_geofence_id=row.end_geofence_id,
        end_location=end_gf.name if end_gf else "",
        expected_trips_per_day=row.expected_trips_per_day,
        effective_from=row.effective_from,
        effective_to=row.effective_to,
    )


@router.get("", response_model=list[RouteAssignmentOut])
def list_route_assignments(
    vehicle_id: int | None = Query(default=None),
    active_only: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> list[RouteAssignmentOut]:
    """List route assignments and historical changes ordered newest first."""
    start_gf = Geofence.__table__.alias("sg")
    end_gf = Geofence.__table__.alias("eg")
    filters = []
    if vehicle_id is not None:
        filters.append(RouteAssignment.vehicle_id == vehicle_id)
    if active_only:
        filters.append(RouteAssignment.effective_to.is_(None))

    rows = db.execute(
        select(
            RouteAssignment,
            Vehicle.vehicle_number,
            start_gf.c.name.label("start_location"),
            end_gf.c.name.label("end_location"),
        )
        .join(Vehicle, Vehicle.id == RouteAssignment.vehicle_id)
        .join(start_gf, start_gf.c.id == RouteAssignment.start_geofence_id)
        .join(end_gf, end_gf.c.id == RouteAssignment.end_geofence_id)
        .where(*filters)
        .order_by(RouteAssignment.effective_from.desc(), RouteAssignment.id.desc())
    ).all()

    return [
        RouteAssignmentOut(
            id=ra.id,
            vehicle_id=ra.vehicle_id,
            vehicle_number=vnum,
            start_geofence_id=ra.start_geofence_id,
            start_location=str(sloc),
            end_geofence_id=ra.end_geofence_id,
            end_location=str(eloc),
            expected_trips_per_day=ra.expected_trips_per_day,
            effective_from=ra.effective_from,
            effective_to=ra.effective_to,
        )
        for ra, vnum, sloc, eloc in rows
    ]


@router.post("", response_model=RouteAssignmentOut, status_code=status.HTTP_201_CREATED)
def create_route_assignment(
    body: RouteAssignmentCreate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> RouteAssignmentOut:
    """Create a route assignment and automatically close previous open assignment on effective_from - 1 day."""
    vehicle = db.get(Vehicle, body.vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    start_gf = db.get(Geofence, body.start_geofence_id)
    end_gf = db.get(Geofence, body.end_geofence_id)
    if start_gf is None or start_gf.zone_type != ZoneType.START:
        raise HTTPException(status_code=400, detail="Invalid START geofence")
    if end_gf is None or end_gf.zone_type != ZoneType.END:
        raise HTTPException(status_code=400, detail="Invalid END geofence")
    if start_gf.id == end_gf.id:
        raise HTTPException(status_code=400, detail="Start and end geofence must differ")

    overlapping = (
        db.execute(
            select(RouteAssignment).where(
                RouteAssignment.vehicle_id == body.vehicle_id,
                or_(
                    RouteAssignment.effective_to.is_(None),
                    RouteAssignment.effective_to >= body.effective_from,
                ),
            )
        )
        .scalars()
        .all()
    )

    for prev in overlapping:
        if prev.effective_from < body.effective_from:
            prev.effective_to = body.effective_from - timedelta(days=1)
        elif prev.effective_from == body.effective_from:
            # Replace same-day assignment in place so GiST exclusion never conflicts
            db.delete(prev)
        else:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Existing route assignment starts on {prev.effective_from.isoformat()}, "
                    f"which is after {body.effective_from.isoformat()}"
                ),
            )

    db.flush()

    new_ra = RouteAssignment(
        vehicle_id=body.vehicle_id,
        start_geofence_id=body.start_geofence_id,
        end_geofence_id=body.end_geofence_id,
        expected_trips_per_day=body.expected_trips_per_day,
        effective_from=body.effective_from,
        effective_to=None,
    )
    db.add(new_ra)
    db.commit()
    db.refresh(new_ra)
    return _to_out(db, new_ra)
