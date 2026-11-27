"""Database introspection and schema retrieval.

The model only ever sees the slice of the schema that is relevant to the
question: tables whose names, columns or sample values match the question,
plus their foreign-key neighbours so join paths stay visible.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field


@dataclass
class Column:
    name: str
    type: str
    pk: bool = False
    samples: list[str] = field(default_factory=list)
    complete: bool = False  # samples are every distinct value (a categorical column)


@dataclass
class ForeignKey:
    column: str
    ref_table: str
    ref_column: str


@dataclass
class Table:
    name: str
    columns: list[Column]
    foreign_keys: list[ForeignKey]
    row_count: int

    def render(self) -> str:
        lines = [f"TABLE {self.name} ({self.row_count} rows)"]
        for c in self.columns:
            line = f"  {c.name} {c.type or 'ANY'}"
            if c.pk:
                line += " PRIMARY KEY"
            if c.samples:
                label = "one of" if c.complete else "e.g."
                line += f"  -- {label} " + ", ".join(repr(s) for s in c.samples)
            lines.append(line)
        for fk in self.foreign_keys:
            lines.append(f"  FOREIGN KEY {fk.column} -> {fk.ref_table}.{fk.ref_column}")
        return "\n".join(lines)


# A text column with at most this many distinct values is shown in full, most common
# first: the model must see 'delivered' even when three arbitrary samples would miss it.
CATEGORICAL_MAX = 10


def pick_samples(column: Column, values: list, sample_values: int) -> None:
    """``values`` are up to CATEGORICAL_MAX + 1 distinct values, most frequent first."""
    column.complete = len(values) <= CATEGORICAL_MAX
    keep = values if column.complete else values[:sample_values]
    column.samples = [str(v)[:40] for v in keep]


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def introspect(conn: sqlite3.Connection, sample_values: int = 3) -> dict[str, Table]:
    """Read every user table: columns, keys, row counts and a few sample text values."""
    names = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    tables: dict[str, Table] = {}
    for name in names:
        q = _quote(name)
        columns = []
        for _cid, col, ctype, _notnull, _default, pk in conn.execute(f"PRAGMA table_info({q})"):
            column = Column(name=col, type=(ctype or "").upper(), pk=bool(pk))
            # Sample values ground the model on real spellings ('Electronics', 'shipped').
            if sample_values and ("CHAR" in column.type or column.type in ("TEXT", "")):
                rows = conn.execute(
                    f"SELECT {_quote(col)} FROM {q} WHERE {_quote(col)} IS NOT NULL "
                    f"GROUP BY 1 ORDER BY COUNT(*) DESC, 1 LIMIT ?",
                    (CATEGORICAL_MAX + 1,),
                ).fetchall()
                pick_samples(column, [r[0] for r in rows], sample_values)
            columns.append(column)
        fks = [
            ForeignKey(column=r[3], ref_table=r[2], ref_column=r[4] or "rowid")
            for r in conn.execute(f"PRAGMA foreign_key_list({q})")
        ]
        count = conn.execute(f"SELECT COUNT(*) FROM {q}").fetchone()[0]
        tables[name] = Table(name=name, columns=columns, foreign_keys=fks, row_count=count)
    return tables


_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the", "a", "an", "of", "in", "on", "for", "to", "by", "and", "or", "with", "is",
    "are", "was", "were", "what", "which", "who", "how", "many", "much", "show", "me",
    "list", "give", "all", "each", "per", "top", "most", "least", "number", "total",
    "id", "name", "from", "that", "have", "has", "did", "do", "does", "their", "its",
}


def _stem(word: str) -> str:
    for suffix in ("ies", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def tokens(text: str) -> set[str]:
    """Lower-case word stems; splits snake_case and camelCase identifiers."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).replace("_", " ").lower()
    return {_stem(w) for w in _WORD.findall(text) if w not in _STOP}


def score_tables(question: str, tables: dict[str, Table]) -> dict[str, float]:
    q = tokens(question)
    scores = {}
    for t in tables.values():
        s = 3.0 * len(q & tokens(t.name))
        for c in t.columns:
            s += 1.0 * len(q & tokens(c.name))
            for v in c.samples:
                s += 2.0 * len(q & tokens(v))
        scores[t.name] = s
    return scores


def relevant_tables(question: str, tables: dict[str, Table], top_k: int = 4) -> list[Table]:
    """Best-matching tables plus their foreign-key neighbours.

    Falls back to the whole schema when the database is small or nothing matches,
    because a missing table is a worse failure than a slightly longer prompt.
    """
    if len(tables) <= top_k:
        return list(tables.values())
    scores = score_tables(question, tables)
    ranked = [n for n in sorted(scores, key=lambda n: (-scores[n], n)) if scores[n] > 0]
    if not ranked:
        return list(tables.values())
    chosen = ranked[:top_k]
    # Pull in join partners in both directions so the model can see the path.
    for name in list(chosen):
        for fk in tables[name].foreign_keys:
            if fk.ref_table in tables and fk.ref_table not in chosen:
                chosen.append(fk.ref_table)
        for other in tables.values():
            if other.name not in chosen and any(fk.ref_table == name for fk in other.foreign_keys):
                if scores.get(other.name, 0) > 0:
                    chosen.append(other.name)
    return [tables[n] for n in chosen]
