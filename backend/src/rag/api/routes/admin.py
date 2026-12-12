"""Admin endpoints. Admin manages the system; it gets no implicit access to document content."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.auth.deps import Principal, require_role
from rag.auth.roles import Role
from rag.db.models import User
from rag.db.session import get_session

router = APIRouter(prefix="/admin", tags=["admin"])


class UserSummary(BaseModel):
    id: uuid.UUID
    email: str
    display_name: str
    is_active: bool
    roles: list[Role]


@router.get("/users")
def list_users(
    _: Annotated[Principal, Depends(require_role(Role.ADMIN))],
    session: Annotated[Session, Depends(get_session)],
) -> list[UserSummary]:
    users = session.scalars(select(User).order_by(User.email)).all()
    return [
        UserSummary(
            id=u.id,
            email=u.email,
            display_name=u.display_name,
            is_active=u.is_active,
            roles=sorted(u.roles),
        )
        for u in users
    ]
