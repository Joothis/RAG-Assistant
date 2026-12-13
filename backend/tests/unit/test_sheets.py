from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest
from openpyxl import Workbook

from rag.ingest.parquet import write_sheet_parquet
from rag.ingest.sheets import MAX_COLUMNS, build_sheet, parse_csv, parse_xlsx, sanitise_identifier
from rag.ingest.types import ParseError


def words(text: str) -> int:
    return len(text.split())


def test_csv_types_ranges_and_header_in_every_chunk(tmp_path: Path) -> None:
    path = tmp_path / "spend.csv"
    rows = ["Vendor Name,Amount (EUR),Paid"] + [f"V{i},{i * 100},yes" for i in range(1, 6)]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    result = parse_csv(path, rows_per_chunk=2, count_tokens=words)

    sheet = result.sheets[0]
    assert sheet.sheet_name == "spend"
    assert [(c.name, c.sql_type) for c in sheet.columns] == [
        ("vendor_name", "VARCHAR"),
        ("amount_eur", "BIGINT"),
        ("paid", "VARCHAR"),
    ]
    assert sheet.cell_range == "A1:C6"
    assert [c.cell_range for c in result.chunks] == ["A2:C3", "A4:C5", "A6:C6"]
    for chunk in result.chunks:
        assert "Columns: Vendor Name | Amount (EUR) | Paid" in chunk.text
        assert chunk.sheet_name == "spend"
    assert "Row 4: Vendor Name = V3, Amount (EUR) = 300, Paid = yes" in result.chunks[1].text


def test_xlsx_multiple_sheets_and_blank_rows(tmp_path: Path) -> None:
    wb = Workbook()
    first = wb.active
    assert first is not None
    first.title = "Q1"
    first.append(["invoice", "amount"])
    first.append(["INV-1", 10.5])
    first.append([None, None])
    first.append(["INV-2", 20])
    second = wb.create_sheet("Notes")
    second.append(["note"])
    second.append(["hello"])
    wb.create_sheet("Empty")
    path = tmp_path / "book.xlsx"
    wb.save(path)

    result = parse_xlsx(path, rows_per_chunk=10, count_tokens=words)

    assert [s.sheet_name for s in result.sheets] == ["Q1", "Notes"]
    q1 = result.sheets[0]
    assert q1.columns[1].sql_type == "DOUBLE"
    assert q1.rows == [["INV-1", 10.5], ["INV-2", 20.0]]
    assert q1.cell_range == "A1:B4"  # blank row 3 skipped, original row numbers kept
    assert any("Empty" in w for w in result.warnings)


def test_empty_csv_is_a_parse_error(tmp_path: Path) -> None:
    path = tmp_path / "empty.csv"
    path.write_text("\n\n", encoding="utf-8")
    with pytest.raises(ParseError):
        parse_csv(path, rows_per_chunk=5, count_tokens=words)


def test_parquet_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "s.csv"
    path.write_text("name,qty\na,1\nb,\nc,3\n", encoding="utf-8")
    sheet = parse_csv(path, rows_per_chunk=5, count_tokens=words).sheets[0]
    target = tmp_path / "out" / "s.parquet"
    write_sheet_parquet(sheet, target)
    con = duckdb.connect()
    assert con.execute(f"SELECT sum(qty), count(*) FROM '{target}'").fetchone() == (4, 3)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Amount (EUR)", "amount_eur"), ("2026 budget", "c_2026_budget"), ("", "col"), ("A-B", "a_b")],
)
def test_sanitise_identifier(raw: str, expected: str) -> None:
    assert sanitise_identifier(raw, "col") == expected


def test_leading_zeros_thousands_separators_and_int64_overflow(tmp_path: Path) -> None:
    path = tmp_path / "codes.csv"
    path.write_text(
        'code,amount,price,big\n00042,"1,200","1,200.50",99999999999999999999\n00007,300,2.5,1\n',
        encoding="utf-8",
    )
    result = parse_csv(path, rows_per_chunk=5, count_tokens=words)
    sheet = result.sheets[0]
    assert [c.sql_type for c in sheet.columns] == ["VARCHAR", "BIGINT", "DOUBLE", "VARCHAR"]
    assert sheet.rows[0] == ["00042", 1200, 1200.5, "99999999999999999999"]
    assert sheet.rows[1] == ["00007", 300, 2.5, "1"]
    # Chunk text keeps the source text, so citations match the file.
    assert "code = 00042, amount = 1,200, price = 1,200.50" in result.chunks[0].text


def test_mixed_text_column_with_thousands_stays_text(tmp_path: Path) -> None:
    path = tmp_path / "m.csv"
    path.write_text('note\n"1,200"\nhello\n', encoding="utf-8")
    sheet = parse_csv(path, rows_per_chunk=5, count_tokens=words).sheets[0]
    assert sheet.columns[0].sql_type == "VARCHAR"
    assert sheet.rows == [["1,200"], ["hello"]]


def test_formatted_empty_trailing_columns_are_ignored(tmp_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["a", "b"])
    ws.append([1, 2])
    for col in range(3, 260):  # styled but empty cells far beyond the column limit
        ws.cell(row=1, column=col).number_format = "0.00"
        ws.cell(row=2, column=col).value = None
    path = tmp_path / "wide.xlsx"
    wb.save(path)
    sheet = parse_xlsx(path, rows_per_chunk=5, count_tokens=words).sheets[0]
    assert [c.name for c in sheet.columns] == ["a", "b"]
    assert sheet.cell_range == "A1:B2"


def test_too_many_columns_is_a_parse_error(tmp_path: Path) -> None:
    path = tmp_path / "wide.csv"
    path.write_text(",".join(f"c{i}" for i in range(250)) + "\n", encoding="utf-8")
    with pytest.raises(ParseError, match="columns"):
        parse_csv(path, rows_per_chunk=5, count_tokens=words)


def test_row_limit_stops_reading_early(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from rag.ingest import sheets

    monkeypatch.setattr(sheets, "MAX_ROWS_PER_SHEET", 10)
    consumed = 0

    def rows() -> Iterator[list[object]]:
        nonlocal consumed
        for i in range(1_000_000):
            consumed += 1
            yield [f"r{i}"]

    with pytest.raises(ParseError, match="rows"):
        sheets.build_sheet("big", rows(), 5, words)
    assert consumed == 12  # header + 10 rows + the one that crossed the limit


def test_long_sheet_name_is_clamped(tmp_path: Path) -> None:
    from rag.ingest.sheets import build_sheet

    sheet, chunks, _ = build_sheet("n" * 300, [["a"], [1]], 5, words)
    assert sheet is not None and len(sheet.sheet_name) == 200
    assert all(c.sheet_name == sheet.sheet_name for c in chunks)


def test_parquet_keeps_row_order_types_and_nulls(tmp_path: Path) -> None:
    path = tmp_path / "s.csv"
    lines = ["id,name,score"] + [f"{i},n{i},{'' if i % 3 == 0 else i / 2}" for i in range(1, 501)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sheet = parse_csv(path, rows_per_chunk=50, count_tokens=words).sheets[0]
    target = tmp_path / "s.parquet"
    write_sheet_parquet(sheet, target)
    con = duckdb.connect()
    rows = con.execute(f"SELECT id, name, score FROM '{target}'").fetchall()
    assert rows == [tuple(r) for r in sheet.rows]
    assert con.execute(f"SELECT count(*) - count(score) FROM '{target}'").fetchone() == (166,)
    types = dict(
        con.execute(f"DESCRIBE SELECT * FROM '{target}'").fetchall()[i][:2] for i in range(3)
    )
    assert types == {"id": "BIGINT", "name": "VARCHAR", "score": "DOUBLE"}


def test_data_beyond_the_column_limit_after_an_empty_gap_is_rejected() -> None:
    rows: list[list[str | None]] = [["h1", "h2"], ["a", "b", *([None] * 247), "SECRET250"]]
    with pytest.raises(ParseError, match="columns"):
        build_sheet("S", rows, 10, len)


def test_csv_data_beyond_the_column_limit_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "wide.csv"
    path.write_text("h1,h2\na,b" + "," * 247 + "SECRET250\n", encoding="utf-8")
    with pytest.raises(ParseError, match="columns"):
        parse_csv(path, rows_per_chunk=10, count_tokens=words)


def test_xlsx_data_beyond_the_column_limit_is_rejected(tmp_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["h1", "h2"])
    ws.append(["a", "b"])
    ws.cell(row=2, column=MAX_COLUMNS + 50, value="SECRET250")
    path = tmp_path / "wide.xlsx"
    wb.save(path)
    with pytest.raises(ParseError, match="columns"):
        parse_xlsx(path, rows_per_chunk=10, count_tokens=words)


def test_trailing_empty_cells_beyond_the_limit_are_ignored() -> None:
    rows: list[list[str | None]] = [["h1", "h2", *([None] * 300)], ["a", "b", *([""] * 300)]]
    sheet, _chunks, _ = build_sheet("S", rows, 10, len)
    assert sheet is not None and len(sheet.columns) == 2
