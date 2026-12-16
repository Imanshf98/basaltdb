"""Recursive-descent parser for Basalt's SQL subset.

Statements:
    CREATE TABLE name (column type [NOT NULL], ...)        type: INTEGER, REAL or TEXT
    INSERT INTO name [(column, ...)] VALUES (expr, ...), ...
    SELECT * | expr, ... [FROM name] [WHERE expr]

Operator precedence, lowest first (the same as SQLite):
    OR
    AND
    NOT
    =  ==  !=  <>  IS  IS NOT
    <  <=  >  >=
    +  -
    *  /  %
    ||
    unary -  +
"""

from __future__ import annotations

from ..errors import SqlSyntaxError
from ..values import INT64_MAX, INT64_MIN
from . import ast
from .lexer import Token, tokenize


def parse(sql: str) -> list[ast.Statement]:
    """Parse one or more statements separated by semicolons."""
    return _Parser(sql).statements()


class _Parser:
    def __init__(self, sql: str):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.pos = 0

    # -- token helpers -------------------------------------------------------

    def peek(self) -> Token:
        return self.tokens[self.pos]

    def advance(self) -> Token:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def at_op(self, *ops: str) -> bool:
        token = self.peek()
        return token.kind == "OP" and token.value in ops

    def accept_op(self, op: str) -> bool:
        if self.at_op(op):
            self.pos += 1
            return True
        return False

    def expect_op(self, op: str) -> None:
        if not self.accept_op(op):
            raise self.error(f"expected '{op}'")

    def at_keyword(self, word: str) -> bool:
        token = self.peek()
        return token.kind == "KEYWORD" and token.value == word

    def accept_keyword(self, word: str) -> bool:
        if self.at_keyword(word):
            self.pos += 1
            return True
        return False

    def expect_keyword(self, word: str) -> None:
        if not self.accept_keyword(word):
            raise self.error(f"expected {word}")

    def identifier(self, what: str) -> str:
        token = self.peek()
        if token.kind != "IDENT":
            raise self.error(f"expected {what}")
        self.pos += 1
        return token.value  # type: ignore[return-value]

    def error(self, message: str) -> SqlSyntaxError:
        token = self.peek()
        found = "end of input" if token.kind == "EOF" else repr(self.sql[token.start:token.end])
        return SqlSyntaxError(f"{message}, found {found}", token.start, self.sql)

    # -- statements ----------------------------------------------------------

    def statements(self) -> list[ast.Statement]:
        out: list[ast.Statement] = []
        while True:
            while self.accept_op(";"):
                pass
            if self.peek().kind == "EOF":
                return out
            out.append(self.statement())
            if not self.accept_op(";") and self.peek().kind != "EOF":
                raise self.error("expected ';' or end of input")

    def statement(self) -> ast.Statement:
        if self.at_keyword("SELECT"):
            return self.select()
        if self.at_keyword("INSERT"):
            return self.insert()
        if self.at_keyword("CREATE"):
            return self.create_table()
        raise self.error("expected SELECT, INSERT or CREATE TABLE")

    def create_table(self) -> ast.CreateTable:
        self.expect_keyword("CREATE")
        self.expect_keyword("TABLE")
        name = self.identifier("a table name")
        self.expect_op("(")
        columns = [self.column_def()]
        while self.accept_op(","):
            columns.append(self.column_def())
        self.expect_op(")")
        return ast.CreateTable(name, tuple(columns))

    def column_def(self) -> ast.ColumnDef:
        name = self.identifier("a column name")
        type_name = self.identifier("a column type").upper()
        not_null = False
        if self.accept_keyword("NOT"):
            self.expect_keyword("NULL")
            not_null = True
        return ast.ColumnDef(name, type_name, not_null)

    def insert(self) -> ast.Insert:
        self.expect_keyword("INSERT")
        self.expect_keyword("INTO")
        table = self.identifier("a table name")
        columns = None
        if self.accept_op("("):
            names = [self.identifier("a column name")]
            while self.accept_op(","):
                names.append(self.identifier("a column name"))
            self.expect_op(")")
            columns = tuple(names)
        self.expect_keyword("VALUES")
        rows = [self.value_row()]
        while self.accept_op(","):
            rows.append(self.value_row())
        return ast.Insert(table, columns, tuple(rows))

    def value_row(self) -> tuple[ast.Expr, ...]:
        self.expect_op("(")
        values = [self.expr()]
        while self.accept_op(","):
            values.append(self.expr())
        self.expect_op(")")
        return tuple(values)

    def select(self) -> ast.Select:
        self.expect_keyword("SELECT")
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        table = self.identifier("a table name") if self.accept_keyword("FROM") else None
        where = self.expr() if self.accept_keyword("WHERE") else None
        return ast.Select(tuple(items), table, where)

    def select_item(self) -> ast.SelectItem:
        if self.accept_op("*"):
            return ast.SelectItem(None, "*")
        start = self.peek().start
        expr = self.expr()
        return ast.SelectItem(expr, self.sql[start:self.tokens[self.pos - 1].end])

    # -- expressions, lowest precedence first --------------------------------

    def expr(self) -> ast.Expr:
        left = self.and_expr()
        while self.accept_keyword("OR"):
            left = ast.Binary("OR", left, self.and_expr())
        return left

    def and_expr(self) -> ast.Expr:
        left = self.not_expr()
        while self.accept_keyword("AND"):
            left = ast.Binary("AND", left, self.not_expr())
        return left

    def not_expr(self) -> ast.Expr:
        if self.accept_keyword("NOT"):
            return ast.Unary("NOT", self.not_expr())
        return self.equality()

    def equality(self) -> ast.Expr:
        left = self.comparison()
        while True:
            if self.at_op("=", "=="):
                self.advance()
                op = "="
            elif self.at_op("!=", "<>"):
                self.advance()
                op = "!="
            elif self.accept_keyword("IS"):
                op = "IS NOT" if self.accept_keyword("NOT") else "IS"
            else:
                return left
            left = ast.Binary(op, left, self.comparison())

    def comparison(self) -> ast.Expr:
        left = self.additive()
        while self.at_op("<", "<=", ">", ">="):
            op = self.advance().value
            left = ast.Binary(op, left, self.additive())  # type: ignore[arg-type]
        return left

    def additive(self) -> ast.Expr:
        left = self.multiplicative()
        while self.at_op("+", "-"):
            op = self.advance().value
            left = ast.Binary(op, left, self.multiplicative())  # type: ignore[arg-type]
        return left

    def multiplicative(self) -> ast.Expr:
        left = self.concat()
        while self.at_op("*", "/", "%"):
            op = self.advance().value
            left = ast.Binary(op, left, self.concat())  # type: ignore[arg-type]
        return left

    def concat(self) -> ast.Expr:
        left = self.unary()
        while self.accept_op("||"):
            left = ast.Binary("||", left, self.unary())
        return left

    def unary(self) -> ast.Expr:
        if self.accept_op("-"):
            operand = self.unary()
            # -9223372036854775808 is the one integer literal whose digits alone overflow.
            if isinstance(operand, ast.Literal) and operand.int_text is not None \
                    and int(operand.int_text) == INT64_MAX + 1:
                return ast.Literal(INT64_MIN)
            return ast.Unary("-", operand)
        if self.accept_op("+"):
            return ast.Unary("+", self.unary())
        if self.accept_keyword("NOT"):
            return ast.Unary("NOT", self.not_expr())
        return self.primary()

    def primary(self) -> ast.Expr:
        token = self.peek()
        if token.kind == "INT":
            self.advance()
            text = token.value
            value = int(text)  # type: ignore[arg-type]
            return ast.Literal(value if value <= INT64_MAX else float(text), int_text=text)  # type: ignore[arg-type]
        if token.kind == "REAL":
            self.advance()
            return ast.Literal(float(token.value))  # type: ignore[arg-type]
        if token.kind == "STRING":
            self.advance()
            return ast.Literal(token.value)
        if token.kind == "KEYWORD" and token.value == "NULL":
            self.advance()
            return ast.Literal(None)
        if token.kind == "IDENT":
            self.advance()
            if self.at_op("("):
                raise self.error(f"functions are not supported yet ({token.value})")
            return ast.ColumnRef(token.value)  # type: ignore[arg-type]
        if self.accept_op("("):
            inner = self.expr()
            self.expect_op(")")
            return inner
        raise self.error("expected an expression")
