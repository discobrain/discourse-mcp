"""The forum tool catalog exposed over MCP.

Two kinds of tools:
  * READS (always registered): search, read topic/post, users, categories,
    the bot's own notifications, and private-message reading.
  * WRITES (registered only when DISCOURSE_MCP_ALLOW_WRITES): posting/replying,
    editing, private messages, and the ENGAGEMENT actions the official
    @discourse/mcp lacks -- like/unlike, custom-emoji react, bookmark, and
    watch/track/mute a topic.

Handlers take (client, config, args) and return a plain dict that the server
JSON-encodes into a single MCP text content block. They raise:
  * ValueError  -> bad arguments        (server -> JSON-RPC -32602)
  * RuntimeError-> Discourse/API failure (server -> result with isError:true)
Read tools PROJECT Discourse's payload to a compact field subset and truncate
raw bodies to config.max_read_length (mirroring @discourse/mcp), so the model
never drowns in the full serializer output.
"""

from dataclasses import dataclass
from typing import Callable

from . import __version__ as VERSION
from .client import TOPIC_NOTIFICATION_LEVELS, topic_is_private_message

# notification_type integers -> names (discourse app/models/notification.rb).
_NOTIF_TYPE_NAMES = {
    1: "mentioned", 2: "replied", 3: "quoted", 4: "edited", 5: "liked",
    6: "private_message", 7: "invited_to_private_message", 8: "invitee_accepted",
    9: "posted", 11: "linked", 12: "granted_badge", 15: "group_mentioned",
    16: "group_message_summary", 17: "watching_first_post", 24: "bookmark_reminder",
    25: "reaction",
}


# --- argument helpers -----------------------------------------------------

def _req_str(args: dict, key: str) -> str:
    v = args.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        raise ValueError(f"missing required argument: {key}")
    return v


def _req_int(args: dict, key: str) -> int:
    v = args.get(key)
    if v is None:
        raise ValueError(f"missing required argument: {key}")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError(f"argument {key} must be an integer")


def _opt_int(args: dict, key: str, default=None):
    v = args.get(key)
    if v is None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ValueError(f"argument {key} must be an integer")


# --- projections ----------------------------------------------------------

def _trunc(raw: str, cfg) -> tuple[str, bool]:
    raw = raw or ""
    if len(raw) > cfg.max_read_length:
        return raw[:cfg.max_read_length], True
    return raw, False


def _project_post(p: dict, cfg) -> dict:
    raw, truncated = _trunc(p.get("raw") or p.get("cooked") or "", cfg)
    return {
        "id": p.get("id"), "topic_id": p.get("topic_id"),
        "post_number": p.get("post_number"), "username": p.get("username"),
        "created_at": p.get("created_at"), "raw": raw, "truncated": truncated,
    }


def _project_topic(t: dict, cfg, limit: int, start) -> dict:
    posts = ((t.get("post_stream") or {}).get("posts")) or []
    if start:
        posts = [p for p in posts if (p.get("post_number") or 0) >= start]
    posts = posts[:limit]
    return {
        "id": t.get("id"), "title": t.get("title"), "slug": t.get("slug"),
        "category_id": t.get("category_id"), "tags": t.get("tags") or [],
        "archetype": t.get("archetype"), "posts_count": t.get("posts_count"),
        "posts": [_project_post(p, cfg) for p in posts],
    }


def _project_search(res: dict, max_results: int) -> dict:
    topics = res.get("topics") or []
    results = [{"id": t.get("id"), "slug": t.get("slug"), "title": t.get("title")}
               for t in topics[:max_results]]
    return {"results": results,
            "meta": {"total": len(topics), "has_more": len(topics) > max_results}}


def _project_user(u: dict) -> dict:
    return {
        "id": u.get("id"), "username": u.get("username"), "name": u.get("name"),
        "trust_level": u.get("trust_level"), "created_at": u.get("created_at"),
        "bio": u.get("bio_raw"), "admin": u.get("admin"), "moderator": u.get("moderator"),
    }


def _project_categories(res: dict) -> dict:
    cats = ((res.get("category_list") or {}).get("categories")) or []
    return {"categories": [
        {"id": c.get("id"), "name": c.get("name"), "slug": c.get("slug"),
         "topic_count": c.get("topic_count"),
         "description": c.get("description_text") or c.get("description")}
        for c in cats]}


def _project_notifications(res: dict) -> dict:
    out = []
    for n in res.get("notifications") or []:
        t = n.get("notification_type")
        out.append({
            "id": n.get("id"), "type": _NOTIF_TYPE_NAMES.get(t, t),
            "read": n.get("read"), "topic_id": n.get("topic_id"),
            "post_number": n.get("post_number"), "title": n.get("fancy_title"),
            "data": n.get("data"),
        })
    return {"notifications": out, "seen_notification_id": res.get("seen_notification_id")}


def _project_pm_list(res: dict) -> dict:
    topics = ((res.get("topic_list") or {}).get("topics")) or []
    return {"messages": [
        {"id": t.get("id"), "title": t.get("title"), "slug": t.get("slug"),
         "last_posted_at": t.get("last_posted_at"),
         "highest_post_number": t.get("highest_post_number")}
        for t in topics]}


# --- read handlers --------------------------------------------------------

def _t_search(client, cfg, args):
    q = _req_str(args, "query")
    if cfg.default_search:
        q = f"{cfg.default_search} {q}"
    return _project_search(client.search(q, page=_opt_int(args, "page")),
                           _opt_int(args, "max_results", 10))


def _t_read_topic(client, cfg, args):
    tid = _req_int(args, "topic_id")
    start = _opt_int(args, "start_post_number")
    return _project_topic(client.get_topic(tid, include_raw=True, post_number=start),
                          cfg, _opt_int(args, "post_limit", 5), start)


def _t_read_post(client, cfg, args):
    return _project_post(client.get_post(_req_int(args, "post_id"), include_raw=True), cfg)


def _t_get_user(client, cfg, args):
    return _project_user(client.get_user(_req_str(args, "username")))


def _t_list_categories(client, cfg, args):
    return _project_categories(client.list_categories())


def _t_list_notifications(client, cfg, args):
    flt = args.get("filter")
    if flt not in (None, "unread", "read"):
        raise ValueError("filter must be 'unread', 'read', or omitted")
    return _project_notifications(client.notifications(flt=flt, limit=_opt_int(args, "limit", 30)))


def _t_read_pm(client, cfg, args):
    tid = _req_int(args, "topic_id")
    topic = client.get_topic(tid, include_raw=True)
    if not topic_is_private_message(topic):
        raise RuntimeError(f"topic {tid} is not a private message")
    return _project_topic(topic, cfg, _opt_int(args, "post_limit", 5),
                          _opt_int(args, "start_post_number"))


def _t_list_pms(client, cfg, args):
    mailbox = args.get("mailbox", "inbox")
    if mailbox not in ("inbox", "sent", "unread", "new", "archive"):
        raise ValueError("mailbox must be one of: inbox, sent, unread, new, archive")
    return _project_pm_list(client.private_messages(
        mailbox=mailbox, page=_opt_int(args, "page"), per_page=_opt_int(args, "per_page")))


# --- write handlers -------------------------------------------------------

def _t_create_post(client, cfg, args):
    r = client.create_post(_req_int(args, "topic_id"), _req_str(args, "raw"))
    return {"id": r.get("id"), "topic_id": r.get("topic_id"),
            "post_number": r.get("post_number"), "username": r.get("username")}


def _t_create_topic(client, cfg, args):
    tags = args.get("tags")
    if tags is not None and not isinstance(tags, list):
        raise ValueError("tags must be an array of strings")
    r = client.create_topic(_req_str(args, "title"), _req_str(args, "raw"),
                            category_id=_opt_int(args, "category_id"), tags=tags)
    return {"id": r.get("id"), "topic_id": r.get("topic_id"), "post_number": r.get("post_number")}


def _t_update_post(client, cfg, args):
    pid = _req_int(args, "post_id")
    r = client.update_post(pid, _req_str(args, "raw"), edit_reason=args.get("edit_reason"))
    post = r.get("post") or r
    return {"id": post.get("id", pid), "post_number": post.get("post_number"), "updated": True}


def _t_create_pm(client, cfg, args):
    usernames = args.get("usernames") or []
    groups = args.get("group_names") or []
    if not isinstance(usernames, list) or not isinstance(groups, list):
        raise ValueError("usernames and group_names must be arrays of strings")
    recipients = list(usernames) + list(groups)
    if not recipients:
        raise ValueError("at least one recipient (usernames or group_names) is required")
    r = client.create_pm(_req_str(args, "title"), _req_str(args, "raw"), recipients)
    return {"id": r.get("id"), "topic_id": r.get("topic_id"), "post_number": r.get("post_number")}


def _t_reply_pm(client, cfg, args):
    tid = _req_int(args, "topic_id")
    topic = client.get_topic(tid, include_raw=False)
    if not topic_is_private_message(topic):
        raise RuntimeError(f"topic {tid} is not a private message")
    r = client.reply_pm(tid, _req_str(args, "raw"),
                        reply_to_post_number=_opt_int(args, "reply_to_post_number"))
    return {"id": r.get("id"), "topic_id": r.get("topic_id"), "post_number": r.get("post_number")}


def _t_like_post(client, cfg, args):
    pid = _req_int(args, "post_id")
    client.like_post(pid)
    return {"post_id": pid, "liked": True}


def _t_unlike_post(client, cfg, args):
    pid = _req_int(args, "post_id")
    client.unlike_post(pid)
    return {"post_id": pid, "liked": False}


def _t_react_post(client, cfg, args):
    pid = _req_int(args, "post_id")
    reaction = _req_str(args, "reaction")
    client.react_post(pid, reaction)
    return {"post_id": pid, "reaction": reaction, "toggled": True}


def _t_bookmark(client, cfg, args):
    pid = _opt_int(args, "post_id")
    tid = _opt_int(args, "topic_id")
    if (pid is None) == (tid is None):
        raise ValueError("provide exactly one of post_id or topic_id")
    bid, btype = (pid, "Post") if pid is not None else (tid, "Topic")
    r = client.bookmark(bid, btype, name=args.get("name"))
    return {"id": r.get("id"), "bookmarkable_id": bid, "bookmarkable_type": btype, "bookmarked": True}


def _t_delete_bookmark(client, cfg, args):
    bid = _req_int(args, "bookmark_id")
    client.delete_bookmark(bid)
    return {"bookmark_id": bid, "deleted": True}


def _t_watch_topic(client, cfg, args):
    tid = _req_int(args, "topic_id")
    level = _req_str(args, "level")
    if level not in TOPIC_NOTIFICATION_LEVELS:
        raise ValueError("level must be one of: " + ", ".join(TOPIC_NOTIFICATION_LEVELS))
    client.set_topic_notification_level(tid, TOPIC_NOTIFICATION_LEVELS[level])
    return {"topic_id": tid, "level": level}


# --- registry -------------------------------------------------------------

@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    input_schema: dict
    writes: bool
    read_only: bool
    handler: Callable

    def to_wire(self) -> dict:
        annotations = {"title": self.title, "readOnlyHint": self.read_only}
        if self.read_only:
            annotations["openWorldHint"] = True
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": annotations,
        }


def _obj(props: dict, required=()) -> dict:
    return {"type": "object", "properties": props, "required": list(required)}


_STR = {"type": "string"}
_INT = {"type": "integer"}


TOOLS: tuple[Tool, ...] = (
    # --- reads ---
    Tool("discourse_search", "Search", "Full-text search of the forum; returns matching topics (id, slug, title).",
         _obj({"query": {**_STR, "description": "search query (Discourse search syntax supported)"},
               "max_results": {**_INT, "description": "max topics to return (default 10)"},
               "page": {**_INT, "description": "1-based page for more results"}}, ["query"]),
         writes=False, read_only=True, handler=_t_search),
    Tool("discourse_read_topic", "Read Topic", "Read a topic's posts (raw markdown), oldest first from an optional start.",
         _obj({"topic_id": {**_INT, "description": "the topic id"},
               "post_limit": {**_INT, "description": "how many posts to return (default 5, max ~50)"},
               "start_post_number": {**_INT, "description": "return posts at/after this post number"}}, ["topic_id"]),
         writes=False, read_only=True, handler=_t_read_topic),
    Tool("discourse_read_post", "Read Post", "Read a single post's raw markdown and metadata by post id.",
         _obj({"post_id": {**_INT, "description": "the post id"}}, ["post_id"]),
         writes=False, read_only=True, handler=_t_read_post),
    Tool("discourse_get_user", "Get User", "A user's public profile: name, trust level, bio (About Me), staff flags.",
         _obj({"username": {**_STR, "description": "the username (no leading @)"}}, ["username"]),
         writes=False, read_only=True, handler=_t_get_user),
    Tool("discourse_list_categories", "List Categories", "List the forum's categories (id, name, slug, topic count).",
         _obj({}), writes=False, read_only=True, handler=_t_list_categories),
    Tool("discourse_list_notifications", "List My Notifications",
         "The bot's OWN notifications (mentions, replies, likes, PMs). Read-only peek; does not clear unread.",
         _obj({"filter": {**_STR, "enum": ["unread", "read"], "description": "only unread or only read; omit for all"},
               "limit": {**_INT, "description": "max notifications (default 30, max 60)"}}),
         writes=False, read_only=True, handler=_t_list_notifications),
    Tool("discourse_read_private_message", "Read Private Message", "Read a private-message topic's posts (raw). Errors if the topic is not a PM.",
         _obj({"topic_id": {**_INT, "description": "the PM topic id"},
               "post_limit": {**_INT, "description": "how many posts (default 5)"},
               "start_post_number": {**_INT, "description": "return posts at/after this post number"}}, ["topic_id"]),
         writes=False, read_only=True, handler=_t_read_pm),
    Tool("discourse_list_private_messages", "List Private Messages", "List the bot's private-message topics in a mailbox.",
         _obj({"mailbox": {**_STR, "enum": ["inbox", "sent", "unread", "new", "archive"], "description": "default inbox"},
               "page": {**_INT}, "per_page": {**_INT}}),
         writes=False, read_only=True, handler=_t_list_pms),
    # --- writes ---
    Tool("discourse_create_post", "Create Post", "Reply into a topic with raw markdown (posts as the bot).",
         _obj({"topic_id": {**_INT, "description": "topic to reply in"},
               "raw": {**_STR, "description": "post body, raw markdown"}}, ["topic_id", "raw"]),
         writes=True, read_only=False, handler=_t_create_post),
    Tool("discourse_create_topic", "Create Topic", "Start a new topic with a title and raw markdown body.",
         _obj({"title": {**_STR, "description": "topic title"},
               "raw": {**_STR, "description": "first post body, raw markdown"},
               "category_id": {**_INT, "description": "category to post in"},
               "tags": {"type": "array", "items": _STR, "description": "up to 10 tags"}}, ["title", "raw"]),
         writes=True, read_only=False, handler=_t_create_topic),
    Tool("discourse_update_post", "Update Post", "Edit an existing post's raw markdown (only the bot's own posts unless staff).",
         _obj({"post_id": {**_INT, "description": "post to edit"},
               "raw": {**_STR, "description": "new body, raw markdown"},
               "edit_reason": {**_STR, "description": "optional edit reason"}}, ["post_id", "raw"]),
         writes=True, read_only=False, handler=_t_update_post),
    Tool("discourse_create_private_message", "Create Private Message", "Start a new private message to users and/or groups.",
         _obj({"title": {**_STR, "description": "PM title"},
               "raw": {**_STR, "description": "PM body, raw markdown"},
               "usernames": {"type": "array", "items": _STR, "description": "recipient usernames"},
               "group_names": {"type": "array", "items": _STR, "description": "recipient group names"}}, ["title", "raw"]),
         writes=True, read_only=False, handler=_t_create_pm),
    Tool("discourse_reply_private_message", "Reply Private Message", "Reply into an existing private-message topic.",
         _obj({"topic_id": {**_INT, "description": "the PM topic id"},
               "raw": {**_STR, "description": "reply body, raw markdown"},
               "reply_to_post_number": {**_INT, "description": "post number being replied to"}}, ["topic_id", "raw"]),
         writes=True, read_only=False, handler=_t_reply_pm),
    Tool("discourse_like_post", "Like Post", "Like a post (post_action 'like').",
         _obj({"post_id": {**_INT, "description": "post to like"}}, ["post_id"]),
         writes=True, read_only=False, handler=_t_like_post),
    Tool("discourse_unlike_post", "Unlike Post", "Remove the bot's like from a post.",
         _obj({"post_id": {**_INT, "description": "post to unlike"}}, ["post_id"]),
         writes=True, read_only=False, handler=_t_unlike_post),
    Tool("discourse_react_post", "React to Post", "Toggle a custom emoji reaction on a post (requires the discourse-reactions plugin).",
         _obj({"post_id": {**_INT, "description": "post to react to"},
               "reaction": {**_STR, "description": "emoji name, e.g. heart, +1, tada"}}, ["post_id", "reaction"]),
         writes=True, read_only=False, handler=_t_react_post),
    Tool("discourse_bookmark", "Bookmark", "Bookmark a post OR a topic (exactly one of post_id/topic_id).",
         _obj({"post_id": {**_INT, "description": "post to bookmark"},
               "topic_id": {**_INT, "description": "topic to bookmark"},
               "name": {**_STR, "description": "optional bookmark label"}}),
         writes=True, read_only=False, handler=_t_bookmark),
    Tool("discourse_delete_bookmark", "Delete Bookmark", "Delete a bookmark by its bookmark id.",
         _obj({"bookmark_id": {**_INT, "description": "the bookmark id"}}, ["bookmark_id"]),
         writes=True, read_only=False, handler=_t_delete_bookmark),
    Tool("discourse_watch_topic", "Watch/Track/Mute Topic",
         "Set the bot's notification level for a topic: muted, regular, tracking, or watching (the 'join a channel' analog).",
         _obj({"topic_id": {**_INT, "description": "the topic id"},
               "level": {**_STR, "enum": ["muted", "regular", "tracking", "watching"], "description": "notification level"}},
              ["topic_id", "level"]),
         writes=True, read_only=False, handler=_t_watch_topic),
)

_BY_NAME = {t.name: t for t in TOOLS}


def get(name: str) -> Tool | None:
    return _BY_NAME.get(name)


def list_tools(allow_writes: bool) -> list[dict]:
    """Tool wire list for tools/list. Write tools are hidden when writes are off
    (mirrors @discourse/mcp's writes_enabled availability gate)."""
    return [t.to_wire() for t in TOOLS if allow_writes or not t.writes]
