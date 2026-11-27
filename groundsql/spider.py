"""Spider benchmark (Yu et al., 2018): execution accuracy on a sample of the dev set.

Spider's dev databases are ones no training question used, so a score here says how
well the agent handles a schema it has never seen. The data is CC BY-SA 4.0 and is not
shipped with groundsql: ``fetch()`` downloads a checksum-pinned mirror of the Yale
release (about 206 MB) once into the cache, and extracts only what the dev set needs.

Scoring matches the rest of groundsql: the agent's result set must equal the gold
query's result set, ignoring row order and float noise and allowing extra columns.
That is a little more lenient than Spider's official order-sensitive comparison for
gold queries with ORDER BY; the report says so.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import random
import re
import sys
import urllib.request
import zipfile

from .agent import Agent
from .db import SQLiteDatabase
from .evals import Case, run_eval
from .llm import LLM

SPIDER_URL = "https://huggingface.co/datasets/HAL-9001/spider-databases/resolve/main/spider_data.zip"
SPIDER_SHA256 = "00636695dabed6b5f4b8328a16b13e069a2f16591d5efcce57660669c85b121b"
CITATION = ("Yu et al., Spider: A Large-Scale Human-Labeled Dataset for Complex and Cross-Domain "
            "Semantic Parsing and Text-to-SQL Task, EMNLP 2018. CC BY-SA 4.0.")


def cache_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("GROUNDSQL_CACHE", pathlib.Path.home() / ".cache" / "groundsql"))


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(quiet: bool = False) -> pathlib.Path:
    """Download (once), verify and extract the dev split. Returns the spider_data folder."""
    root = cache_dir()
    out = root / "spider_data"
    if (out / "dev.json").exists():
        return out
    root.mkdir(parents=True, exist_ok=True)
    archive = root / "spider_data.zip"
    if not archive.exists():
        if not quiet:
            print(f"downloading Spider (~206 MB) to {archive}", file=sys.stderr)
        tmp = archive.with_suffix(".part")
        urllib.request.urlretrieve(SPIDER_URL, tmp)
        tmp.replace(archive)
    digest = _sha256(archive)
    if digest != SPIDER_SHA256:
        raise RuntimeError(f"{archive} has sha256 {digest}, expected {SPIDER_SHA256}; delete it and retry")
    with zipfile.ZipFile(archive) as z:
        dev = json.loads(z.read("spider_data/dev.json"))
        wanted = {"spider_data/dev.json"} | {
            f"spider_data/database/{d}/{d}.sqlite" for d in {q["db_id"] for q in dev}}
        for name in wanted:
            z.extract(name, root)
    return out


def _level(sql: str) -> str:
    """A rough difficulty bucket from the gold SQL's shape (not Spider's official hardness)."""
    s = sql.upper()
    if re.search(r"\b(INTERSECT|UNION|EXCEPT)\b", s) or s.count("SELECT") > 1:
        return "nested/set"
    if " JOIN " in s:
        return "join"
    return "single-table"


def load_dev(n: int | None = 100, seed: int = 0) -> list[tuple[str, Case]]:
    """A reproducible random sample of the dev set: (db_id, Case) pairs."""
    data = json.loads((fetch() / "dev.json").read_text(encoding="utf-8"))
    idx = list(range(len(data)))
    if n is not None and n < len(idx):
        idx = sorted(random.Random(seed).sample(idx, n))
    return [
        (data[i]["db_id"], Case(id=f"dev{i:04d}", level=_level(data[i]["query"]),
                                question=data[i]["question"], gold=data[i]["query"]))
        for i in idx
    ]


def run_spider(llm: LLM, n: int | None = 100, seed: int = 0, max_repairs: int = 2,
               progress=None) -> dict:
    root = fetch()
    by_db: dict[str, list[Case]] = {}
    for db_id, case in load_dev(n, seed):
        by_db.setdefault(db_id, []).append(case)

    results, skipped = [], []
    for db_id, cases in sorted(by_db.items()):
        db = SQLiteDatabase(root / "database" / db_id / f"{db_id}.sqlite", max_rows=10_000)
        try:
            part = run_eval(Agent(db, llm, max_repairs=max_repairs), cases)
        finally:
            db.close()
        skipped += [dict(s, db_id=db_id) for s in part["skipped"]]
        for r in part["results"]:
            r["db_id"] = db_id
            results.append(r)
            if progress:
                progress(r)

    results.sort(key=lambda r: r["id"])
    total = len(results)
    by_level: dict[str, list[bool]] = {}
    for r in results:
        by_level.setdefault(r["level"], []).append(r["passed"])
    return {
        "benchmark": "spider-dev",
        "model": llm.name,
        "sample": {"n": total, "seed": seed, "of": 1034, "databases": len(by_db)},
        "max_repairs": max_repairs,
        "execution_accuracy": round(sum(r["passed"] for r in results) / total, 3) if total else 0.0,
        "valid_sql_rate": round(sum(r["sql"] is not None for r in results) / total, 3) if total else 0.0,
        "by_level": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_level.items())},
        "repaired_and_passed": sum(r["repaired"] and r["passed"] for r in results),
        "skipped": skipped,
        "scoring": "result-set match, order-insensitive, floats to 2 dp, extra columns allowed",
        "data": {"url": SPIDER_URL, "sha256": SPIDER_SHA256, "citation": CITATION},
        "results": results,
    }
