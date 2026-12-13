# 0008 — Spreadsheets are parsed with openpyxl/csv, PDFs with Docling

Status: accepted (2026-12-13)

## Context
Spreadsheets serve two purposes: lookup questions (retrieval over text) and aggregations (SQL in
DuckDB, milestone 5). Citations need the sheet name and exact cell range. Docling supports XLSX
and CSV, but its output is a document model aimed at text, not typed tables with source ranges.

## Options
1. Docling for every format.
2. Docling for PDFs; our own small parser for XLSX/CSV.

## Choice
Option 2. Each sheet becomes a typed table (column types inferred: BIGINT, DOUBLE, VARCHAR),
written to Parquet, and lookup chunks of N rows that repeat the sheet name and header, each with
its cell range (e.g. `A12:E21`). The first non-empty row is the header.

## Trade-off
~200 lines of our own code to maintain, and simple header detection (multi-row headers and
merged cells are not handled; documented limitation). In return we control identifiers, types and
ranges exactly, and the parser is fast and fully unit-tested.
