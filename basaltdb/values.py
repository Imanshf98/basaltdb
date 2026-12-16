"""SQL value semantics: storage classes, comparison, arithmetic and conversions.

Values are plain Python objects:

    NULL -> None      INTEGER -> int (64-bit range)      REAL -> float      TEXT -> str

The rules follow SQLite's behaviour, and the differential tests check them
against the sqlite3 module:

* Integer division truncates toward zero; ``%`` keeps the sign of the dividend.
* ``%`` with a REAL operand first converts both operands to integers.
* Integer overflow falls back to REAL; division by zero gives NULL; a NaN
  result becomes NULL.
* Text used as a number is read from its longest numeric prefix
  (``'3abc' + 1`` is 4, ``'abc' + 1`` is 1), except that ``%`` reads only its
  leading digits (``'1e2' % 7`` is 1.0).
* Comparison order across storage classes: NULL < numbers < text.

Not implemented yet (see the README roadmap): type affinity in comparisons,
BLOBs and collations.
"""

from __future__ import annotations

import math
import re

INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1
_TWO_63 = float(1 << 63)

_SPACE = "[ \t\n\v\f\r]*"
_NUMBER = r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_NUMBER_PREFIX = re.compile(_SPACE + "(" + _NUMBER + ")")
_NUMBER_FULL = re.compile(_SPACE + "(" + _NUMBER + ")" + _SPACE + r"\Z")
_INTEGER_PREFIX = re.compile(_SPACE + "([+-]?)([0-9]*)")
_MINUS_SIGN = re.compile(_SPACE + "-")


class TypeMismatch(Exception):
    """A value cannot be converted to the required type. Carries the value's storage class."""

    def __init__(self, storage_class: str):
        super().__init__(storage_class)
        self.storage_class = storage_class


# --------------------------------------------------------------------------
# Conversions
# --------------------------------------------------------------------------

def _number_from_literal(text: str) -> int | float:
    if "." in text or "e" in text or "E" in text:
        return float(text)
    i = int(text)
    return i if INT64_MIN <= i <= INT64_MAX else float(text)


def text_to_number(s: str) -> int | float:
    """Numeric value of text used in arithmetic: its longest numeric prefix, else 0.
    Whether this is an int or a float decides between integer and floating-point
    arithmetic."""
    m = _NUMBER_PREFIX.match(s)
    return _number_from_literal(m.group(1)) if m else 0


def text_to_real(s: str) -> float:
    """Value of text in floating-point arithmetic: its numeric prefix read as a
    float. A leading minus sign counts even without digits after it, so '-0'
    and '-' give -0.0, as in SQLite."""
    m = _NUMBER_PREFIX.match(s)
    if m:
        return float(m.group(1))
    return -0.0 if _MINUS_SIGN.match(s) else 0.0


def text_to_int(s: str) -> int:
    """Value of text as an operand of %: its leading digits only ('1e2' is 1,
    '12.7' is 12), saturating at the 64-bit limits."""
    m = _INTEGER_PREFIX.match(s)
    assert m is not None  # the pattern matches the empty string
    value = int(m.group(2) or "0")
    if m.group(1) == "-":
        value = -value
    return max(INT64_MIN, min(INT64_MAX, value))


def parse_number(s: str) -> int | float | None:
    """The number a text spells exactly (surrounding spaces allowed), or None."""
    m = _NUMBER_FULL.match(s)
    return _number_from_literal(m.group(1)) if m else None


def float_to_text(x: float) -> str:
    """Text form of a REAL, as SQLite prints it: 15 significant digits, always a '.'."""
    if x == 0.0:
        return "0.0"
    if math.isinf(x):
        return "Inf" if x > 0 else "-Inf"
    s = format(x, ".15g")
    if "e" in s:
        mantissa, exponent = s.split("e")
        if "." not in mantissa:
            mantissa += ".0"
        return mantissa + "e" + exponent
    return s if "." in s else s + ".0"


def to_text(v: int | float | str) -> str:
    if type(v) is str:
        return v
    if type(v) is int:
        return str(v)
    return float_to_text(v)


def float_to_int(x: float) -> int:
    """Truncate toward zero, saturating at the 64-bit limits."""
    if x != x:
        return 0
    if x >= _TWO_63:
        return INT64_MAX
    if x <= -_TWO_63:
        return INT64_MIN
    return int(x)


def _integral_float_to_int(x: float) -> int | None:
    if x.is_integer() and -_TWO_63 <= x < _TWO_63:
        return int(x)
    return None


def coerce_to_column(v: object, column_type: str) -> object:
    """Convert a value for storage in a typed column, or raise TypeMismatch.

    Conversions only happen when nothing is lost: '12' and 7.0 can go into an
    INTEGER column, 2.5 and 'abc' cannot.
    """
    if v is None:
        return None
    if column_type == "TEXT":
        return to_text(v)  # type: ignore[arg-type]
    if type(v) is str:
        number = parse_number(v)
        if number is None:
            raise TypeMismatch("TEXT")
        v = number
    if column_type == "INTEGER":
        if type(v) is int:
            return v
        as_int = _integral_float_to_int(v)  # type: ignore[arg-type]
        if as_int is None:
            raise TypeMismatch("REAL")
        return as_int
    x = float(v)  # type: ignore[arg-type]
    return 0.0 if x == 0.0 else x  # store -0.0 as 0.0


# --------------------------------------------------------------------------
# Arithmetic
# --------------------------------------------------------------------------

# Like SQLite, a TEXT operand is read in three ways: text_to_number decides
# between integer and floating-point arithmetic and gives the integers,
# floating-point arithmetic reads the text again with text_to_real, and %
# uses only its leading digits (text_to_int).

def _numeric(v: object) -> int | float:
    return text_to_number(v) if type(v) is str else v  # type: ignore[return-value]


def _real_value(v: object) -> float:
    return text_to_real(v) if type(v) is str else float(v)  # type: ignore[arg-type]


def _int_value(v: object) -> int:
    if type(v) is int:
        return v
    return text_to_int(v) if type(v) is str else float_to_int(v)  # type: ignore[arg-type]


def _real(x: float) -> float | None:
    return None if x != x else x


def add(a, b):
    if a is None or b is None:
        return None
    x, y = _numeric(a), _numeric(b)
    if type(x) is int and type(y) is int:
        r = x + y
        if INT64_MIN <= r <= INT64_MAX:
            return r
    return _real(_real_value(a) + _real_value(b))


def sub(a, b):
    if a is None or b is None:
        return None
    x, y = _numeric(a), _numeric(b)
    if type(x) is int and type(y) is int:
        r = x - y
        if INT64_MIN <= r <= INT64_MAX:
            return r
    return _real(_real_value(a) - _real_value(b))


def mul(a, b):
    if a is None or b is None:
        return None
    x, y = _numeric(a), _numeric(b)
    if type(x) is int and type(y) is int:
        r = x * y
        if INT64_MIN <= r <= INT64_MAX:
            return r
    return _real(_real_value(a) * _real_value(b))


def div(a, b):
    if a is None or b is None:
        return None
    x, y = _numeric(a), _numeric(b)
    if type(x) is int and type(y) is int:
        if y == 0:
            return None
        q = abs(x) // abs(y)
        if (x < 0) != (y < 0):
            q = -q
        if INT64_MIN <= q <= INT64_MAX:
            return q
        # Only INT64_MIN / -1 overflows; it is computed in floating point.
    divisor = _real_value(b)
    if divisor == 0.0:
        return None
    return _real(_real_value(a) / divisor)


def mod(a, b):
    """Remainder of the operands' integer values, with the sign of the dividend.
    The result is REAL when either operand is a REAL number."""
    if a is None or b is None:
        return None
    real = type(_numeric(a)) is float or type(_numeric(b)) is float
    x, y = _int_value(a), _int_value(b)
    if y == 0:
        return None
    r = abs(x) % abs(y)
    if x < 0:
        r = -r
    return float(r) if real else r


def neg(a):
    """Unary minus on a computed value. SQLite evaluates -x as 0 - x, so the
    result is never negative zero and -INT64_MIN overflows to REAL."""
    return sub(0, a)


def neg_literal(a: int | float) -> int | float:
    """Unary minus written directly on a number literal. SQLite folds it into
    the constant, so -0.0 keeps its sign."""
    if type(a) is int and a == INT64_MIN:
        return -float(a)
    return -a


def pos(a):
    return a  # unary + is a no-op, even for text


def concat(a, b):
    if a is None or b is None:
        return None
    return to_text(a) + to_text(b)


# --------------------------------------------------------------------------
# Comparison and logic
# --------------------------------------------------------------------------

def _rank(v: object) -> int:
    if v is None:
        return 0
    return 2 if type(v) is str else 1


def compare(a: object, b: object) -> int:
    """Total order used by ORDER BY and comparisons: NULL < numbers < text."""
    ra, rb = _rank(a), _rank(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if ra == 0:
        return 0
    return (a > b) - (a < b)  # type: ignore[operator]


def lt(a, b):
    return None if a is None or b is None else int(compare(a, b) < 0)


def le(a, b):
    return None if a is None or b is None else int(compare(a, b) <= 0)


def gt(a, b):
    return None if a is None or b is None else int(compare(a, b) > 0)


def ge(a, b):
    return None if a is None or b is None else int(compare(a, b) >= 0)


def eq(a, b):
    return None if a is None or b is None else int(compare(a, b) == 0)


def ne(a, b):
    return None if a is None or b is None else int(compare(a, b) != 0)


def is_(a, b):
    if a is None or b is None:
        return int(a is None and b is None)
    return int(compare(a, b) == 0)


def is_not(a, b):
    return 1 - is_(a, b)


def truth(v: object) -> bool | None:
    """Truth value of a WHERE condition: NULL is unknown, numbers are true when
    non-zero, and text is read as a number first."""
    if v is None:
        return None
    if type(v) is str:
        return text_to_real(v) != 0.0
    return v != 0


def and_(a, b):
    ta, tb = truth(a), truth(b)
    if ta is False or tb is False:
        return 0
    if ta is None or tb is None:
        return None
    return 1


def or_(a, b):
    ta, tb = truth(a), truth(b)
    if ta is True or tb is True:
        return 1
    if ta is None or tb is None:
        return None
    return 0


def not_(a):
    t = truth(a)
    return None if t is None else int(not t)
