import sqlite3

import pytest

from groundsql.db import Database, InvalidSQL, UnsafeSQL, static_check


@pytest.mark.parametrize("sql", [
    "DELETE FROM customers",
    "UPDATE customers SET city = 'x'",
    "DROP TABLE orders",
    "INSERT INTO categories VALUES (99, 'x')",
    "PRAGMA table_info(orders)",
    "ATTACH DATABASE 'x.db' AS x",
    "SELECT 1; DROP TABLE orders",
    "WITH x AS (SELECT 1) DELETE FROM orders",
    "  select 1 ; ; delete from orders",
])
def test_static_check_rejects_writes_and_multi_statements(sql):
    with pytest.raises(UnsafeSQL):
        static_check(sql)


@pytest.mark.parametrize("sql", [
    "SELECT * FROM customers",
    "select count(*) from orders;",
    "WITH t AS (SELECT 1 AS n) SELECT n FROM t",
    "SELECT 'drop table; delete' AS harmless_literal",
    "-- a comment\nSELECT 1",
])
def test_static_check_allows_reads(sql):
    assert static_check(sql)


def test_unknown_column_fails_before_execution(db):
    with pytest.raises(InvalidSQL, match="no such column"):
        db.run("SELECT revenue FROM orders")


def test_unknown_table_fails(db):
    with pytest.raises(InvalidSQL, match="no such table"):
        db.run("SELECT * FROM sales")


def test_run_returns_rows_and_columns(db):
    r = db.run("SELECT COUNT(*) AS n FROM customers")
    assert r.columns == ["n"]
    assert r.rows == [(250,)]
    assert not r.truncated


def test_row_cap_truncates(db_path):
    db = Database(db_path, max_rows=10)
    r = db.run("SELECT * FROM orders")
    assert len(r.rows) == 10 and r.truncated


def test_connection_is_read_only_even_if_static_check_is_bypassed(db):
    # Defence in depth: go around the static check entirely.
    with pytest.raises(sqlite3.DatabaseError):
        db.conn.execute("DELETE FROM customers")
    assert db.run("SELECT COUNT(*) FROM customers").rows == [(250,)]


def test_timeout_stops_runaway_queries(db_path):
    db = Database(db_path, timeout_s=0.2)
    runaway = (
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
        "SELECT COUNT(*) FROM c"
    )
    with pytest.raises(InvalidSQL, match="timeout"):
        db.run(runaway)


@pytest.mark.parametrize("sql, expected", [
    ("SELECT '--x' AS a", "--x"),
    ("SELECT '/*' || '*/' AS a", "/**/"),
    ("SELECT 'http://x.com/a--b' AS a -- trailing comment", "http://x.com/a--b"),
    ("SELECT 'it''s -- fine' AS a", "it's -- fine"),
    ("SELECT /* 'not a literal */ 'ok' AS a", "ok"),
])
def test_comment_markers_inside_literals_are_text(db, sql, expected):
    assert db.run(sql).rows == [(expected,)]


@pytest.mark.parametrize("sql", [
    "SELECT '--' ; DROP TABLE orders",
    "SELECT 1 /* ; */ ; DELETE FROM orders",
    r"SELECT E'\'' , 1; DELETE FROM orders --'",
])
def test_literal_and_comment_tricks_still_rejected(sql):
    with pytest.raises(UnsafeSQL):
        static_check(sql)


def test_unterminated_literal_is_invalid():
    with pytest.raises(InvalidSQL, match="unterminated"):
        static_check("SELECT 'abc")


@pytest.mark.parametrize("sql", [
    "SELECT $$a;b$$",
    "SELECT $$it's$$",
    "SELECT $tag$x -- y$tag$",
])
def test_static_check_preserves_postgres_dollar_quoted_strings(sql):
    assert static_check(sql) == sql


def test_dollar_quoted_string_does_not_hide_a_second_statement():
    with pytest.raises(UnsafeSQL, match="one statement"):
        static_check("SELECT $$safe$$; DROP TABLE orders")


def test_dollar_without_a_closing_delimiter_is_not_a_quote():
    # SQLite uses $name as a parameter; it is not a dollar-quoted string opener.
    assert static_check("SELECT $name") == "SELECT $name"


@pytest.mark.skipif(not hasattr(sqlite3.Connection, "setlimit"), reason="needs Python 3.11+")
def test_huge_values_are_capped(db_path):
    db = Database(db_path, max_value_bytes=1_000_000)
    with pytest.raises(InvalidSQL, match="too big"):
        db.run("SELECT randomblob(100000000)")
    with pytest.raises(InvalidSQL, match="too big"):
        db.run("SELECT zeroblob(2000000000)")
    assert len(db.run("SELECT randomblob(1000)").rows[0][0]) == 1000
