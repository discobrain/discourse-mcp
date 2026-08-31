"""`discourse-mcp selftest`: prove the MCP wire + tool dispatch end to end with
zero external dependencies. Drives the real MCPServer.dispatch() with canned
JSON-RPC messages and a fake Discourse client that records calls and returns
fixture payloads. No stdio subprocess, no network, no keys.
"""

import io
import json

from .config import Config
from .server import MCPServer, INVALID_PARAMS, METHOD_NOT_FOUND


class _FakeDiscourse:
    """Records write calls; returns minimal fixtures for reads."""

    def __init__(self):
        self.calls: list[tuple] = []

    # reads
    def search(self, query, page=None):
        self.calls.append(("search", query, page))
        return {"topics": [{"id": 1, "slug": "hello-world", "title": "Hello world"}]}

    def get_topic(self, topic_id, include_raw=True, post_number=None):
        self.calls.append(("get_topic", topic_id))
        archetype = "private_message" if topic_id == 999 else "regular"
        return {"id": topic_id, "title": "T", "slug": "t", "category_id": 2, "tags": [],
                "archetype": archetype, "posts_count": 1,
                "post_stream": {"posts": [{"id": 10, "post_number": 1, "username": "alice",
                                           "created_at": "2026-01-01", "raw": "hello"}]}}

    def get_post(self, post_id, include_raw=True):
        self.calls.append(("get_post", post_id))
        return {"id": post_id, "topic_id": 1, "post_number": 3, "username": "bob",
                "created_at": "2026-01-02", "raw": "a post body"}

    def get_user(self, username):
        self.calls.append(("get_user", username))
        return {"id": 5, "username": username, "name": "Alice", "trust_level": 2,
                "bio_raw": "hi", "admin": False, "moderator": False}

    def list_categories(self):
        self.calls.append(("list_categories",))
        return {"category_list": {"categories": [{"id": 1, "name": "General", "slug": "general",
                                                  "topic_count": 3, "description_text": "d"}]}}

    def notifications(self, flt=None, limit=30):
        self.calls.append(("notifications", flt, limit))
        return {"notifications": [{"id": 42, "notification_type": 1, "read": False,
                                   "topic_id": 1, "post_number": 2, "fancy_title": "T", "data": {}}],
                "seen_notification_id": 40}

    def private_messages(self, mailbox="inbox", username=None, page=None, per_page=None):
        self.calls.append(("private_messages", mailbox))
        return {"topic_list": {"topics": [{"id": 999, "title": "PM", "slug": "pm",
                                           "last_posted_at": "x", "highest_post_number": 1}]}}

    # writes
    def create_post(self, topic_id, raw):
        self.calls.append(("create_post", topic_id, raw))
        return {"id": 100, "topic_id": topic_id, "post_number": 2, "username": "bot"}

    def create_topic(self, title, raw, category_id=None, tags=None):
        self.calls.append(("create_topic", title, category_id, tags))
        return {"id": 101, "topic_id": 55, "post_number": 1}

    def update_post(self, post_id, raw, edit_reason=None):
        self.calls.append(("update_post", post_id, edit_reason))
        return {"post": {"id": post_id, "post_number": 4}}

    def create_pm(self, title, raw, recipients):
        self.calls.append(("create_pm", title, recipients))
        return {"id": 102, "topic_id": 999, "post_number": 1}

    def reply_pm(self, topic_id, raw, reply_to_post_number=None):
        self.calls.append(("reply_pm", topic_id, reply_to_post_number))
        return {"id": 103, "topic_id": topic_id, "post_number": 2}

    def like_post(self, post_id):
        self.calls.append(("like_post", post_id))
        return {}

    def unlike_post(self, post_id):
        self.calls.append(("unlike_post", post_id))
        return {}

    def react_post(self, post_id, reaction):
        self.calls.append(("react_post", post_id, reaction))
        return {}

    def bookmark(self, bookmarkable_id, bookmarkable_type, name=None):
        self.calls.append(("bookmark", bookmarkable_id, bookmarkable_type))
        return {"id": 201}

    def delete_bookmark(self, bookmark_id):
        self.calls.append(("delete_bookmark", bookmark_id))
        return {}

    def set_topic_notification_level(self, topic_id, level):
        self.calls.append(("set_topic_notification_level", topic_id, level))
        return {}


def _cfg(allow_writes: bool) -> Config:
    return Config(url="http://forum.test", api_key="k", api_username="bot",
                  allow_writes=allow_writes, max_read_length=4, default_search="")


def _server(fake, allow_writes: bool):
    return MCPServer(fake, _cfg(allow_writes), out=io.StringIO())


def _send(server, msg: dict) -> list[dict]:
    server._out.seek(0)
    server._out.truncate()
    server.dispatch(msg)
    text = server._out.getvalue().strip()
    return [json.loads(line) for line in text.splitlines() if line]


def run() -> int:
    ok = True

    def check(cond, label):
        nonlocal ok
        print(f"[{'PASS' if cond else 'FAIL'}] {label}")
        ok = ok and bool(cond)

    fake = _FakeDiscourse()
    srv = _server(fake, allow_writes=True)

    # initialize
    out = _send(srv, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                      "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "t", "version": "1"}}})
    init = out[0]["result"] if out and "result" in out[0] else {}
    check(init.get("protocolVersion") == "2025-06-18"
          and "tools" in init.get("capabilities", {})
          and init.get("serverInfo", {}).get("name") == "discourse-mcp",
          "initialize returns protocolVersion + tools capability + serverInfo")

    # protocol negotiation fallback for an unknown version
    out = _send(srv, {"jsonrpc": "2.0", "id": 2, "method": "initialize",
                      "params": {"protocolVersion": "1999-01-01"}})
    check(out[0]["result"]["protocolVersion"] == "2025-06-18",
          "unknown protocolVersion falls back to latest")

    # notifications/initialized -> no reply
    out = _send(srv, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    check(out == [], "notifications/initialized produces no response")

    # ping
    out = _send(srv, {"jsonrpc": "2.0", "id": 3, "method": "ping"})
    check(out[0].get("result") == {}, "ping returns empty result")

    # tools/list (writes on) -> read + write tools present
    out = _send(srv, {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})
    names = [t["name"] for t in out[0]["result"]["tools"]]
    check("discourse_search" in names and "discourse_read_topic" in names, "tools/list has core read tools")
    check("discourse_like_post" in names and "discourse_watch_topic" in names
          and "discourse_bookmark" in names and "discourse_create_post" in names,
          "tools/list has the write + engagement tools")
    check(all("inputSchema" in t and t["inputSchema"]["type"] == "object"
              for t in out[0]["result"]["tools"]), "every tool has an object inputSchema")

    # tools/call read: read_topic
    out = _send(srv, {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                      "params": {"name": "discourse_read_topic", "arguments": {"topic_id": 1}}})
    res = out[0]["result"]
    payload = json.loads(res["content"][0]["text"])
    check(not res.get("isError") and payload["id"] == 1 and payload["posts"][0]["username"] == "alice",
          "tools/call discourse_read_topic returns projected topic")
    check(payload["posts"][0]["raw"] == "hell" and payload["posts"][0]["truncated"] is True,
          "raw is truncated to max_read_length (4)")

    # tools/call write: like_post -> client called
    out = _send(srv, {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                      "params": {"name": "discourse_like_post", "arguments": {"post_id": 77}}})
    check(not out[0]["result"].get("isError") and ("like_post", 77) in fake.calls,
          "tools/call discourse_like_post calls the client")

    # tools/call write: watch_topic maps level name -> int 3
    _send(srv, {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "discourse_watch_topic",
                           "arguments": {"topic_id": 5, "level": "watching"}}})
    check(("set_topic_notification_level", 5, 3) in fake.calls,
          "discourse_watch_topic maps 'watching' -> level 3")

    # bad args -> -32602
    out = _send(srv, {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                      "params": {"name": "discourse_read_topic", "arguments": {}}})
    check(out[0].get("error", {}).get("code") == INVALID_PARAMS, "missing required arg -> -32602")

    # unknown tool -> -32601
    out = _send(srv, {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                      "params": {"name": "discourse_nope", "arguments": {}}})
    check(out[0].get("error", {}).get("code") == METHOD_NOT_FOUND, "unknown tool -> -32601")

    # reply to a non-PM topic -> isError tool result (business error)
    out = _send(srv, {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                      "params": {"name": "discourse_read_private_message", "arguments": {"topic_id": 1}}})
    check(out[0]["result"].get("isError") is True, "reading a non-PM as PM -> isError result")

    # read-only server hides + refuses writes
    ro = _server(_FakeDiscourse(), allow_writes=False)
    out = _send(ro, {"jsonrpc": "2.0", "id": 11, "method": "tools/list", "params": {}})
    ro_names = [t["name"] for t in out[0]["result"]["tools"]]
    check("discourse_search" in ro_names and "discourse_create_post" not in ro_names,
          "read-only tools/list hides write tools")
    out = _send(ro, {"jsonrpc": "2.0", "id": 12, "method": "tools/call",
                     "params": {"name": "discourse_create_post",
                                "arguments": {"topic_id": 1, "raw": "x"}}})
    check(out[0]["result"].get("isError") is True, "read-only server refuses a write tool call")

    print("selftest: PASS" if ok else "selftest: FAIL")
    return 0 if ok else 1
