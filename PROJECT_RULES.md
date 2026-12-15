# Project Architecture Rules

This repository hosts a 500-vehicle water tanker GPS tracking and reporting platform. All contributions must follow the architectural boundaries and quality standards below.

## 1. Core Technology Stack

- **GPS Ingestion (`infra/`, Traccar):**
  - Use **Traccar** as the dedicated GPS device ingestion layer.
  - All hardware tracker protocols and simulated GPS feeds must enter through Traccar rather than custom raw socket servers in the application backend.
- **Database Storage (PostgreSQL + TimescaleDB + PostGIS):**
  - Use **PostgreSQL** with **TimescaleDB** (for high-volume time-series telemetry across 500+ vehicles) and **PostGIS** (for geofencing, fill-station/delivery-zone polygons, and spatial queries).
  - Manage schema changes exclusively with **Alembic** migrations inside `backend/`.
- **Application Logic & Reporting (`backend/`, Python / FastAPI):**
  - Implement all REST APIs, webhook consumers, trip-detection logic, geofence evaluation, and `.xlsx`/`.pdf` report generation in **Python / FastAPI**.
  - Keep business logic modular and decoupled from transport/route handlers so it can be unit-tested directly.
- **Mobile App & Mapping (`mobile/`, React Native + Expo SDK 58 + MapLibre):**
  - Build the operator Android & iOS app in `mobile/` using **React Native + Expo SDK 58** (TypeScript, Expo Router), **Expo Dev Client**, and **EAS Build**.
  - Use **MapLibre React Native v11** (`@maplibre/maplibre-react-native`) with **OpenFreeMap** vector tiles (`https://tiles.openfreemap.org/styles/liberty`) for all live fleet maps, clustering, and geofence creation.
  - **No Google Maps API** (or proprietary paid map SDKs/keys) may be introduced anywhere in the stack.

## 2. Testing & Quality Requirements

- **Mandatory `pytest` Coverage for Trip Detection:**
  - Every change to trip-detection logic (e.g., ignition/speed thresholds, stop detection, fill/delivery geofence dwell events, idle/mileage calculations, and edge cases such as GPS jitter or out-of-order pings) **must** include corresponding `pytest` tests in `tests/`.
  - No trip-engine change is considered complete until the `pytest` suite passes.

## 3. Repository & Security Hygiene

- Never commit `.env` files, database dumps, Docker persistent volumes (`data/`, `pgdata/`, `traccar/logs/`), or generated `.xlsx`/`.pdf` reports.
- Keep `.env.example` updated with placeholder values whenever new configuration variables are introduced.
- Keep directory responsibilities separated:
  - `infra/` — Docker Compose definitions and Traccar configuration
  - `backend/` — FastAPI application, Alembic migrations, trip engine, report generator
  - `frontend/` — Optional web dashboard assets
  - `mobile/` — React Native + Expo SDK 58 mobile app (TypeScript, Expo Router, MapLibre v11 + OpenFreeMap)
  - `scripts/` — GPS simulator and CSV bulk vehicle importer
  - `tests/` — `pytest` test suite
