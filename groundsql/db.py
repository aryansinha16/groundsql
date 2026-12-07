"""Read-only database access with layered SQL safety checks.

Every query passes four gates before rows come back. On SQLite:

1. Static check: exactly one statement, starting with SELECT or WITH, with no
   write/DDL keywords outside string literals.
2. The connection is opened with ``mode=ro``, so SQLite itself refuses writes.
3. An authorizer callback allows only read actions, even if a write slipped
   past the static check.
4. ``EXPLAIN`` compiles the query first, so unknown tables or columns fail
   fast with SQLite's own error message (which the agent feeds back to the
   model for repair) instead of a half-run query.

PostgreSQL gets the same shape (see ``postgres.py``): the static check plus a
blocklist of side-effecting functions, a session that is read-only by default,
every query inside a transaction that is always rolled back, and ``EXPLAIN``
before execution.

Execution is bounded by a wall-clock timeout, a row cap and (SQLite) a per-value size cap.
"""

from __future__ import annotations

import pathlib
import re
import sqlite3
import time
from dataclasses import dataclass

from .schema import Table, introspect, relevant_tables


class SQLError(ValueError):
    """The query is invalid or unsafe. The message is safe to show the model."""


class UnsafeSQL(SQLError):
    pass


class InvalidSQL(SQLError):
    pass


_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|PRAGMA|"
    r"VACUUM|REINDEX|TRUNCATE|GRANT|REVOKE|MERGE|INTO)\b",  # REPLACE INTO is caught by INTO;
    re.IGNORECASE,                                          # replace() the function stays usable
)
_ALLOWED_ACTIONS = {
    getattr(sqlite3, name)
    for name in ("SQLITE_SELECT", "SQLITE_READ", "SQLITE_FUNCTION", "SQLITE_RECURSIVE")
    if hasattr(sqlite3, name)
}


def _scan(sql: str) -> tuple[str, str]:
    """One pass over the query, so comments and literals can't be confused.

    Returns ``(clean, bare)``: ``clean`` has comments replaced by a space and string
    literals untouched; ``bare`` is ``clean`` with every quoted span ('...' and "...")
    replaced by ``''``, which is what the keyword checks look at. ``--`` or ``/*``
    inside a literal is text, not a comment. ``E'...'`` (PostgreSQL) honours
    backslash escapes, and PostgreSQL dollar-quoted strings are kept intact.
    """
    clean: list[str] = []
    bare: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "$" and (i == 0 or not (sql[i - 1].isalnum() or sql[i - 1] == "_")):
            delimiter = re.match(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$", sql[i:])
            end = sql.find(delimiter.group(), i + len(delimiter.group())) if delimiter else -1
            if delimiter and end >= 0:
                end += len(delimiter.group())
                clean.append(sql[i:end])
                bare.append("''")
                i = end
            else:
                # A lone $name is also a SQLite parameter, not an unterminated quote.
                clean.append(c)
                bare.append(c)
                i += 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end < 0 else end
            clean.append(" ")
            bare.append(" ")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
            clean.append(" ")
            bare.append(" ")
        elif c in "'\"":
            backslash = (c == "'" and i > 0 and sql[i - 1] in "eE"
                         and (i < 2 or not (sql[i - 2].isalnum() or sql[i - 2] == "_")))
            j = i + 1
            while True:
                if j >= n:
                    raise InvalidSQL("unterminated quoted string or identifier")
                if backslash and sql[j] == "\\":
                    j += 2
                elif sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:  # doubled quote is an escape
                        j += 2
                    else:
                        break
                else:
                    j += 1
            clean.append(sql[i:j + 1])
            bare.append("''")
            i = j + 1
        else:
            clean.append(c)
            bare.append(c)
            i += 1
    return "".join(clean), "".join(bare)


def _strip_semicolons(sql: str, bare: str) -> tuple[str, str]:
    sql, bare = sql.strip(), bare.strip()
    while sql.endswith(";"):
        sql, bare = sql[:-1].rstrip(), bare[:-1].rstrip()
    return sql, bare


def clean_sql(sql: str) -> str:
    """Strip comments (outside string literals) and trailing semicolons."""
    return _strip_semicolons(*_scan(sql))[0]


def static_check(sql: str, extra: re.Pattern | None = None) -> str:
    """Reject anything but one read-only SELECT. ``extra`` adds a dialect's own blocklist."""
    sql, bare = _strip_semicolons(*_scan(sql))
    if not sql:
        raise InvalidSQL("empty query")
    if ";" in bare:
        raise UnsafeSQL("only one statement is allowed")
    first = bare.split(None, 1)[0].upper()
    if first not in ("SELECT", "WITH"):
        raise UnsafeSQL(f"only SELECT queries are allowed, got {first}")
    for pattern in (_FORBIDDEN, extra):
        m = pattern.search(bare) if pattern else None
        if m:
            raise UnsafeSQL(f"{m.group(1).upper()} is not allowed in a read-only query")
    return sql


@dataclass
class Result:
    sql: str
    columns: list[str]
    rows: list[tuple]
    truncated: bool
    elapsed_ms: float


class BaseDatabase:
    """What the agent, the MCP server and the evals need from a database."""

    dialect = "SQL"
    tables: dict[str, Table]
    timeout_s: float
    max_rows: int

    def relevant_tables(self, question: str, top_k: int = 4) -> list[Table]:
        return relevant_tables(question, self.tables, top_k)

    def schema_text(self, tables: list[Table] | None = None) -> str:
        return "\n\n".join(t.render() for t in (tables or self.tables.values()))

    def check(self, sql: str) -> str:
        raise NotImplementedError

    def run(self, sql: str) -> Result:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def _result(self, sql: str, columns: list[str], rows: list, start: float) -> Result:
        return Result(
            sql=sql,
            columns=columns,
            rows=[tuple(r) for r in rows[: self.max_rows]],
            truncated=len(rows) > self.max_rows,
            elapsed_ms=(time.perf_counter() - start) * 1000,
        )


class SQLiteDatabase(BaseDatabase):
    dialect = "SQLite"

    def __init__(self, path: str | pathlib.Path, timeout_s: float = 5.0, max_rows: int = 200,
                 max_value_bytes: int = 10_000_000):
        self.path = pathlib.Path(path)
        if not self.path.exists():
            raise FileNotFoundError(self.path)
        uri = f"file:{self.path.resolve().as_posix()}?mode=ro"
        self.conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        # Cap any single string or blob, so SELECT randomblob(1e9) can't allocate a
        # gigabyte. Connection.setlimit needs Python 3.11+.
        if hasattr(self.conn, "setlimit"):
            self.conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, max_value_bytes)
        # Real-world databases (Spider among them) hold text that is not valid UTF-8.
        self.conn.text_factory = lambda b: b.decode("utf-8", errors="replace")
        self.tables: dict[str, Table] = introspect(self.conn)
        self.timeout_s = timeout_s
        self.max_rows = max_rows
        # Installed after introspection, which needs PRAGMA.
        self.conn.set_authorizer(self._authorize)

    @staticmethod
    def _authorize(action, *_args):
        return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY

    def close(self) -> None:
        self.conn.close()

    def check(self, sql: str) -> str:
        sql = static_check(sql)
        try:
            self.conn.execute("EXPLAIN " + sql)
        except sqlite3.Error as e:
            msg = str(e)
            if "not authorized" in msg:
                raise UnsafeSQL("query tried a non-read operation") from e
            raise InvalidSQL(msg) from e
        return sql

    def run(self, sql: str) -> Result:
        sql = self.check(sql)
        deadline = time.monotonic() + self.timeout_s
        self.conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
        start = time.perf_counter()
        try:
            cur = self.conn.execute(sql)
            rows = cur.fetchmany(self.max_rows + 1)
        except sqlite3.Error as e:  # OperationalError, DataError ('string or blob too big'), ...
            if "interrupted" in str(e):
                raise InvalidSQL(f"query exceeded {self.timeout_s}s timeout") from e
            raise InvalidSQL(str(e)) from e
        finally:
            self.conn.set_progress_handler(None, 0)
        return self._result(sql, [d[0] for d in cur.description or []], rows, start)


# Backwards-compatible name: v0.1 had one SQLite-only Database class.
Database = SQLiteDatabase


def open_database(spec: str | pathlib.Path, **kwargs) -> BaseDatabase:
    """A path (or sqlite:///path) opens SQLite; postgres:// or postgresql:// opens PostgreSQL."""
    s = str(spec)
    if s.startswith(("postgres://", "postgresql://")):
        from .postgres import PostgresDatabase

        return PostgresDatabase(s, **kwargs)
    if s.startswith("sqlite:///"):
        s = s[len("sqlite:///"):]
    return SQLiteDatabase(s, **kwargs)
