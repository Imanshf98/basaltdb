"""A B+tree on pages: 64-bit integer keys mapped to byte strings.

Every table is one B+tree keyed by row id. Leaves hold the rows and are linked
left to right for scans; interior nodes hold separator keys. When a node gets
too big it splits in two and pushes a separator up to its parent. The root
always stays on the same page, so the catalog can point to it.

Page layout:
    header   1 byte node type, 2 bytes cell count, 4 bytes link
             (leaf: next leaf page, 0 if none; interior: rightmost child)
    leaf     cells of (8-byte key, 2-byte length, value bytes)
    interior cells of (4-byte child page, 8-byte key); the child holds the
             keys <= key, and the rightmost child holds the keys above the last key

Not implemented yet (see the README roadmap): delete, update, overflow pages
for large rows, and merging under-full nodes.
"""

from __future__ import annotations

import bisect
import struct
from collections.abc import Iterator

from .errors import StorageError
from .pager import Pager

LEAF = 1
INTERIOR = 2
_NODE_HEADER = struct.Struct(">BHI")
_LEAF_CELL = struct.Struct(">qH")
_INTERIOR_CELL = struct.Struct(">Iq")


class _Node:
    __slots__ = ("page", "kind", "keys", "values", "children", "link")

    def __init__(self, page: int, kind: int, keys: list[int], *, values: list[bytes] | None = None,
                 children: list[int] | None = None, link: int = 0):
        self.page = page
        self.kind = kind
        self.keys = keys
        self.values = values if values is not None else []
        self.children = children if children is not None else []
        self.link = link


class BTree:
    def __init__(self, pager: Pager, root: int):
        self.pager = pager
        self.root = root

    @classmethod
    def create(cls, pager: Pager) -> BTree:
        """Allocate an empty tree and return it."""
        page = pager.allocate()
        tree = cls(pager, page)
        tree._store(_Node(page, LEAF, []))
        return tree

    @property
    def max_payload(self) -> int:
        """Largest value that fits: a leaf must always hold at least four cells."""
        return (self.pager.page_size - _NODE_HEADER.size) // 4 - _LEAF_CELL.size

    # -- reading ------------------------------------------------------------

    def get(self, key: int) -> bytes | None:
        _, leaf = self._descend(key)
        i = bisect.bisect_left(leaf.keys, key)
        if i < len(leaf.keys) and leaf.keys[i] == key:
            return leaf.values[i]
        return None

    def scan(self) -> Iterator[tuple[int, bytes]]:
        """All (key, value) pairs in key order."""
        node = self._load(self.root)
        while node.kind == INTERIOR:
            node = self._load(node.children[0])
        while True:
            yield from zip(node.keys, node.values)
            if not node.link:
                return
            node = self._load(node.link)

    def max_key(self) -> int | None:
        node = self._load(self.root)
        while node.kind == INTERIOR:
            node = self._load(node.link)
        return node.keys[-1] if node.keys else None

    def depth(self) -> int:
        levels, node = 1, self._load(self.root)
        while node.kind == INTERIOR:
            levels += 1
            node = self._load(node.children[0])
        return levels

    # -- writing ------------------------------------------------------------

    def insert(self, key: int, value: bytes) -> None:
        if len(value) > self.max_payload:
            raise StorageError(
                f"row too large: {len(value)} bytes, the limit is {self.max_payload} "
                f"for {self.pager.page_size}-byte pages")
        path, leaf = self._descend(key)
        i = bisect.bisect_left(leaf.keys, key)
        if i < len(leaf.keys) and leaf.keys[i] == key:
            raise StorageError(f"duplicate key {key}")
        leaf.keys.insert(i, key)
        leaf.values.insert(i, value)
        if self._leaf_bytes(leaf) <= self.pager.page_size:
            self._store(leaf)
        else:
            self._split_leaf(path, leaf)

    def _split_leaf(self, path: list[tuple[_Node, int]], leaf: _Node) -> None:
        # Split where the two halves are closest in size.
        sizes = [_LEAF_CELL.size + len(v) for v in leaf.values]
        total, left_size, best = sum(sizes), 0, None
        for s in range(1, len(sizes)):
            left_size += sizes[s - 1]
            cost = abs(2 * left_size - total)
            if best is None or cost < best[0]:
                best = (cost, s)
        assert best is not None
        s = best[1]
        right = _Node(self.pager.allocate(), LEAF, leaf.keys[s:], values=leaf.values[s:], link=leaf.link)
        left_keys, left_values = leaf.keys[:s], leaf.values[:s]
        separator = left_keys[-1]
        if not path:  # the root is a leaf: move its left half out, keep the root page
            left = _Node(self.pager.allocate(), LEAF, left_keys, values=left_values, link=right.page)
            self._store(left)
            self._store(right)
            self._store(_Node(self.root, INTERIOR, [separator], children=[left.page], link=right.page))
            return
        leaf.keys, leaf.values, leaf.link = left_keys, left_values, right.page
        self._store(leaf)
        self._store(right)
        self._insert_separator(path, leaf.page, separator, right.page)

    def _insert_separator(self, path: list[tuple[_Node, int]], left: int, separator: int, right: int) -> None:
        parent, i = path.pop()
        # The pointer at position i pointed to the node that split. It now
        # points to the left half, and the right half takes the next slot.
        parent.keys.insert(i, separator)
        parent.children.insert(i, left)
        if i + 1 < len(parent.keys):
            parent.children[i + 1] = right
        else:
            parent.link = right
        capacity = (self.pager.page_size - _NODE_HEADER.size) // _INTERIOR_CELL.size
        if len(parent.keys) <= capacity:
            self._store(parent)
        else:
            self._split_interior(path, parent)

    def _split_interior(self, path: list[tuple[_Node, int]], node: _Node) -> None:
        mid = len(node.keys) // 2
        separator = node.keys[mid]
        right = _Node(self.pager.allocate(), INTERIOR, node.keys[mid + 1:],
                      children=node.children[mid + 1:], link=node.link)
        left_keys, left_children, left_link = node.keys[:mid], node.children[:mid], node.children[mid]
        if not path:  # splitting the root: keep the root page, push both halves down
            left = _Node(self.pager.allocate(), INTERIOR, left_keys, children=left_children, link=left_link)
            self._store(left)
            self._store(right)
            self._store(_Node(self.root, INTERIOR, [separator], children=[left.page], link=right.page))
            return
        node.keys, node.children, node.link = left_keys, left_children, left_link
        self._store(node)
        self._store(right)
        self._insert_separator(path, node.page, separator, right.page)

    # -- pages <-> nodes ----------------------------------------------------

    def _descend(self, key: int) -> tuple[list[tuple[_Node, int]], _Node]:
        """Walk from the root to the leaf for key, remembering the path."""
        path: list[tuple[_Node, int]] = []
        node = self._load(self.root)
        while node.kind == INTERIOR:
            i = bisect.bisect_left(node.keys, key)
            path.append((node, i))
            node = self._load(node.children[i] if i < len(node.keys) else node.link)
        return path, node

    def _load(self, pgno: int) -> _Node:
        data = self.pager.read(pgno)
        kind, count, link = _NODE_HEADER.unpack_from(data, 0)
        pos = _NODE_HEADER.size
        keys: list[int] = []
        if kind == LEAF:
            values = []
            for _ in range(count):
                key, length = _LEAF_CELL.unpack_from(data, pos)
                pos += _LEAF_CELL.size
                keys.append(key)
                values.append(bytes(data[pos:pos + length]))
                pos += length
            return _Node(pgno, LEAF, keys, values=values, link=link)
        if kind == INTERIOR:
            children = []
            for _ in range(count):
                child, key = _INTERIOR_CELL.unpack_from(data, pos)
                pos += _INTERIOR_CELL.size
                children.append(child)
                keys.append(key)
            return _Node(pgno, INTERIOR, keys, children=children, link=link)
        raise StorageError(f"page {pgno} is not a B+tree node")

    def _store(self, node: _Node) -> None:
        buf = bytearray(self.pager.page_size)
        _NODE_HEADER.pack_into(buf, 0, node.kind, len(node.keys), node.link)
        pos = _NODE_HEADER.size
        if node.kind == LEAF:
            for key, value in zip(node.keys, node.values):
                _LEAF_CELL.pack_into(buf, pos, key, len(value))
                pos += _LEAF_CELL.size
                buf[pos:pos + len(value)] = value
                pos += len(value)
        else:
            for child, key in zip(node.children, node.keys):
                _INTERIOR_CELL.pack_into(buf, pos, child, key)
                pos += _INTERIOR_CELL.size
        self.pager.write(node.page, bytes(buf))

    @staticmethod
    def _leaf_bytes(node: _Node) -> int:
        return _NODE_HEADER.size + sum(_LEAF_CELL.size + len(v) for v in node.values)
