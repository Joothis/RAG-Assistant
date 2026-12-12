"""FastAPI dependencies for authentication and role checks."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from rag.auth.roles import Role
from rag.auth.service import get_active_user
from rag.auth.tokens import InvalidTokenError, decode_access_token
from rag.config import Settings, get_settings
from rag.db.models import User
from rag.db.session import get_session

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller. `roles` always comes from the database, never from the client."""

    user: User
    roles: frozenset[Role]


def get_principal(
    token: Annotated[str, Depends(oauth2_scheme)],
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Principal:
    try:
        user_id = decode_access_token(token, settings)
    except InvalidTokenError:
        raise _UNAUTHORIZED from None
    user = get_active_user(session, user_id)
    if user is None:
        raise _UNAUTHORIZED
    return Principal(user=user, roles=user.roles)


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_role(role: Role) -> Callable[[Principal], Principal]:
    def check(principal: CurrentPrincipal) -> Principal:
        if role not in principal.roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        return principal

    return check
