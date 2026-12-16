"""Hand-written tests of the SQL layer."""

import math

import pytest

from basaltdb import ConstraintError, Database, SchemaError, SqlSyntaxError, StorageError


@pytest.fixture
def db():
    with Database(":memory:", page_size=512) as database:
        yield database


def test_create_insert_and_select(db):
    db.execute("CREATE TABLE people (id INTEGER NOT NULL, name TEXT, score REAL)")
    assert db.execute("INSERT INTO people VALUES (1, 'Ana', 9.5), (2, 'Bo', NULL)").rowcount == 2
    result = db.execute("SELECT name, score * 2 FROM people")
    assert result.columns == ["name", "score * 2"]
    assert result.rows == [("Ana", 19.0), ("Bo", None)]
    assert db.execute("SELECT * FROM people").columns == ["id", "name", "score"]


def test_where_uses_three_valued_logic(db):
    db.execute("CREATE TABLE t (x INTEGER)")
    db.execute("INSERT INTO t VALUES (1), (NULL), (3)")
    assert db.query("SELECT x FROM t WHERE x > 1") == [(3,)]
    assert db.query("SELECT x FROM t WHERE NOT x > 1") == [(1,)]  # NULL > 1 is unknown either way
    assert db.query("SELECT x FROM t WHERE x IS NULL") == [(None,)]
    assert db.query("SELECT x FROM t WHERE x > 1 OR x IS NULL") == [(None,), (3,)]


def test_insert_with_a_column_list_fills_the_rest_with_null(db):
    db.execute("CREATE TABLE t (a INTEGER, b TEXT, c REAL)")
    db.execute("INSERT INTO t (c, a) VALUES (1.5, 7)")
    assert db.query("SELECT * FROM t") == [(7, None, 1.5)]


@pytest.mark.parametrize("expr, expected", [
    ("7 / 2", 3),
    ("-7 / 2", -3),
    ("7 % -3", 1),
    ("-7 % 3", -1),
    ("7 / 0", None),
    ("7.5 % 2", 1.0),
    ("9223372036854775807 + 1", 9.223372036854776e18),
    ("-9223372036854775808", -9223372036854775808),
    ("'3abc' + 1", 4),
    ("'1e2' + 0", 100.0),
    ("'1e2' % 7", 1.0),  # % reads only the leading digits of text
    ("2 * 3 || 4", 68),
    ("'x' || (0.1 + 0.2)", "x0.3"),
    ("1 < 2 < 3", 1),
    ("NOT 0 + 1", 0),
    ("NULL AND 0", 0),
    ("NULL OR 1", 1),
    ("NULL = NULL", None),
    ("NULL IS NULL", 1),
])
def test_expression_semantics(db, expr, expected):
    [(value,)] = db.query(f"SELECT {expr}")
    assert value == expected and type(value) is type(expected)


def test_the_sign_of_zero_follows_sqlite(db):
    db.execute("CREATE TABLE t (x REAL)")
    db.execute("INSERT INTO t VALUES (0.0)")
    [row] = db.query("SELECT - 0.0, - x, '-0' * 1.0, '-' * 1.0 FROM t")
    # A minus sign on a number literal belongs to the literal; on anything else
    # it means 0 - x. Text read as a REAL keeps a leading minus sign.
    assert [math.copysign(1.0, v) for v in row] == [-1.0, 1.0, -1.0, -1.0]


def test_values_are_converted_to_the_column_type(db):
    db.execute("CREATE TABLE t (i INTEGER, r REAL, s TEXT)")
    db.execute("INSERT INTO t VALUES ('12', 5, 2.5), (7.0, '1e2', 1e16)")
    rows = db.query("SELECT * FROM t")
    assert rows == [(12, 5.0, "2.5"), (7, 100.0, "1.0e+16")]
    assert [type(v) for v in rows[0]] == [int, float, str]


@pytest.mark.parametrize("value", ["2.5", "'abc'", "'12abc'"])
def test_lossy_conversions_are_rejected(db, value):
    db.execute("CREATE TABLE t (i INTEGER)")
    with pytest.raises(ConstraintError, match="cannot store"):
        db.execute(f"INSERT INTO t VALUES ({value})")


def test_a_failed_statement_changes_nothing(db):
    db.execute("CREATE TABLE t (x INTEGER NOT NULL)")
    with pytest.raises(ConstraintError, match="NOT NULL"):
        db.execute("INSERT INTO t VALUES (1), (2), (NULL)")
    assert db.query("SELECT x FROM t") == []
    with pytest.raises(StorageError, match="too large"):
        db.execute("CREATE TABLE big (s TEXT); INSERT INTO big VALUES ('" + "x" * 500 + "')")
    assert db.table_names() == ["big", "t"]  # the CREATE before the failing INSERT was kept
    assert db.query("SELECT * FROM big") == []


def test_a_syntax_error_anywhere_runs_nothing(db):
    with pytest.raises(SqlSyntaxError, match="line 2, column 1"):
        db.execute("CREATE TABLE t (x INTEGER);\nSELEC 1")
    assert db.table_names() == []


@pytest.mark.parametrize("sql, error, message", [
    ("SELECT * FROM missing", SchemaError, "no such table: missing"),
    ("SELECT nope FROM t", SchemaError, "no such column: nope"),
    ("SELECT *", SchemaError, "no tables specified"),
    ("CREATE TABLE t (y TEXT)", SchemaError, "already exists"),
    ("CREATE TABLE u (a BLOB)", SchemaError, "unsupported type BLOB"),
    ("CREATE TABLE u (a TEXT, a REAL)", SchemaError, "duplicate column"),
    ("INSERT INTO t VALUES (1, 2)", SchemaError, "2 values for 1 columns"),
    ("INSERT INTO t (y) VALUES (1)", SchemaError, "no column named y"),
    ("INSERT INTO t VALUES (x)", SchemaError, "no such column: x"),
    ("SELECT count(x) FROM t", SqlSyntaxError, "functions are not supported yet"),
    ("SELECT 'unterminated", SqlSyntaxError, "unterminated string"),
    ("SELECT 1abc", SqlSyntaxError, "unrecognized token"),
])
def test_errors(db, sql, error, message):
    db.execute("CREATE TABLE t (x INTEGER)")
    with pytest.raises(error, match=message):
        db.execute(sql)


def test_data_survives_closing_and_reopening(tmp_path):
    path = str(tmp_path / "data.basalt")
    with Database(path, page_size=1024) as db:
        db.execute("CREATE TABLE events (id INTEGER NOT NULL, label TEXT, weight REAL)")
        for start in range(0, 2000, 100):
            values = ", ".join(f"({i}, 'event {i}', {i / 4})" for i in range(start, start + 100))
            db.execute(f"INSERT INTO events VALUES {values}")
    with Database(path) as db:
        assert db.page_size == 1024
        assert db.table_names() == ["events"]
        rows = db.query("SELECT id, label, weight FROM events WHERE id % 500 = 0")
        assert rows == [(0, "event 0", 0.0), (500, "event 500", 125.0),
                        (1000, "event 1000", 250.0), (1500, "event 1500", 375.0)]
        db.execute("INSERT INTO events VALUES (2000, 'after reopen', NULL)")
        assert len(db.query("SELECT id FROM events")) == 2001


def test_quoted_identifiers_survive_reopening(tmp_path):
    path = str(tmp_path / "quoted.basalt")
    with Database(path) as db:
        db.execute('CREATE TABLE "select" ("from" TEXT, "two words" INTEGER)')
        db.execute('INSERT INTO "select" VALUES (\'a\', 1)')
    with Database(path) as db:
        assert db.query('SELECT "from", "two words" FROM "select"') == [("a", 1)]


def test_a_file_that_is_not_a_database_is_rejected(tmp_path):
    path = tmp_path / "junk.basalt"
    path.write_bytes(b"this is not a database file" * 100)
    with pytest.raises(StorageError, match="not a Basalt database"):
        Database(str(path))
