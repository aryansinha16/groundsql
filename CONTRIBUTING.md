# Contributing to groundsql

Thanks for taking a look. Bug reports, new backends, eval results on other models and
safety findings are all welcome.

## Setup

```bash
git clone https://github.com/aryansinha16/groundsql && cd groundsql
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -q
```

The PostgreSQL tests are skipped unless you point them at a server you don't mind
writing a sample schema into:

```bash
GROUNDSQL_TEST_PG=postgresql://postgres@localhost/postgres pytest -q
```

CI runs everything on Ubuntu and Windows, Python 3.10 to 3.14, plus a real PostgreSQL.

## Ground rules

- **The runtime stays dependency-free for SQLite.** Standard library only; new backends
  go behind an optional extra, like `groundsql[postgres]`.
- **Safety changes need an attack test.** If you touch `db.py` or `postgres.py`, add a
  test that tries to get a write, a side effect or a wrong result past the gates, and
  show it fails. Tests that only show the happy path don't prove anything about safety.
- **The model writes SQL, the database computes every number.** Don't add features
  where the LLM summarises or recomputes results.
- **Eval claims come with a report.** If a change is meant to improve accuracy, run
  `groundsql eval` or `groundsql spider` before and after and commit the JSON from
  `--out` to `evals/results/`. Report the result even if it got worse.

## Reporting a safety issue

If you find a way to write to the database, run a side-effecting function or read files
through groundsql, please open an issue with the query that does it. A minimal
reproduction against `groundsql sample shop.db` is ideal.

## Pull requests

Keep them focused, describe what you tested, and make sure `pytest -q` passes.
