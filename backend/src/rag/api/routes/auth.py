"""Login and identity endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy.orm import Session

from rag.auth.deps import CurrentPrincipal
from rag.auth.roles import Role
from rag.auth.service import authenticate
from rag.auth.tokens import create_access_token
from rag.config import Settings, get_settings
from rag.db.session import get_session
from rag.log import get_logger

router = APIRouter(tags=["auth"])
log = get_logger(__name__)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token type, not a secret
    expires_in: int


class MeResponse(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    roles: list[Role]


@router.post("/auth/login")
def login(
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    # Any `scope` field in the form is ignored: roles are never chosen by the client.
    user = authenticate(session, form.username, form.password)
    if user is None:
        log.info("login_failed")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    log.info("login_ok", user_id=str(user.id))
    return TokenResponse(
        access_token=create_access_token(user.id, settings),
        expires_in=settings.jwt_access_token_minutes * 60,
    )


@router.get("/me")
def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(
        id=principal.user.id,
        email=principal.user.email,
        display_name=principal.user.display_name,
        roles=sorted(principal.roles),
    )
