"""Read-only access to client warehouses (CLAUDE.md rule 1).

Only DuckDB for now. A new warehouse type (e.g. Azure SQL) is new code here plus a new
value in config.SUPPORTED_WAREHOUSES; adding a client on a supported type is config only.
"""

from __future__ import annotations

from pathlib import Path

import duckdb


class WarehouseError(Exception):
    """The warehouse could not be opened or queried. The message is plain English."""


class TableNotFound(WarehouseError):
    pass


class DuckDBWarehouse:
    def __init__(self, path: Path):
        if not path.is_file():
            raise WarehouseError(f"Warehouse file not found ({path.as_posix()}).")
        try:
            # read_only=True: the monitor can never change a client's warehouse, and it
            # can open the file while the client's dashboard also has it open read-only.
            self._con = duckdb.connect(str(path), read_only=True)
        except duckdb.Error as error:
            raise WarehouseError(
                f"Warehouse could not be opened read-only ({path.name}): {_first_line(error)}. "
                "A dbt build may be writing to it right now.") from None

    def count_rows(self, table: str) -> int:
        """table is a validated identifier (config.TABLE_NAME), so it is safe to interpolate."""
        try:
            return self._con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except duckdb.CatalogException:
            raise TableNotFound(f"Table {table} not found in the warehouse.") from None
        except duckdb.Error as error:
            raise WarehouseError(f"Could not count {table}: {_first_line(error)}.") from None

    def scalar(self, sql: str):
        """First value of the first row; the connection is read-only, so SQL cannot write."""
        try:
            row = self._con.execute(sql).fetchone()
        except duckdb.Error as error:
            raise WarehouseError(_first_line(error)) from None
        return None if row is None else row[0]

    def close(self) -> None:
        self._con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def open_warehouse(kind: str, path: Path) -> DuckDBWarehouse:
    if kind == "duckdb":
        return DuckDBWarehouse(path)
    raise WarehouseError(f"Warehouse type '{kind}' is not supported.")


def count_csv_rows(path: str) -> int:
    """Data rows in a CSV export (header excluded), parsed by DuckDB in memory so quoted
    line breaks are handled; every column read as text so nothing is type-guessed."""
    with duckdb.connect() as con:  # in-memory, nothing written to disk
        try:
            return con.execute("SELECT COUNT(*) FROM read_csv(?, header = true, all_varchar = true)",
                               [path]).fetchone()[0]
        except duckdb.Error as error:
            raise WarehouseError(f"Could not read {Path(path).name}: {_first_line(error)}.") from None


def _first_line(error: Exception) -> str:
    return str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
