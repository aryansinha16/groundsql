"""Question -> SQL -> rows, with schema grounding and a bounded repair loop.

Design rule: the model writes SQL, the database computes every number. The answer is
the result set itself, never a model-written summary of it.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from .db import BaseDatabase, Result, SQLError
from .llm import LLM

SYSTEM_PROMPT = """You translate a question into ONE {dialect} query.

Rules:
- Use only the tables and columns in the schema you are given. Never invent names.
- Read-only: a single SELECT (CTEs allowed). No INSERT/UPDATE/DELETE/DDL/PRAGMA.
- Match text values exactly as they appear in the schema samples.
- Give computed columns short descriptive aliases.
- Prefer explicit JOIN ... ON using the listed foreign keys.
- If the question cannot be answered from this schema, reply with exactly: CANNOT_ANSWER

Reply with the query in a ```sql code block and nothing else."""

_FENCE = re.compile(r"```(?:sql|sqlite)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_BARE = re.compile(r"\b(SELECT|WITH)\b.*", re.DOTALL | re.IGNORECASE)


def extract_sql(text: str) -> str | None:
    """Pull the query out of a model reply. Returns None for CANNOT_ANSWER."""
    if "CANNOT_ANSWER" in text:
        return None
    m = _FENCE.search(text)
    if m:
        return m.group(1).strip()
    m = _BARE.search(text)
    return m.group(0).strip() if m else text.strip()


@dataclass
class Attempt:
    sql: str | None
    error: str | None


@dataclass
class Answer:
    question: str
    result: Result | None
    attempts: list[Attempt] = field(default_factory=list)
    tables_shown: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.result is not None

    @property
    def sql(self) -> str | None:
        return self.result.sql if self.result else None

    def as_dict(self) -> dict:
        r = self.result
        return {
            "question": self.question,
            "ok": self.ok,
            "sql": self.sql,
            "columns": r.columns if r else [],
            "rows": [list(row) for row in r.rows] if r else [],
            "truncated": r.truncated if r else False,
            "attempts": [a.__dict__ for a in self.attempts],
            "tables_shown": self.tables_shown,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "error": self.error,
        }


class AgentError(RuntimeError):
    pass


class Agent:
    def __init__(self, db: BaseDatabase, llm: LLM, max_repairs: int = 2, top_k: int = 4):
        self.db = db
        self.llm = llm
        self.max_repairs = max_repairs
        self.top_k = top_k

    def ask(self, question: str) -> Answer:
        start = time.perf_counter()
        tables = self.db.relevant_tables(question, self.top_k)
        shown = {t.name for t in tables}
        answer = Answer(question=question, result=None, tables_shown=sorted(shown))
        messages = [{
            "role": "user",
            "content": f"Schema:\n{self.db.schema_text(tables)}\n\nQuestion: {question}",
        }]

        for _ in range(self.max_repairs + 1):
            reply = self.llm.complete(SYSTEM_PROMPT.format(dialect=self.db.dialect), messages)
            sql = extract_sql(reply)
            if sql is None:
                answer.attempts.append(Attempt(sql=None, error="model said CANNOT_ANSWER"))
                answer.error = "the model could not answer this from the schema"
                break
            try:
                answer.result = self.db.run(sql)
                answer.attempts.append(Attempt(sql=answer.result.sql, error=None))
                break
            except SQLError as e:
                answer.attempts.append(Attempt(sql=sql, error=str(e)))
                feedback = f"That query failed: {e}\nFix it and reply with the corrected query."
                # Retrieval can miss a table; on a 'no such table/column' error,
                # show the full schema so the repair has what it needs.
                if "no such" in str(e) and len(shown) < len(self.db.tables):
                    shown = set(self.db.tables)
                    answer.tables_shown = sorted(shown)
                    feedback += f"\n\nFull schema:\n{self.db.schema_text()}"
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": feedback},
                ]
        else:
            answer.error = f"no valid query after {len(answer.attempts)} attempts"

        answer.elapsed_ms = (time.perf_counter() - start) * 1000
        return answer


def format_table(result: Result, max_width: int = 40) -> str:
    """Plain-text table for terminals."""
    def cell(v) -> str:
        s = "NULL" if v is None else (f"{v:,.2f}" if isinstance(v, float) else str(v))
        return s if len(s) <= max_width else s[: max_width - 1] + "…"

    header = [cell(c) for c in result.columns]
    body = [[cell(v) for v in row] for row in result.rows]
    widths = [max(len(r[i]) for r in [header, *body]) for i in range(len(header))]
    line = lambda r: "  ".join(v.ljust(w) for v, w in zip(r, widths))  # noqa: E731
    out = [line(header), "  ".join("-" * w for w in widths), *map(line, body)]
    if result.truncated:
        out.append(f"... truncated at {len(result.rows)} rows")
    return "\n".join(out)
