"""Execution-accuracy evals: does the agent's query return the same answer as gold SQL?

Comparison is on result values, not SQL text, and ignores column names and
row order (unless only one row is asked for, where order does not matter
anyway). Floats are rounded to 2 places so 1234.5 == 1234.50.
"""

from __future__ import annotations

import itertools
import json
import pathlib
import time
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from .agent import Agent
from .db import BaseDatabase, SQLError


def _norm(value):
    if isinstance(value, Decimal):  # PostgreSQL NUMERIC
        value = float(value)
    if isinstance(value, float):
        return round(value, 2)
    return value


def same_result(a: list[tuple], b: list[tuple]) -> bool:
    """Order-insensitive multiset comparison of rows.

    Also accepts a result whose rows are the gold rows plus extra columns
    (e.g. the model returned name AND count when only the name was asked).
    """
    pred = [tuple(_norm(v) for v in r) for r in a]
    gold = Counter(tuple(_norm(v) for v in r) for r in b)
    if Counter(pred) == gold:
        return True
    if not b or len(a) != len(b):
        return False
    gold_width, pred_width = len(b[0]), len(a[0])
    if pred_width <= gold_width or pred_width > 8:
        return False
    # Some choice of the predicted columns must reproduce the gold rows exactly.
    for idx in itertools.permutations(range(pred_width), gold_width):
        if Counter(tuple(r[i] for i in idx) for r in pred) == gold:
            return True
    return False


@dataclass
class Case:
    id: str
    level: str
    question: str
    gold: str


def load_cases(path: str | pathlib.Path) -> list[Case]:
    lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    return [Case(**json.loads(line)) for line in lines if line.strip()]


def run_eval(agent: Agent, cases: list[Case]) -> dict:
    db: BaseDatabase = agent.db
    results = []
    skipped = []
    for case in cases:
        try:
            gold = db.run(case.gold).rows
        except SQLError as e:  # a benchmark's own gold query can trip the safety gates
            skipped.append({"id": case.id, "reason": f"gold query rejected: {e}"})
            continue
        t0 = time.perf_counter()
        try:
            answer = agent.ask(case.question)
            error = answer.error
        except Exception as e:  # a provider outage should not abort the whole run
            answer, error = None, f"{type(e).__name__}: {e}"
        passed = bool(
            answer is not None and answer.result is not None
            and same_result(answer.result.rows, gold)
        )
        results.append({
            "id": case.id,
            "level": case.level,
            "question": case.question,
            "passed": passed,
            "sql": answer.sql if answer else None,
            "attempts": len(answer.attempts) if answer else 0,
            "repaired": bool(answer and answer.ok and len(answer.attempts) > 1),
            "error": error,
            "seconds": round(time.perf_counter() - t0, 2),
        })

    by_level: dict[str, list[bool]] = {}
    for r in results:
        by_level.setdefault(r["level"], []).append(r["passed"])
    n = len(results)
    return {
        "model": agent.llm.name,
        "cases": n,
        "execution_accuracy": round(sum(r["passed"] for r in results) / n, 3) if n else 0.0,
        "valid_sql_rate": round(sum(r["sql"] is not None for r in results) / n, 3) if n else 0.0,
        "by_level": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_level.items())},
        "repaired_and_passed": sum(r["repaired"] and r["passed"] for r in results),
        "skipped": skipped,
        "results": results,
    }
