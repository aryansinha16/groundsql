"""PostgreSQL backend (``pip install groundsql[postgres]``).

The same four gates as SQLite, in Postgres terms:

1. The shared static check, plus a blocklist of functions with side effects
   that a read-only transaction would still let through (``pg_terminate_backend``,
   ``pg_read_file``, ``dblink``, ``pg_sleep``...).
2. The session starts with ``default_transaction_read_only=on``, so the server
   refuses any write, and every query runs in a transaction that is rolled back.
3. ``statement_timeout`` bounds execution on the server side.
4. ``EXPLAIN`` compiles the query first, so a wrong column fails with the
   server's own message before anything runs.

Defence in depth still wants a least-privilege role: connect as a user with
SELECT on the tables it should see and nothing else.
"""

from __future__ import annotations

import re
import time

from .db import BaseDatabase, InvalidSQL, Result, UnsafeSQL, static_check
from .schema import CATEGORICAL_MAX, Column, ForeignKey, Table, pick_samples

_PG_FUNCTIONS = re.compile(
    r"\b(pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_rotate_logfile|"
    r"pg_read_file|pg_read_binary_file|pg_ls_dir|pg_stat_file|lo_import|lo_export|lo_unlink|"
    r"dblink\w*|pg_sleep\w*|set_config|pg_advisory\w*|pg_notify|nextval|setval|"
    r"pg_logical_emit_message|query_to_xml\w*)\s*\(",
    re.IGNORECASE,
)

_TEXT_TYPES = {"text", "character varying", "character", "citext"}
_ROW_CAP = 1_000_000  # count rows up to this, then say "1000000+"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _enforce_value_limit(rows: list, max_value_bytes: int) -> None:
    """Raise InvalidSQL if any single fetched value exceeds the byte cap.

    Mirrors SQLite's SQLITE_LIMIT_LENGTH: text is measured in UTF-8 bytes and
    bytea in raw bytes, so SELECT repeat('x', 500000000) fails cleanly instead
    of handing a huge value to the caller.
    """
    for row in rows:
        for value in row:
            if isinstance(value, str):
                size = len(value.encode("utf-8"))
            elif isinstance(value, (bytes, bytearray, memoryview)):
                size = len(value)
            else:
                continue
            if size > max_value_bytes:
                raise InvalidSQL(
                    f"value of {size} bytes exceeds max_value_bytes={max_value_bytes}"
                )


class PostgresDatabase(BaseDatabase):
    dialect = "PostgreSQL"

    def __init__(self, url: str, schema: str = "public", timeout_s: float = 5.0,
                 max_rows: int = 200, sample_values: int = 3,
                 max_value_bytes: int = 10_000_000):
        try:
            import psycopg
        except ImportError as e:  # pragma: no cover - exercised only without the extra
            raise RuntimeError("PostgreSQL needs psycopg: pip install 'groundsql[postgres]'") from e
        self._psycopg = psycopg
        self.url = url
        self.schema = schema
        self.timeout_s = timeout_s
        self.max_rows = max_rows
        self.max_value_bytes = max_value_bytes
        self.conn = psycopg.connect(url, options="-c default_transaction_read_only=on")
        with self.conn.cursor() as cur:
            # Unqualified names in the model's SQL resolve to this schema.
            cur.execute(f"SET search_path TO {_ident(schema)}")
        self.conn.commit()
        try:
            self.tables = self._introspect(sample_values)
        finally:
            self.conn.rollback()

    def close(self) -> None:
        self.conn.close()

    # ── introspection ──────────────────────────────────────────────────────
    def _introspect(self, sample_values: int) -> dict[str, Table]:
        tables: dict[str, Table] = {}
        with self.conn.cursor() as cur:
            cur.execute(f"SET LOCAL statement_timeout = {int(self.timeout_s * 1000)}")
            cur.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s AND table_type IN ('BASE TABLE', 'VIEW') ORDER BY 1",
                (self.schema,),
            )
            names = [r[0] for r in cur.fetchall()]
            for name in names:
                qualified = f"{_ident(self.schema)}.{_ident(name)}"
                cur.execute(
                    "SELECT a.attname FROM pg_index i JOIN pg_attribute a "
                    "ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                    "WHERE i.indrelid = %s::regclass AND i.indisprimary",
                    (qualified,),
                )
                pks = {r[0] for r in cur.fetchall()}
                cur.execute(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
                    (self.schema, name),
                )
                columns = []
                for col, dtype in cur.fetchall():
                    column = Column(name=col, type=dtype.upper(), pk=col in pks)
                    if sample_values and dtype in _TEXT_TYPES:
                        cur.execute(
                            f"SELECT {_ident(col)} FROM {qualified} WHERE {_ident(col)} IS NOT NULL "
                            f"GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT %s",
                            (CATEGORICAL_MAX + 1,),
                        )
                        pick_samples(column, [r[0] for r in cur.fetchall()], sample_values)
                    columns.append(column)
                cur.execute(
                    "SELECT kcu.column_name, ccu.table_name, ccu.column_name "
                    "FROM information_schema.table_constraints tc "
                    "JOIN information_schema.key_column_usage kcu "
                    "  ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema "
                    "JOIN information_schema.constraint_column_usage ccu "
                    "  ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema "
                    "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = %s AND tc.table_name = %s",
                    (self.schema, name),
                )
                fks = [ForeignKey(column=c, ref_table=t, ref_column=rc) for c, t, rc in cur.fetchall()]
                cur.execute(f"SELECT count(*) FROM (SELECT 1 FROM {qualified} LIMIT {_ROW_CAP}) s")
                count = cur.fetchone()[0]
                tables[name] = Table(name=name, columns=columns, foreign_keys=fks, row_count=count)
        return tables

    # ── the gates ──────────────────────────────────────────────────────────
    def _message(self, e: Exception) -> str:
        diag = getattr(e, "diag", None)
        primary = getattr(diag, "message_primary", None) if diag else None
        return primary or str(e).splitlines()[0]

    def _execute(self, sql: str, fetch: bool):
        errors = self._psycopg.errors
        try:
            with self.conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {int(self.timeout_s * 1000)}")
                cur.execute(sql)
                if not fetch:
                    return None, None
                rows = cur.fetchmany(self.max_rows + 1)
                _enforce_value_limit(rows, self.max_value_bytes)
                return [d.name for d in cur.description or []], rows
        except errors.QueryCanceled as e:
            raise InvalidSQL(f"query exceeded {self.timeout_s}s timeout") from e
        except (errors.ReadOnlySqlTransaction, errors.InsufficientPrivilege) as e:
            raise UnsafeSQL(f"query tried a non-read operation: {self._message(e)}") from e
        except self._psycopg.Error as e:
            raise InvalidSQL(self._message(e)) from e
        finally:
            self.conn.rollback()  # nothing a query does survives it

    def check(self, sql: str) -> str:
        sql = static_check(sql, extra=_PG_FUNCTIONS)
        self._execute("EXPLAIN " + sql, fetch=False)
        return sql

    def run(self, sql: str) -> Result:
        sql = self.check(sql)
        start = time.perf_counter()
        columns, rows = self._execute(sql, fetch=True)
        return self._result(sql, columns or [], rows or [], start)
