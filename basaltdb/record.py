"""Row encoding: a list of SQL values <-> bytes stored in a B+tree leaf.

Layout: a 2-byte column count, then per value a 1-byte tag and its payload.

    tag 0  NULL       (no payload)
    tag 1  INTEGER    8 bytes, big-endian signed
    tag 2  REAL       8 bytes, IEEE 754 double
    tag 3  TEXT       4-byte length + UTF-8 bytes
"""

from __future__ import annotations

import struct

from .errors import StorageError

_COUNT = struct.Struct(">H")
_INT = struct.Struct(">q")
_REAL = struct.Struct(">d")
_LENGTH = struct.Struct(">I")


def encode_row(values: list[object]) -> bytes:
    parts = [_COUNT.pack(len(values))]
    for v in values:
        if v is None:
            parts.append(b"\x00")
        elif type(v) is int:
            parts.append(b"\x01" + _INT.pack(v))
        elif type(v) is float:
            parts.append(b"\x02" + _REAL.pack(v))
        elif type(v) is str:
            data = v.encode("utf-8")
            parts.append(b"\x03" + _LENGTH.pack(len(data)) + data)
        else:
            raise StorageError(f"cannot store a value of type {type(v).__name__}")
    return b"".join(parts)


def decode_row(data: bytes) -> list[object]:
    try:
        (count,) = _COUNT.unpack_from(data, 0)
        pos = _COUNT.size
        out: list[object] = []
        for _ in range(count):
            tag = data[pos]
            pos += 1
            if tag == 0:
                out.append(None)
            elif tag == 1:
                out.append(_INT.unpack_from(data, pos)[0])
                pos += 8
            elif tag == 2:
                out.append(_REAL.unpack_from(data, pos)[0])
                pos += 8
            elif tag == 3:
                (length,) = _LENGTH.unpack_from(data, pos)
                pos += _LENGTH.size
                out.append(bytes(data[pos:pos + length]).decode("utf-8"))
                pos += length
            else:
                raise StorageError(f"corrupt record: unknown value tag {tag}")
        return out
    except (struct.error, IndexError, UnicodeDecodeError) as e:
        raise StorageError(f"corrupt record: {e}") from None
