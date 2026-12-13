"""Run pytest against a private test database and Qdrant collection.

Lets several test runs share one Postgres/Qdrant without clobbering each other:
    cd backend && uv run python ../scripts/pytest_isolated.py <name> [pytest args...]
uses database `rag_test_<name>` and collection `test_chunks_<name>`.
"""

import os
import re
import sys
from pathlib import Path

from dotenv import dotenv_values


def main() -> int:
    if len(sys.argv) < 2 or not re.fullmatch(r"[a-z0-9_]{1,20}", sys.argv[1]):
        print("usage: pytest_isolated.py <name: [a-z0-9_]{1,20}> [pytest args...]")
        return 2
    name, args = sys.argv[1], sys.argv[2:]
    env = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    base = os.environ.get("TEST_DATABASE_URL") or env.get("TEST_DATABASE_URL")
    if not base:
        print("TEST_DATABASE_URL not set (run `make init`)")
        return 2
    os.environ["TEST_DATABASE_URL"] = base.rsplit("/", 1)[0] + f"/rag_test_{name}"
    os.environ["TEST_QDRANT_COLLECTION"] = f"test_chunks_{name}"
    import pytest

    return int(pytest.main(args))


if __name__ == "__main__":
    raise SystemExit(main())
