# 0003 — Admin has no implicit content access

Status: accepted (2026-12-12)

## Context
Someone has to manage users, uploads and ACLs and read the audit log. If that role can also read
every document, one compromised admin account exposes everything, and RBAC tests have an exception.

## Options
1. `admin` reads everything.
2. `admin` manages the system and sees management metadata, but reads content only through ACLs.

## Choice
Option 2. The access rule has no special case for any role.

## Trade-off
An admin debugging an answer cannot read restricted chunk text through the app; the audit log and
traces store chunk ids, so they can be resolved by someone who is entitled to the document.
