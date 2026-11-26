"""groundsql: schema-grounded, read-only Text-to-SQL agent with an MCP server."""

__version__ = "0.1.0"

from .agent import Agent, Answer, format_table  # noqa: E402
from .db import Database, InvalidSQL, SQLError, UnsafeSQL  # noqa: E402

__all__ = ["Agent", "Answer", "Database", "InvalidSQL", "SQLError", "UnsafeSQL", "format_table"]
