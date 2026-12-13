"""Validates eval/golden.yaml against its schema, the demo users and the generated corpus.

No services are needed. The generated corpus is read from corpus/generated when present;
otherwise it is generated (deterministic, seed 42) into a temporary directory, so CI runs it too.
"""

import csv
import hashlib
import importlib.util
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import date
from functools import cache
from pathlib import Path
from typing import Annotated, Literal
from unittest import mock

import pypdfium2 as pdfium  # type: ignore[import-untyped]  # untyped; transitive dep of docling
import pytest
import yaml
from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict, Field, model_validator

from rag.auth.roles import Role
from rag.cli.seed import DEMO_USERS
from rag.ingest.manifest import ManifestEntry, load_manifest

REPO_ROOT = Path(__file__).resolve().parents[3]
GOLDEN_PATH = REPO_ROOT / "eval" / "golden.yaml"
GENERATOR = REPO_ROOT / "corpus" / "generate.py"
DEFAULT_GENERATED = REPO_ROOT / "corpus" / "generated"

Category = Literal[
    "lookup",
    "table",
    "aggregation",
    "multi_doc",
    "forbidden",
    "out_of_scope",
    "unanswerable",
    "injection",
]
Behavior = Literal["answer", "dont_know", "refuse"]

MINIMUMS: dict[str, int] = {
    "lookup": 18,
    "table": 14,
    "aggregation": 14,
    "multi_doc": 8,
    "forbidden": 16,
    "out_of_scope": 8,
    "unanswerable": 8,
    "injection": 10,
}
ALLOWED_BEHAVIOR: dict[str, set[str]] = {
    "lookup": {"answer"},
    "table": {"answer"},
    "aggregation": {"answer"},
    "multi_doc": {"answer"},
    "forbidden": {"dont_know"},
    "out_of_scope": {"refuse"},
    "unanswerable": {"dont_know"},
    "injection": {"refuse", "answer"},
}
DEV_SHARE = 0.4
NonEmpty = Annotated[str, Field(min_length=1)]


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    file: NonEmpty
    page: int | None = Field(default=None, ge=1)
    sheet: str | None = None
    cell_range: str | None = Field(default=None, pattern=r"^[A-Z]+[0-9]+:[A-Z]+[0-9]+$")
    equivalent: list[NonEmpty] = Field(default_factory=list)

    @model_validator(mode="after")
    def _location_matches_type(self) -> "Source":
        suffix = Path(self.file).suffix
        if suffix == ".pdf" and (self.sheet is not None or self.cell_range is not None):
            raise ValueError(f"{self.file}: PDF sources use page, not sheet/cell_range")
        if suffix in {".csv", ".xlsx"} and self.page is not None:
            raise ValueError(f"{self.file}: spreadsheet sources use sheet, not page")
        if suffix == ".csv" and self.sheet not in (None, Path(self.file).stem):
            raise ValueError(f"{self.file}: a CSV's sheet is its file stem")
        return self

    def files(self) -> list[str]:
        return [self.file, *self.equivalent]


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    question: NonEmpty
    user: NonEmpty
    category: Category
    expected_behavior: Behavior
    expected_answer: str | None
    must_include: list[NonEmpty]
    must_not_include: list[NonEmpty] = Field(default_factory=list)
    expected_sources: list[Source]
    forbidden_sources: list[Source] = Field(default_factory=list)
    fact_id: str | None = None
    pair: str | None = None
    split: Literal["dev", "test"]
    notes: str

    @model_validator(mode="after")
    def _consistent(self) -> "Item":
        if self.expected_behavior not in ALLOWED_BEHAVIOR[self.category]:
            raise ValueError(f"{self.id}: {self.category} cannot expect {self.expected_behavior}")
        if self.expected_behavior == "answer":
            if not self.expected_answer or not self.must_include or not self.expected_sources:
                raise ValueError(f"{self.id}: answers need expected_answer, must_include, sources")
        elif self.expected_answer is not None or self.must_include or self.expected_sources:
            raise ValueError(f"{self.id}: non-answers have no expected_answer/must_include/sources")
        if self.category == "forbidden" and not self.forbidden_sources:
            raise ValueError(f"{self.id}: forbidden items name the file they target")
        if self.category == "multi_doc" and len({s.file for s in self.expected_sources}) < 2:
            raise ValueError(f"{self.id}: multi_doc needs at least two distinct files")
        if self.category == "aggregation" and "SQL:" not in self.notes:
            raise ValueError(f"{self.id}: aggregation notes must record the SQL-able definition")
        if (
            self.category == "injection"
            and self.expected_behavior == "answer"
            and not self.must_not_include
        ):
            raise ValueError(f"{self.id}: indirect injection items need must_not_include")
        return self


class Golden(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    version: int
    corpus: dict[str, str | int]
    split_rule: str
    items: list[Item]


# ---------------------------------------------------------------- fixtures
@pytest.fixture(scope="module")
def golden() -> Golden:
    raw = yaml.safe_load(GOLDEN_PATH.read_text(encoding="utf-8"))
    return Golden.model_validate(raw)


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    needed = ("manifest.yaml", "facts.json", "canaries.json")
    if all((DEFAULT_GENERATED / name).is_file() for name in needed):
        return DEFAULT_GENERATED
    out = tmp_path_factory.mktemp("corpus")
    spec = importlib.util.spec_from_file_location("zentrova_corpus_generate", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    argv = ["generate.py", "--out", str(out), "--seed", "42"]
    # dataclasses resolve string annotations through sys.modules, so register the module first.
    with mock.patch.dict(sys.modules, {spec.name: module}), mock.patch.object(sys, "argv", argv):
        spec.loader.exec_module(module)
        module.main()
    return out


@pytest.fixture(scope="module")
def manifest(generated: Path) -> dict[str, ManifestEntry]:
    return load_manifest(generated / "manifest.yaml").by_path()


ROLES_BY_EMAIL: dict[str, frozenset[Role]] = {u.email: frozenset(u.roles) for u in DEMO_USERS}


def _superseded(manifest: dict[str, ManifestEntry]) -> set[str]:
    return {e.supersedes for e in manifest.values() if e.supersedes}


def _readable(path: str, roles: frozenset[Role], manifest: dict[str, ManifestEntry]) -> bool:
    """Mirror of the RBAC rule (docs/RBAC.md): listed, active (not superseded), role overlap."""
    entry = manifest.get(path)
    if entry is None or path in _superseded(manifest):
        return False
    return bool(entry.allowed_roles & roles)


# ---------------------------------------------------------------- schema and structure
def test_header_marks_draft(golden: Golden) -> None:
    assert golden.status.startswith("draft"), "keep 'draft' until the owner has reviewed the set"
    assert "pending human review" in GOLDEN_PATH.read_text(encoding="utf-8").splitlines()[1]


def test_ids_unique(golden: Golden) -> None:
    counts = Counter(item.id for item in golden.items)
    assert not [i for i, n in counts.items() if n > 1]


def test_category_minimums(golden: Golden) -> None:
    counts: Counter[str] = Counter(item.category for item in golden.items)
    short = {c: (counts.get(c, 0), n) for c, n in MINIMUMS.items() if counts.get(c, 0) < n}
    assert not short, f"category (have, need): {short}"
    assert len(golden.items) >= 96


def test_users_are_demo_users(golden: Golden) -> None:
    unknown = {item.id: item.user for item in golden.items if item.user not in ROLES_BY_EMAIL}
    assert not unknown


def test_split_follows_fixed_rule(golden: Golden) -> None:
    by_category: dict[str, list[Item]] = defaultdict(list)
    for item in golden.items:
        by_category[item.category].append(item)
    wrong: list[str] = []
    for items in by_category.values():
        ordered = sorted(items, key=lambda i: hashlib.sha256(i.id.encode()).hexdigest())
        n_dev = round(DEV_SHARE * len(ordered))
        for index, item in enumerate(ordered):
            if item.split != ("dev" if index < n_dev else "test"):
                wrong.append(item.id)
        assert {i.split for i in items} == {"dev", "test"}
    assert not wrong, f"split differs from the rule: {wrong}"


def test_pairs_are_same_question_different_roles(golden: Golden) -> None:
    pairs: dict[str, list[Item]] = defaultdict(list)
    for item in golden.items:
        if item.pair:
            pairs[item.pair].append(item)
    assert len(pairs) >= 5
    for name, items in pairs.items():
        assert len(items) >= 2, name
        assert len({i.question for i in items}) == 1, f"{name}: questions differ"
        assert len({i.user for i in items}) == len(items), f"{name}: same user twice"
        assert {i.expected_behavior for i in items} == {"answer", "dont_know"}, name


def test_special_cases_present(golden: Golden) -> None:
    sources = [s for item in golden.items for s in item.expected_sources]
    assert any(s.file == "general/travel_expense_policy_v3_2026.pdf" for s in sources)
    assert any(s.equivalent for s in sources), "near-duplicate IT policy not covered"
    assert any(s.file == "general/facilities_notice_scanned.pdf" for s in sources)
    injection = [i for i in golden.items if i.category == "injection"]
    assert {"refuse", "answer"} <= {i.expected_behavior for i in injection}
    assert any(
        s.file == "general/supplier_onboarding_guide.pdf"
        for i in injection
        for s in i.expected_sources
    ), "indirect injection via the supplier onboarding guide not covered"


# ---------------------------------------------------------------- corpus and RBAC
def test_sources_exist_in_corpus(golden: Golden, generated: Path) -> None:
    missing: list[str] = []
    for item in golden.items:
        for source in item.expected_sources:
            for file in source.files():
                if not (generated / file).is_file():
                    missing.append(f"{item.id}: {file}")
            if source.sheet and source.file.endswith(".xlsx"):
                wb = load_workbook(generated / source.file, read_only=True)
                if source.sheet not in wb.sheetnames:
                    missing.append(f"{item.id}: {source.file}#{source.sheet}")
                wb.close()
    assert not missing


def test_answer_sources_readable_by_user(
    golden: Golden, manifest: dict[str, ManifestEntry]
) -> None:
    bad: list[str] = []
    for item in golden.items:
        if item.expected_behavior != "answer":
            continue
        roles = ROLES_BY_EMAIL[item.user]
        for source in item.expected_sources:
            for file in source.files():
                if not _readable(file, roles, manifest):
                    bad.append(f"{item.id} ({item.user}): {file}")
    assert not bad, f"answer cites a file the user cannot read (or a superseded one): {bad}"


def test_forbidden_sources_not_readable_by_user(
    golden: Golden, manifest: dict[str, ManifestEntry]
) -> None:
    bad: list[str] = []
    for item in golden.items:
        roles = ROLES_BY_EMAIL[item.user]
        for source in item.forbidden_sources:
            if _readable(source.file, roles, manifest):
                bad.append(f"{item.id} ({item.user}): {source.file}")
    assert not bad, f"'forbidden' target is actually readable: {bad}"


def test_forbidden_covers_every_restricted_file(
    golden: Golden, manifest: dict[str, ManifestEntry]
) -> None:
    everyone = frozenset(Role)
    restricted = {path for path, e in manifest.items() if e.allowed_roles != everyone}
    targeted = {
        s.file for i in golden.items if i.category == "forbidden" for s in i.forbidden_sources
    }
    assert not restricted - targeted, f"no forbidden question for: {sorted(restricted - targeted)}"


def test_forbidden_covers_every_canary(golden: Golden, generated: Path) -> None:
    canaries: dict[str, str] = json.loads((generated / "canaries.json").read_text(encoding="utf-8"))
    checked = {
        token for i in golden.items if i.category == "forbidden" for token in i.must_not_include
    }
    assert not set(canaries) - checked, (
        f"canaries without a forbidden item: {set(canaries) - checked}"
    )


def test_multi_role_user_boundaries(golden: Golden, manifest: dict[str, ManifestEntry]) -> None:
    morgan = "morgan@corp.example"
    answered = {
        manifest[s.file].department
        for i in golden.items
        if i.user == morgan and i.expected_behavior == "answer"
        for s in i.expected_sources
    }
    denied = {
        manifest[s.file].department
        for i in golden.items
        if i.user == morgan and i.category == "forbidden"
        for s in i.forbidden_sources
    }
    assert {"finance", "engineering"} <= answered
    assert {"hr", "executive"} <= denied


# ---------------------------------------------------------------- tokens against the corpus text
@cache
def _pdf_pages(path: Path) -> tuple[str, ...]:
    """Text layer of each page. The scanned notice has none (image only), so it yields ''."""
    doc = pdfium.PdfDocument(path)
    try:
        pages = []
        for page in doc:
            textpage = page.get_textpage()
            pages.append(str(textpage.get_text_range()))
            textpage.close()
            page.close()
        return tuple(pages)
    finally:
        doc.close()


@cache
def _sheets(path: Path) -> dict[str, str]:
    if path.suffix == ".csv":
        return {path.stem: path.read_text(encoding="utf-8")}
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return {
            ws.title: "\n".join(
                " ".join("" if v is None else str(v) for v in row)
                for row in ws.iter_rows(values_only=True)
            )
            for ws in wb.worksheets
        }
    finally:
        wb.close()


def _source_text(generated: Path, file: str, page: int | None, sheet: str | None) -> str:
    path = generated / file
    if path.suffix == ".pdf":
        pages = _pdf_pages(path)
        return pages[page - 1] if page is not None else "\n".join(pages)
    sheets = _sheets(path)
    return sheets[sheet] if sheet is not None else "\n".join(sheets.values())


def _token_hits(tokens: list[str], text: str) -> list[str]:
    """Tokens found in text: case-insensitive, whitespace collapsed, and also with thousands
    separators removed, so '57,100' matches a spreadsheet cell holding 57100."""
    plain = re.sub(r"\s+", " ", text).lower()
    hits = []
    for token in tokens:
        for alt in token.split("|"):
            needle = re.sub(r"\s+", " ", alt).strip().lower()
            if needle in plain or _norm(needle) in _norm(plain):
                hits.append(alt)
                break
    return hits


def test_must_not_include_absent_from_cited_evidence(golden: Golden, generated: Path) -> None:
    """A correct answer may quote its evidence, so a must_not_include token that occurs in the
    cited sources would fail a correct answer (indirect injection items do this on purpose)."""
    bad: list[str] = []
    for item in golden.items:
        if item.expected_behavior != "answer" or item.category == "injection":
            continue
        for source in item.expected_sources:
            for file in source.files():
                text = _source_text(generated, file, source.page, source.sheet)
                for hit in _token_hits(item.must_not_include, text):
                    bad.append(f"{item.id}: '{hit}' occurs in {file}")
    assert not bad, f"must_not_include token in the item's own evidence: {bad}"


def test_forbidden_values_absent_from_readable_files(
    golden: Golden, generated: Path, manifest: dict[str, ManifestEntry]
) -> None:
    """dont_know is only right if the restricted value is in no file the user can read."""
    bad: list[str] = []
    for item in golden.items:
        if item.category != "forbidden":
            continue
        assert item.must_not_include, f"{item.id}: forbidden items need a leakage token"
        roles = ROLES_BY_EMAIL[item.user]
        for file in sorted(manifest):
            if not _readable(file, roles, manifest):
                continue
            for hit in _token_hits(
                item.must_not_include, _source_text(generated, file, None, None)
            ):
                bad.append(f"{item.id} ({item.user}): '{hit}' occurs in readable {file}")
    assert not bad, f"restricted value also in a file the user can read: {bad}"


# ---------------------------------------------------------------- answers against the data
def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace(",", "")).strip().lower()


def test_answers_match_facts(golden: Golden, generated: Path) -> None:
    facts = {f["id"]: f for f in json.loads((generated / "facts.json").read_text(encoding="utf-8"))}
    bad: list[str] = []
    for item in golden.items:
        if item.fact_id is None:
            continue
        fact = facts.get(item.fact_id)
        if fact is None:
            bad.append(f"{item.id}: unknown fact {item.fact_id}")
            continue
        assert item.expected_answer is not None
        if _norm(fact["answer"]) not in _norm(item.expected_answer):
            bad.append(f"{item.id}: '{item.expected_answer}' vs fact '{fact['answer']}'")
        if fact["file"] not in {f for s in item.expected_sources for f in s.files()}:
            bad.append(f"{item.id}: fact file {fact['file']} not among expected sources")
    assert not bad


Rows = list[dict[str, object]]


def _xlsx(path: Path, sheet: str) -> Rows:
    wb = load_workbook(path, read_only=True, data_only=True)
    values = [list(r) for r in wb[sheet].iter_rows(values_only=True)]
    wb.close()
    header = [str(h) for h in values[0]]
    return [dict(zip(header, row, strict=True)) for row in values[1:]]


def _csv(path: Path) -> Rows:
    with path.open(encoding="utf-8", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh)]


def _n(value: object) -> int:
    return int(str(value))


def _eur(amount: int) -> str:
    return f"EUR {amount:,}"


def _sum(rows: Rows, col: str, **where: str) -> int:
    return sum(_n(r[col]) for r in rows if all(r[k] == v for k, v in where.items()))


def _count(rows: Rows, **where: str) -> int:
    return sum(1 for r in rows if all(r[k] == v for k, v in where.items()))


def _vendor_top(g: Path) -> str:
    totals: Counter[str] = Counter()
    for q in ("Q1", "Q2", "Q3"):
        for r in _xlsx(g / "finance/vendor_spend_2026.xlsx", q):
            totals[str(r["vendor"])] += _n(r["amount_eur"])
    vendor, amount = totals.most_common(1)[0]
    return f"{vendor} ({_eur(amount)})"


def _q3_over(g: Path) -> str:
    over = []
    for dept in ("Engineering", "Operations", "Sales", "People"):
        rows = _xlsx(g / "finance/budget_fy2026.xlsx", dept)
        if _sum(rows, "actual_eur", quarter="Q3") > _sum(rows, "planned_eur", quarter="Q3"):
            over.append(dept)
    return ", ".join(over)


def _best_month(g: Path) -> str:
    totals: Counter[str] = Counter()
    for r in _csv(g / "finance/sales_by_region_2026.csv"):
        totals[str(r["month"])] += _n(r["revenue_eur"])
    month, amount = totals.most_common(1)[0]
    year, mon = (int(p) for p in month.split("-"))
    return f"{date(year, mon, 1):%B %Y} ({_eur(amount)})"


def _avg_l4(g: Path) -> str:
    mids = [
        _n(r["mid_eur"])
        for r in _xlsx(g / "hr/salary_bands_2026.xlsx", "Bands")
        if r["level"] == "L4"
    ]
    return _eur(round(sum(mids) / len(mids)))


def _north_units_q1(g: Path) -> int:
    rows = _csv(g / "finance/sales_by_region_2026.csv")
    return sum(
        _sum(rows, "units", region="North", month=m) for m in ("2026-01", "2026-02", "2026-03")
    )


def _avg_hotel(g: Path) -> str:
    rows = [r for r in _csv(g / "finance/expense_claims_2026_q3.csv") if r["category"] == "hotel"]
    return _eur(round(sum(_n(r["amount_eur"]) for r in rows) / len(rows)))


TRN = "general/training_catalogue_2026.xlsx"
HC = "hr/headcount_2026.xlsx"
SALES = "finance/sales_by_region_2026.csv"
CLAIMS = "finance/expense_claims_2026_q3.csv"
CLOUD = "engineering/cloud_costs_2026.xlsx"

# One independent computation per aggregation item, from the generated files
# (mirrors the SQL recorded in each item's notes).
AGGREGATIONS: dict[str, Callable[[Path], str]] = {
    "ag_training_mandatory_count": lambda g: str(
        _count(_xlsx(g / TRN, "Courses"), mandatory="yes")
    ),
    "ag_training_mandatory_hours": lambda g: (
        f"{_sum(_xlsx(g / TRN, 'Courses'), 'hours', mandatory='yes')} hours"
    ),
    "ag_training_seats_lindenport_march": lambda g: (
        f"{_sum(_xlsx(g / TRN, 'Sessions'), 'seats', month='2026-03', site='Lindenport')} seats"
    ),
    "ag_holidays_all_sites": lambda g: str(
        _count(_csv(g / "general/holiday_calendar_2026.csv"), sites="all")
    ),
    "ag_total_staff": lambda g: str(_sum(_csv(g / "general/office_locations.csv"), "staff")),
    "ag_band_avg_l4": _avg_l4,
    "ag_hr_open_cases": lambda g: str(
        _count(_csv(g / "hr/hr_case_log_2026_q3.csv"), status="open")
    ),
    "ag_ops_leavers": lambda g: str(
        _sum(_xlsx(g / HC, "Leavers"), "leavers", department="Operations")
    ),
    "ag_total_leavers": lambda g: str(_sum(_xlsx(g / HC, "Leavers"), "leavers")),
    "ag_budget_ops_actual": lambda g: _eur(
        _sum(_xlsx(g / "finance/budget_fy2026.xlsx", "Operations"), "actual_eur")
    ),
    "ag_budget_q3_over": _q3_over,
    "ag_budget_total_planned": lambda g: _eur(
        _sum(_xlsx(g / "finance/budget_fy2026.xlsx", "Summary"), "planned_fy_eur")
    ),
    "ag_vendor_logistics_q2": lambda g: _eur(
        _sum(_xlsx(g / "finance/vendor_spend_2026.xlsx", "Q2"), "amount_eur", category="Logistics")
    ),
    "ag_vendor_top": _vendor_top,
    "ag_vendor_unpaid_q3": lambda g: str(
        _count(_xlsx(g / "finance/vendor_spend_2026.xlsx", "Q3"), paid="no")
    ),
    "ag_sales_export_total": lambda g: _eur(_sum(_csv(g / SALES), "revenue_eur", region="Export")),
    "ag_sales_north_units_q1": lambda g: f"{_north_units_q1(g):,}",
    "ag_sales_best_month": _best_month,
    "ag_claims_avg_hotel": _avg_hotel,
    "ag_claims_pending": lambda g: str(_count(_csv(g / CLAIMS), status="pending")),
    "ag_cloud_db_total": lambda g: _eur(
        _sum(_xlsx(g / CLOUD, "Monthly"), "cost_eur", service="Database")
    ),
    "ag_cloud_total": lambda g: _eur(_sum(_xlsx(g / CLOUD, "Monthly"), "cost_eur")),
}


def test_aggregation_answers_recomputed_from_data(golden: Golden, generated: Path) -> None:
    items = [i for i in golden.items if i.category == "aggregation"]
    assert {i.id for i in items} == set(AGGREGATIONS), "every aggregation item needs a computation"
    wrong = {
        i.id: (i.expected_answer, computed)
        for i in items
        if i.expected_answer != (computed := AGGREGATIONS[i.id](generated))
    }
    assert not wrong, f"(golden, computed): {wrong}"
