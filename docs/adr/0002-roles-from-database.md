# 0002 — Roles are loaded from the database on every request

Status: accepted (2026-12-12)

## Context
RBAC is the most important property of the system. The client must never be able to choose its
roles, and a revoked role must stop working promptly.

## Options
1. Put roles in the JWT and trust the signature.
2. Put only the user id in the JWT and load roles from PostgreSQL per request.

## Choice
Option 2. The token holds `sub`, `iss`, `iat`, `exp` only. `get_principal` decodes the token with an
explicit algorithm list (rejects `none` and algorithm switching), then loads the active user and
roles from the database. Deactivation and role changes take effect on the next request.

## Trade-off
One extra indexed query per request, negligible next to retrieval and LLM time. Revocation is
immediate without a token denylist. Short-lived tokens (60 min) with no refresh flow keep the demo
simple; production would use an identity provider (OIDC) and keep the same server-side role lookup.
