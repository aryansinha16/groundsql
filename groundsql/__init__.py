"""groundsql: schema-grounded, read-only Text-to-SQL agent with an MCP server."""

__version__ = "0.2.1"

from .agent import Agent, Answer, format_table  # noqa: E402
from .db import (  # noqa: E402
    BaseDatabase, Database, InvalidSQL, SQLError, SQLiteDatabase, UnsafeSQL, open_database,
)

__all__ = [
    "Agent", "Answer", "BaseDatabase", "Database", "InvalidSQL", "SQLError", "SQLiteDatabase",
    "UnsafeSQL", "format_table", "open_database",
]
