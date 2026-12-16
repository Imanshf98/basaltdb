"""Differential tests: Basalt and SQLite must give exactly the same answers.

1. Expressions: 2,000 random expressions (arithmetic, overflow, NULL logic,
   text-to-number conversion, comparisons, precedence) evaluated with
   SELECT <expr> in both engines.
2. Workloads: 300 random sessions of CREATE TABLE / INSERT / SELECT ... WHERE,
   with the Basalt file closed and reopened along the way. SQLite runs the same
   statements on STRICT tables, which use the same typing rules as Basalt.

Values are compared with their types (1 and 1.0 differ), REALs bit for bit, and
a statement must fail in Basalt exactly when it fails in SQLite.

The generators avoid comparing a column with a value of another type, because
Basalt does not implement SQLite's type-affinity rules yet (see the README).
"""

import random
import sqlite3

import pytest

from basaltdb import BasaltError, Database


def canonical(v):
    if v is None:
        return ("null",)
    if type(v) is int:
        return ("int", v)
    if type(v) is float:
        return ("real", v.hex())
    if type(v) is str:
        return ("text", v)
    raise TypeError(f"unexpected value {v!r}")


def run_basalt(db, sql):
    try:
        return [tuple(map(canonical, row)) for row in db.query(sql)]
    except BasaltError:
        return "error"


def run_sqlite(con, sql):
    try:
        return [tuple(map(canonical, row)) for row in con.execute(sql).fetchall()]
    except sqlite3.Error:
        return "error"


# --------------------------------------------------------------------------
# 1. Random expressions
# --------------------------------------------------------------------------

INTS = [0, 1, 2, 3, 5, 7, 10, 100, 12345, 3037000500, 4611686018427387904,
        9223372036854775807, -9223372036854775808]
# No 1e-300: SQLite's own text-to-float conversion reads that literal one bit
# off, while Python's float() is correctly rounded (see the README).
REALS = [0.0, -0.0, 0.5, 1.5, 2.5, 3.0, 0.1, 0.2, 7.9, 123456.789, 2.5e-07,
         1e-5, 1e15, 1e16, 1e19, 1e308]
TEXTS = ["", "a", "abc", "B", "é", "it's", "3abc", " 12 ", "12.0", "1e2", "1e", "e5",
         "-", "-0", ".5", "5.", "+4", "  -2", "0x10", "9223372036854775808"]
UNARY_OPS = {"-": 9, "+": 9, "NOT": 3}  # operator -> precedence
BINARY_OPS = {"OR": 1, "AND": 2, "=": 4, "==": 4, "!=": 4, "<>": 4, "IS": 4, "IS NOT": 4,
              "<": 5, "<=": 5, ">": 5, ">=": 5, "+": 6, "-": 6, "*": 7, "/": 7, "%": 7, "||": 8}


def literal_sql(v):
    if v is None:
        return "NULL"
    if type(v) is int:
        return str(v)
    if type(v) is float:
        return repr(v)
    return "'" + v.replace("'", "''") + "'"


def random_expression(rng, depth):
    if depth == 0 or rng.random() < 0.25:
        r = rng.random()
        value = None if r < 0.1 else rng.choice(INTS if r < 0.45 else REALS if r < 0.75 else TEXTS)
        return ("literal", value)
    if rng.random() < 0.2:
        return ("unary", rng.choice(list(UNARY_OPS)), random_expression(rng, depth - 1))
    return ("binary", rng.choice(list(BINARY_OPS)),
            random_expression(rng, depth - 1), random_expression(rng, depth - 1))


def render(node, parenthesize_all):
    """SQL text and precedence of an expression tree, with the fewest parentheses
    SQLite's precedence rules allow (or around every operation)."""
    if node[0] == "literal":
        return literal_sql(node[1]), 10
    if node[0] == "unary":
        op, child = node[1], node[2]
        prec = UNARY_OPS[op]
        text, child_prec = render(child, parenthesize_all)
        if (parenthesize_all and child[0] != "literal") or child_prec < prec:
            text = f"({text})"
        return f"{op} {text}", prec
    op, left, right = node[1], node[2], node[3]
    prec = BINARY_OPS[op]
    left_text, left_prec = render(left, parenthesize_all)
    right_text, right_prec = render(right, parenthesize_all)
    if (parenthesize_all and left[0] != "literal") or left_prec < prec:
        left_text = f"({left_text})"
    if (parenthesize_all and right[0] != "literal") or right_prec <= prec:
        right_text = f"({right_text})"
    return f"{left_text} {op} {right_text}", prec


@pytest.mark.differential
@pytest.mark.parametrize("batch", range(40))
def test_random_expressions_match_sqlite(batch):
    rng = random.Random(10_000 + batch)
    con = sqlite3.connect(":memory:")
    with Database(":memory:") as db:
        for _ in range(50):
            sql = "SELECT " + render(random_expression(rng, rng.randint(1, 4)), rng.random() < 0.5)[0]
            assert run_basalt(db, sql) == run_sqlite(con, sql), sql
    con.close()


# --------------------------------------------------------------------------
# 2. Random workloads
# --------------------------------------------------------------------------

TYPES = ("INTEGER", "REAL", "TEXT")
COMPARISONS = ("<", "<=", ">", ">=", "=", "==", "!=", "<>", "IS", "IS NOT")
ALPHABET = "abcABxyz 019é'"
# Values of the "wrong" type: some convert without loss, some must be rejected.
OTHER_TYPE_VALUES = {
    "INTEGER": ["7.0", "'12'", "' 3 '", "'1e2'", "-0.0", "2.5", "'abc'", "1e300"],
    "REAL": ["5", "-3", "'2.5'", "'  7 '", "'x'"],
    "TEXT": ["7", "-12", "2.5", "0.1", "1e16", "-0.0"],
}


class Workload:
    def __init__(self, rng):
        self.rng = rng
        self.tables = {}  # name -> list of (column, type, not_null)

    def create_table(self, name):
        rng = self.rng
        columns = [(f"c{i}", rng.choice(TYPES), rng.random() < 0.2) for i in range(rng.randint(1, 5))]
        self.tables[name] = columns
        body = ", ".join(f"{c} {t}" + (" NOT NULL" if nn else "") for c, t, nn in columns)
        return f"CREATE TABLE {name} ({body})"

    # -- literals --
    def integer(self):
        r = self.rng.random()
        if r < 0.85:
            return str(self.rng.randint(-50, 50))
        if r < 0.95:
            return str(self.rng.randint(-10**6, 10**6))
        return self.rng.choice(["9223372036854775807", "-9223372036854775808", "4611686018427387904"])

    def real(self):
        if self.rng.random() < 0.7:
            return repr(round(self.rng.uniform(-100, 100), self.rng.randint(0, 3)))
        return self.rng.choice(["0.0", "-0.0", "0.1", "3.0", "2.5e-07", "1e16", "1e300"])

    def text(self):
        s = "".join(self.rng.choice(ALPHABET) for _ in range(self.rng.randint(0, 6)))
        return "'" + s.replace("'", "''") + "'"

    def value(self, column_type):
        r = self.rng.random()
        if r < 0.1:
            return "NULL"
        if r < 0.15:
            return self.rng.choice(OTHER_TYPE_VALUES[column_type])
        return {"INTEGER": self.integer, "REAL": self.real, "TEXT": self.text}[column_type]()

    # -- expressions over one table's columns --
    def numeric(self, columns, depth):
        rng = self.rng
        names = [c for c, t, _ in columns if t != "TEXT"]
        r = rng.random()
        if depth <= 0 or r < 0.4:
            if names and rng.random() < 0.6:
                return rng.choice(names)
            return self.integer() if rng.random() < 0.6 else self.real()
        if r < 0.5:
            return f"-({self.numeric(columns, depth - 1)})"
        op = rng.choice(["+", "-", "*", "/", "%"])
        return f"({self.numeric(columns, depth - 1)} {op} {self.numeric(columns, depth - 1)})"

    def textual(self, columns):
        rng = self.rng
        text_names = [c for c, t, _ in columns if t == "TEXT"]
        numeric_names = [c for c, t, _ in columns if t != "TEXT"]
        r = rng.random()
        if r < 0.5:
            return rng.choice(text_names) if text_names and rng.random() < 0.6 else self.text()
        if r < 0.75 and numeric_names:
            return f"({rng.choice(numeric_names)} || {self.text()})"
        base = rng.choice(text_names) if text_names else self.text()
        return f"({base} || {self.text()})"

    def condition(self, columns, depth):
        rng = self.rng
        r = rng.random()
        if depth > 0 and r < 0.15:
            return f"NOT ({self.condition(columns, depth - 1)})"
        if depth > 0 and r < 0.35:
            op = rng.choice(["AND", "OR"])
            return f"({self.condition(columns, depth - 1)}) {op} ({self.condition(columns, depth - 1)})"
        if r < 0.45:
            return f"{rng.choice(columns)[0]} IS {'NOT ' if rng.random() < 0.5 else ''}NULL"
        text_names = [c for c, t, _ in columns if t == "TEXT"]
        if text_names and r < 0.65:  # text compared with text
            left, right = rng.choice(text_names), self.textual(columns)
            if rng.random() < 0.5:
                left, right = right, left
            return f"{left} {rng.choice(COMPARISONS)} {right}"
        if r < 0.75:
            return self.numeric(columns, 1)  # a number used as a condition
        return f"{self.numeric(columns, 1)} {rng.choice(COMPARISONS)} {self.numeric(columns, 1)}"

    # -- statements --
    def insert(self, name):
        rng = self.rng
        columns = self.tables[name]
        if rng.random() < 0.3:
            chosen = rng.sample(columns, rng.randint(1, len(columns)))
            column_list = " (" + ", ".join(c for c, _, _ in chosen) + ")"
        else:
            chosen, column_list = columns, ""
        rows = ["(" + ", ".join(self.value(t) for _, t, _ in chosen) + ")"
                for _ in range(rng.randint(1, 5))]
        return f"INSERT INTO {name}{column_list} VALUES {', '.join(rows)}"

    def select(self, name):
        rng = self.rng
        columns = self.tables[name]
        if rng.random() < 0.2:
            items = ["*"]
        else:
            items = []
            for _ in range(rng.randint(1, 4)):
                r = rng.random()
                if r < 0.4:
                    items.append(rng.choice(columns)[0])
                elif r < 0.65:
                    items.append(self.numeric(columns, 2))
                elif r < 0.85:
                    items.append(self.textual(columns))
                else:
                    items.append(f"({self.condition(columns, 1)})")
        sql = f"SELECT {', '.join(items)} FROM {name}"
        if rng.random() < 0.75:
            sql += f" WHERE {self.condition(columns, 2)}"
        return sql


@pytest.mark.differential
@pytest.mark.parametrize("seed", range(300))
def test_random_workloads_match_sqlite(tmp_path, seed):
    rng = random.Random(seed)
    path = str(tmp_path / "workload.basalt")
    db = Database(path, page_size=1024, synchronous=False)
    con = sqlite3.connect(":memory:", isolation_level=None)
    workload = Workload(rng)
    try:
        for i in range(rng.randint(1, 3)):
            sql = workload.create_table(f"t{i}")
            db.execute(sql)
            con.execute(sql + " STRICT")
        for step in range(rng.randint(30, 80)):
            if rng.random() < 0.04:  # close and reopen the database file
                db.close()
                db = Database(path, synchronous=False)
                continue
            name = rng.choice(list(workload.tables))
            if rng.random() < 0.55:
                sql = workload.insert(name)
                ours, theirs = run_basalt(db, sql), run_sqlite(con, sql)
                assert (ours == "error") == (theirs == "error"), f"step {step}: {sql}"
            else:
                sql = workload.select(name)
                ours, theirs = run_basalt(db, sql), run_sqlite(con, sql)
                if ours == "error" or theirs == "error":
                    assert ours == theirs, f"step {step}: {sql}"
                else:  # no ORDER BY yet, so compare the rows as multisets
                    assert sorted(ours) == sorted(theirs), f"step {step}: {sql}"
        for name in workload.tables:  # final contents must match exactly
            sql = f"SELECT * FROM {name}"
            assert sorted(run_basalt(db, sql)) == sorted(run_sqlite(con, sql)), name
    finally:
        db.close()
        con.close()
