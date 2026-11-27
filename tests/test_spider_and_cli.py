import json
import sqlite3

from groundsql.cli import load_dotenv
from groundsql.llm import Scripted
from groundsql.spider import _level, load_dev, run_spider


def test_level_buckets():
    assert _level("SELECT count(*) FROM singer") == "single-table"
    assert _level("SELECT T1.name FROM a AS T1 JOIN b AS T2 ON T1.id = T2.id") == "join"
    assert _level("SELECT name FROM a WHERE id NOT IN (SELECT id FROM b)") == "nested/set"
    assert _level("SELECT name FROM a INTERSECT SELECT name FROM b") == "nested/set"


def _fake_spider(root):
    """A two-question 'Spider' in the cache layout, so the runner is tested offline."""
    data = root / "spider_data"
    (data / "database" / "concert").mkdir(parents=True)
    conn = sqlite3.connect(data / "database" / "concert" / "concert.sqlite")
    conn.executescript(
        "CREATE TABLE singer (singer_id INTEGER PRIMARY KEY, name TEXT, country TEXT);"
        "INSERT INTO singer VALUES (1,'Joe','France'),(2,'Ana','Spain'),(3,'Li','France');")
    conn.commit()
    conn.close()
    dev = [
        {"db_id": "concert", "question": "How many singers are there?",
         "query": "SELECT count(*) FROM singer"},
        {"db_id": "concert", "question": "Names of singers from France?",
         "query": "SELECT name FROM singer WHERE country = 'France'"},
    ]
    (data / "dev.json").write_text(json.dumps(dev), encoding="utf-8")


def test_run_spider_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("GROUNDSQL_CACHE", str(tmp_path))
    _fake_spider(tmp_path)
    assert [c.id for _, c in load_dev(None)] == ["dev0000", "dev0001"]
    llm = Scripted([
        "```sql\nSELECT COUNT(*) FROM singer\n```",
        "```sql\nSELECT name FROM singer WHERE country = 'Spain'\n```",  # wrong on purpose
    ], name="scripted")
    report = run_spider(llm, n=None)
    assert report["sample"]["n"] == 2
    assert report["execution_accuracy"] == 0.5
    assert [r["passed"] for r in report["results"]] == [True, False]
    assert report["results"][0]["db_id"] == "concert"


def test_load_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text('# keys\nGROUNDSQL_TEST_A="from-file"\nexport GROUNDSQL_TEST_B=b\n', encoding="utf-8")
    monkeypatch.setenv("GROUNDSQL_TEST_B", "from-shell")
    monkeypatch.delenv("GROUNDSQL_TEST_A", raising=False)
    load_dotenv(env)
    import os
    assert os.environ["GROUNDSQL_TEST_A"] == "from-file"
    assert os.environ["GROUNDSQL_TEST_B"] == "from-shell"  # the shell wins
