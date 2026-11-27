"""MCP server over stdio (JSON-RPC 2.0, newline-delimited), no SDK required.

Exposes the database to any MCP client (Claude Desktop, Claude Code, Cursor...):

    list_tables     table names with row counts
    describe_table  columns, keys and sample values for one table
    run_sql         run a read-only query through the same safety gates
    ask             natural-language question -> SQL -> rows (needs --model)
"""

from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import __version__
from .agent import Agent, format_table
from .db import BaseDatabase, SQLError

PROTOCOL_VERSION = "2025-06-18"


class MCPServer:
    def __init__(self, db: BaseDatabase, agent: Agent | None = None):
        self.db = db
        self.agent = agent

    def tools(self) -> list[dict]:
        tools = [
            {
                "name": "list_tables",
                "description": "List the database tables with their row counts.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "describe_table",
                "description": "Columns, types, keys and sample values for one table.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"table": {"type": "string"}},
                    "required": ["table"],
                },
            },
            {
                "name": "run_sql",
                "description": f"Run ONE read-only {self.db.dialect} SELECT query and return the rows.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"sql": {"type": "string"}},
                    "required": ["sql"],
                },
            },
        ]
        if self.agent:
            tools.append({
                "name": "ask",
                "description": "Answer a question about the data: writes SQL, validates it, runs it.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"question": {"type": "string"}},
                    "required": ["question"],
                },
            })
        return tools

    def call_tool(self, name: str, args: dict) -> tuple[str, bool]:
        if name == "list_tables":
            return "\n".join(f"{t.name} ({t.row_count} rows)" for t in self.db.tables.values()), False
        if name == "describe_table":
            table = self.db.tables.get(args.get("table", ""))
            if not table:
                return f"unknown table {args.get('table')!r}; try list_tables", True
            return table.render(), False
        if name == "run_sql":
            try:
                return format_table(self.db.run(args.get("sql", ""))), False
            except SQLError as e:
                return f"query rejected: {e}", True
        if name == "ask" and self.agent:
            answer = self.agent.ask(args.get("question", ""))
            if answer.result is None:
                return f"could not answer: {answer.error}", True
            return f"SQL:\n{answer.sql}\n\n{format_table(answer.result)}", False
        return f"unknown tool {name!r}", True

    def handle(self, msg: dict) -> dict | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # notification, e.g. notifications/initialized
            return None
        try:
            result: Any
            if method == "initialize":
                result = {
                    "protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL_VERSION),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "groundsql", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tools()}
            elif method == "tools/call":
                params = msg.get("params", {})
                text, is_error = self.call_tool(params.get("name", ""), params.get("arguments") or {})
                result = {"content": [{"type": "text", "text": text}], "isError": is_error}
            else:
                return {"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32601, "message": f"method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": mid, "result": result}
        except Exception as e:  # never kill the stdio loop on one bad call
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}

    def serve(self, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            else:
                reply = self.handle(msg)
            if reply is not None:
                stdout.write(json.dumps(reply, default=str) + "\n")
                stdout.flush()
