"""Application configuration loaded from environment variables and root .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    """Typed runtime settings for the FastAPI backend and Alembic migrations."""

    model_config = SettingsConfigDict(
        env_file=str(ROOT_ENV_FILE) if ROOT_ENV_FILE.exists() else ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="development", alias="APP_ENV")
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    postgres_host: str = Field(default="localhost", alias="POSTGRES_HOST")
    postgres_port: int = Field(default=5432, alias="POSTGRES_PORT")
    postgres_user: str = Field(default="tanker_app", alias="POSTGRES_USER")
    postgres_password: str = Field(default="", alias="POSTGRES_PASSWORD")
    postgres_db: str = Field(default="water_tanker_tracker", alias="POSTGRES_DB")
    database_url: str | None = Field(default=None, alias="DATABASE_URL")

    traccar_base_url: str = Field(default="http://localhost:8082", alias="TRACCAR_BASE_URL")
    fleet_timezone: str = Field(default="Asia/Kolkata", alias="FLEET_TIMEZONE")
    reports_output_dir: str = Field(default="./data/reports", alias="REPORTS_OUTPUT_DIR")

    # Trip Detection Engine Settings
    min_start_dwell_minutes: int = Field(default=10, alias="MIN_START_DWELL_MINUTES")
    min_end_dwell_minutes: int = Field(default=10, alias="MIN_END_DWELL_MINUTES")
    lookback_window_hours: int = Field(default=6, alias="LOOKBACK_WINDOW_HOURS")
    bounce_tolerance_seconds: int = Field(default=120, alias="BOUNCE_TOLERANCE_SECONDS")

    # API Auth & CORS Settings
    jwt_secret_key: str = Field(
        default="local_dev_jwt_secret_key_32bytes_min", alias="JWT_SECRET_KEY"
    )
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    jwt_access_expire_minutes: int = Field(default=15, alias="JWT_ACCESS_EXPIRE_MINUTES")
    jwt_refresh_expire_days: int = Field(default=30, alias="JWT_REFRESH_EXPIRE_DAYS")
    admin_username: str = Field(default="admin", alias="ADMIN_USERNAME")
    admin_password: str = Field(default="local_dev_admin", alias="ADMIN_PASSWORD")
    cors_origins: str = Field(default="*", alias="CORS_ORIGINS")

    @property
    def sync_database_url(self) -> str:
        """Return a SQLAlchemy psycopg (v3) sync connection URL."""
        if self.database_url:
            url = self.database_url
            if url.startswith("postgresql+asyncpg://"):
                return url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
            if url.startswith("postgresql://"):
                return url.replace("postgresql://", "postgresql+psycopg://", 1)
            return url

        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password)
        return (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
