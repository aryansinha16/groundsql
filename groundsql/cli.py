"""Command line: groundsql {ask,sql,schema,serve,eval,spider,sample}."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

from .agent import Agent, format_table
from .db import SQLError, open_database
from .llm import LLMError, from_spec

DEFAULT_MODEL = "ollama:llama3.2"
BUILTIN_CASES = pathlib.Path(__file__).with_name("data") / "questions.jsonl"


def load_dotenv(path: str | pathlib.Path = ".env") -> None:
    """Read KEY=value lines from ./.env into the environment (existing variables win).

    Lets you keep GROQ_API_KEY and friends in a git-ignored file instead of the shell.
    """
    p = pathlib.Path(path)
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _agent(args) -> Agent:
    return Agent(open_database(args.db), from_spec(args.model), max_repairs=args.repairs)


def _write_report(report: dict, out: str | None) -> None:
    if out:
        pathlib.Path(out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(f"report -> {out}")


def _print_result(r: dict) -> None:
    mark = "PASS" if r["passed"] else "FAIL"
    note = " (repaired)" if r["repaired"] else ""
    where = f" {r['db_id']}" if "db_id" in r else ""
    print(f"{mark} {r['id']}{where} [{r['level']}] {r['question']}{note}", flush=True)


def _summary(report: dict) -> str:
    return (f"{report['model']}: execution accuracy {report['execution_accuracy']:.0%} "
            f"({report['by_level']}), valid SQL {report['valid_sql_rate']:.0%}, "
            f"{report['repaired_and_passed']} passed after repair")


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
        print(format_table(open_database(args.db).run(args.query)))
        return 0
    except SQLError as e:
        print(f"rejected: {e}", file=sys.stderr)
        return 1


def cmd_schema(args) -> int:
    db = open_database(args.db)
    tables = db.relevant_tables(args.question) if args.question else None
    print(db.schema_text(tables))
    return 0


def cmd_serve(args) -> int:
    from .mcp_server import MCPServer

    db = open_database(args.db)
    agent = Agent(db, from_spec(args.model), max_repairs=args.repairs) if args.model else None
    MCPServer(db, agent).serve()
    return 0


def cmd_eval(args) -> int:
    from .evals import load_cases, run_eval

    report = run_eval(_agent(args), load_cases(args.cases))
    for r in report["results"]:
        _print_result(r)
        if not r["passed"]:
            print(f"     sql: {r['sql']}\n     err: {r['error']}")
    print("\n" + _summary(report))
    _write_report(report, args.out)
    return 0


def cmd_spider(args) -> int:
    from .spider import run_spider

    report = run_spider(from_spec(args.model), n=args.n or None, seed=args.seed,
                        max_repairs=args.repairs, progress=_print_result)
    print(f"\nSpider dev, {report['sample']['n']} questions over {report['sample']['databases']} "
          f"databases (seed {args.seed})")
    print(_summary(report))
    if report["skipped"]:
        print(f"{len(report['skipped'])} skipped: gold query rejected by the safety gates")
    _write_report(report, args.out)
    return 0


def cmd_sample(args) -> int:
    if args.postgres:
        from .sample import build_postgres

        build_postgres(args.postgres)
        print("loaded the sample tables into PostgreSQL")
        return 0
    from .sample import build

    print(f"wrote {build(args.path)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    p = argparse.ArgumentParser(prog="groundsql", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    db_help = "a SQLite file, or postgresql://user:pass@host/db"

    def with_model(sp, model_default: str | None = DEFAULT_MODEL):
        sp.add_argument("--model", default=model_default,
                        help="provider:model, e.g. ollama:llama3.2, groq:openai/gpt-oss-120b, "
                             "anthropic:claude-sonnet-4-6")
        sp.add_argument("--repairs", type=int, default=2, help="max repair attempts (default 2)")
        return sp

    def with_db(sp, model_default: str | None = DEFAULT_MODEL):
        sp.add_argument("--db", required=True, help=db_help)
        return with_model(sp, model_default)

    s = with_db(sub.add_parser("ask", help="ask a question in plain English"))
    s.add_argument("question")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_ask)

    s = sub.add_parser("sql", help="run a read-only query through the safety gates")
    s.add_argument("--db", required=True, help=db_help)
    s.add_argument("query")
    s.set_defaults(fn=cmd_sql)

    s = sub.add_parser("schema", help="print the schema (or the slice relevant to a question)")
    s.add_argument("--db", required=True, help=db_help)
    s.add_argument("question", nargs="?")
    s.set_defaults(fn=cmd_schema)

    s = with_db(sub.add_parser("serve", help="run as an MCP server over stdio"), model_default=None)
    s.set_defaults(fn=cmd_serve)

    s = with_db(sub.add_parser("eval", help="execution-accuracy eval against gold SQL"))
    s.add_argument("--cases", default=str(BUILTIN_CASES),
                   help="JSONL of {id, level, question, gold} (default: the 15 sample-shop questions)")
    s.add_argument("--out", help="write the JSON report here")
    s.set_defaults(fn=cmd_eval)

    s = with_model(sub.add_parser("spider", help="execution accuracy on a sample of the Spider dev set"))
    s.add_argument("--n", type=int, default=100, help="questions to sample (0 = all 1,034)")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--out", help="write the JSON report here")
    s.set_defaults(fn=cmd_spider)

    s = sub.add_parser("sample", help="build the sample retail database")
    s.add_argument("path", nargs="?", default="shop.db")
    s.add_argument("--postgres", metavar="URL", help="load it into PostgreSQL instead")
    s.set_defaults(fn=cmd_sample)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except (LLMError, FileNotFoundError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
