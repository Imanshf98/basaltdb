"""Page-level file access: fixed-size pages, a page cache, and commit/rollback.

The database file is an array of pages. Page 0 holds the file header; every
other page belongs to a B+tree. Changes stay in memory until commit() writes
them to the file, and rollback() throws them away, which makes each statement
atomic. There is no journal yet, so a crash in the middle of commit() can
leave the file damaged (see the README roadmap: write-ahead log).
"""

from __future__ import annotations

import io
import os
import struct

from .errors import StorageError

MAGIC = b"BASALTDB"
FORMAT_VERSION = 1
_HEADER = struct.Struct(">8sHII")  # magic, format version, page size, page count
MIN_PAGE_SIZE = 512
MAX_PAGE_SIZE = 65536


class Pager:
    def __init__(self, path: str, page_size: int = 4096, *, sync: bool = True):
        if path == ":memory:":
            self._file: io.BufferedRandom | io.BytesIO = io.BytesIO()
            existing = False
        else:
            existing = os.path.exists(path) and os.path.getsize(path) > 0
            self._file = open(path, "r+b" if existing else "w+b")
        try:
            if existing:
                self.page_size, self.page_count = self._read_header()
            else:
                if not MIN_PAGE_SIZE <= page_size <= MAX_PAGE_SIZE or page_size & (page_size - 1):
                    raise ValueError(
                        f"page_size must be a power of two from {MIN_PAGE_SIZE} to {MAX_PAGE_SIZE}")
                self.page_size, self.page_count = page_size, 1
        except BaseException:
            self._file.close()
            raise
        self.sync = sync and path != ":memory:"
        self.is_new = not existing
        self._cache: dict[int, bytes] = {}
        self._dirty: set[int] = set()
        self._header_dirty = not existing
        self._committed_page_count = self.page_count

    def _read_header(self) -> tuple[int, int]:
        self._file.seek(0)
        raw = self._file.read(_HEADER.size)
        if len(raw) < _HEADER.size:
            raise StorageError("not a Basalt database: the file is too short")
        magic, version, page_size, page_count = _HEADER.unpack(raw)
        if magic != MAGIC:
            raise StorageError("not a Basalt database")
        if version != FORMAT_VERSION:
            raise StorageError(f"unsupported file format version {version}")
        return page_size, page_count

    def read(self, pgno: int) -> bytes:
        page = self._cache.get(pgno)
        if page is not None:
            return page
        if not 1 <= pgno < self.page_count:
            raise StorageError(f"page {pgno} does not exist")
        self._file.seek(pgno * self.page_size)
        page = self._file.read(self.page_size)
        if len(page) != self.page_size:
            raise StorageError(f"page {pgno} is truncated")
        self._cache[pgno] = page
        return page

    def write(self, pgno: int, data: bytes) -> None:
        if len(data) != self.page_size:
            raise StorageError(f"internal error: page {pgno} has {len(data)} bytes")
        if not 1 <= pgno < self.page_count:
            raise StorageError(f"page {pgno} does not exist")
        self._cache[pgno] = bytes(data)
        self._dirty.add(pgno)

    def allocate(self) -> int:
        """Add a zero-filled page at the end of the file and return its number."""
        pgno = self.page_count
        self.page_count += 1
        self.write(pgno, bytes(self.page_size))
        return pgno

    def commit(self) -> None:
        if not self._dirty and not self._header_dirty and self.page_count == self._committed_page_count:
            return
        for pgno in sorted(self._dirty):
            self._file.seek(pgno * self.page_size)
            self._file.write(self._cache[pgno])
        header = _HEADER.pack(MAGIC, FORMAT_VERSION, self.page_size, self.page_count)
        self._file.seek(0)
        self._file.write(header.ljust(self.page_size, b"\0"))
        self._file.flush()
        if self.sync:
            os.fsync(self._file.fileno())
        self._dirty.clear()
        self._header_dirty = False
        self._committed_page_count = self.page_count

    def rollback(self) -> None:
        for pgno in self._dirty:
            self._cache.pop(pgno, None)
        self._dirty.clear()
        self.page_count = self._committed_page_count

    def close(self) -> None:
        self._file.close()
