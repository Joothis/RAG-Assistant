"""Seed demo users. Idempotent: existing users get their roles and password reset to the seed."""

import sys
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.auth.passwords import hash_password
from rag.auth.roles import Role
from rag.config import get_settings
from rag.db.models import User, UserRole
from rag.db.session import get_sessionmaker


@dataclass(frozen=True)
class DemoUser:
    email: str
    display_name: str
    roles: frozenset[Role]


# Fictional people on a reserved domain (.example, RFC 2606).
DEMO_USERS: tuple[DemoUser, ...] = (
    DemoUser("emma@corp.example", "Emma Employee", frozenset({Role.EMPLOYEE})),
    DemoUser("henry@corp.example", "Henry HR", frozenset({Role.EMPLOYEE, Role.HR})),
    DemoUser("fiona@corp.example", "Fiona Finance", frozenset({Role.EMPLOYEE, Role.FINANCE})),
    DemoUser("eli@corp.example", "Eli Engineer", frozenset({Role.EMPLOYEE, Role.ENGINEERING})),
    DemoUser("xavier@corp.example", "Xavier Executive", frozenset({Role.EMPLOYEE, Role.EXECUTIVE})),
    DemoUser("ada@corp.example", "Ada Admin", frozenset({Role.EMPLOYEE, Role.ADMIN})),
    DemoUser(
        "morgan@corp.example",
        "Morgan Multi-role",
        frozenset({Role.EMPLOYEE, Role.FINANCE, Role.ENGINEERING}),
    ),
)


def seed_users(session: Session, password: str) -> int:
    password_hash = hash_password(password)
    for demo in DEMO_USERS:
        user = session.scalar(select(User).where(User.email == demo.email))
        if user is None:
            user = User(email=demo.email, display_name=demo.display_name, password_hash="")
            session.add(user)
        user.display_name = demo.display_name
        user.password_hash = password_hash
        user.is_active = True
        user.role_rows = [UserRole(role=role) for role in sorted(demo.roles)]
    session.commit()
    return len(DEMO_USERS)


def main() -> None:
    settings = get_settings()
    if settings.demo_user_password is None:
        sys.exit("DEMO_USER_PASSWORD is not set; refusing to seed users without a password.")
    with get_sessionmaker()() as session:
        count = seed_users(session, settings.demo_user_password.get_secret_value())
    print(f"Seeded {count} demo users.")


if __name__ == "__main__":
    main()
