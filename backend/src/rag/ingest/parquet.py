"""Write parsed sheets to Parquet with DuckDB, using the column types inferred at parse time.

Rows are loaded column-wise: each column is bound once as a typed list and the lists are zipped
by `unnest` in one INSERT, instead of one bound statement per row (much faster for large sheets,
and no extra dependency such as pyarrow at runtime).
"""

from pathlib import Path

import duckdb

from rag.ingest.types import ParsedSheet


def write_sheet_parquet(sheet: ParsedSheet, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Column names are sanitised identifiers ([a-z0-9_]) and types come from a fixed set.
    columns = ", ".join(f'"{c.name}" {c.sql_type}' for c in sheet.columns)
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"CREATE TABLE t ({columns})")
        if sheet.rows:
            unnests = ", ".join(
                f"unnest(${i + 1}::{c.sql_type}[])" for i, c in enumerate(sheet.columns)
            )
            values = [[row[i] for row in sheet.rows] for i in range(len(sheet.columns))]
            # Only "$n" placeholders and fixed type names are interpolated; values are bound.
            con.execute(f"INSERT INTO t SELECT {unnests}", values)
        target = str(path).replace("'", "''")
        con.execute(f"COPY t TO '{target}' (FORMAT parquet)")
    finally:
        con.close()
