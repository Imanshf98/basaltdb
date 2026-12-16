"""The catalog: table definitions, stored in their own B+tree on page 1.

Each catalog row is ("table", name, root page, CREATE TABLE text). Opening a
database parses those statements again to rebuild the schema, as SQLite does.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .btree import BTree
from .errors import SchemaError, StorageError
from .pager import Pager
from .record import decode_row, encode_row
from .sql import ast
from .sql.lexer import KEYWORDS
from .sql.parser import parse

CATALOG_ROOT = 1
COLUMN_TYPES = {"INTEGER": "INTEGER", "INT": "INTEGER", "REAL": "REAL", "TEXT": "TEXT"}
_PLAIN_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # INTEGER, REAL or TEXT
    not_null: bool = False


@dataclass
class Table:
    name: str
    columns: list[Column]
    root_page: int
    _positions: dict[str, int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._positions = {c.name: i for i, c in enumerate(self.columns)}

    def column_index(self, name: str) -> int | None:
        return self._positions.get(name)


def quote_identifier(name: str) -> str:
    if _PLAIN_IDENTIFIER.match(name) and name.upper() not in KEYWORDS:
        return name
    return '"' + name.replace('"', '""') + '"'


def create_table_sql(name: str, columns: list[Column]) -> str:
    body = ", ".join(
        f"{quote_identifier(c.name)} {c.type}" + (" NOT NULL" if c.not_null else "") for c in columns)
    return f"CREATE TABLE {quote_identifier(name)} ({body})"


class Catalog:
    def __init__(self, pager: Pager):
        self.pager = pager
        self._tree = BTree(pager, CATALOG_ROOT)
        self._tables: dict[str, Table] = {}
        self.reload()

    @staticmethod
    def initialize(pager: Pager) -> None:
        """Create the catalog tree in a new, empty database file."""
        if BTree.create(pager).root != CATALOG_ROOT:
            raise StorageError("internal error: the catalog must be on page 1")

    def reload(self) -> None:
        """Rebuild the in-memory schema from the catalog tree."""
        tables: dict[str, Table] = {}
        for _, payload in self._tree.scan():
            kind, name, root_page, sql = decode_row(payload)
            if kind != "table":
                raise StorageError(f"unknown catalog entry type {kind!r}")
            (stmt,) = parse(sql)  # type: ignore[arg-type]
            assert isinstance(stmt, ast.CreateTable)
            columns = [Column(c.name, c.type_name, c.not_null) for c in stmt.columns]
            tables[name] = Table(name, columns, root_page)  # type: ignore[arg-type]
        self._tables = tables

    def table_names(self) -> list[str]:
        return sorted(self._tables)

    def get(self, name: str) -> Table:
        table = self._tables.get(name)
        if table is None:
            raise SchemaError(f"no such table: {name}")
        return table

    def create_table(self, stmt: ast.CreateTable) -> Table:
        if stmt.name in self._tables:
            raise SchemaError(f"table {stmt.name} already exists")
        columns: list[Column] = []
        for c in stmt.columns:
            if any(existing.name == c.name for existing in columns):
                raise SchemaError(f"duplicate column name: {c.name}")
            column_type = COLUMN_TYPES.get(c.type_name)
            if column_type is None:
                raise SchemaError(
                    f"unsupported type {c.type_name} for column {c.name} (use INTEGER, REAL or TEXT)")
            columns.append(Column(c.name, column_type, c.not_null))
        tree = BTree.create(self.pager)
        key = (self._tree.max_key() or 0) + 1
        sql = create_table_sql(stmt.name, columns)
        self._tree.insert(key, encode_row(["table", stmt.name, tree.root, sql]))
        table = Table(stmt.name, columns, tree.root)
        self._tables[stmt.name] = table
        return table
