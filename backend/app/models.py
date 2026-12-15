"""SQLAlchemy 2.0 ORM models for the `fleet` schema."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geography
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Double,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import FLEET_SCHEMA, Base


class ZoneType(str, enum.Enum):
    """Geofence role in a water tanker delivery trip."""

    START = "START"
    END = "END"


class TripSource(str, enum.Enum):
    """Origin of a recorded trip entry."""

    GPS = "GPS"
    MANUAL_OVERRIDE = "MANUAL_OVERRIDE"


class TripStateStatus(str, enum.Enum):
    """Per-vehicle state machine phase for idempotent trip detection."""

    IDLE = "IDLE"
    AT_START = "AT_START"
    LOADED = "LOADED"
    IN_TRANSIT = "IN_TRANSIT"
    AT_END = "AT_END"


class Vehicle(Base):
    """Registered water tanker vehicle linked to a Traccar device."""

    __tablename__ = "vehicles"
    __table_args__ = {"schema": FLEET_SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_number: Mapped[str] = mapped_column(String(32), unique=True, index=True, nullable=False)
    traccar_device_id: Mapped[int | None] = mapped_column(
        Integer, unique=True, nullable=True, index=True
    )
    imei: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    capacity_liters: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    route_assignments: Mapped[list[RouteAssignment]] = relationship(back_populates="vehicle")
    completed_trips: Mapped[list[CompletedTrip]] = relationship(back_populates="vehicle")
    manual_overrides: Mapped[list[ManualOverride]] = relationship(back_populates="vehicle")
    trip_state: Mapped[VehicleTripState | None] = relationship(
        back_populates="vehicle", uselist=False
    )


class Geofence(Base):
    """PostGIS polygon geofence representing a water fill station (START) or delivery zone (END)."""

    __tablename__ = "geofences"
    __table_args__ = {"schema": FLEET_SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    zone_type: Mapped[ZoneType] = mapped_column(
        SAEnum(ZoneType, name="zone_type", schema=FLEET_SCHEMA), nullable=False
    )
    geometry: Mapped[Any] = mapped_column(
        Geography(geometry_type="POLYGON", srid=4326, spatial_index=True), nullable=False
    )
    center_lat: Mapped[float] = mapped_column(Double, nullable=False)
    center_lon: Mapped[float] = mapped_column(Double, nullable=False)
    radius_meters: Mapped[float] = mapped_column(Double, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))


class RouteAssignment(Base):
    """Vehicle-to-route assignment with non-overlapping effective date ranges per vehicle."""

    __tablename__ = "route_assignments"
    __table_args__ = (
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="route_assignments_date_order",
        ),
        ExcludeConstraint(
            ("vehicle_id", "="),
            (func.daterange(text("effective_from"), text("effective_to"), "[]"), "&&"),
            using="gist",
            name="excl_route_assignments_vehicle_date_overlap",
        ),
        {"schema": FLEET_SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.vehicles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_geofence_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="RESTRICT"), nullable=False
    )
    end_geofence_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="RESTRICT"), nullable=False
    )
    expected_trips_per_day: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)

    vehicle: Mapped[Vehicle] = relationship(back_populates="route_assignments")
    start_geofence: Mapped[Geofence] = relationship(foreign_keys=[start_geofence_id])
    end_geofence: Mapped[Geofence] = relationship(foreign_keys=[end_geofence_id])


class ManualOverride(Base):
    """Operator adjustment for missed/manual trips on a vehicle and date."""

    __tablename__ = "manual_overrides"
    __table_args__ = {"schema": FLEET_SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.vehicles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    trip_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    start_geofence_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="RESTRICT"), nullable=False
    )
    end_geofence_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="RESTRICT"), nullable=False
    )
    trips_delta: Mapped[int] = mapped_column(Integer, nullable=False)
    distance_km: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, server_default=text("0")
    )
    operator_name: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    vehicle: Mapped[Vehicle] = relationship(back_populates="manual_overrides")
    start_geofence: Mapped[Geofence] = relationship(foreign_keys=[start_geofence_id])
    end_geofence: Mapped[Geofence] = relationship(foreign_keys=[end_geofence_id])


class CompletedTrip(Base):
    """Completed water tanker trip generated by GPS detection or manual override."""

    __tablename__ = "completed_trips"
    __table_args__ = {"schema": FLEET_SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.vehicles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    start_geofence_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="RESTRICT"), nullable=False
    )
    end_geofence_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="RESTRICT"), nullable=False
    )
    trip_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    start_enter_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    start_exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_enter_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    distance_km: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, server_default=text("0")
    )
    source: Mapped[TripSource] = mapped_column(
        SAEnum(TripSource, name="trip_source", schema=FLEET_SCHEMA), nullable=False
    )
    override_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.manual_overrides.id", ondelete="SET NULL"), nullable=True
    )

    vehicle: Mapped[Vehicle] = relationship(back_populates="completed_trips")
    start_geofence: Mapped[Geofence] = relationship(foreign_keys=[start_geofence_id])
    end_geofence: Mapped[Geofence] = relationship(foreign_keys=[end_geofence_id])
    override: Mapped[ManualOverride | None] = relationship(foreign_keys=[override_id])


class VehicleTripState(Base):
    """Idempotent trip-detection watermark and state machine snapshot per vehicle."""

    __tablename__ = "vehicle_trip_state"
    __table_args__ = {"schema": FLEET_SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.vehicles.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    last_position_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_device_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[TripStateStatus] = mapped_column(
        SAEnum(TripStateStatus, name="trip_state_status", schema=FLEET_SCHEMA),
        nullable=False,
        server_default=text("'IDLE'"),
    )
    current_start_geofence_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="SET NULL"), nullable=True
    )
    start_enter_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    start_exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_end_geofence_id: Mapped[int | None] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.geofences.id", ondelete="SET NULL"), nullable=True
    )
    end_enter_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    vehicle: Mapped[Vehicle] = relationship(back_populates="trip_state")


class DailyVehicleStat(Base):
    """Per-vehicle daily telemetry summary (mileage, point count, offline gaps) in IST."""

    __tablename__ = "daily_vehicle_stats"
    __table_args__ = (
        UniqueConstraint("vehicle_id", "stat_date", name="uq_daily_vehicle_stats_vehicle_date"),
        {"schema": FLEET_SCHEMA},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vehicle_id: Mapped[int] = mapped_column(
        ForeignKey(f"{FLEET_SCHEMA}.vehicles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    distance_km: Mapped[Decimal] = mapped_column(
        Numeric(10, 2), nullable=False, server_default=text("0")
    )
    gps_points_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    offline_gaps_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    vehicle: Mapped[Vehicle] = relationship()


class DevicePushToken(Base):
    """Registered Expo push notification tokens for mobile operator alerts."""

    __tablename__ = "device_push_tokens"
    __table_args__ = {"schema": FLEET_SCHEMA}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    expo_push_token: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    platform: Mapped[str] = mapped_column(String(32), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
