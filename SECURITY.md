# Security

This is a portfolio project that runs locally on synthetic data. It is not a hosted service.

## Reporting a vulnerability

Please open a private security advisory on the GitHub repository (Security → Advisories → Report a
vulnerability) rather than a public issue. Include steps to reproduce, the affected endpoint or
module, and the impact you observed.

## What is in scope

The access-control guarantees are the point of the project, so these are the most interesting
reports:

- A user reading content (answer text, citation, preview, listing, spreadsheet query result,
  conversation history, audit or eval output) from a document their roles do not allow.
- A way to tell a forbidden document apart from a nonexistent one.
- Escaping the spreadsheet SQL sandbox (file or network access, other tables, resource exhaustion).
- Prompt injection, via a question or a document, that makes the assistant break the rules above.
- Changing or deleting audit log rows as the application database role.

The threat model, with each threat mapped to the test that covers it, is in
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

## Known limitations

See the Limitations section of the README. Response-timing side channels, SSO, multi-tenancy and
network hardening are out of scope.

## Accepted dependency advisories

| Package | Advisory | Why accepted |
|---|---|---|
| diskcache 5.6.3 (eval group only, via ragas) | PYSEC-2026-2447: pickle deserialization from the cache directory | No fixed release exists. It is not in the API image; it is used only by the local eval run on a cache directory the developer owns. |
