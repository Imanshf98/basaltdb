"""Syntax tree for Basalt's SQL subset."""

from __future__ import annotations

from dataclasses import dataclass


# -- expressions -----------------------------------------------------------

@dataclass(frozen=True)
class Literal:
    value: object                # None, int, float or str
    int_text: str | None = None  # source text when written as an integer literal


@dataclass(frozen=True)
class ColumnRef:
    name: str


@dataclass(frozen=True)
class Unary:
    op: str  # "-", "+" or "NOT"
    operand: Expr


@dataclass(frozen=True)
class Binary:
    op: str  # + - * / % || < <= > >= = != IS "IS NOT" AND OR
    left: Expr
    right: Expr


Expr = Literal | ColumnRef | Unary | Binary


# -- statements ------------------------------------------------------------

@dataclass(frozen=True)
class ColumnDef:
    name: str
    type_name: str
    not_null: bool = False


@dataclass(frozen=True)
class CreateTable:
    name: str
    columns: tuple[ColumnDef, ...]


@dataclass(frozen=True)
class Insert:
    table: str
    columns: tuple[str, ...] | None  # None means all columns, in table order
    rows: tuple[tuple[Expr, ...], ...]


@dataclass(frozen=True)
class SelectItem:
    expr: Expr | None  # None means "*"
    text: str          # source text, used as the result column name


@dataclass(frozen=True)
class Select:
    items: tuple[SelectItem, ...]
    table: str | None
    where: Expr | None


Statement = CreateTable | Insert | Select
