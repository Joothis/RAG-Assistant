"""User lookup and credential checks."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.auth.passwords import dummy_hash, verify_password
from rag.db.models import User


def get_active_user(session: Session, user_id: uuid.UUID) -> User | None:
    user = session.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


def authenticate(session: Session, email: str, password: str) -> User | None:
    """Return the user if the credentials are valid, else None.

    Unknown email, wrong password and inactive user all return None, and a hash is verified in
    every case so the response time does not reveal which emails exist.
    """
    user = session.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        verify_password(password, dummy_hash())
        return None
    if not verify_password(password, user.password_hash):
        return None
    if not user.is_active:
        return None
    return user
