"""Roles known to the system. The permission matrix is documented in docs/RBAC.md."""

from enum import StrEnum


class Role(StrEnum):
    EMPLOYEE = "employee"
    HR = "hr"
    FINANCE = "finance"
    ENGINEERING = "engineering"
    EXECUTIVE = "executive"
    ADMIN = "admin"
