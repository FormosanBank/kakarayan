"""Encoding of the relational tables in SQLite and delimited files."""

from __future__ import annotations

from api.layout import INTEGER_COLUMNS, REAL_COLUMNS


def delimited_cell(value: object) -> object:
    """Keep null distinct from source strings beginning with a backslash."""
    if value is None:
        return r"\N"
    return "\\" + value if isinstance(value, str) and value.startswith("\\") else value


def sqlite_type(column: str) -> str:
    if column in INTEGER_COLUMNS:
        return "INTEGER"
    if column in REAL_COLUMNS:
        return "REAL"
    return "TEXT"
