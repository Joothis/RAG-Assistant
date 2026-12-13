from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from rag.auth.roles import Role
from rag.ingest.manifest import ManifestEntry
from rag.ingest.service import load_manifest_entries


def _entry(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "path": "hr/bands.xlsx",
        "title": "Bands",
        "department": "hr",
        "classification": "restricted",
        "allowed_roles": ["hr"],
    }
    return {**base, **overrides}


def test_valid_entry() -> None:
    entry = ManifestEntry.model_validate(_entry(path="\\hr\\bands.xlsx"))
    assert entry.path == "hr/bands.xlsx"
    assert entry.allowed_roles == frozenset({Role.HR})


@pytest.mark.parametrize(
    "overrides",
    [
        {"allowed_roles": []},
        {"allowed_roles": ["superuser"]},
        {"classification": "top-secret"},
        {"path": "../etc/passwd"},
        {"unexpected": "field"},
    ],
    ids=["empty-acl", "unknown-role", "bad-classification", "path-traversal", "extra-field"],
)
def test_invalid_entries_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ManifestEntry.model_validate(_entry(**overrides))


def test_bad_entry_rejects_only_that_file(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "documents": [
                    _entry(path="a.csv"),
                    _entry(path="b.csv", allowed_roles=[]),
                    _entry(path="c.csv"),
                    _entry(path="c.csv"),
                ]
            }
        ),
        encoding="utf-8",
    )
    valid, errors = load_manifest_entries(manifest)
    assert set(valid) == {"a.csv"}
    assert set(errors) == {"b.csv", "c.csv"}
    assert "allowed_roles" in errors["b.csv"]
    assert errors["c.csv"] == "duplicate manifest entry"
