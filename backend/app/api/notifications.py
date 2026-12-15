"""Expo push notification token registration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import DevicePushToken
from .deps import get_current_user

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


class RegisterTokenRequest(BaseModel):
    expo_push_token: str = Field(min_length=10, max_length=255)
    platform: str = Field(pattern="^(ios|android|web)$")


class RegisterTokenResponse(BaseModel):
    id: int
    user_id: str
    expo_push_token: str
    platform: str
    active: bool


@router.post("/register-token", response_model=RegisterTokenResponse)
def register_push_token(
    body: RegisterTokenRequest,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
) -> RegisterTokenResponse:
    """Upsert an Expo push token for the authenticated user."""
    stmt = (
        pg_insert(DevicePushToken)
        .values(
            user_id=current_user,
            expo_push_token=body.expo_push_token.strip(),
            platform=body.platform,
            active=True,
        )
        .on_conflict_do_update(
            index_elements=["expo_push_token"],
            set_={
                "user_id": current_user,
                "platform": body.platform,
                "active": True,
            },
        )
        .returning(
            DevicePushToken.id,
            DevicePushToken.user_id,
            DevicePushToken.expo_push_token,
            DevicePushToken.platform,
            DevicePushToken.active,
        )
    )
    row = db.execute(stmt).one()
    db.commit()
    return RegisterTokenResponse(
        id=int(row.id),
        user_id=str(row.user_id),
        expo_push_token=str(row.expo_push_token),
        platform=str(row.platform),
        active=bool(row.active),
    )
