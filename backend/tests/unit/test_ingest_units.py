"""Pure helpers of the ingestion pipeline: section path clamping, payload narrowing, ingest key."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from docling.datamodel.base_models import ConversionStatus, DoclingComponentType, ErrorItem

from rag.config import Settings
from rag.index.qdrant_store import DocPayload
from rag.ingest import pdf
from rag.ingest.service import ingest_key, pipeline_fingerprint
from rag.ingest.types import (
    SECTION_PATH_MAX,
    ParseError,
    clamp_section_path,
    clamp_sheet_name,
)


def test_section_path_short_is_joined() -> None:
    assert clamp_section_path(["A", "B"]) == "A > B"
    assert clamp_section_path([]) is None


def test_section_path_keeps_innermost_headings() -> None:
    headings = [f"H{i} " + "x" * 200 for i in range(10)]
    path = clamp_section_path(headings)
    assert path is not None and len(path) <= SECTION_PATH_MAX
    assert path.startswith("... > ")
    assert path.endswith(headings[-1])
    assert headings[0] not in path


def test_section_path_single_huge_heading_keeps_tail() -> None:
    path = clamp_section_path(["y" * 5000 + "END"])
    assert path is not None and len(path) == SECTION_PATH_MAX and path.endswith("END")


def test_sheet_name_clamp() -> None:
    assert clamp_sheet_name("short") == "short"
    assert len(clamp_sheet_name("s" * 500)) == 200


def payload(roles: tuple[str, ...], status: str = "active") -> DocPayload:
    return DocPayload(roles, status, "hr", "restricted")


def test_narrowest_intersects_roles_and_prefers_inactive_status() -> None:
    old = payload(("executive", "hr"))
    new = payload(("employee", "hr"), "superseded")
    assert old.narrowest(new) == payload(("hr",), "superseded")
    assert new.narrowest(old) == payload(("hr",), "superseded")
    assert old.narrowest(payload(("finance",))).allowed_roles == ()  # nobody, never everybody


def test_narrowest_of_pure_narrowing_is_the_new_state() -> None:
    old, new = payload(("executive", "hr")), payload(("hr",))
    assert old.narrowest(new) == new
    assert new.narrowest(old) == new  # widening: interim is the old state, nothing to pre-apply


def test_payload_matches() -> None:
    state = payload(("hr",))
    assert state.matches(state.as_dict() | {"chunk_id": "x"})
    assert not state.matches(payload(("employee", "hr")).as_dict())


def test_fingerprint_changes_with_pipeline_settings(settings: Settings) -> None:
    base = pipeline_fingerprint(settings, ".csv")
    assert pipeline_fingerprint(settings, ".csv") == base
    changed = settings.model_copy(
        update={"sheet_rows_per_chunk": settings.sheet_rows_per_chunk + 1}
    )
    assert pipeline_fingerprint(changed, ".csv") != base
    other_model = settings.model_copy(update={"embedding_model": "other/model"})
    assert pipeline_fingerprint(other_model, ".pdf") != pipeline_fingerprint(settings, ".pdf")
    chunking = settings.model_copy(update={"chunk_max_tokens": 128})
    assert pipeline_fingerprint(chunking, ".pdf") != pipeline_fingerprint(settings, ".pdf")
    # PDF chunk size does not force spreadsheets to be re-ingested.
    assert pipeline_fingerprint(chunking, ".csv") == base


def test_ingest_key_combines_bytes_and_fingerprint() -> None:
    assert ingest_key("a" * 64, "f1") != ingest_key("a" * 64, "f2")
    assert ingest_key("a" * 64, "f1") != ingest_key("b" * 64, "f1")
    assert len(ingest_key("a" * 64, "f1")) == 64


SECRET = "SECRET-CHUNK-TEXT C:/srv/data/uploads/.staging/abc/payroll.pdf"


class FakeConverter:
    def __init__(self, status: ConversionStatus) -> None:
        self.status = status

    def convert(self, path: Path, raises_on_error: bool) -> SimpleNamespace:
        error = ErrorItem(
            component_type=DoclingComponentType.PIPELINE,
            module_name="StandardPdfPipeline",
            error_message=SECRET,
        )
        return SimpleNamespace(status=self.status, errors=[error, error])


@pytest.mark.security
def test_docling_error_message_never_reaches_the_parse_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(pdf, "_converter", lambda: FakeConverter(ConversionStatus.FAILURE))
    with pytest.raises(ParseError) as caught:
        pdf.parse_pdf(tmp_path / "x.pdf", "unused", 10)
    message = str(caught.value)
    assert "SECRET" not in message and "staging" not in message
    assert message == (
        "Docling conversion failed: FAILURE (2 error(s): pipeline/StandardPdfPipeline)"
    )


def test_docling_error_summary_strips_unsafe_characters() -> None:
    item = SimpleNamespace(
        component_type="model", module_name="Ocr<script> /etc/passwd", error_message=SECRET
    )
    summary = pdf._error_sources([item])
    assert summary == "1 error(s): model/Ocrscriptetcpasswd"
    assert "SECRET" not in summary
