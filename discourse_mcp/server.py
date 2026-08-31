"""Minimal MCP stdio server: JSON-RPC 2.0, newline-delimited (NDJSON), stdlib only.

Implements exactly the surface an agent's MCP client needs -- initialize,
notifications/initialized, tools/list, tools/call, ping -- per the MCP stdio
transport spec (protocolVersion 2025-06-18): one JSON object per line, no
Content-Length framing, and stdout carries ONLY protocol messages (all logging
goes to stderr, or the client's parser breaks).
"""

import json
import sys

from . import tools

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL = "2025-06-18"
MAX_LINE = 10_000_000  # reject absurd lines (OOM guard)

# JSON-RPC 2.0 error codes (MCP schema constants).
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class MCPServer:
    def __init__(self, client, config, out=None):
        self.client = client
        self.config = config
        self._out = out if out is not None else sys.stdout

    def log(self, msg: str) -> None:
        sys.stderr.write(f"discourse-mcp: {msg}\n")
        sys.stderr.flush()

    def _send(self, obj: dict) -> None:
        self._out.write(json.dumps(obj) + "\n")
        self._out.flush()

    def _result(self, mid, result) -> None:
        self._send({"jsonrpc": "2.0", "id": mid, "result": result})

    def _error(self, mid, code: int, message: str, data=None) -> None:
        err = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        self._send({"jsonrpc": "2.0", "id": mid, "error": err})

    def run(self) -> int:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            if len(line) > MAX_LINE:
                self._error(None, PARSE_ERROR, "message too large")
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self._error(None, PARSE_ERROR, "invalid JSON")
                continue
            self.dispatch(msg)
        return 0

    def dispatch(self, msg) -> None:
        """Route one parsed message. Notifications (no id) never get a response."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            mid = msg.get("id") if isinstance(msg, dict) else None
            self._error(mid, INVALID_REQUEST, "not a JSON-RPC 2.0 message")
            return
        method = msg.get("method")
        mid = msg.get("id")
        is_notification = mid is None
        if method is None:
            return  # a response to us; we send no server->client requests
        if method.startswith("notifications/"):
            return  # client notification (e.g. initialized): operate, no reply
        try:
            if method == "initialize":
                self._result(mid, self._initialize(msg.get("params") or {}))
            elif method == "ping":
                self._result(mid, {})
            elif method == "tools/list":
                self._result(mid, {"tools": tools.list_tools(self.config.allow_writes)})
            elif method == "tools/call":
                self._tools_call(mid, msg.get("params") or {})
            elif is_notification:
                return
            else:
                self._error(mid, METHOD_NOT_FOUND, f"unknown method: {method}")
        except Exception as e:  # one bad message must never kill the loop
            self.log(f"internal error handling {method}: {e}")
            if not is_notification:
                self._error(mid, INTERNAL_ERROR, str(e))

    def _initialize(self, params: dict) -> dict:
        requested = params.get("protocolVersion")
        version = requested if requested in PROTOCOL_VERSIONS else DEFAULT_PROTOCOL
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "discourse-mcp", "version": tools.VERSION},
            "instructions": "Tools to read and act on a Discourse forum via its REST API.",
        }

    def _tools_call(self, mid, params: dict) -> None:
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = tools.get(name)
        if tool is None:
            self._error(mid, METHOD_NOT_FOUND, f"unknown tool: {name}")
            return
        if tool.writes and not self.config.allow_writes:
            self._result(mid, text_result(
                f"tool '{name}' is a write action, but this server is read-only "
                "(set DISCOURSE_MCP_ALLOW_WRITES=1 to enable)", is_error=True))
            return
        try:
            data = tool.handler(self.client, self.config, args)
        except ValueError as e:            # bad arguments -> protocol error
            self._error(mid, INVALID_PARAMS, str(e))
            return
        except RuntimeError as e:          # Discourse/API failure -> tool error
            self._result(mid, text_result(str(e), is_error=True))
            return
        self._result(mid, text_result(json.dumps(data)))


def text_result(text: str, is_error: bool = False) -> dict:
    r = {"content": [{"type": "text", "text": text}]}
    if is_error:
        r["isError"] = True
    return r
