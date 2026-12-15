"""Authentication endpoints (/api/auth/login, /api/auth/refresh)."""

from __future__ import annotations

import hmac
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from ..config import get_settings
from .deps import create_token, decode_token, get_current_user

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    username: str


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest) -> TokenResponse:
    """Authenticate admin credentials from .env and issue access + refresh JWTs."""
    settings = get_settings()
    user_ok = hmac.compare_digest(body.username.strip(), settings.admin_username)
    pass_ok = hmac.compare_digest(body.password, settings.admin_password)
    if not (user_ok and pass_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )

    access_ttl = timedelta(minutes=settings.jwt_access_expire_minutes)
    refresh_ttl = timedelta(days=settings.jwt_refresh_expire_days)
    return TokenResponse(
        access_token=create_token(settings.admin_username, "access", access_ttl),
        refresh_token=create_token(settings.admin_username, "refresh", refresh_ttl),
        expires_in=int(access_ttl.total_seconds()),
        username=settings.admin_username,
    )


@router.post("/refresh", response_model=TokenResponse)
def refresh_token(body: RefreshRequest) -> TokenResponse:
    """Exchange a valid 30-day refresh token for a fresh short-lived access token."""
    settings = get_settings()
    payload = decode_token(body.refresh_token, expected_type="refresh")
    username = str(payload["sub"])
    access_ttl = timedelta(minutes=settings.jwt_access_expire_minutes)
    refresh_ttl = timedelta(days=settings.jwt_refresh_expire_days)
    return TokenResponse(
        access_token=create_token(username, "access", access_ttl),
        refresh_token=create_token(username, "refresh", refresh_ttl),
        expires_in=int(access_ttl.total_seconds()),
        username=username,
    )


@router.get("/me")
def me(current_user: str = Depends(get_current_user)) -> dict[str, str]:
    """Return the authenticated operator identifier."""
    return {"username": current_user}
