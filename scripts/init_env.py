"""Create .env from .env.example with fresh random secrets. Never overwrites an existing .env."""

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / ".env.example"
TARGET = ROOT / ".env"


def main() -> None:
    if TARGET.exists():
        print(".env already exists; leaving it unchanged.")
        return
    text = EXAMPLE.read_text(encoding="utf-8")
    pg_password = secrets.token_urlsafe(18)
    text = text.replace("change-me-local-only", pg_password)
    text = text.replace(
        "replace-with-a-random-string-of-at-least-32-characters", secrets.token_urlsafe(48)
    )
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print("Created .env with random POSTGRES_PASSWORD and JWT_SECRET.")


if __name__ == "__main__":
    sys.exit(main())
