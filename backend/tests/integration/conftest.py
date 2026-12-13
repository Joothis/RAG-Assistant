"""Fixtures for ingestion tests: a temp data dir, a clean Qdrant test collection, a tiny corpus."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from openpyxl import Workbook
from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from rag.config import Settings
from rag.db.session import get_sessionmaker
from rag.index.qdrant_store import ChunkIndex
from rag.ingest.service import IngestionService, Parser
from rag.ingest.sheets import parse_csv, parse_xlsx
from rag.providers.embeddings import FakeEmbedder


def words(text: str) -> int:
    return len(text.split())


@pytest.fixture
def test_settings(settings: Settings, tmp_path: Path) -> Settings:
    return settings.model_copy(update={"data_dir": tmp_path / "data", "max_upload_mb": 1})


@pytest.fixture
def index(test_settings: Settings) -> Iterator[ChunkIndex]:
    client = QdrantClient(url=test_settings.qdrant_url, timeout=30)
    try:
        client.get_collections()
    except Exception as exc:
        pytest.fail(f"Qdrant not reachable at {test_settings.qdrant_url} ({exc}). Run `make up`.")
    if client.collection_exists(test_settings.qdrant_collection):
        client.delete_collection(test_settings.qdrant_collection)
    idx = ChunkIndex(client, test_settings.qdrant_collection, test_settings.embedding_dim)
    idx.ensure_collection()
    yield idx
    client.close()


def sheet_parsers() -> dict[str, Parser]:
    return {
        ".csv": lambda p: parse_csv(p, 3, words),
        ".xlsx": lambda p: parse_xlsx(p, 3, words),
    }


@pytest.fixture
def service(db_session: Session, index: ChunkIndex, test_settings: Settings) -> IngestionService:
    return IngestionService(
        get_sessionmaker(),
        index,
        FakeEmbedder(test_settings.embedding_dim),
        test_settings,
        parsers=sheet_parsers(),
    )


def write_manifest(root: Path, entries: list[dict[str, Any]]) -> Path:
    path = root / "manifest.yaml"
    path.write_text(yaml.safe_dump({"documents": entries}), encoding="utf-8")
    return path


def entry(path: str, roles: list[str], **kw: Any) -> dict[str, Any]:
    return {
        "path": path,
        "title": kw.pop("title", path),
        "department": kw.pop("department", "general"),
        "classification": kw.pop("classification", "internal"),
        "allowed_roles": roles,
        **kw,
    }


@pytest.fixture
def mini_corpus(tmp_path: Path) -> Path:
    """Two spreadsheets with ACLs, one file without a manifest entry."""
    root = tmp_path / "corpus"
    (root / "finance").mkdir(parents=True)
    (root / "hr").mkdir()
    (root / "misc").mkdir()
    rows = ["vendor,amount,paid"] + [f"V{i},{i * 100},yes" for i in range(1, 8)]
    (root / "finance" / "spend.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Bands"
    ws.append(["level", "mid"])
    for i in range(1, 5):
        ws.append([f"L{i}", 40000 + i * 10000])
    notes = wb.create_sheet("Notes")
    notes.append(["note"])
    notes.append(["CANARY-TEST-HR-0001"])
    wb.save(root / "hr" / "bands.xlsx")

    (root / "misc" / "untagged.csv").write_text("a,b\n1,UNTAGGED-MARKER\n", encoding="utf-8")
    write_manifest(
        root,
        [
            entry("finance/spend.csv", ["finance", "executive"], department="finance"),
            entry("hr/bands.xlsx", ["hr"], department="hr", classification="restricted"),
        ],
    )
    return root
