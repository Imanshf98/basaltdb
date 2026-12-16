"""The public API: open a database file and run SQL on it."""

from __future__ import annotations

from .catalog import Catalog
from .errors import BasaltError
from .executor import Executor, Result
from .pager import Pager
from .sql.parser import parse


class Database:
    """A Basalt database in one file, or in memory with path ":memory:".

    Every statement is atomic: if it fails, none of its changes are kept.
    """

    def __init__(self, path: str = ":memory:", *, page_size: int = 4096, synchronous: bool = True):
        self._pager = Pager(path, page_size, sync=synchronous)
        try:
            if self._pager.is_new:
                Catalog.initialize(self._pager)
                self._pager.commit()
            self._catalog = Catalog(self._pager)
        except BaseException:
            self._pager.close()
            raise
        self._executor = Executor(self._catalog)
        self._closed = False

    def execute(self, sql: str) -> Result:
        """Run one or more statements and return the result of the last one."""
        if self._closed:
            raise BasaltError("the database is closed")
        statements = parse(sql)  # a syntax error anywhere runs nothing
        result = Result()
        for stmt in statements:
            try:
                result = self._executor.run(stmt)
                self._pager.commit()
            except BaseException:
                self._pager.rollback()
                self._catalog.reload()
                raise
        return result

    def query(self, sql: str) -> list[tuple]:
        """Run a statement and return its rows."""
        return self.execute(sql).rows

    def table_names(self) -> list[str]:
        return self._catalog.table_names()

    @property
    def page_size(self) -> int:
        return self._pager.page_size

    def close(self) -> None:
        if not self._closed:
            self._pager.close()
            self._closed = True

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def connect(path: str = ":memory:", **options: object) -> Database:
    return Database(path, **options)  # type: ignore[arg-type]
