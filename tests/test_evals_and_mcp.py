import json
import pathlib
import subprocess
import sys

from groundsql.agent import Agent
from groundsql.evals import load_cases, run_eval, same_result
from groundsql.llm import Scripted

ROOT = pathlib.Path(__file__).resolve().parents[1]
CASES = ROOT / "groundsql" / "data" / "questions.jsonl"


def test_same_result_ignores_order_and_float_noise():
    assert same_result([(2,), (1,)], [(1,), (2,)])
    assert same_result([(1234.5,)], [(1234.4999999,)])
    assert not same_result([(1,)], [(2,)])


def test_same_result_accepts_extra_columns():
    assert same_result([("Footwear", 12)], [("Footwear",)])
    assert not same_result([("Apparel", 12)], [("Footwear",)])


def test_every_gold_query_runs(db):
    for case in load_cases(CASES):
        assert db.run(case.gold).rows, case.id


def test_eval_with_gold_answers_scores_100(db):
    cases = load_cases(CASES)
    llm = Scripted([f"```sql\n{c.gold}\n```" for c in cases], name="oracle")
    report = run_eval(Agent(db, llm), cases)
    assert report["execution_accuracy"] == 1.0


def test_mcp_server_over_stdio(db_path):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "run_sql", "arguments": {"sql": "SELECT COUNT(*) AS n FROM categories"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "run_sql", "arguments": {"sql": "DROP TABLE orders"}}},
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "groundsql", "serve", "--db", str(db_path)],
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        capture_output=True, text=True, timeout=30, cwd=ROOT,
    )
    replies = {r["id"]: r for r in map(json.loads, proc.stdout.splitlines())}
    assert set(replies) == {1, 2, 3, 4}  # the notification got no reply
    assert replies[1]["result"]["serverInfo"]["name"] == "groundsql"
    tools = {t["name"] for t in replies[2]["result"]["tools"]}
    assert tools == {"list_tables", "describe_table", "run_sql"}  # no --model, no 'ask'
    assert "5" in replies[3]["result"]["content"][0]["text"]
    assert replies[4]["result"]["isError"] is True
