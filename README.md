# groundsql

**Ask a SQLite database questions in plain English, safely.** A schema-grounded Text-to-SQL agent with a repair loop, layered read-only safety, execution-accuracy evals, and an MCP server for Claude, Cursor or any MCP client.

Zero runtime dependencies: standard library only, any LLM (Ollama, Groq, OpenAI-compatible, Anthropic) over plain HTTP.

```
$ groundsql ask --db shop.db --model ollama:llama3.2:1b "How many customers are based in India?"
SELECT COUNT(*)
FROM customers AS T1
WHERE country = 'India'

COUNT(*)
--------
98
```

## Why

Text-to-SQL demos break in production in three predictable ways. Each one has a mechanism here:

| Failure | What groundsql does |
|---|---|
| The model invents tables or columns | **Schema grounding**: the prompt holds only the relevant tables (matched on table names, column names *and sample values*), plus their foreign-key neighbours so join paths stay visible |
| The query is wrong but plausible | **Repair loop**: SQLite compiles the query with `EXPLAIN` before it runs, and the exact error (`no such column: revenue`) goes back to the model. If retrieval missed a table, the repair turn gets the full schema |
| The query is dangerous | **Four independent safety gates** (below). Writes are impossible, not just discouraged |

And one rule from running this kind of system for real: **the model writes SQL, SQLite computes every number.** The answer is the result set, never a model-written summary of it, so totals can't be hallucinated.

## Safety gates

Every query passes all four:

1. **Static check**: exactly one statement, starting `SELECT`/`WITH`, no write/DDL keywords outside string literals (`SELECT 'drop table'` is fine, `SELECT 1; DROP TABLE x` is not)
2. **Read-only connection**: `mode=ro`, so SQLite itself refuses writes
3. **Authorizer callback**: only read actions are allowed, even if something slipped past gate 1
4. **Compile before run**: `EXPLAIN` validates names first; execution then has a wall-clock timeout (a runaway recursive CTE is killed) and a row cap

The tests bypass gate 1 deliberately to prove gates 2 and 3 still hold.

## Quick start

```bash
pip install -e .
groundsql sample shop.db                 # deterministic 6-table retail database

# any of these model specs work
groundsql ask --db shop.db --model ollama:llama3.2 "How many orders were cancelled?"
groundsql ask --db shop.db --model groq:llama-3.3-70b-versatile "Revenue per category for delivered orders"
groundsql ask --db shop.db --model anthropic:claude-sonnet-4-6 "Top 3 most returned products" --json

groundsql sql    --db shop.db "SELECT channel, COUNT(*) FROM orders GROUP BY channel"   # safety gates, no LLM
groundsql schema --db shop.db "revenue from Footwear"                                   # what the model will see
```

Keys come from `GROQ_API_KEY`, `OPENAI_API_KEY` (+ optional `OPENAI_BASE_URL`), `ANTHROPIC_API_KEY`; Ollama needs none.

## MCP server

```bash
groundsql serve --db shop.db                          # tools: list_tables, describe_table, run_sql
groundsql serve --db shop.db --model ollama:llama3.2  # + ask
```

Claude Desktop / Claude Code config:

```json
{
  "mcpServers": {
    "shop-db": { "command": "groundsql", "args": ["serve", "--db", "/path/to/shop.db"] }
  }
}
```

The server is a small, dependency-free JSON-RPC 2.0 implementation of the MCP stdio transport (`initialize`, `tools/list`, `tools/call`, `ping`). `run_sql` goes through the same four safety gates, so an MCP client can't write to the database either.

## Evals

`evals/questions.jsonl` has 15 questions (easy / medium / hard: filters, joins, multi-hop aggregates, anti-joins) with gold SQL. Scoring is **execution accuracy**: does the agent's result set equal the gold result set? Row order and float noise are ignored, and extra columns are allowed (returning `city, count` when only `city` was asked still passes).

```bash
groundsql eval --db shop.db --model ollama:llama3.2:1b --out evals/results/llama3.2-1b.json
```

Baseline on a laptop with a **1B-parameter local model** (Llama 3.2 1B via Ollama, temperature 0):

| Setting | Execution accuracy | Valid SQL | easy | medium | hard |
|---|---|---|---|---|---|
| no repair (`--repairs 0`) | 40% | 47% | 4/4 | 1/6 | 1/5 |
| repair loop (default, 2 repairs) | 40% | **60%** | 4/4 | 1/6 | 1/5 |

A tiny model is a deliberately hard baseline, and the result is an honest one. The repair loop does its job: it turns hallucinated columns and syntax errors into queries that compile (47% to 60% valid SQL). But at 1B parameters the repaired queries are often still semantically wrong. For example, it used `list_price` instead of `unit_price` for revenue, and counted orders when asked for customers. That gap between "runs" and "right" is exactly why scoring is on execution results, not on whether SQL runs.

Two eval design choices came out of this run. Questions with a `LIMIT 1` answer ask for the count too, so a wrong query can't pass by landing on the same top row. And no gold answer is zero, so a wrong filter can't pass by accident. Full per-question reports, with the SQL the model wrote, are in [`evals/results/`](evals/results). PRs with results from larger models are welcome.

## Layout

```
groundsql/
  schema.py      introspection, sample values, table retrieval + FK expansion
  db.py          read-only Database, the four safety gates, timeout, row cap
  agent.py       prompt, SQL extraction, repair loop, CANNOT_ANSWER handling
  llm.py         Ollama / Groq / OpenAI-compatible / Anthropic over urllib, + Scripted for tests
  mcp_server.py  MCP stdio server
  evals.py       execution-accuracy scoring
  sample.py      deterministic sample database
tests/           36 tests, all offline: safety gates, retrieval, repair loop, evals, MCP over a real subprocess
```

```bash
pip install -e ".[dev]" && pytest -q
```

## License

MIT
