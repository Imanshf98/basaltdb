"""Basalt: a relational database engine in pure Python."""

from .database import Database, connect
from .errors import BasaltError, ConstraintError, SchemaError, SqlSyntaxError, StorageError
from .executor import Result

__version__ = "0.1.0"

__all__ = [
    "BasaltError",
    "ConstraintError",
    "Database",
    "Result",
    "SchemaError",
    "SqlSyntaxError",
    "StorageError",
    "connect",
]
