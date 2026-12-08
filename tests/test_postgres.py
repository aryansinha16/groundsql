"""PostgreSQL backend tests. They run when GROUNDSQL_TEST_PG points at a server where the
test may (re)create the six sample tables in the public schema, e.g.

    GROUNDSQL_TEST_PG=postgresql://postgres@127.0.0.1:5432/postgres pytest -q
"""

import os
import pathlib

import pytest

from groundsql.agent import Agent
from groundsql.db import InvalidSQL, UnsafeSQL, open_database
from groundsql.evals import load_cases, run_eval, same_result
from groundsql.llm import Scripted

URL = os.environ.get("GROUNDSQL_TEST_PG")
pytestmark = pytest.mark.skipif(not URL, reason="set GROUNDSQL_TEST_PG to run PostgreSQL tests")
CASES = pathlib.Path(__file__).resolve().parents[1] / "groundsql" / "data" / "questions.jsonl"


@pytest.fixture(scope="module")
def pg():
    psycopg = pytest.importorskip("psycopg")
    from groundsql.sample import build_postgres

    build_postgres(URL)
    db = open_database(URL, timeout_s=0.5)
    yield db
    db.close()
    del psycopg


def test_introspection(pg):
    assert pg.dialect == "PostgreSQL"
    assert pg.tables["customers"].row_count == 250
    text = pg.tables["orders"].render()
    assert "order_id INTEGER PRIMARY KEY" in text
    assert "FOREIGN KEY customer_id -> customers.customer_id" in text
    assert "'delivered'" in text  # sample values ground the model on real spellings


@pytest.mark.parametrize("sql", [
    "DELETE FROM customers",
    "SELECT * INTO copy_of_customers FROM customers",
    "SELECT pg_sleep(10)",
    "SELECT pg_terminate_backend(1)",
    "SELECT pg_read_file('postgresql.conf')",
    "SELECT nextval('some_seq')",
    "SELECT set_config('default_transaction_read_only', 'off', false)",
    "WITH d AS (DELETE FROM customers RETURNING *) SELECT * FROM d",
])
def test_static_and_function_blocklist(pg, sql):
    with pytest.raises(UnsafeSQL):
        pg.run(sql)


def test_server_refuses_writes_even_past_the_static_check(pg):
    with pytest.raises(UnsafeSQL, match="non-read"):
        pg._execute("DELETE FROM customers", fetch=False)
    assert pg.run("SELECT COUNT(*) FROM customers").rows == [(250,)]


def test_unknown_column_fails_with_server_message(pg):
    with pytest.raises(InvalidSQL, match="revenue"):
        pg.run("SELECT revenue FROM orders")


def test_timeout(pg):
    runaway = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
               "SELECT COUNT(*) FROM c")
    with pytest.raises(InvalidSQL, match="timeout"):
        pg.run(runaway)
    assert pg.run("SELECT 1").rows == [(1,)]  # the connection is usable afterwards


def test_gold_answers_match_sqlite(pg, db):
    for case in load_cases(CASES):
        assert same_result(pg.run(case.gold).rows, db.run(case.gold).rows), case.id


def test_agent_and_eval_on_postgres(pg):
    cases = load_cases(CASES)
    llm = Scripted([f"```sql\n{c.gold}\n```" for c in cases], name="oracle")
    report = run_eval(Agent(pg, llm), cases)
    assert report["execution_accuracy"] == 1.0


def test_prompt_names_the_dialect(pg):
    seen = {}

    class Spy(Scripted):
        def complete(self, system, messages):
            seen["system"] = system
            return super().complete(system, messages)

    Agent(pg, Spy(["```sql\nSELECT 1\n```"])).ask("anything")
    assert "ONE PostgreSQL query" in seen["system"]


def test_oversized_value_is_rejected():
    db = open_database(URL, timeout_s=0.5, max_value_bytes=1_000)
    try:
        assert db.run("SELECT repeat('x', 1000)").rows == [("x" * 1000,)]
        with pytest.raises(InvalidSQL, match="max_value_bytes"):
            db.run("SELECT repeat('x', 1001)")
        with pytest.raises(InvalidSQL, match="max_value_bytes"):
            db.run("SELECT decode(repeat('00', 1001), 'hex')")
        assert db.run("SELECT 1").rows == [(1,)]  # connection usable afterwards
    finally:
        db.close()
