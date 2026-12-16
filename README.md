# basaltdb

A relational database engine written from scratch in pure Python: a paged file,
B+tree tables and a small SQL engine. Every answer it gives is checked against
SQLite.

Version 0.1 is the foundation: storage, a catalog, and `CREATE TABLE`,
`INSERT` and `SELECT ... WHERE`. The [roadmap](#roadmap) lists the milestones
that build on it.

```python
from basaltdb import Database

with Database("shop.basalt") as db:
    db.execute("CREATE TABLE items (id INTEGER NOT NULL, name TEXT, price REAL)")
    db.execute("INSERT INTO items VALUES (1, 'pen', 1.5), (2, 'book', 12), (3, 'lamp', NULL)")
    print(db.query("SELECT name, price * 2 FROM items WHERE price > 1"))
    # [('pen', 3.0), ('book', 24.0)]

with Database("shop.basalt") as db:  # the schema and rows are read back from the file
    db.execute("INSERT INTO items VALUES (4, 'mug', 'cheap')")
    # ConstraintError: cannot store TEXT value in REAL column items.price
```

## What works in 0.1

- **Storage.** One file of fixed-size pages (512 bytes to 64 KB, 4 KB by
  default). Each table is a B+tree keyed by a 64-bit row id. Leaves are linked
  for scans, nodes split as they fill, and a tree's root page never moves.
- **Atomic statements.** Changes stay in the page cache until a statement
  succeeds; then they are written and synced to disk. A statement that fails
  leaves nothing behind. The file is not yet safe against a crash in the middle
  of a write (milestone 1).
- **Catalog.** Table definitions are stored as `CREATE TABLE` text in a B+tree
  on page 1 and parsed again when the file is opened, as SQLite does.
- **SQL.**
  - `CREATE TABLE t (col TYPE [NOT NULL], ...)` with the types `INTEGER` (or `INT`), `REAL` and `TEXT`
  - `INSERT INTO t [(col, ...)] VALUES (...), (...)`
  - `SELECT * | expr, ... [FROM t] [WHERE condition]`
  - expressions: `+ - * / % ||`, `= == != <> < <= > >=`, `IS`, `IS NOT`,
    `AND`, `OR`, `NOT`, unary `-` and `+`, `NULL`, quoted identifiers, `--` comments
- **Types.** Columns behave like SQLite's STRICT tables. A value is converted
  to the column's type only when nothing is lost: `'12'` and `7.0` can go into
  an `INTEGER` column; `2.5` and `'abc'` are rejected.
- **SQLite's value rules.** Integer overflow becomes REAL, division by zero
  gives NULL, NULL follows three-valued logic, text used as a number is read
  from its numeric prefix, and REALs print with 15 significant digits.
- **Errors.** Syntax errors give the line and column. If any statement in a
  batch has a syntax error, none of them run.

## How it is built

```
Database        database.py    execute() and query(); each statement commits or rolls back
SQL front end   sql/           lexer, recursive-descent parser, AST
Executor        executor.py    compiles expressions to Python closures, scans tables
Catalog         catalog.py     table definitions, kept in the B+tree on page 1
Values          values.py      SQLite's arithmetic, comparison and conversion rules
Records         record.py      a row <-> bytes
B+tree          btree.py       64-bit key -> row bytes; splits; linked leaves
Pager           pager.py       fixed-size pages, page cache, commit and rollback
```

File format:

| Page | Contents |
|---|---|
| 0 | header: magic `BASALTDB`, format version, page size, page count |
| 1 | root of the catalog B+tree |
| 2 and up | table B+tree nodes |

- **B+tree node:** a 7-byte header (node type, cell count, link) followed by cells.
  - A leaf cell is a key (8 bytes), a length (2 bytes) and the row bytes.
  - An interior cell is a child page (4 bytes) and a key (8 bytes). The child
    holds keys up to and including that key.
  - The link is the next leaf for a leaf, and the rightmost child for an interior node.
- **Row:** a column count (2 bytes), then one tagged value per column:
  - NULL: no payload
  - INTEGER: 8 bytes
  - REAL: 8 bytes, IEEE 754
  - TEXT: 4-byte length, then UTF-8

## How it is checked

417 tests run in about 6 seconds.

| File | Tests | What they check |
|---|---|---|
| `tests/test_btree.py` | 33 | 30 random runs of up to 1,500 inserts with values of random size, on 512-byte pages so nodes split often. The file is reopened at random points, and the final tree is compared with a Python dict. Also: the root page stays put while the tree grows to three levels (20,000 keys); duplicate keys and oversized rows are rejected; rollback discards new pages. |
| `tests/test_sql.py` | 44 | Hand-written cases: typing and conversions, three-valued logic, atomicity, error messages, persistence across reopening. |
| `tests/test_vs_sqlite.py` | 340 | Differential tests against SQLite, through Python's `sqlite3` module. |

The differential tests:

- **2,000 random expressions.** Nested arithmetic, overflow, NULL logic,
  comparisons, text-to-number conversion and operator precedence. They are
  built from edge-case values such as 2^63 - 1, -2^63, -0.0, 1e308, `'it''s'`,
  `' 12 '`, `'1e2'` and `'0x10'`. Each expression is written either with the
  fewest parentheses SQLite's precedence allows or with parentheses around
  everything, which tests the parser as well. Both engines run
  `SELECT <expression>`. Results must match in type and value, with REALs
  compared bit for bit.
- **300 random sessions: 16,774 statements.** That is 586 `CREATE TABLE`,
  8,945 `INSERT` and 7,243 `SELECT`.
  - Schemas are random.
  - Inserts include values of the wrong type; some must be converted and some must fail.
  - Queries use random expressions and `WHERE` conditions.
  - The basalt file is closed and reopened 650 times along the way.
  - SQLite runs the same statements on STRICT tables.
  - A statement must fail in basalt exactly when it fails in SQLite.
  - Query results must contain the same rows. They are compared in any order,
    because there is no `ORDER BY` yet.
  - Every table's final contents must be identical.

The tests compare with whatever SQLite your Python links to. They were last run
with SQLite 3.50.4 and Python 3.12.

The random tests caught these SQLite rules while 0.1 was being built. Each is
now also a fixed test:

- `-x` is computed as `0 - x` unless `x` is a number literal, so `-(x)` is
  never negative zero, but `-0.0` is.
- `%` reads only the leading digits of a text operand: `'1e2' % 7` is `1.0`,
  although `'1e2' + 0` is `100.0`.
- In floating-point arithmetic, text keeps a leading minus sign even without
  digits after it: `'-' * 1.0` is `-0.0`.

## Running the tests

Python 3.11 or newer. The engine uses only the standard library.

With [uv](https://docs.astral.sh/uv/):

```
uv run pytest
```

With pip:

```
python -m venv .venv
.venv/bin/pip install -e . pytest        # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest
```

To run only the comparisons with SQLite, use `pytest -m differential`.

## Known differences from SQLite

1. **No type affinity in comparisons.** In SQLite, `WHERE x = '5'` matches an
   `INTEGER` column that holds 5. In basalt it does not, because a number never
   equals a text value. The random tests do not compare a column with a value
   of another type. Affinity is part of milestone 14.
2. **Parsing REALs.** basalt uses Python's correctly rounded `float()`.
   SQLite's own parser is one bit off for some numbers with large exponents,
   such as `1e-300` and `'9e125'`. The random tests do not use such numbers.
3. **Printing REALs.** basalt rounds correctly to 15 significant digits.
   SQLite rounds its own decimal expansion, so a few values end differently:
   `'' || 933595280044002.5` gives `'933595280044002.0'` in basalt and
   `'933595280044003.0'` in SQLite.
4. **Row size.** An encoded row must fit in a quarter of a page: 1,012 bytes
   with 4 KB pages. Milestone 15 adds overflow pages.
5. **Identifiers.** Names are case-insensitive and stored in lower case,
   including quoted ones.

## Roadmap

Each milestone ends with a check that must hold, in the style of the tests
above.

| # | Milestone | What it adds | Must hold |
|---|---|---|---|
| 1 | Crash safety | Write-ahead log, recovery when a file is opened, page checksums | Fault injection stops the process at every write of a random workload; every reopen sees the old or the new state, never a mix |
| 2 | Integrity check | A command that walks every tree and checks key order, leaf links and page ownership | Runs after every random test and finds every corruption a mutation test plants |
| 3 | UPDATE and DELETE | B+tree delete with merging of under-full nodes | Random insert, update and delete sequences match a dict and SQLite; no leaf except the root drops below half full |
| 4 | Free space | Free-page list, `DROP TABLE`, `VACUUM` | The file stops growing in an insert/delete loop; `VACUUM` shrinks it and keeps every row |
| 5 | Sorting and paging | `ORDER BY`, `LIMIT`/`OFFSET`, `DISTINCT`, column aliases | Differential tests compare row order, not just the set of rows |
| 6 | Aggregates | `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, `GROUP BY`, `HAVING` | Random grouped queries match SQLite, including NULL groups and integer overflow in `SUM` |
| 7 | Functions | `LENGTH`, `SUBSTR`, `UPPER`, `LOWER`, `ABS`, `ROUND`, `COALESCE`, `CASE`, `CAST`, `LIKE`, `IN`, `BETWEEN` | The expression fuzzer covers every function |
| 8 | Constraints | `INTEGER PRIMARY KEY` as the row id, `UNIQUE`, `CHECK`, `DEFAULT` | Violations fail exactly when SQLite's do, and a failed statement leaves no partial rows |
| 9 | Indexes | `CREATE INDEX`: B+trees on composite keys | Every query returns the same rows with and without an index; index and table never disagree after random workloads |
| 10 | Query planner | Index selection, `EXPLAIN`, table statistics | `EXPLAIN` shows an index for selective conditions, and the results do not change |
| 11 | Joins | Inner and left joins, table aliases; nested-loop, index and hash joins | Random multi-table queries match SQLite, and every join method returns the same rows |
| 12 | Subqueries and views | Scalar subqueries, `IN (SELECT ...)`, `EXISTS`, `CREATE VIEW` | Differential tests over nested queries |
| 13 | Transactions | `BEGIN`, `COMMIT`, `ROLLBACK`, savepoints | A rolled-back transaction leaves the file byte for byte unchanged |
| 14 | Full type system | Type affinity for non-STRICT tables, BLOBs, collations | The differential tests drop `STRICT` and the same-type restriction |
| 15 | Large rows | Overflow pages | Rows from 0 bytes to 10 MB survive a reopen, including sizes just under and over each page boundary |
| 16 | Buffer pool | A bounded page cache with LRU eviction | A database ten times larger than the cache works, and cache hit rates are reported |
| 17 | Concurrency | File locking for several processes, then MVCC snapshots | A multi-process stress test where readers only ever see committed states |
| 18 | Driver | Prepared statements, `?` and `:name` parameters, a PEP 249 (DB-API 2.0) interface | A DB-API compliance suite passes |
| 19 | Shell | An interactive shell with `.tables`, `.schema`, CSV import and timing | Scripted shell sessions as tests |
| 20 | Server | A network protocol, many clients, authentication | Concurrent clients never see a half-applied statement |
| 21 | Replication | Ship the write-ahead log to a follower; point-in-time restore | After random workloads and crashes, the follower matches the leader |
| 22 | Performance | Benchmarks against SQLite on standard workloads | Published numbers for each release; no slowdown over 10% between releases |

## License

MIT. See [LICENSE](LICENSE).
