"""Exceptions raised by Basalt. Every error a user can cause is a BasaltError."""

from __future__ import annotations


class BasaltError(Exception):
    """Base class for all errors raised by Basalt."""


class SqlSyntaxError(BasaltError):
    """The SQL text could not be parsed."""

    def __init__(self, message: str, position: int | None = None, sql: str | None = None):
        self.position = position
        if position is not None and sql is not None:
            line = sql.count("\n", 0, position) + 1
            column = position - (sql.rfind("\n", 0, position) + 1) + 1
            message = f"{message} (line {line}, column {column})"
        super().__init__(message)


class SchemaError(BasaltError):
    """A table or column does not exist, or already exists."""


class ConstraintError(BasaltError):
    """A write would break a constraint: NOT NULL or a column's data type."""


class StorageError(BasaltError):
    """The database file is not valid, or a row does not fit the storage format."""
