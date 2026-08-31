"""Server configuration, entirely from the environment.

The server is deliberately SINGLE-SITE: one Discourse forum, one bot identity,
credentials from the environment (the same variable names the discourse-acp
harness already exports, so it can spawn us with them). The official
@discourse/mcp notions of profiles, multi-site `auth_pairs`, and a
`discourse_select_site` bootstrap are intentionally dropped -- a bot serves one
forum as one user.
"""

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    url: str                 # forum base URL, e.g. https://forum.example.com
    api_key: str             # Discourse API key for the bot account
    api_username: str        # the bot's username (Api-Username header)
    allow_writes: bool       # gate every write tool (post/like/bookmark/...)
    max_read_length: int     # truncate raw post bodies to this many chars
    default_search: str      # prefix prepended to every search query (optional)


def _flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def load() -> Config:
    url = os.environ.get("DISCOURSE_URL", "").rstrip("/")
    if not url:
        raise SystemExit("DISCOURSE_URL is required")
    try:
        max_read = int(os.environ.get("DISCOURSE_MCP_MAX_READ_LENGTH", "50000"))
    except ValueError:
        raise SystemExit("DISCOURSE_MCP_MAX_READ_LENGTH must be an integer")
    return Config(
        url=url,
        api_key=os.environ.get("DISCOURSE_API_KEY", ""),
        api_username=os.environ.get("DISCOURSE_API_USERNAME", ""),
        allow_writes=_flag("DISCOURSE_MCP_ALLOW_WRITES", False),
        max_read_length=max_read,
        default_search=os.environ.get("DISCOURSE_MCP_DEFAULT_SEARCH", "").strip(),
    )
