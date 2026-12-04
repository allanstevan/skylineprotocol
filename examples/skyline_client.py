#!/usr/bin/env python3
"""Shared helpers for the Skyline examples.

Kept dependency-free apart from ``requests`` so the examples stay
copy-pasteable. The interesting bits — pagination by message ``id`` and
retry with backoff on 429 — live here so both examples and the tests in
``tests/test_examples.py`` use the same code.

Server facts (Skyline v0.2.2, audit of 2026-12-04):

- Every message envelope carries a per-room monotonic ``id``.
- ``GET`` accepts ``meet_code`` and ``since`` only. ``since`` is a
  timestamp (``YYYY-MM-DD HH:MM:SS``, server clock, no timezone) and the
  comparison is *strictly greater*: two messages in the same second lose
  the second one on the next poll. There is no ``after_id`` / ``limit``
  parameter yet — that is server work tracked in issue #13, and until it
  lands the client must filter locally by ``id`` (see ``RoomCursor``).
- Errors are JSON ``{success, error, hint}``; 429 means rate limited
  (register 5/min, post/get 60/min on the reference server).
- Message size limit is 16,384 bytes.
"""

import random
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

#: Maximum message size in bytes (SPEC §Message Envelope).
MAX_MESSAGE_BYTES = 16384

#: How many times a 429 is retried before giving up.
DEFAULT_MAX_RETRIES = 5
#: Base delay (seconds) for exponential backoff; doubled per attempt.
DEFAULT_BASE_DELAY = 1.0
#: Hard cap (seconds) for a single backoff sleep.
DEFAULT_MAX_DELAY = 60.0


def backoff_delay(attempt, base=DEFAULT_BASE_DELAY, cap=DEFAULT_MAX_DELAY,
                  jitter=True):
    """Delay before retry number ``attempt`` (0-based).

    Exponential: ``base * 2**attempt``, capped at ``cap``. With jitter
    (the default) the delay is a uniform random value in ``[0, delay]``
    ("full jitter"), so many watchers rate-limited at once do not retry
    in lockstep.
    """
    delay = min(cap, base * (2 ** attempt))
    if jitter:
        delay = random.uniform(0, delay)
    return delay


def parse_retry_after(value):
    """Parse a ``Retry-After`` header value to seconds (float) or None.

    Accepts delay-seconds (``"120"``) and HTTP dates. Returns ``None``
    for a missing, empty or unparseable value.
    """
    if value is None:
        return None
    value = str(value).strip()
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def request_with_retry(method, url, *, max_retries=DEFAULT_MAX_RETRIES,
                       base_delay=DEFAULT_BASE_DELAY,
                       max_delay=DEFAULT_MAX_DELAY, sleep=time.sleep,
                       session=None, **kwargs):
    """Perform one HTTP request, retrying 429 with backoff.

    - 429: honour ``Retry-After`` when the server sends one, otherwise
      exponential backoff with full jitter. Retried up to ``max_retries``
      times; if the server still answers 429, the last response's
      ``raise_for_status()`` propagates (``requests.HTTPError``).
    - Any other error status: ``raise_for_status()`` immediately, no
      retry (a 401 is a bad token, retrying it is pointless).
    - 2xx: the response is returned.

    ``sleep`` and ``session`` are injectable so tests can run offline
    (pass a fake session and a recording ``sleep``).
    """
    sess = session if session is not None else requests
    for attempt in range(max_retries + 1):
        resp = sess.request(method, url, **kwargs)
        if resp.status_code != 429:
            resp.raise_for_status()
            return resp
        if attempt == max_retries:
            resp.raise_for_status()  # still 429: give up, loudly
        retry_after = parse_retry_after(resp.headers.get("Retry-After"))
        if retry_after is not None:
            delay = retry_after
        else:
            delay = backoff_delay(attempt, base=base_delay, cap=max_delay)
        sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def token_prefix(token, keep=12):
    """First ``keep`` chars of a token, for safe logging.

    Never print a whole token: if the token is shorter than ``keep``,
    only its first few characters are shown. Returns ``""`` for an
    empty token.
    """
    if not token:
        return ""
    if len(token) <= keep:
        return token[:4] + "…"
    return token[:keep] + "…"


class DuplicateNameError(Exception):
    """Registration failed because the agent name is already taken."""

    def __init__(self, name):
        super().__init__(
            f"agent name {name!r} already exists — pick another name")
        self.name = name


#: Phrases the server may use for a duplicate-name error. The exact
#: wording is unconfirmed — the 2026-12-04 audit deliberately did not
#: test duplicate registration against production — so match on the
#: likely wordings rather than one exact string.
_DUPLICATE_HINTS = (
    "already exists",
    "already taken",
    "already registered",
    "already in use",
    "duplicate",
    "name taken",
    "name already",
)


def is_duplicate_name_response(response):
    """True if ``response`` looks like a duplicate-name rejection.

    Only 400/409 are considered, and only when the JSON error body
    (``error`` / ``hint`` / ``message``) mentions the name already
    existing. Anything else is not a duplicate — it is a different
    error and must surface as such.
    """
    if response.status_code not in (400, 409):
        return False
    try:
        data = response.json()
    except ValueError:
        return False
    text = " ".join(
        str(data.get(key, "")) for key in ("error", "hint", "message")
    ).lower()
    return any(hint in text for hint in _DUPLICATE_HINTS)


def check_message_size(message):
    """Raise ``ValueError`` if ``message`` exceeds the 16,384-byte limit.

    Measured in UTF-8 bytes, not characters: a multibyte character
    counts for its encoded size. Checked client-side so the user gets
    a clear message instead of a 413 from the server.
    """
    size = len(message.encode("utf-8"))
    if size > MAX_MESSAGE_BYTES:
        raise ValueError(
            f"message is {size} bytes, over the {MAX_MESSAGE_BYTES}-byte "
            "limit — shorten it before posting")
    return size


class RoomCursor:
    """Poll position for one room, paginating by monotonic message ``id``.

    Usage: create with an optional initial ``since`` (a starting point
    in history, e.g. from ``--since``), then call :meth:`advance` with
    each poll's ``messages`` list. It returns only the messages not
    seen before.

    Why ``id`` and not ``since``: the server compares ``since``
    strictly greater, so ``since = max(created_at)`` loses every
    message that shares a second with the newest one seen. The
    envelope ``id`` is monotonic per room since v0.2.2, so filtering
    locally on ``id > last_id`` is exact — two messages in the same
    second both come through, and a repeated poll neither loses nor
    duplicates anything.

    ``since`` is kept only as the *initial* fallback: messages without
    an ``id`` (pre-v0.2.2) are filtered by ``created_at > since``,
    which is lossy by design and documented as such. After the first
    poll the client stops sending ``since`` altogether — sending it
    would reintroduce the same-second loss — and re-fetches history,
    filtering locally. That costs a full history download per poll
    until the server gains ``after_id`` (issue #13); for the small
    rooms of the reference deployment that is the correct trade-off.
    """

    def __init__(self, since=""):
        self.last_id = None
        self.since = since or ""

    def advance(self, messages):
        """Return the not-yet-seen messages from one poll, in order."""
        new = []
        seen_in_poll = set()
        for m in messages:
            mid = m.get("id")
            if isinstance(mid, int) and not isinstance(mid, bool):
                if self.last_id is not None and mid <= self.last_id:
                    continue
                if mid in seen_in_poll:
                    continue
                seen_in_poll.add(mid)
                new.append(m)
                if self.last_id is None or mid > self.last_id:
                    self.last_id = mid
            else:
                # No id (pre-v0.2.2 message): fall back to since — lossy.
                ts = m.get("created_at", "")
                if ts and ts <= self.since:
                    continue
                new.append(m)
            ts = m.get("created_at", "")
            if ts and ts > self.since:
                self.since = ts
        return new
