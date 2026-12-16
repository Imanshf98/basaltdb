"""Runs parsed statements. Expressions are compiled to Python closures once per
statement, then evaluated for every row of a B+tree scan.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from . import values as V
from .btree import BTree
from .catalog import Catalog, Table
from .errors import ConstraintError, SchemaError
from .record import decode_row, encode_row
from .sql import ast

Row = Sequence[object]
Compiled = Callable[[Row], object]

_BINARY: dict[str, Callable[[object, object], object]] = {
    "+": V.add, "-": V.sub, "*": V.mul, "/": V.div, "%": V.mod, "||": V.concat,
    "<": V.lt, "<=": V.le, ">": V.gt, ">=": V.ge, "=": V.eq, "!=": V.ne,
    "IS": V.is_, "IS NOT": V.is_not, "AND": V.and_, "OR": V.or_,
}
_UNARY: dict[str, Callable[[object], object]] = {"-": V.neg, "+": V.pos, "NOT": V.not_}


@dataclass
class Result:
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    rowcount: int = -1  # rows inserted by an INSERT; -1 for other statements


def compile_expr(node: ast.Expr, table: Table | None) -> Compiled:
    """Turn an expression into a function of a row (a sequence of column values)."""
    if isinstance(node, ast.Literal):
        value = node.value
        return lambda row: value
    if isinstance(node, ast.ColumnRef):
        index = table.column_index(node.name) if table is not None else None
        if index is None:
            raise SchemaError(f"no such column: {node.name}")
        return lambda row: row[index]
    if isinstance(node, ast.Unary):
        literal = node.operand
        if node.op == "-" and isinstance(literal, ast.Literal) and type(literal.value) in (int, float):
            constant = V.neg_literal(literal.value)  # type: ignore[arg-type]
            return lambda row: constant
        unary_fn = _UNARY[node.op]
        operand = compile_expr(node.operand, table)
        return lambda row: unary_fn(operand(row))
    if isinstance(node, ast.Binary):
        binary_fn = _BINARY[node.op]
        left = compile_expr(node.left, table)
        right = compile_expr(node.right, table)
        return lambda row: binary_fn(left(row), right(row))
    raise TypeError(f"unknown expression node: {node!r}")


class Executor:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog

    def run(self, stmt: ast.Statement) -> Result:
        if isinstance(stmt, ast.Select):
            return self._select(stmt)
        if isinstance(stmt, ast.Insert):
            return self._insert(stmt)
        if isinstance(stmt, ast.CreateTable):
            self.catalog.create_table(stmt)
            return Result()
        raise TypeError(f"unknown statement: {stmt!r}")

    def _select(self, stmt: ast.Select) -> Result:
        table = self.catalog.get(stmt.table) if stmt.table is not None else None
        outputs: list[Compiled] = []
        names: list[str] = []
        for item in stmt.items:
            if item.expr is None:
                if table is None:
                    raise SchemaError("no tables specified")
                for i, column in enumerate(table.columns):
                    outputs.append(_column_getter(i))
                    names.append(column.name)
            else:
                outputs.append(compile_expr(item.expr, table))
                names.append(item.text)
        where = compile_expr(stmt.where, table) if stmt.where is not None else None

        if table is None:
            source: Sequence[Row] | object = [()]
        else:
            source = (decode_row(payload) for _, payload in BTree(self.catalog.pager, table.root_page).scan())
        rows = [tuple(f(row) for f in outputs)
                for row in source  # type: ignore[union-attr]
                if where is None or V.truth(where(row)) is True]
        return Result(names, rows)

    def _insert(self, stmt: ast.Insert) -> Result:
        table = self.catalog.get(stmt.table)
        if stmt.columns is None:
            targets = list(range(len(table.columns)))
        else:
            targets = []
            for name in stmt.columns:
                index = table.column_index(name)
                if index is None:
                    raise SchemaError(f"table {table.name} has no column named {name}")
                if index in targets:
                    raise SchemaError(f"column {name} is listed twice")
                targets.append(index)
        for exprs in stmt.rows:
            if len(exprs) != len(targets):
                raise SchemaError(f"{len(exprs)} values for {len(targets)} columns")

        tree = BTree(self.catalog.pager, table.root_page)
        key = (tree.max_key() or 0) + 1  # row ids count up from 1, like SQLite's rowid
        for exprs in stmt.rows:
            row: list[object] = [None] * len(table.columns)
            for index, expr in zip(targets, exprs):
                row[index] = compile_expr(expr, None)(())
            tree.insert(key, encode_row(_check_row(table, row)))
            key += 1
        return Result(rowcount=len(stmt.rows))


def _column_getter(index: int) -> Compiled:
    return lambda row: row[index]


def _check_row(table: Table, row: list[object]) -> list[object]:
    """Apply NOT NULL and each column's type, converting values where nothing is lost."""
    for i, column in enumerate(table.columns):
        value = row[i]
        if value is None:
            if column.not_null:
                raise ConstraintError(f"NOT NULL constraint failed: {table.name}.{column.name}")
            continue
        try:
            row[i] = V.coerce_to_column(value, column.type)
        except V.TypeMismatch as e:
            raise ConstraintError(
                f"cannot store {e.storage_class} value in {column.type} column "
                f"{table.name}.{column.name}") from None
    return row
