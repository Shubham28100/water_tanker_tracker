"""Geofence CRUD endpoints supporting center+radius circles and GeoJSON polygons."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Geofence, ZoneType
from .deps import get_current_user

router = APIRouter(prefix="/api/geofences", tags=["geofences"])


class GeofenceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    zone_type: ZoneType
    center_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    center_lon: float | None = Field(default=None, ge=-180.0, le=180.0)
    radius_meters: float | None = Field(default=None, gt=0.0, le=50_000.0)
    geojson: dict[str, Any] | None = None


class GeofenceOut(BaseModel):
    id: int
    name: str
    zone_type: ZoneType
    center_lat: float
    center_lon: float
    radius_meters: float
    active: bool
    geometry: dict[str, Any]


@router.get("", response_model=list[GeofenceOut])
def list_geofences(
    active_only: bool = Query(default=True),
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> list[GeofenceOut]:
    """List geofences with GeoJSON polygon geometries."""
    where_clause = "WHERE active = true" if active_only else ""
    rows = db.execute(
        text(
            f"""
            SELECT id, name, zone_type::text AS zone_type,
                   center_lat, center_lon, radius_meters, active,
                   ST_AsGeoJSON(geometry::geometry)::json AS geojson
            FROM fleet.geofences
            {where_clause}
            ORDER BY zone_type ASC, name ASC
            """
        )
    ).all()
    return [
        GeofenceOut(
            id=int(r.id),
            name=str(r.name),
            zone_type=ZoneType(r.zone_type),
            center_lat=float(r.center_lat),
            center_lon=float(r.center_lon),
            radius_meters=float(r.radius_meters),
            active=bool(r.active),
            geometry=r.geojson,
        )
        for r in rows
    ]


@router.post("", response_model=GeofenceOut, status_code=status.HTTP_201_CREATED)
def create_geofence(
    body: GeofenceCreate,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> GeofenceOut:
    """Create a START/END geofence from either (center_lat, center_lon, radius_meters) or GeoJSON Polygon."""
    name = body.name.strip()
    if body.geojson is not None:
        if body.geojson.get("type") != "Polygon":
            raise HTTPException(status_code=400, detail="geojson must be a Polygon")
        geom_json = json.dumps(body.geojson)
        sql = text(
            """
            WITH poly AS (
                SELECT ST_SetSRID(ST_GeomFromGeoJSON(:geojson), 4326) AS g
            )
            INSERT INTO fleet.geofences (
                name, zone_type, geometry, center_lat, center_lon, radius_meters, active
            )
            SELECT
                :name,
                CAST(:zone_type AS fleet.zone_type),
                poly.g::geography,
                COALESCE(:center_lat, ST_Y(ST_Centroid(poly.g))),
                COALESCE(:center_lon, ST_X(ST_Centroid(poly.g))),
                COALESCE(:radius_meters, SQRT(ST_Area(poly.g::geography) / PI())),
                true
            FROM poly
            RETURNING id, name, zone_type::text AS zone_type,
                      center_lat, center_lon, radius_meters, active,
                      ST_AsGeoJSON(geometry::geometry)::json AS geojson
            """
        )
        params: dict[str, Any] = {
            "name": name,
            "zone_type": body.zone_type.value,
            "geojson": geom_json,
            "center_lat": body.center_lat,
            "center_lon": body.center_lon,
            "radius_meters": body.radius_meters,
        }
    elif (
        body.center_lat is not None
        and body.center_lon is not None
        and body.radius_meters is not None
    ):
        sql = text(
            """
            INSERT INTO fleet.geofences (
                name, zone_type, geometry, center_lat, center_lon, radius_meters, active
            )
            VALUES (
                :name,
                CAST(:zone_type AS fleet.zone_type),
                ST_Buffer(
                    ST_SetSRID(ST_MakePoint(:center_lon, :center_lat), 4326)::geography,
                    :radius_meters
                )::geography,
                :center_lat,
                :center_lon,
                :radius_meters,
                true
            )
            RETURNING id, name, zone_type::text AS zone_type,
                      center_lat, center_lon, radius_meters, active,
                      ST_AsGeoJSON(geometry::geometry)::json AS geojson
            """
        )
        params = {
            "name": name,
            "zone_type": body.zone_type.value,
            "center_lat": body.center_lat,
            "center_lon": body.center_lon,
            "radius_meters": body.radius_meters,
        }
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide either (center_lat, center_lon, radius_meters) or geojson Polygon",
        )

    try:
        row = db.execute(sql, params).one()
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Geofence name already exists") from exc

    return GeofenceOut(
        id=int(row.id),
        name=str(row.name),
        zone_type=ZoneType(row.zone_type),
        center_lat=float(row.center_lat),
        center_lon=float(row.center_lon),
        radius_meters=float(row.radius_meters),
        active=bool(row.active),
        geometry=row.geojson,
    )


@router.delete("/{geofence_id}")
def delete_geofence(
    geofence_id: int,
    db: Session = Depends(get_db),
    _: str = Depends(get_current_user),
) -> dict[str, Any]:
    """Delete an unreferenced geofence, or soft-deactivate if referenced by trips/routes."""
    gf = db.get(Geofence, geofence_id)
    if gf is None:
        raise HTTPException(status_code=404, detail="Geofence not found")

    try:
        db.delete(gf)
        db.commit()
        return {"id": geofence_id, "deleted": True, "active": False}
    except IntegrityError:
        db.rollback()
        gf = db.get(Geofence, geofence_id)
        if gf is not None:
            gf.active = False
            db.commit()
        return {"id": geofence_id, "deleted": False, "active": False}
