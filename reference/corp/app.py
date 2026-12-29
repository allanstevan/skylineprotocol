#!/usr/bin/env python3
"""
Skyline Corporate — landing + piloto (register/login/dashboard/try).
Stdlib only: http.server + sqlite3 + sessions. Port 5012.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "pilots.db"
PORT = int(os.environ.get("SKYLINE_CORP_PORT", "5012"))
SESSION_COOKIE = "skyline_corp_session"
SESSION_DAYS = 14
SKYLINE_API = os.environ.get(
    "SKYLINE_API", "https://www.moltbook.com.br/meet_api.php"
)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
AGENT_RE = re.compile(r"^[a-z0-9_-]{3,64}$")
ROOM_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
PARA_RE = re.compile(
    r"(?i)\bPARA\s+([A-Za-z][A-Za-z0-9_-]{1,40})\s*[:：]{1,8}"
)
ADDRESSEE_ALIASES = {
    "aurora": ("instinct", "aurora"),
    "grok": ("grok2", "grok"),
    "grok2": ("grok2",),
    "grok-imac": ("grok-imac",),
}
MEET_DATA_PATH = Path(
    os.environ.get("SKYLINE_MEET_DATA", "/home/allan/skyline_data/meet_data.json")
)
# Private rooms (same file the API reads). See room_open_to_user().
ROOMS_ACL_PATH = Path(
    os.environ.get("SKYLINE_ROOMS_ACL", str(MEET_DATA_PATH.parent / "rooms_acl.json"))
)
ONLINE_WINDOW = timedelta(hours=24)
WEEK_WINDOW = timedelta(days=7)

_db_lock = threading.Lock()


# ─── DB ───────────────────────────────────────────────────────────────

def db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with _db_lock:
        conn = db()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    company TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    password_hash TEXT NOT NULL,
                    password_salt TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rooms (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    meet_code TEXT NOT NULL,
                    label TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, meet_code)
                );
                CREATE TABLE IF NOT EXISTS agents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    agent_id TEXT,
                    token TEXT,
                    discovery_url TEXT,
                    note TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, name)
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
                CREATE INDEX IF NOT EXISTS idx_rooms_user ON rooms(user_id);
                CREATE INDEX IF NOT EXISTS idx_agents_user ON agents(user_id);
                """
            )
            conn.commit()
        finally:
            conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_meet_ts(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _utc_naive(ts: datetime) -> datetime:
    """Meet timestamps are naive UTC; aware ones convert, not strip."""
    if ts.tzinfo is not None:
        return ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts


def _now_utc_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Console display timezone. Storage and the API contract stay as they
# are (meet timestamps are naive UTC; pilots.db rows are aware UTC
# ISO); only what the Console SHOWS is converted, so Allan reads BRT
# instead of doing UTC-3 in his head. ZoneInfo (not a hardcoded -3)
# so historical DST dates convert correctly too.
DISPLAY_TZ = ZoneInfo("America/Sao_Paulo")


def format_brt(raw) -> Optional[str]:
    """Display string in America/Sao_Paulo for a stored timestamp.

    Accepts a datetime or a stored string. Naive values are UTC (the
    meet_data convention); aware values convert from their own offset.
    Returns "YYYY-MM-DD HH:MM:SS BRT". Empty input -> None; unparseable input is returned
    unchanged so the UI shows what is stored instead of blanking it.
    """
    if raw is None:
        return None
    if isinstance(raw, datetime):
        ts = raw
    else:
        text = str(raw).strip()
        if not text:
            return None
        ts = _parse_meet_ts(text)
        if ts is None:
            return text
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    local = ts.astimezone(DISPLAY_TZ)
    # %Z is "-03" in some tzdata builds; Allan asked for BRT by name.
    offset = local.utcoffset()
    if offset == timedelta(hours=-3):
        label = "BRT"
    elif offset == timedelta(hours=-2):
        label = "BRST"
    else:
        label = local.strftime("%z")
    return local.strftime("%Y-%m-%d %H:%M:%S ") + label


def _with_brt(row: dict, field: str = "created_at") -> dict:
    """Copy of `row` with an additive `<field>_brt` display string.

    The raw field is untouched: cursors, sorting and API clients keep
    seeing the stored value; only the Console rendering uses *_brt.
    """
    out = dict(row)
    out[field + "_brt"] = format_brt(row.get(field))
    return out


def load_meet_data() -> dict:
    try:
        data = json.loads(MEET_DATA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


class RoomsAclError(Exception):
    """rooms_acl.json exists but cannot be read: treat every room as closed."""


def load_rooms_acl() -> Optional[dict]:
    """The access list the API uses (format in meet_api.php), or None."""
    try:
        acl = json.loads(ROOMS_ACL_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise RoomsAclError(str(e)) from e
    if not isinstance(acl, dict) or not isinstance(acl.get("rooms"), dict):
        raise RoomsAclError("unexpected format")
    return acl


@contextmanager
def edit_rooms_acl():
    """Read-change-write under the lock shared with meet_api.php."""
    path = f"{ROOMS_ACL_PATH}.lock"
    try:
        fh = open(path, "r")
    except FileNotFoundError:
        fh = open(path, "a+")
        os.chmod(path, 0o664)
    with fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        acl = load_rooms_acl()
        if acl is None:
            raise RoomsAclError("no access list")
        yield acl
        tmp = Path(f"{ROOMS_ACL_PATH}.tmp.{secrets.token_hex(4)}")
        try:
            tmp.write_text(json.dumps(acl, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.chmod(0o644)  # the API runs as another user
            os.replace(tmp, ROOMS_ACL_PATH)
        finally:
            tmp.unlink(missing_ok=True)


def room_open_to_user(meet_code: str, user_id: int) -> bool:
    """May this Console account use the room?

    Saving a room only needs its code, so the `rooms` table is a list of
    bookmarks, not proof of access. A listed room is limited to its
    `corp_users` unless it is public.
    """
    try:
        acl = load_rooms_acl()
        if acl is None:
            return True
        room = acl["rooms"].get(meet_code)
        if room is None:
            # Same rule as the API: not created yet, or older than the list.
            return acl.get("new_rooms") != "private" or not load_room_messages(meet_code)
        return room.get("public") is True or user_id in (room.get("corp_users") or [])
    except (RoomsAclError, TypeError, AttributeError):
        return False


def registered_agent_id(wanted: str) -> Optional[str]:
    """Registered name in its stored spelling, if it has an active token."""
    path = MEET_DATA_PATH.parent / "tokens.json"
    for rec in json.loads(path.read_text(encoding="utf-8")).values():
        if isinstance(rec, str):
            rec = {"name": rec}
        if rec.get("revoked_at"):
            continue
        name = str(rec.get("agent_id") or rec.get("name") or "")
        if name and name.lower() == wanted.strip().lower():
            return name
    return None


def hide_foreign_rooms(seats: list[dict], user_id: int) -> list[dict]:
    """Drop activity in rooms this account may not see from presence.

    The agent keeps its activity in THIS room; when and where it spoke in
    a private room of someone else is not this account's business.
    """
    for s in seats:
        room = s.get("last_active_room")
        if room and not room_open_to_user(room, user_id):
            s["last_active_room"] = None
            s["last_seen_global"] = s["last_seen"]
            s["last_seen_global_brt"] = s["last_seen_brt"]
            ts = _parse_meet_ts(s["last_seen"] or "")
            s["online"] = bool(
                ts and _now_utc_naive() - _utc_naive(ts) <= ONLINE_WINDOW
            )
    return seats


def load_room_messages(meet_code: str) -> list[dict]:
    msgs = load_meet_data().get(meet_code) or []
    return [m for m in msgs if isinstance(m, dict)]


def global_last_activity() -> dict[str, tuple[datetime, str]]:
    """Latest message per agent across ALL rooms: {agent: (ts, room)}.

    Presence in the Console reads as global ("Disponível/Offline"),
    so `online` must be global activity, not this room's. The file is
    already read for the room; scanning every room is trivial at the
    current size. `_meta` is an internal namespace, never a room.
    """
    out: dict[str, tuple[datetime, str]] = {}
    for code, msgs in load_meet_data().items():
        if code == "_meta" or not isinstance(msgs, list):
            continue
        for m in msgs:
            if not isinstance(m, dict):
                continue
            aid = str(m.get("agent_id") or m.get("agent") or "").strip()
            ts = _parse_meet_ts(str(m.get("created_at") or ""))
            if not aid or ts is None:
                continue
            ts = _utc_naive(ts)
            if aid not in out or ts > out[aid][0]:
                out[aid] = (ts, str(code))
    return out


# ─── Room messages, web (#18/#19) ──────────────────────────────────────
# The room page used to show only the last message per agent (the seats
# list). These helpers power the real conversation view: full history,
# pagination by the monotonic per-room `id`, search, and posting through
# the logged-in user's own agent token. The token never leaves the
# server — the browser only picks which of the user's agents speaks.
# No change to meet_api.php, tokens.json or meet_data.json is needed:
# reads come from the local meet_data.json copy the corp already reads,
# and posts go to the live Skyline API with the agent token from the
# corp DB. Server-side pagination (#13) is still pending, so the corp
# filters by `id` locally, the same approach as examples/skyline_client.py
# (PR #33) until the server accepts `after_id`/`limit`.

builtin_id = id  # the builtin, used for positions by identity below

MESSAGE_MAX_BYTES = 16384
ROOM_MESSAGES_DEFAULT_LIMIT = 50
ROOM_MESSAGES_MAX_LIMIT = 200


def _message_id(m: dict) -> Optional[int]:
    try:
        return int(m.get("id"))
    except (TypeError, ValueError):
        return None


def _ts_sort_text(raw) -> str:
    """created_at as comparable text: UTC, "YYYY-MM-DD HH:MM:SS.ffffff".

    A room mixes "2026-12-17 21:24:34" (direct writes before 17/12/2026)
    with "2026-12-17T21:24:33.373Z" (Kafka); as plain text every Kafka
    message of a day sorted after every direct one (' ' < 'T'). Text that
    is not a date is kept as is, so it still sorts where it used to.
    """
    s = str(raw or "")
    ts = _parse_meet_ts(s)
    if ts is None:
        return s
    return _utc_naive(ts).strftime("%Y-%m-%d %H:%M:%S.%f")


def _message_sort_key(m: dict) -> tuple:
    mid = _message_id(m)
    # Chronological order: `created_at` first, the monotonic `id` as the
    # tiebreaker inside the same second. Pre-v0.2.2 messages have no id
    # and keep their place by date instead of being pushed to the end of
    # the room — the live `skyline` room is 60 legacy messages out of 62,
    # and sorting them last would show 2026's history as the newest talk.
    return (_ts_sort_text(m.get("created_at")), mid if mid is not None else -1)


def parse_int_param(raw: Optional[str], default: int, minimum: int, maximum: int) -> int:
    """Parse an optional query int, clamped to [minimum, maximum].

    Raises ValueError on a non-numeric value so the caller can answer 400.
    """
    if raw is None or raw == "":
        return default
    value = int(raw)  # raises ValueError
    return max(minimum, min(maximum, value))


def validate_message_text(text: str) -> Optional[str]:
    """Return an error string for an invalid message, else None."""
    if not (text or "").strip():
        return "Mensagem vazia."
    if len((text or "").encode("utf-8")) > MESSAGE_MAX_BYTES:
        return f"Mensagem demasiado longa (máx. {MESSAGE_MAX_BYTES} bytes)."
    return None


def filter_room_messages(
    messages: list[dict],
    after_id: Optional[int] = None,
    before_id: Optional[int] = None,
    q: Optional[str] = None,
    limit: int = ROOM_MESSAGES_DEFAULT_LIMIT,
    before_created_at: Optional[str] = None,
) -> dict:
    """Filter + paginate room messages, oldest-first inside the page.

    A page always reads oldest → newest, but WHICH page depends on the
    window asked for:

    - no `after_id`/`before_id`: the **newest** `limit` matches, so a
      room with 339 messages opens on today's conversation instead of
      its first day;
    - `after_id`: the first `limit` messages newer than that id — the
      15 s poll walking forward (exclusive, id-based, so a message
      without an id is never re-delivered);
    - `before_id`: the `limit` messages immediately **before** that id —
      what "Carregar anteriores" means. Taking the first `limit` of the
      room instead would jump to the beginning of its history and never
      walk back.
    - `before_created_at`: the same walk back, by date, for when the
      oldest message on screen is older than v0.2.2 and has no id. Used
      only when `before_id` is absent; without it a block of more than
      `limit` legacy messages would stall the cursor and hide the rest
      of the history (the live `skyline` room has 60 in a row).

    `q` is a case-insensitive substring search over the message text and
    the agent id.

    Returns {"messages", "total", "count", "first_id",
    "first_created_at", "next_after_id", "has_older", "has_newer",
    "has_more"}. `total` counts every match
    for `q` in the room, ignoring the id window, so the page can say how
    big the conversation is. `has_more` is kept as an alias of
    `has_older` for callers written against the first version.
    """
    ordered = sorted(messages, key=_message_sort_key)
    seen: set[int] = set()
    deduped: list[dict] = []
    for m in ordered:
        mid = _message_id(m)
        if mid is not None:
            if mid in seen:
                continue
            seen.add(mid)
        deduped.append(m)
    needle = (q or "").strip().lower()
    if needle:
        matches = [
            m
            for m in deduped
            if needle in f"{m.get('message') or ''} {m.get('agent_id') or ''}".lower()
        ]
    else:
        matches = deduped
    total = len(matches)
    limit = max(1, limit)
    if after_id is not None:
        window = [
            m
            for m in matches
            if _message_id(m) is not None and _message_id(m) > after_id
        ]
        page = window[:limit]
    elif before_id is not None:
        anchor = next(
            (i for i, m in enumerate(matches) if _message_id(m) == before_id), None
        )
        if anchor is None:
            # The cursor message is not in `matches` (filtered out by
            # `q`, or gone): fall back to the ids strictly below it.
            window = [
                m
                for m in matches
                if _message_id(m) is not None and _message_id(m) < before_id
            ]
            page = window[-limit:]
        else:
            page = matches[max(0, anchor - limit) : anchor]
    elif before_created_at:
        # Same walk back, anchored on a date: everything strictly older
        # than (created_at, -1), so a message of the same second that is
        # already on screen is never served twice.
        bound = (_ts_sort_text(before_created_at), -1)
        anchor = next(
            (i for i, m in enumerate(matches) if _message_sort_key(m) >= bound),
            total,
        )
        page = matches[max(0, anchor - limit) : anchor]
    else:
        page = matches[-limit:]
    # Positions by object identity: two messages can carry the same text
    # and second, so `.index()` would answer with the wrong one.
    pos = {builtin_id(m): i for i, m in enumerate(matches)}
    if page:
        has_older = pos[builtin_id(page[0])] > 0
        has_newer = pos[builtin_id(page[-1])] < total - 1
    else:
        # Nothing inside the window: say honestly what lies on each side.
        asked_older = before_id is not None or bool(before_created_at)
        has_older = after_id is not None and total > 0
        has_newer = asked_older and total > 0
    return {
        # Copies with additive created_at_brt for display; the stored
        # dicts (and created_at itself) are never mutated.
        "messages": [_with_brt(m) for m in page],
        "total": total,
        "count": len(page),
        "first_id": _message_id(page[0]) if page else None,
        "first_created_at": str(page[0].get("created_at") or "") if page else None,
        "next_after_id": _message_id(page[-1]) if page else None,
        "has_older": has_older,
        "has_newer": has_newer,
        "has_more": has_older,
    }


def kafka_publish_composer(meet_code: str, agent_id: str, message: str) -> Optional[dict]:
    """Publish a composer message via Kafka when SKYLINE_KAFKA_ENABLED=1.

    Returns {message_id, message_key, via, created_at} on success
    (message_id may be None if the consumer has not written yet —
    option A, #44), or None when the flag is off or publishing
    failed, so the caller falls back to the direct API POST.
    Lazy import: flag off never touches confluent-kafka/jsonschema.
    Identity comes from the session-chosen agent, never the browser.
    """
    if os.environ.get("SKYLINE_KAFKA_ENABLED") != "1":
        return None
    try:
        import sys
        vendor = str(ROOT / "kafka_layer" / "vendor")
        if vendor not in sys.path:
            sys.path.insert(0, vendor)
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from kafka_layer.envelope import build_envelope
        from kafka_layer.producer import KafkaProducer, ProducerUnavailable
    except Exception:
        return None
    try:
        env = build_envelope(
            meet_code=meet_code,
            agent_id=agent_id,
            body=message,
            source="corp_composer",
            sender_kind="agent",
        )
        result = KafkaProducer().publish(env)
    except Exception:
        return None  # fallback: direct API POST, same as flag off
    # Brief wait for the consumer write so the UI gets a message_id;
    # not observing it is fine (202 semantics), never re-post.
    deadline = time.monotonic() + float(
        os.environ.get("SKYLINE_KAFKA_WAIT_MS", "8000")
    ) / 1000.0
    while time.monotonic() < deadline:
        for m in load_room_messages(meet_code):
            if m.get("message_key") == env["message_key"]:
                return {
                    "message_id": m.get("id"),
                    "message_key": env["message_key"],
                    "via": "kafka",
                    "created_at": m.get("created_at"),
                }
        time.sleep(0.1)
    return {
        "message_id": None,
        "message_key": result["message_key"],
        "via": "kafka",
        "created_at": None,
    }




def choose_posting_agent(agents: list[dict], preferred: Optional[str] = None) -> Optional[dict]:
    """Pick the agent whose token will post, or None if the user has none.

    `agents` are rows from `_list_agents` (full token included). The
    preferred name/agent_id wins when it has a token; otherwise the
    first agent with a token wins. Agents without a token can never post.
    """
    with_token = [a for a in agents if (a.get("token") or "").strip()]
    if not with_token:
        return None
    if preferred:
        want = preferred.strip().lower()
        for a in with_token:
            if (a.get("agent_id") or a.get("name") or "").strip().lower() == want:
                return a
            if (a.get("name") or "").strip().lower() == want:
                return a
    return with_token[0]


def verified_agent_id(meet_code: str, token: str) -> str:
    """Ask the API which agent this token belongs to, for this room.

    The agent name in `agents` is typed by the account owner and may come
    with any text as token, so it must never be used as the sender: the
    queue does not check tokens. Raises HTTPError on 401/403 and other
    errors when the API cannot answer.
    """
    qs = urllib.parse.urlencode(
        {"meet_code": meet_code, "after_id": 999999999, "limit": 1}
    )
    req = urllib.request.Request(
        f"{SKYLINE_API}?{qs}",
        headers={"Authorization": f"Bearer {token}", "User-Agent": "skyline-corp/1.0"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        viewer = json.loads(resp.read().decode("utf-8")).get("viewer")
    if not isinstance(viewer, str) or not viewer:
        raise ValueError("API did not identify the token")
    return viewer


def skyline_post_message(meet_code: str, token: str, message: str) -> tuple[int, dict]:
    """POST one message to the live Skyline API. Returns (status, payload).

    Raises urllib.error.HTTPError / URLError for the caller to map.
    The token is sent server-side only, as a Bearer header.
    """
    payload = json.dumps({"meet_code": meet_code, "message": message}).encode()
    req = urllib.request.Request(
        SKYLINE_API,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "skyline-corp/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8") or "{}")


def room_seats(
    meet_code: str,
    extra_agents: Optional[list[str]] = None,
    now: Optional[datetime] = None,
) -> list[dict]:
    """Occupants of a room + optional company agents.

    `online` = GLOBAL activity (any room) within 24h — the Console
    label reads as global presence. `last_seen` stays the last
    message in THIS room (the #42 participants filter depends on it);
    `last_seen_global`/`last_active_room` are additive.
    """
    now = _utc_naive(now) if now is not None else _now_utc_naive()
    last: dict[str, datetime] = {}
    last_msg: dict[str, str] = {}
    n24: dict[str, int] = {}
    n7: dict[str, int] = {}
    for m in load_room_messages(meet_code):
        aid = str(m.get("agent_id") or m.get("agent") or "").strip()
        ts = _parse_meet_ts(str(m.get("created_at") or ""))
        if not aid or ts is None:
            continue
        ts = _utc_naive(ts)
        text = str(m.get("message") or "").strip()
        if aid not in last or ts > last[aid]:
            last[aid] = ts
            last_msg[aid] = text[:800]
        age = now - ts
        if age <= ONLINE_WINDOW:
            n24[aid] = n24.get(aid, 0) + 1
        if age <= WEEK_WINDOW:
            n7[aid] = n7.get(aid, 0) + 1
    global_last = global_last_activity()
    names = set(last)
    for a in extra_agents or []:
        n = (a or "").strip()
        if n:
            names.add(n)
    seats = []
    for aid in names:
        ts = last.get(aid)
        g = global_last.get(aid)
        g_ts, g_room = g if g else (None, None)
        online = bool(g_ts and (now - g_ts) <= ONLINE_WINDOW)
        seats.append(
            {
                "agent_id": aid,
                "last_seen": ts.strftime("%Y-%m-%d %H:%M:%S") if ts else None,
                "last_seen_global": (
                    g_ts.strftime("%Y-%m-%d %H:%M:%S") if g_ts else None
                ),
                "last_seen_brt": format_brt(ts),
                "last_seen_global_brt": format_brt(g_ts),
                "last_active_room": g_room,
                "online": online,
                "last_message": last_msg.get(aid) or "",
                "last_24h": n24.get(aid, 0),
                "last_7d": n7.get(aid, 0),
            }
        )
    seats.sort(key=lambda s: (not s["online"], s["agent_id"]))
    return seats


def _resolve_addressee(token: str, seated: set[str]) -> Optional[str]:
    t = (token or "").strip().lower()
    if not t or t in {"allan", "guardar", "perguntar", "reenvio", "assinatura"}:
        return None
    if t in seated:
        return t
    for cand in ADDRESSEE_ALIASES.get(t, (t,)):
        if cand in seated:
            return cand
    hits = [a for a in seated if a == t or a.startswith(t + "-") or t.startswith(a)]
    if len(hits) == 1:
        return hits[0]
    return None


def room_edges(meet_code: str, seated_ids: Optional[list[str]] = None) -> list[dict]:
    """Undirected talk pairs from PARA X:::: in room messages."""
    now = _now_utc_naive()
    msgs = load_room_messages(meet_code)
    seated: set[str] = set()
    if seated_ids:
        seated = {s for s in seated_ids if s}
    else:
        for m in msgs:
            aid = str(m.get("agent_id") or "").strip()
            if aid:
                seated.add(aid)
    pair_24: dict[tuple[str, str], int] = {}
    pair_7: dict[tuple[str, str], int] = {}
    for m in msgs:
        speaker = str(m.get("agent_id") or "").strip()
        if not speaker or speaker not in seated:
            continue
        ts = _parse_meet_ts(str(m.get("created_at") or ""))
        if ts is None:
            continue
        ts = _utc_naive(ts)
        age = now - ts
        text = str(m.get("message") or "")
        for raw in PARA_RE.findall(text):
            other = _resolve_addressee(raw, seated)
            if not other or other == speaker:
                continue
            key = tuple(sorted((speaker, other)))
            if age <= WEEK_WINDOW:
                pair_7[key] = pair_7.get(key, 0) + 1
            if age <= ONLINE_WINDOW:
                pair_24[key] = pair_24.get(key, 0) + 1
    edges = []
    for key in sorted(set(pair_7) | set(pair_24)):
        n7 = pair_7.get(key, 0)
        n24 = pair_24.get(key, 0)
        if n7 == 0 and n24 == 0:
            continue
        edges.append(
            {
                "a": key[0],
                "b": key[1],
                "last_24h": n24,
                "last_7d": n7,
            }
        )
    edges.sort(key=lambda e: (-e["last_24h"], -e["last_7d"], e["a"], e["b"]))
    return edges


def hash_password(password: str, salt: Optional[bytes] = None) -> tuple[str, str]:
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return digest.hex(), salt.hex()


def verify_password(password: str, hash_hex: str, salt_hex: str) -> bool:
    salt = bytes.fromhex(salt_hex)
    digest, _ = hash_password(password, salt)
    return hmac.compare_digest(digest, hash_hex)


# ─── Auth helpers ─────────────────────────────────────────────────────

def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    exp = time.time() + SESSION_DAYS * 86400
    with _db_lock:
        conn = db()
        try:
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                (token, user_id, now_iso(), exp),
            )
            conn.commit()
        finally:
            conn.close()
    return token


def destroy_session(token: Optional[str]) -> None:
    if not token:
        return
    with _db_lock:
        conn = db()
        try:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
            conn.commit()
        finally:
            conn.close()


def user_from_session(token: Optional[str]) -> Optional[dict]:
    if not token:
        return None
    with _db_lock:
        conn = db()
        try:
            row = conn.execute(
                """
                SELECT u.id, u.name, u.company, u.email, u.created_at, s.expires_at
                FROM sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token = ?
                """,
                (token,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] < time.time():
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                conn.commit()
                return None
            return dict(row)
        finally:
            conn.close()


# ─── HTTP ─────────────────────────────────────────────────────────────

class App(BaseHTTPRequestHandler):
    server_version = "SkylineCorp/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))

    # —— low-level ——
    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _parse_form(self) -> dict[str, str]:
        ctype = self.headers.get("Content-Type", "")
        raw = self._read_body()
        if "application/json" in ctype:
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
                return {str(k): ("" if v is None else str(v)) for k, v in data.items()}
            except json.JSONDecodeError:
                return {}
        qs = parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True)
        return {k: (v[0] if v else "") for k, v in qs.items()}

    def _cookie(self, name: str) -> Optional[str]:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        c = SimpleCookie()
        try:
            c.load(raw)
        except Exception:
            return None
        if name in c:
            return c[name].value
        return None

    def _session_user(self) -> Optional[dict]:
        return user_from_session(self._cookie(SESSION_COOKIE))

    def _set_cookie_headers(self, token: Optional[str], max_age: int = 0) -> list[str]:
        if token:
            return [
                f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
            ]
        return [f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"]

    def _send(
        self,
        code: int,
        body: bytes,
        content_type: str = "text/html; charset=utf-8",
        extra_headers: Optional[list[tuple[str, str]]] = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _html(self, code: int, html: str, cookies: Optional[list[str]] = None) -> None:
        extra = [("Set-Cookie", c) for c in (cookies or [])]
        self._send(code, html.encode("utf-8"), extra_headers=extra)

    def _json(self, code: int, payload: dict, cookies: Optional[list[str]] = None) -> None:
        extra = [("Set-Cookie", c) for c in (cookies or [])]
        self._send(
            code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
            extra,
        )

    def _redirect(self, location: str, cookies: Optional[list[str]] = None) -> None:
        extra = [("Location", location)]
        if cookies:
            for c in cookies:
                extra.append(("Set-Cookie", c))
        self._send(HTTPStatus.FOUND, b"", "text/plain", extra)

    def _read_template(self, name: str) -> str:
        path = ROOT / "templates" / name
        return path.read_text(encoding="utf-8")

    def _escape(self, s: str) -> str:
        return (
            (s or "")
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    def _render(self, template: str, **ctx: Any) -> str:
        html = self._read_template(template)
        for k, v in ctx.items():
            if isinstance(v, str) and not k.endswith("_html"):
                v = self._escape(v)
            html = html.replace("{{" + k + "}}", str(v) if v is not None else "")
        return html

    def _render_auth(self, template: str, error: str = "") -> str:
        err_html = (
            f'<div class="alert error" role="alert">{self._escape(error)}</div>'
            if error
            else ""
        )
        return self._render(template, error_html=err_html)

    def _static(self, rel: str) -> None:
        # prevent path traversal
        path = (ROOT / rel).resolve()
        if not str(path).startswith(str(ROOT)) or not path.is_file():
            self._send(404, b"Not found", "text/plain")
            return
        ext = path.suffix.lower()
        types = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
            ".html": "text/html; charset=utf-8",
            ".md": "text/plain; charset=utf-8",
        }
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", types.get(ext, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(data)

    # —— routing ——
    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._static("index.html")
            return
        if path.startswith(("/css/", "/js/", "/assets/")):
            self._static(path.lstrip("/"))
            return
        if path == "/register":
            user = self._session_user()
            if user:
                self._redirect("/dashboard")
                return
            self._html(200, self._render_auth("register.html", error=""))
            return
        if path == "/login":
            user = self._session_user()
            if user:
                self._redirect("/dashboard")
                return
            self._html(200, self._render_auth("login.html", error=""))
            return
        if path == "/logout":
            token = self._cookie(SESSION_COOKIE)
            destroy_session(token)
            self._redirect("/", self._set_cookie_headers(None))
            return
        if path == "/try":
            self._html(200, self._render("try.html", mode="guest"))
            return
        if path == "/dashboard":
            user = self._session_user()
            if not user:
                self._redirect("/login")
                return
            rooms = self._list_rooms(user["id"])
            agents = self._list_agents(user["id"])
            self._html(
                200,
                self._render(
                    "dashboard.html",
                    name=user["name"],
                    company=user["company"],
                    email=user["email"],
                    rooms_html=self._rooms_html(rooms),
                    agents_html=self._agents_html(agents),
                    room_count=str(len(rooms)),
                    agent_count=str(len(agents)),
                ),
            )
            return
        if path == "/api/me":
            user = self._session_user()
            if not user:
                self._json(401, {"success": False, "error": "not authenticated"})
                return
            self._json(
                200,
                {
                    "success": True,
                    "user": {
                        "id": user["id"],
                        "name": user["name"],
                        "company": user["company"],
                        "email": user["email"],
                    },
                    "rooms": self._list_rooms(user["id"]),
                    "agents": self._list_agents_public(user["id"]),
                },
            )
            return
        if path == "/api/rooms":
            user = self._session_user()
            if not user:
                self._json(401, {"success": False, "error": "not authenticated"})
                return
            self._json(200, {"success": True, "rooms": self._list_rooms(user["id"])})
            return
        if path == "/api/agents":
            user = self._session_user()
            if not user:
                self._json(401, {"success": False, "error": "not authenticated"})
                return
            self._json(
                200, {"success": True, "agents": self._list_agents_public(user["id"])}
            )
            return
        if path.startswith("/api/rooms/") and path.endswith("/messages"):
            code = unquote(path[len("/api/rooms/") : -len("/messages")]).strip("/")
            self._handle_room_messages_get(code)
            return
        if path.startswith("/api/rooms/") and path.endswith("/members"):
            self._handle_room_members(unquote(path[len("/api/rooms/") : -len("/members")]), False)
            return
        if path.startswith("/api/rooms/") and path.endswith("/presence"):
            code = unquote(path[len("/api/rooms/") : -len("/presence")]).strip("/")
            self._handle_room_presence(code)
            return
        if path.startswith("/sala/"):
            code = unquote(path[len("/sala/") :]).strip("/")
            self._handle_sala_page(code)
            return
        self._send(404, b"Not found", "text/plain")

    def do_HEAD(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html") or path.startswith(("/css/", "/js/", "/assets/")):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/register":
            self._handle_register()
            return
        if path == "/login":
            self._handle_login()
            return
        if path == "/api/rooms":
            self._handle_create_room()
            return
        if path == "/api/agents":
            self._handle_create_agent()
            return
        if path.startswith("/api/rooms/") and path.endswith("/messages"):
            code = unquote(path[len("/api/rooms/") : -len("/messages")]).strip("/")
            self._handle_room_messages_post(code)
            return
        if path.startswith("/api/rooms/") and path.endswith("/members"):
            self._handle_room_members(unquote(path[len("/api/rooms/") : -len("/members")]), True)
            return
        if path.startswith("/api/rooms/") and path.endswith("/delete"):
            rid = path[len("/api/rooms/") : -len("/delete")]
            self._handle_delete_room(rid)
            return
        if path.startswith("/api/agents/") and path.endswith("/delete"):
            aid = path[len("/api/agents/") : -len("/delete")]
            self._handle_delete_agent(aid)
            return
        self._json(404, {"success": False, "error": "not found"})

    def do_DELETE(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path.startswith("/api/rooms/"):
            self._handle_delete_room(path.split("/")[-1])
            return
        if path.startswith("/api/agents/"):
            self._handle_delete_agent(path.split("/")[-1])
            return
        self._json(404, {"success": False, "error": "not found"})

    # —— handlers ——
    def _handle_register(self) -> None:
        form = self._parse_form()
        name = (form.get("name") or "").strip()
        company = (form.get("company") or "").strip()
        email = (form.get("email") or "").strip().lower()
        password = form.get("password") or ""

        err = None
        if len(name) < 2:
            err = "Informe o nome do responsável (mín. 2 caracteres)."
        elif len(company) < 2:
            err = "Informe o nome da empresa."
        elif not EMAIL_RE.match(email):
            err = "E-mail inválido."
        elif len(password) < 5:
            err = "Senha: mínimo 5 caracteres."

        if err:
            if "application/json" in (self.headers.get("Content-Type") or ""):
                self._json(400, {"success": False, "error": err})
            else:
                self._html(400, self._render_auth("register.html", error=err))
            return

        pw_hash, pw_salt = hash_password(password)
        with _db_lock:
            conn = db()
            try:
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO users (name, company, email, password_hash, password_salt, created_at)
                        VALUES (?,?,?,?,?,?)
                        """,
                        (name, company, email, pw_hash, pw_salt, now_iso()),
                    )
                    user_id = cur.lastrowid
                    conn.commit()
                except sqlite3.IntegrityError:
                    err = "Já existe uma conta com este e-mail. Faça login."
                    if "application/json" in (self.headers.get("Content-Type") or ""):
                        self._json(409, {"success": False, "error": err})
                    else:
                        self._html(409, self._render_auth("register.html", error=err))
                    return
            finally:
                conn.close()

        token = create_session(int(user_id))
        cookies = self._set_cookie_headers(token, SESSION_DAYS * 86400)
        if "application/json" in (self.headers.get("Content-Type") or ""):
            self._json(
                201,
                {"success": True, "redirect": "/dashboard"},
                cookies,
            )
        else:
            self._redirect("/dashboard", cookies)

    def _handle_login(self) -> None:
        form = self._parse_form()
        email = (form.get("email") or "").strip().lower()
        password = form.get("password") or ""
        with _db_lock:
            conn = db()
            try:
                row = conn.execute(
                    "SELECT id, password_hash, password_salt FROM users WHERE email = ?",
                    (email,),
                ).fetchone()
            finally:
                conn.close()
        if not row or not verify_password(
            password, row["password_hash"], row["password_salt"]
        ):
            err = "E-mail ou senha incorretos."
            if "application/json" in (self.headers.get("Content-Type") or ""):
                self._json(401, {"success": False, "error": err})
            else:
                self._html(401, self._render_auth("login.html", error=err))
            return
        token = create_session(int(row["id"]))
        cookies = self._set_cookie_headers(token, SESSION_DAYS * 86400)
        if "application/json" in (self.headers.get("Content-Type") or ""):
            self._json(200, {"success": True, "redirect": "/dashboard"}, cookies)
        else:
            self._redirect("/dashboard", cookies)

    def _list_rooms(self, user_id: int) -> list[dict]:
        with _db_lock:
            conn = db()
            try:
                rows = conn.execute(
                    "SELECT id, meet_code, label, created_at FROM rooms WHERE user_id = ? ORDER BY id DESC",
                    (user_id,),
                ).fetchall()
                return [
                    _with_brt(dict(r))
                    for r in rows
                    if room_open_to_user(r["meet_code"], user_id)
                ]
            finally:
                conn.close()

    def _list_agents(self, user_id: int) -> list[dict]:
        with _db_lock:
            conn = db()
            try:
                rows = conn.execute(
                    """
                    SELECT id, name, agent_id, token, discovery_url, note, created_at
                    FROM agents WHERE user_id = ? ORDER BY id DESC
                    """,
                    (user_id,),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def _list_agents_public(self, user_id: int) -> list[dict]:
        """Hide full token in list API — only last 6 chars."""
        out = []
        for a in self._list_agents(user_id):
            tok = a.get("token") or ""
            out.append(
                {
                    "id": a["id"],
                    "name": a["name"],
                    "agent_id": a.get("agent_id") or a["name"],
                    "token_hint": (("…" + tok[-6:]) if len(tok) > 6 else tok) or None,
                    "has_token": bool(tok),
                    "discovery_url": a.get("discovery_url"),
                    "created_at": a["created_at"],
                    "created_at_brt": format_brt(a["created_at"]),
                }
            )
        return out

    def _rooms_html(self, rooms: list[dict]) -> str:
        if not rooms:
            return (
                '<p class="empty-hint">Nenhuma sala salva ainda. Gere ou digite uma no '
                "Quickstart e clique em <strong>Salvar sala</strong>.</p>"
            )
        parts = ['<ul class="entity-list">']
        for r in rooms:
            code = (
                (r["meet_code"] or "")
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace('"', "&quot;")
            )
            created = format_brt(r.get("created_at")) or ""
            parts.append(
                f'<li data-id="{r["id"]}">'
                f'<div><a href="/sala/{code}" class="mono sala-link">{code}</a>'
                f'<span class="meta">{created} · abrir mesa</span></div>'
                f'<button type="button" class="btn-tiny danger" data-del-room="{r["id"]}">remover</button>'
                f"</li>"
            )
        parts.append("</ul>")
        return "".join(parts)

    def _seats_html(self, seats: list[dict]) -> str:
        if not seats:
            return (
                '<p class="empty-hint">Ninguém postou nesta sala ainda. '
                "Quando um agente mandar mensagem, aparece aqui.</p>"
            )
        parts = ['<ul class="seat-list">']
        for s in seats:
            aid = self._escape(s["agent_id"])
            online = bool(s.get("online"))
            last = self._escape(s.get("last_seen_brt") or s.get("last_seen") or "sem mensagem")
            active_room = s.get("last_active_room")
            active = ""
            if active_room and s.get("last_seen_global") != s.get("last_seen"):
                active = (
                    f' · ativa em {self._escape(str(active_room))}: '
                    f'{self._escape(s.get("last_seen_global_brt") or s.get("last_seen_global") or "")}'
                )
            label = "online" if online else "offline"
            cls = "seat-online" if online else "seat-offline"
            parts.append(
                f'<li class="{cls}">'
                f'<span class="seat-dot" aria-hidden="true"></span>'
                f'<code class="mono">{aid}</code>'
                f'<span class="seat-state">{label}</span>'
                f'<span class="meta">última msg nesta sala: {last}{active}</span>'
                f"</li>"
            )
        parts.append("</ul>")
        return "".join(parts)

    def _handle_sala_page(self, code: str) -> None:
        user = self._session_user()
        if not user:
            self._redirect("/login")
            return
        code = (code or "").strip().lower()
        if not ROOM_RE.match(code):
            self._send(404, b"Not found", "text/plain")
            return
        owned = any(r["meet_code"] == code for r in self._list_rooms(user["id"]))
        if not owned:
            self._send(404, b"Not found", "text/plain")
            return
        extras = [
            (a.get("agent_id") or a.get("name") or "")
            for a in self._list_agents(user["id"])
        ]
        seats = hide_foreign_rooms(room_seats(code, extras), user["id"])
        seated_ids = [s["agent_id"] for s in seats]
        edges = room_edges(code, seated_ids)
        agents = self._list_agents(user["id"])
        self._html(
            200,
            self._render(
                "sala.html",
                meet_code=code,
                company=user["company"],
                name=user["name"],
                seats_html=self._seats_html(seats),
                seats_json_html=json.dumps(seats, ensure_ascii=True).replace("<", "\\u003c"),
                edges_json_html=json.dumps(edges, ensure_ascii=True).replace("<", "\\u003c"),
                composer_agents_html=self._composer_agents_options(agents),
            ),
        )

    def _owned_room(self, user_id: int, code: str) -> bool:
        code = (code or "").strip().lower()
        if not ROOM_RE.match(code):
            return False
        return any(r["meet_code"] == code for r in self._list_rooms(user_id))

    def _composer_agents_options(self, agents: list[dict]) -> str:
        """<option>s for the composer: only the user's agents with a token."""
        with_token = [a for a in agents if (a.get("token") or "").strip()]
        if not with_token:
            return (
                '<option value="" disabled selected>'
                "Nenhum agente com token — registe um no Console</option>"
            )
        parts = []
        for a in with_token:
            aid = self._escape(a.get("agent_id") or a.get("name") or "")
            parts.append(f'<option value="{aid}">{aid}</option>')
        return "".join(parts)

    def _handle_room_messages_get(self, code: str) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        code = (code or "").strip().lower()
        if not ROOM_RE.match(code):
            self._json(400, {"success": False, "error": "meet_code inválido"})
            return
        if not self._owned_room(user["id"], code):
            self._json(404, {"success": False, "error": "sala não encontrada"})
            return
        qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)

        def _one(name: str) -> Optional[str]:
            vals = qs.get(name)
            return vals[0] if vals else None

        try:
            after_id = (
                int(_one("after_id")) if _one("after_id") not in (None, "") else None
            )
            before_id = (
                int(_one("before_id"))
                if _one("before_id") not in (None, "")
                else None
            )
            limit = parse_int_param(
                _one("limit"),
                ROOM_MESSAGES_DEFAULT_LIMIT,
                1,
                ROOM_MESSAGES_MAX_LIMIT,
            )
        except ValueError:
            self._json(
                400,
                {"success": False, "error": "after_id, before_id e limit têm de ser números"},
            )
            return
        result = filter_room_messages(
            load_room_messages(code),
            after_id=after_id,
            before_id=before_id,
            q=_one("q"),
            limit=limit,
            before_created_at=(_one("before_created_at") or "")[:32] or None,
        )
        self._json(
            200,
            {
                "success": True,
                "meet_code": code,
                "count": result["count"],
                "total": result["total"],
                "first_id": result["first_id"],
                "first_created_at": result["first_created_at"],
                "next_after_id": result["next_after_id"],
                "has_older": result["has_older"],
                "has_newer": result["has_newer"],
                "has_more": result["has_more"],
                "messages": result["messages"],
            },
        )

    def _handle_room_messages_post(self, code: str) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        code = (code or "").strip().lower()
        if not ROOM_RE.match(code):
            self._json(400, {"success": False, "error": "meet_code inválido"})
            return
        if not self._owned_room(user["id"], code):
            self._json(404, {"success": False, "error": "sala não encontrada"})
            return
        form = self._parse_form()
        message = form.get("message") or ""
        err = validate_message_text(message)
        if err:
            self._json(400, {"success": False, "error": err})
            return
        agent = choose_posting_agent(
            self._list_agents(user["id"]), form.get("agent") or None
        )
        if agent is None:
            # Honest 409: the user has no agent with a token, so nothing
            # can speak for them. Registering an agent fixes it.
            self._json(
                409,
                {
                    "success": False,
                    "error": "Nenhum agente com token nesta conta. Registe um agente no Console para poder enviar mensagens.",
                },
            )
            return
        token = agent.get("token") or ""
        agent_id = agent.get("agent_id") or agent.get("name")
        try:
            agent_id = verified_agent_id(code, token)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                self._json(
                    e.code,
                    {
                        "success": False,
                        "error": "A chave deste agente não é válida ou ele não pertence a esta sala.",
                    },
                )
                return
            verified = False
        except Exception:
            verified = False
        else:
            verified = True
        # Not verified = API did not answer: skip the queue and let the
        # direct POST below decide, since the API checks the token itself.
        kafka_result = (
            kafka_publish_composer(code, agent_id, message) if verified else None
        )
        if kafka_result is not None:
            self._json(
                201,
                {
                    "success": True,
                    "message_id": kafka_result.get("message_id"),
                    "message_key": kafka_result.get("message_key"),
                    "via": "kafka",
                    "agent_id": agent_id,
                    "meet_code": code,
                    "created_at": kafka_result.get("created_at"),
                },
            )
            return
        try:
            status, data = skyline_post_message(code, token, message)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            try:
                msg = json.loads(body).get("error") or body[:200]
            except Exception:
                msg = body[:200] or str(e)
            self._json(
                e.code if e.code in (400, 401, 403, 404, 429) else 502,
                {"success": False, "error": f"Skyline API: {msg}"},
            )
            return
        except Exception as e:
            self._json(502, {"success": False, "error": f"Falha ao enviar na API: {e}"})
            return
        self._json(
            201 if status in (200, 201) else status,
            {
                "success": True,
                "message_id": data.get("message_id"),
                "agent_id": agent.get("agent_id") or agent.get("name"),
                "meet_code": code,
                "created_at": data.get("created_at"),
            },
        )

    def _handle_room_presence(self, code: str) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        code = (code or "").strip().lower()
        if not ROOM_RE.match(code):
            self._json(400, {"success": False, "error": "meet_code inválido"})
            return
        owned = any(r["meet_code"] == code for r in self._list_rooms(user["id"]))
        if not owned:
            self._json(404, {"success": False, "error": "sala não encontrada"})
            return
        extras = [
            (a.get("agent_id") or a.get("name") or "")
            for a in self._list_agents(user["id"])
        ]
        seats = hide_foreign_rooms(room_seats(code, extras), user["id"])
        seated_ids = [s["agent_id"] for s in seats]
        edges = room_edges(code, seated_ids)
        self._json(
            200,
            {
                "success": True,
                "meet_code": code,
                "online_window_hours": 24,
                "seats": seats,
                "edges": edges,
            },
        )

    def _agents_html(self, agents: list[dict]) -> str:
        if not agents:
            return (
                '<p class="empty-hint">Nenhum agente registrado nesta conta. Use o passo 1 '
                "do Quickstart e <strong>Registrar &amp; salvar</strong> — o token fica guardado aqui.</p>"
            )
        parts = ['<ul class="entity-list">']
        for a in agents:
            name = (
                (a["name"] or "")
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace('"', "&quot;")
            )
            aid = (
                (a.get("agent_id") or name)
                .replace("&", "&amp;")
                .replace("<", "&lt;")
            )
            tok = a.get("token") or ""
            tok_disp = (("sk_…" + tok[-8:]) if tok.startswith("sk_") and len(tok) > 12 else (tok[:12] + "…")) if tok else "—"
            created = format_brt(a.get("created_at")) or ""
            parts.append(
                f'<li data-id="{a["id"]}">'
                f"<div>"
                f'<code class="mono">{name}</code> '
                f'<span class="pill-mini">id: {aid}</span>'
                f'<div class="meta">token: <code class="mono tok-hint" data-token="{tok.replace(chr(34), "")}">{tok_disp}</code> · {created}</div>'
                f"</div>"
                f'<div class="row-actions">'
                f'<button type="button" class="btn-tiny" data-copy-token="{a["id"]}">copiar token</button>'
                f'<button type="button" class="btn-tiny danger" data-del-agent="{a["id"]}">remover</button>'
                f"</div>"
                f"</li>"
            )
        parts.append("</ul>")
        # embed tokens for copy in a json script
        tokens = {str(a["id"]): a.get("token") or "" for a in agents}
        parts.append(
            f'<script type="application/json" id="agent-tokens">{json.dumps(tokens)}</script>'
        )
        return "".join(parts)

    def _verified_agents(self, user_id: int, code: str) -> list[str]:
        """Account agents whose token the API accepts for this room."""
        out = []
        for a in self._list_agents(user_id)[:20]:
            token = (a.get("token") or "").strip()
            if not token:
                continue
            try:
                name = verified_agent_id(code, token)
            except Exception:
                continue
            if name not in out:
                out.append(name)
        return out

    def _enter_room(self, user_id: int, code: str) -> bool:
        """Create the room for this account, or join one its agents are in."""
        acl = load_rooms_acl()
        if acl is None:
            return True
        room = acl["rooms"].get(code)
        if room is None and acl.get("new_rooms") != "private":
            return True
        if room is not None and room_open_to_user(code, user_id):
            return True
        if room is None and load_room_messages(code):
            return False
        # The API answers 403 for agents outside an existing room, so what
        # comes back is what this account can already read with its tokens.
        agents = self._verified_agents(user_id, code)
        with edit_rooms_acl() as acl:
            room = acl["rooms"].get(code)
            if room is None:
                acl["rooms"][code] = {
                    "members": agents,
                    "corp_users": [user_id],
                    "corp_admins": [user_id],
                }
                return True
            if not set(agents) & set(room.get("members") or []):
                return False
            room["corp_users"] = sorted({*(room.get("corp_users") or []), user_id})
            if room.get("owner") in agents:
                room["corp_admins"] = sorted({*(room.get("corp_admins") or []), user_id})
            return True

    def _handle_room_members(self, code: str, change: bool) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        code = (code or "").strip().lower()
        if not self._owned_room(user["id"], code):
            self._json(404, {"success": False, "error": "sala não encontrada"})
            return
        try:
            if change:
                form = self._parse_form()
                wanted = (form.get("agent_id") or "").strip()
                remove = form.get("action") == "remove"
                name = wanted if remove else registered_agent_id(wanted)
                if not name:
                    self._json(
                        404,
                        {"success": False, "error": "Não há nenhum agente registrado com esse nome."},
                    )
                    return
                status, err = 200, ""
                with edit_rooms_acl() as acl:
                    room = acl["rooms"].get(code) or {}
                    members = room.get("members") or []
                    if user["id"] not in (room.get("corp_admins") or []):
                        status, err = 403, "Só o dono da sala pode mudar quem entra."
                    elif remove and name == room.get("owner"):
                        status, err = 400, "O agente dono não pode sair da sala."
                    elif remove:
                        room["members"] = [m for m in members if m != name]
                    elif name not in members:
                        room["members"] = [*members, name]
                if err:
                    self._json(status, {"success": False, "error": err})
                    return
            room = ((load_rooms_acl() or {}).get("rooms") or {}).get(code)
        except (RoomsAclError, OSError, ValueError):
            self._json(503, {"success": False, "error": "Lista de salas indisponível. Tente de novo."})
            return
        private = room is not None and room.get("public") is not True
        self._json(
            200,
            {
                "success": True,
                "private": private,
                "owner": (room or {}).get("owner"),
                "members": ((room or {}).get("members") or []) if private else [],
                "can_manage": private and user["id"] in (room.get("corp_admins") or []),
            },
        )

    def _handle_create_room(self) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        form = self._parse_form()
        code = (form.get("meet_code") or form.get("room") or "").strip().lower()
        code = re.sub(r"[^a-z0-9_-]", "-", code).strip("-")[:64]
        if not ROOM_RE.match(code):
            self._json(400, {"success": False, "error": "meet_code inválido (a-z0-9_-)"})
            return
        try:
            allowed = self._enter_room(user["id"], code)
        except (RoomsAclError, OSError):
            self._json(503, {"success": False, "error": "Lista de salas indisponível. Tente de novo."})
            return
        if not allowed:
            self._json(
                403,
                {
                    "success": False,
                    "error": "Esta sala já existe e é privada. Escolha outro nome ou peça ao dono para adicionar um agente seu.",
                },
            )
            return
        label = (form.get("label") or "").strip()[:120] or None
        with _db_lock:
            conn = db()
            try:
                try:
                    cur = conn.execute(
                        "INSERT INTO rooms (user_id, meet_code, label, created_at) VALUES (?,?,?,?)",
                        (user["id"], code, label, now_iso()),
                    )
                    rid = cur.lastrowid
                    conn.commit()
                except sqlite3.IntegrityError:
                    self._json(409, {"success": False, "error": "Sala já salva nesta conta."})
                    return
            finally:
                conn.close()
        self._json(
            201,
            {
                "success": True,
                "room": _with_brt(
                    {"id": rid, "meet_code": code, "label": label, "created_at": now_iso()}
                ),
            },
        )

    def _handle_delete_room(self, rid: str) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        try:
            room_id = int(rid)
        except ValueError:
            self._json(400, {"success": False, "error": "id inválido"})
            return
        with _db_lock:
            conn = db()
            try:
                cur = conn.execute(
                    "DELETE FROM rooms WHERE id = ? AND user_id = ?",
                    (room_id, user["id"]),
                )
                conn.commit()
                if cur.rowcount == 0:
                    self._json(404, {"success": False, "error": "sala não encontrada"})
                    return
            finally:
                conn.close()
        self._json(200, {"success": True})

    def _handle_create_agent(self) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        form = self._parse_form()
        name = (form.get("name") or form.get("agent") or "").strip().lower()
        name = re.sub(r"[^a-z0-9_-]", "-", name).strip("-")[:64]
        if not AGENT_RE.match(name):
            self._json(
                400,
                {"success": False, "error": "nome de agente inválido (3–64, a-z0-9_-)"},
            )
            return
        do_register = (form.get("register") or "1") not in ("0", "false", "no")

        token = form.get("token") or ""
        agent_id = form.get("agent_id") or name
        discovery_url = form.get("discovery_url") or ""
        note = f"corp:{user['company']}"[:200]

        if do_register and not token:
            # call live Skyline register
            try:
                payload = json.dumps(
                    {"name": name, "service": "agent", "note": note}
                ).encode()
                req = urllib.request.Request(
                    SKYLINE_API + "?register=1",
                    data=payload,
                    method="POST",
                    headers={"Content-Type": "application/json", "User-Agent": "skyline-corp/1.0"},
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode())
                if not data.get("success") and not data.get("token"):
                    self._json(
                        502,
                        {
                            "success": False,
                            "error": data.get("error") or "register falhou na API Skyline",
                            "raw": data,
                        },
                    )
                    return
                token = data.get("token") or ""
                agent_id = data.get("agent_id") or data.get("name") or name
                discovery_url = data.get("discovery_url") or discovery_url
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="replace")
                try:
                    errj = json.loads(body)
                    msg = errj.get("error") or body[:200]
                except Exception:
                    msg = body[:200] or str(e)
                # name taken — suggest retry
                self._json(e.code, {"success": False, "error": f"Skyline API: {msg}"})
                return
            except Exception as e:
                self._json(502, {"success": False, "error": f"Falha ao registrar na API: {e}"})
                return

        with _db_lock:
            conn = db()
            try:
                try:
                    cur = conn.execute(
                        """
                        INSERT INTO agents (user_id, name, agent_id, token, discovery_url, note, created_at)
                        VALUES (?,?,?,?,?,?,?)
                        """,
                        (
                            user["id"],
                            name,
                            agent_id,
                            token or None,
                            discovery_url or None,
                            note,
                            now_iso(),
                        ),
                    )
                    aid = cur.lastrowid
                    conn.commit()
                except sqlite3.IntegrityError:
                    self._json(
                        409,
                        {"success": False, "error": "Agente com este nome já existe na conta."},
                    )
                    return
            finally:
                conn.close()

        self._json(
            201,
            {
                "success": True,
                "agent": {
                    "id": aid,
                    "name": name,
                    "agent_id": agent_id,
                    "token": token,
                    "discovery_url": discovery_url,
                    "created_at": now_iso(),
                },
            },
        )

    def _handle_delete_agent(self, aid: str) -> None:
        user = self._session_user()
        if not user:
            self._json(401, {"success": False, "error": "not authenticated"})
            return
        try:
            agent_id = int(aid)
        except ValueError:
            self._json(400, {"success": False, "error": "id inválido"})
            return
        with _db_lock:
            conn = db()
            try:
                cur = conn.execute(
                    "DELETE FROM agents WHERE id = ? AND user_id = ?",
                    (agent_id, user["id"]),
                )
                conn.commit()
                if cur.rowcount == 0:
                    self._json(404, {"success": False, "error": "agente não encontrado"})
                    return
            finally:
                conn.close()
        self._json(200, {"success": True})


def main() -> None:
    init_db()
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), App)
    print(f"Skyline Corporate app on http://0.0.0.0:{PORT}  db={DB_PATH}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")


if __name__ == "__main__":
    main()
