# RBAC

## Rule

A user may read a document if and only if the document is `active` and at least one of the user's
roles is in the document's `allowed_roles`. There are no other grants, no role hierarchy and no
wildcard. A document without an ACL is rejected at ingestion.

Roles are stored in `user_roles` and loaded from PostgreSQL on every request. The JWT carries only
the user id. Roles sent by the client (body, headers, query, login `scope`, prompt) are ignored.

## Roles

| Role | Purpose |
|---|---|
| `employee` | Every staff member. Company-wide documents |
| `hr` | HR department documents |
| `finance` | Finance department documents and spreadsheets |
| `engineering` | Engineering documents |
| `executive` | Executive documents; some HR/finance/engineering material by explicit ACL |
| `admin` | System administration: users, uploads, ACLs, audit log. **No implicit content access** (ADR 0003) |

## Default ACL pattern used by the demo corpus

The manifest decides per file. This is the pattern the generator follows.

| Content | employee | hr | finance | engineering | executive | admin |
|---|---|---|---|---|---|---|
| Company-wide policies, handbook, holidays | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| HR: salary bands, performance cases | | ✓ | | | some | |
| Finance: budgets, vendor spend, forecasts | | | ✓ | | ✓ | |
| Engineering: runbooks, incident reports | | | | ✓ | some | |
| Executive: board minutes, M&A plan | | | | | ✓ | |

(Company-wide documents list every role explicitly, so a user holding only `admin` still sees them.)

## Demo users

Password: `DEMO_USER_PASSWORD` from `.env`.

| Email | Roles |
|---|---|
| emma@corp.example | employee |
| henry@corp.example | employee, hr |
| fiona@corp.example | employee, finance |
| eli@corp.example | employee, engineering |
| xavier@corp.example | employee, executive |
| ada@corp.example | employee, admin |
| morgan@corp.example | employee, finance, engineering |

## Endpoint permissions (current)

| Endpoint | Who |
|---|---|
| `POST /auth/login` | anyone |
| `GET /me` | any authenticated user |
| `GET /admin/users` | `admin` |
| `GET /health`, `GET /ready` | anyone |
