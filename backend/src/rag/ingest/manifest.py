"""Manifest: the ACL and metadata for each file. A file without a valid entry is rejected."""

from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from rag.auth.roles import Role

Classification = Literal["public", "internal", "confidential", "restricted"]


class ManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str = Field(min_length=1, max_length=500)
    title: str = Field(min_length=1, max_length=300)
    department: str = Field(min_length=1, max_length=50)
    classification: Classification
    allowed_roles: frozenset[Role] = Field(min_length=1)  # empty ACL is invalid, never public
    effective_date: date | None = None
    supersedes: str | None = None

    @field_validator("path", "supersedes")
    @classmethod
    def _posix_relative(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalised = value.replace("\\", "/").lstrip("/")
        if ".." in normalised.split("/"):
            raise ValueError("path must not contain '..'")
        return normalised


class Manifest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    documents: list[ManifestEntry]

    def by_path(self) -> dict[str, ManifestEntry]:
        entries: dict[str, ManifestEntry] = {}
        for entry in self.documents:
            if entry.path in entries:
                raise ValueError(f"duplicate manifest entry for {entry.path}")
            entries[entry.path] = entry
        return entries


def load_manifest(path: Path) -> Manifest:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Manifest.model_validate(raw)
