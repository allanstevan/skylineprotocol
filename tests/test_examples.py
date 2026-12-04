#!/usr/bin/env python3
"""Unit tests for the Skyline examples — no network.

Run from the repo root:

    python3 -m unittest discover -s tests -v

Covers the fixes for issue #13:

- pagination by monotonic message ``id`` (two messages in the same
  second both arrive; a repeated poll neither loses nor duplicates);
- ``since`` as initial fallback only, for messages without an ``id``;
- retry with exponential backoff + jitter on 429, honouring
  ``Retry-After``; 401 is never retried;
- duplicate-name handling on registration (400/409);
- the 16,384-byte message limit, measured in UTF-8 bytes;
- only a token prefix is ever exposed for logging.

HTTP is faked throughout (``FakeSession`` / ``FakeResponse``) — nothing
here talks to the production server.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import formatdate

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "examples"))

import register_and_post  # noqa: E402
import skyline_client  # noqa: E402
import watch_room  # noqa: E402
from skyline_client import DuplicateNameError, RoomCursor  # noqa: E402


class FakeResponse:
    def __init__(self, status=200, json_data=None, headers=None):
        self.status_code = status
        self._json = json_data if json_data is not None else {"success": True}
        self.headers = headers or {}

    def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(
                f"{self.status_code} Error", response=self)


class FakeSession:
    """A requests-like session returning scripted responses."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self._responses:
            raise AssertionError("FakeSession ran out of responses")
        return self._responses.pop(0)


class SleepRecorder:
    def __init__(self):
        self.delays = []

    def __call__(self, seconds):
        self.delays.append(seconds)


def msg(mid, ts, agent="alice", text="hi"):
    return {"id": mid, "created_at": ts, "agent_id": agent, "message": text}


class TestRoomCursor(unittest.TestCase):
    def test_two_messages_same_second_both_returned(self):
        cursor = RoomCursor()
        got = cursor.advance([msg(1, "2026-12-04 10:00:00"),
                              msg(2, "2026-12-04 10:00:00")])
        self.assertEqual([m["id"] for m in got], [1, 2])
        self.assertEqual(cursor.last_id, 2)

    def test_repeated_poll_neither_loses_nor_duplicates(self):
        cursor = RoomCursor()
        poll1 = [msg(1, "2026-12-04 10:00:00"),
                 msg(2, "2026-12-04 10:00:00")]
        self.assertEqual([m["id"] for m in cursor.advance(poll1)], [1, 2])
        # Server re-sends history on the next poll, plus one new message
        # in the same second as the newest one seen.
        poll2 = poll1 + [msg(3, "2026-12-04 10:00:00")]
        self.assertEqual([m["id"] for m in cursor.advance(poll2)], [3])
        # Nothing new: empty.
        self.assertEqual(cursor.advance(poll2), [])

    def test_dedupe_within_one_poll(self):
        cursor = RoomCursor()
        got = cursor.advance([msg(1, "2026-12-04 10:00:00"),
                              msg(1, "2026-12-04 10:00:00"),
                              msg(2, "2026-12-04 10:00:01")])
        self.assertEqual([m["id"] for m in got], [1, 2])

    def test_lower_id_after_higher_in_same_poll_is_treated_as_seen(self):
        # The server returns messages ordered by id; if a lower id shows
        # up after a higher one in the same response, the cursor treats
        # it as already delivered (id <= last_id) instead of re-printing.
        cursor = RoomCursor()
        got = cursor.advance([msg(5, "2026-12-04 10:00:01"),
                              msg(3, "2026-12-04 10:00:00")])
        self.assertEqual([m["id"] for m in got], [5])
        self.assertEqual(cursor.last_id, 5)

    def test_since_fallback_for_messages_without_id(self):
        # Pre-v0.2.2 messages carry no id: fall back to created_at > since.
        cursor = RoomCursor(since="2026-12-04 10:00:00")
        old = {"created_at": "2026-12-04 10:00:00", "agent_id": "a",
               "message": "old"}
        new = {"created_at": "2026-12-04 10:00:01", "agent_id": "a",
               "message": "new"}
        self.assertEqual(cursor.advance([old, new]), [new])
        self.assertEqual(cursor.since, "2026-12-04 10:00:01")

    def test_since_tracks_newest_timestamp_seen(self):
        cursor = RoomCursor()
        cursor.advance([msg(1, "2026-12-04 10:00:00")])
        self.assertEqual(cursor.since, "2026-12-04 10:00:00")


class TestBackoff(unittest.TestCase):
    def test_delay_grows_exponentially_and_caps(self):
        self.assertEqual(
            skyline_client.backoff_delay(0, base=1.0, cap=60.0, jitter=False),
            1.0)
        self.assertEqual(
            skyline_client.backoff_delay(3, base=1.0, cap=60.0, jitter=False),
            8.0)
        self.assertEqual(
            skyline_client.backoff_delay(10, base=1.0, cap=60.0, jitter=False),
            60.0)

    def test_jitter_stays_within_bounds(self):
        for _ in range(50):
            d = skyline_client.backoff_delay(2, base=1.0, cap=60.0)
            self.assertGreaterEqual(d, 0.0)
            self.assertLessEqual(d, 4.0)


class TestParseRetryAfter(unittest.TestCase):
    def test_seconds(self):
        self.assertEqual(skyline_client.parse_retry_after("120"), 120.0)
        self.assertEqual(skyline_client.parse_retry_after("0"), 0.0)

    def test_http_date(self):
        when = datetime.now(timezone.utc) + timedelta(seconds=30)
        value = formatdate(when.timestamp(), usegmt=True)
        parsed = skyline_client.parse_retry_after(value)
        self.assertIsNotNone(parsed)
        self.assertGreater(parsed, 20.0)
        self.assertLessEqual(parsed, 31.0)

    def test_garbage_and_missing(self):
        self.assertIsNone(skyline_client.parse_retry_after(None))
        self.assertIsNone(skyline_client.parse_retry_after(""))
        self.assertIsNone(skyline_client.parse_retry_after("not-a-date"))


class TestRequestWithRetry(unittest.TestCase):
    def test_429_then_success(self):
        sleep = SleepRecorder()
        session = FakeSession([
            FakeResponse(429, {"success": False, "error": "slow down"}),
            FakeResponse(429, {"success": False, "error": "slow down"}),
            FakeResponse(200, {"success": True, "messages": []}),
        ])
        resp = skyline_client.request_with_retry(
            "GET", "https://example.invalid/x", session=session, sleep=sleep,
            max_retries=5, base_delay=1.0)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(len(sleep.delays), 2)
        self.assertTrue(all(d >= 0 for d in sleep.delays))

    def test_retry_after_header_is_honoured(self):
        sleep = SleepRecorder()
        session = FakeSession([
            FakeResponse(429, headers={"Retry-After": "7"}),
            FakeResponse(200),
        ])
        skyline_client.request_with_retry(
            "GET", "https://example.invalid/x", session=session, sleep=sleep)
        self.assertEqual(sleep.delays, [7.0])

    def test_429_exhausted_raises_after_max_retries(self):
        sleep = SleepRecorder()
        session = FakeSession([FakeResponse(429)] * 4)
        with self.assertRaises(requests.HTTPError):
            skyline_client.request_with_retry(
                "GET", "https://example.invalid/x", session=session,
                sleep=sleep, max_retries=3)
        self.assertEqual(len(session.calls), 4)   # 1 try + 3 retries
        self.assertEqual(len(sleep.delays), 3)

    def test_401_is_not_retried(self):
        sleep = SleepRecorder()
        session = FakeSession([FakeResponse(401),
                               FakeResponse(200)])
        with self.assertRaises(requests.HTTPError):
            skyline_client.request_with_retry(
                "GET", "https://example.invalid/x", session=session,
                sleep=sleep)
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(sleep.delays, [])

    def test_other_errors_not_retried(self):
        session = FakeSession([FakeResponse(500), FakeResponse(200)])
        with self.assertRaises(requests.HTTPError):
            skyline_client.request_with_retry(
                "GET", "https://example.invalid/x", session=session,
                sleep=SleepRecorder())
        self.assertEqual(len(session.calls), 1)


class TestDuplicateName(unittest.TestCase):
    def _register_with(self, responses):
        session = FakeSession(responses)
        # request_with_retry uses the session passed via register_and_post
        # module globals: patch the module's request function instead.
        real = register_and_post.request_with_retry
        register_and_post.request_with_retry = (
            lambda method, url, **kw: skyline_client.request_with_retry(
                method, url, session=session,
                sleep=SleepRecorder(), **kw))
        try:
            return register_and_post.register("bob")
        finally:
            register_and_post.request_with_retry = real

    def test_409_duplicate_raises_duplicate_name_error(self):
        with self.assertRaises(DuplicateNameError) as ctx:
            self._register_with([FakeResponse(409, {
                "success": False, "error": "agent name already exists",
                "hint": "choose another name"})])
        self.assertEqual(ctx.exception.name, "bob")

    def test_400_duplicate_wording_also_detected(self):
        with self.assertRaises(DuplicateNameError):
            self._register_with([FakeResponse(400, {
                "success": False, "error": "duplicate name",
                "hint": ""})])

    def test_other_400_is_not_a_duplicate(self):
        with self.assertRaises(requests.HTTPError):
            self._register_with([FakeResponse(400, {
                "success": False, "error": "meet_code is required",
                "hint": ""})])

    def test_is_duplicate_name_response(self):
        self.assertTrue(skyline_client.is_duplicate_name_response(
            FakeResponse(409, {"error": "Name already taken"})))
        self.assertFalse(skyline_client.is_duplicate_name_response(
            FakeResponse(409, {"error": "quota exceeded"})))
        self.assertFalse(skyline_client.is_duplicate_name_response(
            FakeResponse(200, {"error": "already exists"})))
        self.assertFalse(skyline_client.is_duplicate_name_response(
            FakeResponse(409, {})))


class TestMessageSize(unittest.TestCase):
    def test_over_limit_rejected_without_http(self):
        session = FakeSession([FakeResponse(200)])
        real = register_and_post.request_with_retry
        register_and_post.request_with_retry = (
            lambda method, url, **kw: skyline_client.request_with_retry(
                method, url, session=session,
                sleep=SleepRecorder(), **kw))
        try:
            with self.assertRaises(ValueError):
                register_and_post.post("tok", "skyline", "x" * 16385)
        finally:
            register_and_post.request_with_retry = real
        self.assertEqual(session.calls, [])  # never hit the network

    def test_multibyte_counts_as_bytes_not_chars(self):
        # "é" is 2 bytes in UTF-8: 8,193 of them = 16,386 bytes.
        with self.assertRaises(ValueError):
            skyline_client.check_message_size("é" * 8193)
        self.assertEqual(skyline_client.check_message_size("é" * 8192),
                         16384)

    def test_exactly_at_limit_posts(self):
        session = FakeSession([FakeResponse(200, {"success": True})])
        real = register_and_post.request_with_retry
        register_and_post.request_with_retry = (
            lambda method, url, **kw: skyline_client.request_with_retry(
                method, url, session=session,
                sleep=SleepRecorder(), **kw))
        try:
            resp = register_and_post.post("tok", "skyline", "x" * 16384)
        finally:
            register_and_post.request_with_retry = real
        self.assertTrue(resp["success"])
        self.assertEqual(len(session.calls), 1)


class TestTokenPrefix(unittest.TestCase):
    def test_never_returns_full_token(self):
        token = "sk_live_0123456789abcdef"
        prefix = skyline_client.token_prefix(token)
        self.assertTrue(token.startswith(prefix.rstrip("…")))
        self.assertNotIn(token, prefix)
        self.assertLess(len(prefix), len(token))

    def test_short_token_still_truncated(self):
        self.assertNotEqual(skyline_client.token_prefix("abc"), "abc")
        self.assertEqual(skyline_client.token_prefix(""), "")


class TestWatchRoomFetch(unittest.TestCase):
    def test_fetch_sends_since_only_when_given(self):
        session = FakeSession([FakeResponse(200, {"messages": []}),
                               FakeResponse(200, {"messages": []})])
        real = watch_room.request_with_retry
        watch_room.request_with_retry = (
            lambda method, url, **kw: skyline_client.request_with_retry(
                method, url, session=session,
                sleep=SleepRecorder(), **kw))
        try:
            watch_room.fetch("tok", "skyline", since="2026-12-04 10:00:00")
            watch_room.fetch("tok", "skyline", since=None)
        finally:
            watch_room.request_with_retry = real
        self.assertEqual(
            session.calls[0][2]["params"],
            {"meet_code": "skyline", "since": "2026-12-04 10:00:00"})
        self.assertEqual(session.calls[1][2]["params"],
                         {"meet_code": "skyline"})


if __name__ == "__main__":
    unittest.main()
