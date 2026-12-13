"""Admin document API: upload requires an ACL, only admins may manage, unknown ids are 404."""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from rag.api.app import create_app
from rag.api.routes.admin_documents import get_ingestion_service
from rag.config import Settings, get_settings
from rag.db.models import Document
from rag.index.qdrant_store import ChunkIndex
from rag.ingest.service import IngestionService
from tests.conftest import auth_header, login

pytestmark = pytest.mark.integration

CSV = b"vendor,amount\nAcme,10\nBeta,20\n"


@pytest.fixture
def api(
    service: IngestionService, test_settings: Settings, db_session: Session
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_ingestion_service] = lambda: service
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app) as client:
        yield client


def upload(
    client: TestClient,
    token: str,
    roles: list[str] | None = None,
    name: str = "spend.csv",
    body: bytes = CSV,
    replace: bool | None = None,
) -> object:
    data: dict[str, object] = {
        "title": "Spend",
        "department": "finance",
        "classification": "confidential",
    }
    if roles is not None:
        data["allowed_roles"] = roles
    if replace is not None:
        data["replace"] = "true" if replace else "false"
    return client.post(
        "/admin/documents",
        headers=auth_header(token),
        data=data,
        files={"file": (name, body, "text/csv")},
    )


def test_admin_upload_list_acl_delete(
    api: TestClient, index: ChunkIndex, test_settings: Settings
) -> None:
    token = login(api, "ada@corp.example")
    response = upload(api, token, ["finance", "executive"])
    assert response.status_code == 201, response.text  # type: ignore[attr-defined]
    body = response.json()  # type: ignore[attr-defined]
    assert body["status"] == "ingested" and body["source_path"] == "uploads/spend.csv"
    doc_id = body["document_id"]

    listing = api.get("/admin/documents", headers=auth_header(token)).json()
    assert [d["allowed_roles"] for d in listing] == [["executive", "finance"]]
    assert "Acme" not in str(listing)  # metadata only, never chunk text

    r = api.put(
        f"/admin/documents/{doc_id}/acl",
        headers=auth_header(token),
        json={"allowed_roles": ["finance"]},
    )
    assert r.status_code == 200 and r.json()["status"] == "acl_updated"
    # The ACL reached Qdrant too, not only PostgreSQL.
    payloads = index.payloads(uuid.UUID(doc_id))
    assert payloads and all(p["allowed_roles"] == ["finance"] for p in payloads)
    assert all(p["status"] == "active" for p in payloads)
    stored = test_settings.data_dir / "uploads" / "spend.csv"
    assert stored.read_bytes() == CSV

    events = api.get("/admin/ingestion/events", headers=auth_header(token)).json()
    assert events[-1]["status"] == "acl_updated"

    assert (
        api.delete(f"/admin/documents/{doc_id}", headers=auth_header(token)).json()["status"]
        == "deleted"
    )
    assert api.get("/admin/documents", headers=auth_header(token)).json() == []
    assert index.count(uuid.UUID(doc_id)) == 0
    assert not stored.exists()  # the uploaded file is removed with the document


def test_upload_without_acl_is_rejected(api: TestClient) -> None:
    token = login(api, "ada@corp.example")
    assert upload(api, token, roles=None).status_code == 422  # type: ignore[attr-defined]
    assert api.get("/admin/documents", headers=auth_header(token)).json() == []


def test_upload_with_unknown_role_is_rejected(api: TestClient) -> None:
    token = login(api, "ada@corp.example")
    assert upload(api, token, roles=["superuser"]).status_code == 422  # type: ignore[attr-defined]


@pytest.mark.security
def test_unsupported_type_and_oversize(api: TestClient, test_settings: Settings) -> None:
    token = login(api, "ada@corp.example")
    assert upload(api, token, ["finance"], name="evil.exe").status_code == 415  # type: ignore[attr-defined]
    big = b"a,b\n" + b"1,2\n" * (test_settings.max_upload_mb * 1024 * 1024 // 4 + 10)
    assert upload(api, token, ["finance"], body=big).status_code == 413  # type: ignore[attr-defined]


@pytest.mark.security
def test_path_traversal_in_filename_is_neutralised(api: TestClient) -> None:
    token = login(api, "ada@corp.example")
    response = upload(api, token, ["finance"], name="../../etc/passwd.csv")
    assert response.json()["source_path"] == "uploads/passwd.csv"  # type: ignore[attr-defined]


@pytest.mark.security
@pytest.mark.parametrize(
    "email", ["emma@corp.example", "henry@corp.example", "xavier@corp.example"]
)
def test_non_admins_cannot_manage_documents(api: TestClient, email: str) -> None:
    token = login(api, email)
    random_id = uuid.uuid4()
    assert upload(api, token, ["employee"]).status_code == 403  # type: ignore[attr-defined]
    assert api.get("/admin/documents", headers=auth_header(token)).status_code == 403
    assert (
        api.put(
            f"/admin/documents/{random_id}/acl",
            headers=auth_header(token),
            json={"allowed_roles": ["employee"]},
        ).status_code
        == 403
    )
    assert (
        api.delete(f"/admin/documents/{random_id}", headers=auth_header(token)).status_code == 403
    )


def test_unknown_document_is_404(api: TestClient) -> None:
    token = login(api, "ada@corp.example")
    random_id = uuid.uuid4()
    assert (
        api.delete(f"/admin/documents/{random_id}", headers=auth_header(token)).status_code == 404
    )
    assert (
        api.put(
            f"/admin/documents/{random_id}/acl",
            headers=auth_header(token),
            json={"allowed_roles": ["hr"]},
        ).status_code
        == 404
    )


def staging_is_empty(settings: Settings) -> bool:
    staging = settings.data_dir / "uploads" / ".staging"
    return not staging.exists() or not any(staging.iterdir())


def test_name_collision_needs_replace(
    api: TestClient, db_session: Session, test_settings: Settings
) -> None:
    token = login(api, "ada@corp.example")
    first = upload(api, token, ["finance"])
    assert first.json()["status"] == "ingested"  # type: ignore[attr-defined]

    clash = upload(api, token, ["employee"], body=b"vendor,amount\nOther,1\n")
    assert clash.status_code == 409  # type: ignore[attr-defined]
    db_session.expire_all()
    doc = db_session.scalar(select(Document).where(Document.source_path == "uploads/spend.csv"))
    assert doc is not None and sorted(doc.allowed_roles) == ["finance"] and doc.version == 1
    assert (test_settings.data_dir / "uploads" / "spend.csv").read_bytes() == CSV

    replaced = upload(api, token, ["finance"], body=b"vendor,amount\nOther,1\n", replace=True)
    assert replaced.status_code == 201  # type: ignore[attr-defined]
    assert replaced.json()["status"] == "updated"  # type: ignore[attr-defined]
    assert staging_is_empty(test_settings)


def test_broken_reupload_keeps_previous_version(
    api: TestClient, db_session: Session, index: ChunkIndex, test_settings: Settings
) -> None:
    token = login(api, "ada@corp.example")
    doc_id = uuid.UUID(upload(api, token, ["finance"]).json()["document_id"])  # type: ignore[attr-defined]
    points_before = index.count(doc_id)

    broken = upload(api, token, ["finance"], body=b"\xff\xfe\x00broken", replace=True)
    assert broken.status_code == 201  # type: ignore[attr-defined]
    assert broken.json()["status"] == "parse_error"  # type: ignore[attr-defined]

    db_session.expire_all()
    doc = db_session.get(Document, doc_id)
    assert doc is not None and doc.version == 1
    assert index.count(doc_id) == points_before
    assert (test_settings.data_dir / "uploads" / "spend.csv").read_bytes() == CSV
    assert staging_is_empty(test_settings)


def test_failed_first_upload_leaves_nothing_on_disk(
    api: TestClient, test_settings: Settings
) -> None:
    token = login(api, "ada@corp.example")
    response = upload(api, token, ["finance"], name="bad.csv", body=b"\xff\xfe")
    assert response.json()["status"] == "parse_error"  # type: ignore[attr-defined]
    assert not (test_settings.data_dir / "uploads" / "bad.csv").exists()
    assert staging_is_empty(test_settings)


def test_acl_of_manifest_managed_document_cannot_be_edited_via_api(
    api: TestClient, service: IngestionService, mini_corpus: Path, index: ChunkIndex
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    token = login(api, "ada@corp.example")
    docs = {
        d["source_path"]: d for d in api.get("/admin/documents", headers=auth_header(token)).json()
    }
    bands_id = docs["hr/bands.xlsx"]["id"]

    r = api.put(
        f"/admin/documents/{bands_id}/acl",
        headers=auth_header(token),
        json={"allowed_roles": ["employee"]},
    )
    assert r.status_code == 409
    assert {tuple(p["allowed_roles"]) for p in index.payloads(uuid.UUID(bands_id))} == {("hr",)}  # type: ignore[arg-type]


@pytest.mark.security
def test_oversized_content_length_is_rejected_before_the_body_is_read(
    api: TestClient, test_settings: Settings
) -> None:
    limit = test_settings.max_upload_mb * 1024 * 1024
    # No token at all: the size check runs before parsing the body, and before auth.
    response = api.post(
        "/admin/documents",
        content=b"x" * 16,
        headers={
            "Content-Type": "multipart/form-data; boundary=b",
            "Content-Length": str(limit * 2),
        },
    )
    assert response.status_code == 413


@pytest.mark.security
def test_upload_without_content_length_is_rejected(api: TestClient) -> None:
    token = login(api, "ada@corp.example")

    def body() -> Iterator[bytes]:
        yield b"--b\r\n"

    response = api.post(
        "/admin/documents",
        content=body(),
        headers={**auth_header(token), "Content-Type": "multipart/form-data; boundary=b"},
    )
    assert response.status_code == 411


def test_upload_while_ingestion_is_running_returns_503(
    api: TestClient, service: IngestionService
) -> None:
    token = login(api, "ada@corp.example")
    service.api_lock_wait_s = 0.2
    with service.exclusive(None):
        response = upload(api, token, ["finance"])
    assert response.status_code == 503  # type: ignore[attr-defined]
    assert response.headers["Retry-After"]  # type: ignore[attr-defined]


@pytest.mark.security
def test_non_ascii_digit_content_length_is_rejected_not_a_crash(api: TestClient) -> None:
    # Starlette decodes headers as latin-1: b"\xb2" is '²', which str.isdigit() accepts.
    response = api.post(
        "/admin/documents",
        content=b"x",
        headers=[
            (b"Content-Type", b"multipart/form-data; boundary=b"),
            (b"Content-Length", b"\xb2"),
        ],
    )
    assert response.status_code == 411


@pytest.mark.security
def test_upload_cannot_supersede_a_manifest_managed_document(
    api: TestClient,
    service: IngestionService,
    mini_corpus: Path,
    db_session: Session,
) -> None:
    service.ingest_directory(mini_corpus, mini_corpus / "manifest.yaml")
    token = login(api, "ada@corp.example")

    r = api.post(
        "/admin/documents",
        headers=auth_header(token),
        data={
            "title": "Spend v2",
            "department": "finance",
            "classification": "confidential",
            "allowed_roles": ["finance"],
            "supersedes": "hr/bands.xlsx",
        },
        files={"file": ("spend2.csv", CSV, "text/csv")},
    )
    assert r.status_code == 422

    # A link stored earlier (before this check existed) is ignored by supersession too.
    assert upload(api, token, ["finance"], name="old.csv").status_code == 201  # type: ignore[attr-defined]
    old = db_session.scalar(select(Document).where(Document.source_path == "uploads/old.csv"))
    assert old is not None
    old.supersedes_path = "hr/bands.xlsx"
    db_session.commit()
    service.refresh_supersession()
    db_session.expire_all()
    bands = db_session.scalar(select(Document).where(Document.source_path == "hr/bands.xlsx"))
    assert bands is not None and bands.status == "active"


def test_upload_may_supersede_another_upload(api: TestClient, db_session: Session) -> None:
    token = login(api, "ada@corp.example")
    assert upload(api, token, ["finance"], name="v1.csv").status_code == 201  # type: ignore[attr-defined]
    r = api.post(
        "/admin/documents",
        headers=auth_header(token),
        data={
            "title": "Spend v2",
            "department": "finance",
            "classification": "confidential",
            "allowed_roles": ["finance"],
            "supersedes": "uploads/v1.csv",
        },
        files={"file": ("v2.csv", CSV, "text/csv")},
    )
    assert r.status_code == 201, r.text
    db_session.expire_all()
    v1 = db_session.scalar(select(Document).where(Document.source_path == "uploads/v1.csv"))
    assert v1 is not None and v1.status == "superseded"
