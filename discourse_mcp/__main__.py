"""discourse-mcp -- a Python (stdlib) MCP stdio server for one Discourse forum.

  discourse-mcp            run the MCP server on stdio (default)
  discourse-mcp run        same
  discourse-mcp selftest   drive initialize + tools/list + tools/call against a
                           fake client (no network, no keys, no forum)
  discourse-mcp tools      print the full tool catalog as JSON and exit

Credentials come from the environment: DISCOURSE_URL, DISCOURSE_API_KEY,
DISCOURSE_API_USERNAME. Writes are gated by DISCOURSE_MCP_ALLOW_WRITES.
"""

import json
import sys

from . import config, tools
from .client import Discourse
from .server import MCPServer


def _run() -> int:
    cfg = config.load()
    client = Discourse(cfg.url, cfg.api_key, cfg.api_username)
    return MCPServer(client, cfg).run()


def _cmd_tools() -> int:
    print(json.dumps(tools.list_tools(allow_writes=True), indent=2))
    return 0


def main() -> int:
    argv = sys.argv[1:]
    cmd = argv[0] if argv else "run"
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if cmd == "tools":
        return _cmd_tools()
    if cmd == "selftest":
        from ._selftest import run as selftest_run
        return selftest_run()
    if cmd != "run":
        print(f"unknown command: {cmd}", file=sys.stderr)
        return 2
    return _run()


if __name__ == "__main__":
    raise SystemExit(main())
