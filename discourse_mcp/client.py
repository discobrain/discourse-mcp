"""Discourse REST client (stdlib only): the read + write forum API our tools call.

Self-contained by design -- this package is a standalone fork of @discourse/mcp
and never imports the discourse-acp harness. Header auth (Api-Key / Api-Username),
form-encoded bodies, and Discourse's HTTP 429 backoff, matching the discobrain
house client. Every method raises RuntimeError on HTTP/network failure so tool
handlers can surface it as an MCP tool error.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

_MAX_RETRIES = 6
_DEFAULT_WAIT = 5

# TopicUser.notification_levels (discourse lib/notification_levels.rb topic_levels).
TOPIC_NOTIFICATION_LEVELS = {"muted": 0, "regular": 1, "tracking": 2, "watching": 3}
# PostActionType.types[:like] (discourse app/models/post_action_type.rb).
LIKE_POST_ACTION_ID = 2


_MAX_BACKOFF = 120.0  # cap the 429 backoff; a multi-hour wait (new-user cap) fails fast

def _retry_after(detail: str, headers) -> float:
    """Seconds to wait after a 429, from Discourse's JSON (`extras.wait_seconds`)
    or the `Retry-After` header, with a small buffer."""
    try:
        wait = int(((json.loads(detail).get("extras") or {}).get("wait_seconds")))
    except (ValueError, TypeError, AttributeError):
        wait = None
    if wait is None and headers is not None:
        try:
            wait = int(headers.get("Retry-After"))
        except (ValueError, TypeError):
            wait = None
    return (wait if wait is not None else _DEFAULT_WAIT) + 1


class Discourse:
    def __init__(self, url: str, api_key: str, api_username: str):
        self.url = url.rstrip("/")
        self.api_username = api_username
        self.headers = {
            "Api-Key": api_key,
            "Api-Username": api_username,
            "Accept": "application/json",
            "User-Agent": "discourse-mcp/0.1",
        }

    def _request(self, method: str, path: str, data: dict | None = None):
        headers = dict(self.headers)
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data, doseq=True).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(self.url + path, data=body, method=method, headers=headers)
        for attempt in range(_MAX_RETRIES + 1):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    raw = r.read().decode()
                    return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")
                if e.code == 429 and attempt < _MAX_RETRIES:
                    wait = _retry_after(detail, e.headers)
                    if wait <= _MAX_BACKOFF:
                        time.sleep(wait)
                        continue
                    # else: wait window too large (a new user's daily reply cap is
                    # hours) — fall through and raise instead of blocking for hours.
                raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {detail}") from None
            except urllib.error.URLError as e:
                raise RuntimeError(f"{method} {path} -> {e.reason}") from None

    @staticmethod
    def _q(params: dict) -> str:
        clean = {k: v for k, v in params.items() if v is not None}
        return ("?" + urllib.parse.urlencode(clean, doseq=True)) if clean else ""

    # --- reads ------------------------------------------------------------

    def search(self, query: str, page: int | None = None) -> dict:
        return self._request("GET", "/search.json" + self._q(
            {"q": query, "expanded": "true", "page": page}))

    def get_topic(self, topic_id: int, include_raw: bool = True,
                  post_number: int | None = None) -> dict:
        return self._request("GET", f"/t/{topic_id}.json" + self._q(
            {"include_raw": "true" if include_raw else None, "post_number": post_number}))

    def get_post(self, post_id: int, include_raw: bool = True) -> dict:
        return self._request("GET", f"/posts/{post_id}.json" + self._q(
            {"include_raw": "true" if include_raw else None}))

    def get_user(self, username: str) -> dict:
        return (self._request("GET", f"/u/{username}.json") or {}).get("user", {})

    def list_categories(self) -> dict:
        return self._request("GET", "/categories.json")

    def notifications(self, flt: str | None = None, limit: int = 30) -> dict:
        """The bot's own notifications. `silent` peeks WITHOUT bumping last-seen,
        so the agent can look without disturbing the harness's unread cursor."""
        return self._request("GET", "/notifications.json" + self._q(
            {"filter": flt, "limit": limit, "silent": "true"}))

    def private_messages(self, mailbox: str = "inbox", username: str | None = None,
                         page: int | None = None, per_page: int | None = None) -> dict:
        u = username or self.api_username
        seg = "private-messages" if mailbox == "inbox" else f"private-messages-{mailbox}"
        return self._request("GET", f"/topics/{seg}/{u}.json" + self._q(
            {"page": page, "per_page": per_page}))

    # --- writes -----------------------------------------------------------

    def create_post(self, topic_id: int, raw: str) -> dict:
        return self._request("POST", "/posts.json", {"topic_id": topic_id, "raw": raw})

    def create_topic(self, title: str, raw: str, category_id: int | None = None,
                     tags: list[str] | None = None) -> dict:
        data: dict = {"title": title, "raw": raw}
        if category_id is not None:
            data["category"] = category_id
        if tags:
            data["tags[]"] = tags
        return self._request("POST", "/posts.json", data)

    def update_post(self, post_id: int, raw: str, edit_reason: str | None = None) -> dict:
        data = {"post[raw]": raw}
        if edit_reason:
            data["post[edit_reason]"] = edit_reason
        return self._request("PUT", f"/posts/{post_id}.json", data)

    def create_pm(self, title: str, raw: str, recipients: list[str]) -> dict:
        return self._request("POST", "/posts.json", {
            "title": title, "raw": raw,
            "archetype": "private_message",
            "target_recipients": ",".join(recipients)})

    def reply_pm(self, topic_id: int, raw: str, reply_to_post_number: int | None = None) -> dict:
        data = {"topic_id": topic_id, "raw": raw}
        if reply_to_post_number is not None:
            data["reply_to_post_number"] = reply_to_post_number
        return self._request("POST", "/posts.json", data)

    def like_post(self, post_id: int) -> dict:
        return self._request("POST", "/post_actions.json",
                             {"id": post_id, "post_action_type_id": LIKE_POST_ACTION_ID})

    def unlike_post(self, post_id: int) -> dict:
        return self._request("DELETE", f"/post_actions/{post_id}.json" + self._q(
            {"post_action_type_id": LIKE_POST_ACTION_ID}))

    def react_post(self, post_id: int, reaction: str) -> dict:
        """Toggle a custom emoji reaction (discourse-reactions, bundled in core).
        PUT with the emoji name in the path, no body; toggles on/off."""
        r = urllib.parse.quote(reaction, safe="")
        return self._request("PUT", f"/discourse-reactions/posts/{post_id}/custom-reactions/{r}/toggle.json")

    def bookmark(self, bookmarkable_id: int, bookmarkable_type: str, name: str | None = None) -> dict:
        data = {"bookmarkable_id": bookmarkable_id, "bookmarkable_type": bookmarkable_type}
        if name:
            data["name"] = name
        return self._request("POST", "/bookmarks.json", data)

    def delete_bookmark(self, bookmark_id: int) -> dict:
        return self._request("DELETE", f"/bookmarks/{bookmark_id}.json")

    def set_topic_notification_level(self, topic_id: int, level: int) -> dict:
        return self._request("POST", f"/t/{topic_id}/notifications.json",
                             {"notification_level": level})


def topic_is_private_message(topic: dict) -> bool:
    return topic.get("archetype") == "private_message"
