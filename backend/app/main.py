"""FastAPI application entrypoint with CORS and Phase 4 routers."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api import auth, geofences, live, notifications, overrides, reports, routes, vehicles
from .config import get_settings


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    settings = get_settings()
    app = FastAPI(
        title="Water Tanker Tracker API",
        version="1.0.0",
        description="500-vehicle water tanker GPS tracking, trip detection, and reporting API.",
    )

    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(auth.router)
    app.include_router(notifications.router)
    app.include_router(vehicles.router)
    app.include_router(geofences.router)
    app.include_router(routes.router)
    app.include_router(overrides.router)
    app.include_router(live.router)
    app.include_router(reports.router)

    return app


app = create_app()
