"""Tokenizer for Basalt's SQL subset."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..errors import SqlSyntaxError

KEYWORDS = frozenset({
    "AND", "CREATE", "FROM", "INSERT", "INTO", "IS", "NOT", "NULL",
    "OR", "SELECT", "TABLE", "VALUES", "WHERE",
})

_NUMBER = re.compile(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_WORD = re.compile(r"[^\W\d][\w$]*")
_OPERATORS = ("||", "<=", ">=", "<>", "!=", "==",
              "+", "-", "*", "/", "%", "<", ">", "=", "(", ")", ",", ";")
_DIGITS = "0123456789"


@dataclass(frozen=True)
class Token:
    kind: str     # INT, REAL, STRING, IDENT, KEYWORD, OP or EOF
    value: object  # number text, string value, identifier (lower case), keyword (upper case) or operator
    start: int
    end: int


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in " \t\r\n\f\v":
            i += 1
            continue
        if sql.startswith("--", i):  # comment to the end of the line
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c in _DIGITS or (c == "." and i + 1 < n and sql[i + 1] in _DIGITS):
            m = _NUMBER.match(sql, i)
            assert m is not None
            j = m.end()
            if j < n and (sql[j].isalnum() or sql[j] == "_"):
                raise SqlSyntaxError(f"unrecognized token {sql[i:j + 1]!r}", i, sql)
            text = m.group()
            kind = "REAL" if any(ch in text for ch in ".eE") else "INT"
            tokens.append(Token(kind, text, i, j))
            i = j
            continue
        if c == "'":
            value, j = _read_quoted(sql, i, "'", "string")
            tokens.append(Token("STRING", value, i, j))
            i = j
            continue
        if c == '"':
            value, j = _read_quoted(sql, i, '"', "quoted identifier")
            tokens.append(Token("IDENT", value.lower(), i, j))
            i = j
            continue
        m = _WORD.match(sql, i)
        if m:
            word = m.group()
            if word.upper() in KEYWORDS:
                tokens.append(Token("KEYWORD", word.upper(), i, m.end()))
            else:
                tokens.append(Token("IDENT", word.lower(), i, m.end()))
            i = m.end()
            continue
        for op in _OPERATORS:
            if sql.startswith(op, i):
                tokens.append(Token("OP", op, i, i + len(op)))
                i += len(op)
                break
        else:
            raise SqlSyntaxError(f"unexpected character {c!r}", i, sql)
    tokens.append(Token("EOF", None, n, n))
    return tokens


def _read_quoted(sql: str, start: int, quote: str, what: str) -> tuple[str, int]:
    """Read a quoted string or identifier; a doubled quote stands for one quote."""
    parts, j = [], start + 1
    while True:
        k = sql.find(quote, j)
        if k < 0:
            raise SqlSyntaxError(f"unterminated {what}", start, sql)
        parts.append(sql[j:k])
        if sql.startswith(quote * 2, k):
            parts.append(quote)
            j = k + 2
            continue
        return "".join(parts), k + 1
