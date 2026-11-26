from groundsql.agent import Agent, extract_sql
from groundsql.llm import Scripted


def fenced(sql: str) -> str:
    return f"Here you go:\n```sql\n{sql}\n```"


def test_extract_sql_variants():
    assert extract_sql(fenced("SELECT 1")) == "SELECT 1"
    assert extract_sql("Sure! SELECT 2") == "SELECT 2"
    assert extract_sql("CANNOT_ANSWER") is None


def test_happy_path(db):
    llm = Scripted([fenced("SELECT COUNT(*) AS n FROM customers WHERE country = 'India'")])
    answer = Agent(db, llm).ask("How many customers are in India?")
    assert answer.ok
    assert answer.result.rows[0][0] > 0
    assert len(answer.attempts) == 1


def test_repair_loop_feeds_sqlite_error_back(db):
    llm = Scripted([
        fenced("SELECT SUM(revenue) FROM orders"),  # hallucinated column
        fenced("SELECT SUM(quantity * unit_price) AS revenue FROM order_items"),
    ])
    answer = Agent(db, llm).ask("What is total revenue?")
    assert answer.ok
    assert [a.error is None for a in answer.attempts] == [False, True]
    feedback = llm.calls[1][-1]["content"]
    assert "no such column: revenue" in feedback


def test_missing_table_expands_schema_on_repair(db):
    llm = Scripted([fenced("SELECT * FROM sales"), fenced("SELECT COUNT(*) FROM returns")])
    agent = Agent(db, llm, top_k=1)
    answer = agent.ask("How many customers?")
    assert answer.ok
    assert "Full schema:" in llm.calls[1][-1]["content"]
    assert set(answer.tables_shown) == set(db.tables)


def test_write_attempt_is_rejected_and_never_runs(db):
    llm = Scripted([fenced("DELETE FROM customers")] * 3)
    answer = Agent(db, llm, max_repairs=2).ask("Delete all customers")
    assert not answer.ok
    assert len(answer.attempts) == 3
    assert all(a.error and "allowed" in a.error for a in answer.attempts)
    assert db.run("SELECT COUNT(*) FROM customers").rows == [(250,)]


def test_cannot_answer_stops_without_retrying(db):
    llm = Scripted(["CANNOT_ANSWER"])
    answer = Agent(db, llm).ask("What is the weather in Paris?")
    assert not answer.ok
    assert len(llm.calls) == 1
