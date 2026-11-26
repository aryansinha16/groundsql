"""Command line: groundsql {ask,sql,schema,serve,eval,sample}."""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

from .agent import Agent, format_table
from .db import Database, SQLError
from .llm import LLMError, from_spec

DEFAULT_MODEL = "ollama:llama3.2"


def _agent(args) -> Agent:
    return Agent(Database(args.db), from_spec(args.model), max_repairs=args.repairs)


def cmd_ask(args) -> int:
    answer = _agent(args).ask(args.question)
    if args.json:
        print(json.dumps(answer.as_dict(), indent=2, default=str))
        return 0 if answer.ok else 1
    for i, a in enumerate(answer.attempts, 1):
        if a.error:
            print(f"[attempt {i}] rejected: {a.error}", file=sys.stderr)
    if answer.result is None:
        print(f"error: {answer.error}", file=sys.stderr)
        return 1
    print(answer.sql, end="\n\n")
    print(format_table(answer.result))
    return 0


def cmd_sql(args) -> int:
    try:
        print(format_table(Database(args.db).run(args.query)))
        return 0
    except SQLError as e:
        print(f"rejected: {e}", file=sys.stderr)
        return 1


def cmd_schema(args) -> int:
    db = Database(args.db)
    tables = db.relevant_tables(args.question) if args.question else None
    print(db.schema_text(tables))
    return 0


def cmd_serve(args) -> int:
    from .mcp_server import MCPServer

    db = Database(args.db)
    agent = Agent(db, from_spec(args.model), max_repairs=args.repairs) if args.model else None
    MCPServer(db, agent).serve()
    return 0


def cmd_eval(args) -> int:
    from .evals import load_cases, run_eval

    report = run_eval(_agent(args), load_cases(args.cases))
    for r in report["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        note = " (repaired)" if r["repaired"] else ""
        print(f"{mark} {r['id']} [{r['level']}] {r['question']}{note}")
        if not r["passed"]:
            print(f"     sql: {r['sql']}\n     err: {r['error']}")
    print(f"\n{report['model']}: execution accuracy {report['execution_accuracy']:.0%} "
          f"({report['by_level']}), valid SQL {report['valid_sql_rate']:.0%}, "
          f"{report['repaired_and_passed']} passed after repair")
    if args.out:
        pathlib.Path(args.out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(f"report -> {args.out}")
    return 0


def cmd_sample(args) -> int:
    from .sample import build

    print(f"wrote {build(args.path)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="groundsql", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def with_db(sp, model_default: str | None = DEFAULT_MODEL):
        sp.add_argument("--db", required=True, help="path to a SQLite database")
        sp.add_argument("--model", default=model_default,
                        help="provider:model, e.g. ollama:llama3.2, groq:llama-3.3-70b-versatile, "
                             "anthropic:claude-sonnet-4-6")
        sp.add_argument("--repairs", type=int, default=2, help="max repair attempts (default 2)")
        return sp

    s = with_db(sub.add_parser("ask", help="ask a question in plain English"))
    s.add_argument("question")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_ask)

    s = sub.add_parser("sql", help="run a read-only query through the safety gates")
    s.add_argument("--db", required=True)
    s.add_argument("query")
    s.set_defaults(fn=cmd_sql)

    s = sub.add_parser("schema", help="print the schema (or the slice relevant to a question)")
    s.add_argument("--db", required=True)
    s.add_argument("question", nargs="?")
    s.set_defaults(fn=cmd_schema)

    s = with_db(sub.add_parser("serve", help="run as an MCP server over stdio"), model_default=None)
    s.set_defaults(fn=cmd_serve)

    s = with_db(sub.add_parser("eval", help="execution-accuracy eval against gold SQL"))
    s.add_argument("--cases", default="evals/questions.jsonl")
    s.add_argument("--out", help="write the JSON report here")
    s.set_defaults(fn=cmd_eval)

    s = sub.add_parser("sample", help="build the sample retail database")
    s.add_argument("path", nargs="?", default="shop.db")
    s.set_defaults(fn=cmd_sample)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (LLMError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
