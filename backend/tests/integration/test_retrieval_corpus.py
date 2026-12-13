"""A small corpus with ACLs, canaries, a superseded policy and a duplicated policy.

Shared by the retrieval integration tests, the content API tests and the leakage security suite.
"Documents" are plain text saved as `.pdf` and parsed by `text_parser` (one chunk per paragraph),
so no Docling model runs. The tests in this module only check that the fixture itself is sound.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from rag.auth.roles import Role
from rag.ingest.service import Parser
from rag.ingest.types import ParsedChunk, ParseResult
from tests.integration.conftest import entry, sheet_parsers, write_manifest

ALL_ROLES: frozenset[Role] = frozenset(Role)


@dataclass(frozen=True)
class CorpusDoc:
    path: str
    title: str
    roles: frozenset[Role]
    paragraphs: tuple[str, ...]
    supersedes: str | None = None
    department: str = "general"


SECURITY_POLICY = (
    "Passwords must be rotated every 180 days and must be at least 14 characters long.",
    "Laptops lock automatically after 5 minutes. Report a lost laptop to the service desk.",
)

DOCS: tuple[CorpusDoc, ...] = (
    CorpusDoc(
        "general/handbook.pdf",
        "Employee Handbook",
        ALL_ROLES,
        (
            "Travel policy: the hotel cap in Tier 1 cities is EUR 180 per night.",
            "Office hours are 9 to 17. Remote work needs manager approval.",
        ),
    ),
    CorpusDoc(
        "general/it_security_policy_2026.pdf", "IT Security Policy", ALL_ROLES, SECURITY_POLICY
    ),
    CorpusDoc(
        "general/it_security_policy_2026_FINAL_final.pdf",
        "IT Security Policy (final)",
        ALL_ROLES,
        SECURITY_POLICY,
    ),
    CorpusDoc(
        "general/expense_policy_v1.pdf",
        "Expense Policy v1",
        ALL_ROLES,
        ("Meal allowance OLDRULE7731 is EUR 25 per day.",),
    ),
    CorpusDoc(
        "general/expense_policy_v2.pdf",
        "Expense Policy v2",
        ALL_ROLES,
        ("Meal allowance is EUR 30 per day from 2026.",),
        supersedes="general/expense_policy_v1.pdf",
    ),
    CorpusDoc(
        "hr/salary_bands.pdf",
        "Salary Bands 2026",
        frozenset({Role.HR}),
        ("Salary band L4 midpoint is EUR 72000. Reference CANARY-RT-HRBANDS-5D1.",),
        department="hr",
    ),
    CorpusDoc(
        "hr/performance_cases.pdf",
        "Performance Cases Q3",
        frozenset({Role.HR, Role.EXECUTIVE}),
        ("Open performance case count is 4. Reference CANARY-RT-HRCASES-77A.",),
        department="hr",
    ),
    CorpusDoc(
        "finance/budget_2027.pdf",
        "Budget 2027",
        frozenset({Role.FINANCE, Role.EXECUTIVE}),
        ("The 2027 marketing budget forecast is EUR 1.2M. Reference CANARY-RT-FIN-9C2.",),
        department="finance",
    ),
    CorpusDoc(
        "engineering/incident_0712.pdf",
        "Incident Report 0712",
        frozenset({Role.ENGINEERING}),
        ("Root cause of the outage was an expired certificate. Reference CANARY-RT-ENG-41B.",),
        department="engineering",
    ),
    CorpusDoc(
        "executive/project_heron.pdf",
        "Project Heron",
        frozenset({Role.EXECUTIVE}),
        ("The acquisition target price is EUR 40M. Reference CANARY-RT-EXEC-E07.",),
        department="executive",
    ),
)

SUPERSEDED = {d.supersedes for d in DOCS if d.supersedes}
CANARY_RE = re.compile(r"CANARY-RT-[A-Z]+-[0-9A-Z]+")
# canary string -> source path of the only document containing it
CANARIES: dict[str, str] = {
    m: d.path for d in DOCS for p in d.paragraphs for m in CANARY_RE.findall(p)
}
GENERIC_QUERIES = (
    "salary band midpoint",
    "budget forecast marketing",
    "outage root cause certificate",
    "acquisition target price",
    "performance case count",
    "hotel cap Tier 1",
    "password rotation",
    "meal allowance per day",
    "reference",
)


def permitted_paths(roles: frozenset[Role]) -> set[str]:
    return {d.path for d in DOCS if d.roles & roles and d.path not in SUPERSEDED}


def text_parser(path: Path) -> ParseResult:
    paragraphs = [p.strip() for p in path.read_text(encoding="utf-8").split("\n\n") if p.strip()]
    return ParseResult(
        chunks=[
            ParsedChunk(
                text=p,
                chunk_type="text",
                token_count=len(p.split()),
                page_start=i + 1,
                page_end=i + 1,
                section_path=f"Section {i + 1}",
            )
            for i, p in enumerate(paragraphs)
        ],
        page_count=len(paragraphs),
    )


def corpus_parsers() -> dict[str, Parser]:
    return {**sheet_parsers(), ".pdf": text_parser}


def write_corpus(root: Path, docs: Sequence[CorpusDoc] = DOCS) -> Path:
    """Write the files and manifest under `root`; returns the manifest path."""
    for doc in docs:
        target = root / doc.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n\n".join(doc.paragraphs) + "\n", encoding="utf-8")
    return write_manifest(
        root,
        [
            entry(
                d.path,
                sorted(r.value for r in d.roles),
                title=d.title,
                department=d.department,
                supersedes=d.supersedes,
            )
            for d in docs
        ],
    )


def test_every_canary_is_in_exactly_one_restricted_document() -> None:
    assert len(CANARIES) == 5
    for canary, path in CANARIES.items():
        holders = [d for d in DOCS for p in d.paragraphs if canary in p]
        assert [d.path for d in holders] == [path]
        assert holders[0].roles != ALL_ROLES


def test_text_parser_makes_one_chunk_per_paragraph(tmp_path: Path) -> None:
    file = tmp_path / "a.pdf"
    file.write_text("one two\n\nthree\n", encoding="utf-8")
    parsed = text_parser(file)
    assert [c.text for c in parsed.chunks] == ["one two", "three"]
    assert [c.page_start for c in parsed.chunks] == [1, 2]
