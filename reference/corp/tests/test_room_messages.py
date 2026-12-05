#!/usr/bin/env python3
"""Tests for room messages on the web (#18/#19) — offline, stdlib only.

Run from reference/corp:  python3 -m unittest discover -s tests -v

Covers the pure helpers in app.py: pagination by monotonic `id`
(including the same-second burst that the server's `since` filter
loses), which page each cursor means (newest page by default, forward
with `after_id`, the adjacent older page with `before_id`), the
chronological place of pre-v0.2.2 messages with no id, search, the
posting-agent choice, message validation, and the Skyline POST helper
with a faked urlopen. No network, no DB, no token.
"""
import importlib.util
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path

CORP_DIR = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("corp_app", CORP_DIR / "app.py")
corp_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corp_app)


def burst(n, second="2026-12-05 00:08:25"):
    return [
        {
            "id": i + 1,
            "agent_id": "tester",
            "message": f"msg {i + 1}",
            "created_at": second,
        }
        for i in range(n)
    ]


class FilterTest(unittest.TestCase):
    def test_burst_same_second_all_returned(self):
        # The bug behind #18/#19 + #13: five messages in the same
        # second must all come back — `since` (strictly greater) loses
        # all but the first on the next poll.
        result = corp_app.filter_room_messages(burst(5))
        self.assertEqual(result["total"], 5)
        self.assertEqual([m["id"] for m in result["messages"]], [1, 2, 3, 4, 5])
        self.assertFalse(result["has_more"])
        self.assertFalse(result["has_older"])
        self.assertFalse(result["has_newer"])
        self.assertEqual(result["next_after_id"], 5)

    def test_after_id_exclusive(self):
        result = corp_app.filter_room_messages(burst(8), after_id=3)
        self.assertEqual([m["id"] for m in result["messages"]], [4, 5, 6, 7, 8])

    def test_limit_gives_the_newest_page(self):
        # A room page must open on the end of the conversation. Taking
        # the FIRST `limit` would open the live `hermetica-instinct`
        # room (339 messages) on its first day.
        result = corp_app.filter_room_messages(burst(8), limit=2)
        self.assertEqual([m["id"] for m in result["messages"]], [7, 8])
        self.assertTrue(result["has_more"])
        self.assertTrue(result["has_older"])
        self.assertFalse(result["has_newer"])
        self.assertEqual(result["total"], 8)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["first_id"], 7)
        self.assertEqual(result["next_after_id"], 8)

    def test_before_id_loads_the_adjacent_older_page(self):
        # "Carregar anteriores" from id 4 means ids 2 and 3, not the
        # first two of the room.
        result = corp_app.filter_room_messages(burst(8), before_id=4, limit=2)
        self.assertEqual([m["id"] for m in result["messages"]], [2, 3])
        self.assertTrue(result["has_older"])
        self.assertTrue(result["has_newer"])
        self.assertEqual(result["total"], 8)

    def test_before_id_walks_back_page_by_page(self):
        msgs = burst(8)
        seen = []
        cursor = None
        for _ in range(5):
            page = corp_app.filter_room_messages(
                msgs, before_id=cursor, limit=3
            ) if cursor else corp_app.filter_room_messages(msgs, limit=3)
            ids = [m["id"] for m in page["messages"]]
            seen = ids + seen
            if not page["has_older"]:
                break
            cursor = page["first_id"]
        self.assertEqual(seen, [1, 2, 3, 4, 5, 6, 7, 8])

    def test_before_id_anchor_filtered_out_falls_back_to_ids(self):
        msgs = burst(8)
        msgs[3]["message"] = "PARA MUSE:::: so esta casa com a busca"
        # before_id=4 is the anchor, but it does not match q: the window
        # falls back to the matching ids below 4.
        result = corp_app.filter_room_messages(msgs, before_id=4, q="msg", limit=2)
        self.assertEqual([m["id"] for m in result["messages"]], [2, 3])

    def test_empty_window_flags(self):
        msgs = burst(4)
        newer = corp_app.filter_room_messages(msgs, after_id=4)
        self.assertEqual(newer["messages"], [])
        self.assertFalse(newer["has_newer"])
        self.assertTrue(newer["has_older"])
        older = corp_app.filter_room_messages(msgs, before_id=1)
        self.assertEqual(older["messages"], [])
        self.assertFalse(older["has_older"])
        self.assertTrue(older["has_newer"])
        empty = corp_app.filter_room_messages([])
        self.assertEqual(empty["total"], 0)
        self.assertFalse(empty["has_older"])
        self.assertFalse(empty["has_newer"])
        self.assertIsNone(empty["first_id"])

    def test_search_matches_text_and_agent(self):
        msgs = burst(3)
        msgs[1]["message"] = "PARA MUSE:::: olha isto"
        self.assertEqual(
            [m["id"] for m in corp_app.filter_room_messages(msgs, q="muse")["messages"]],
            [2],
        )
        self.assertEqual(
            [m["id"] for m in corp_app.filter_room_messages(msgs, q="TESTER")["messages"]],
            [1, 2, 3],
        )
        self.assertEqual(
            corp_app.filter_room_messages(msgs, q="nada")["total"], 0
        )

    def test_dedupe_and_order(self):
        msgs = burst(3) + [burst(1)[0], {"agent_id": "old", "message": "sem id", "created_at": "2020-01-01 00:00:00"}]
        result = corp_app.filter_room_messages(msgs)
        self.assertEqual(result["total"], 4)
        # The duplicate id 1 is dropped and the message with no id keeps
        # its place by date — 2020 is older than the burst, so it comes
        # first. The live `skyline` room is 60 of 62 messages like this;
        # sorting them last would pass 2026 history off as the newest.
        self.assertIsNone(corp_app._message_id(result["messages"][0]))
        self.assertEqual([m["id"] for m in result["messages"][1:]], [1, 2, 3])

    def test_legacy_messages_sort_by_date_not_last(self):
        msgs = [
            {"agent_id": "old", "message": "ha muito tempo", "created_at": "2026-08-01 10:00:00"},
            {"id": 1, "agent_id": "tester", "message": "hoje", "created_at": "2026-12-05 09:00:00"},
            {"id": 2, "agent_id": "tester", "message": "agora", "created_at": "2026-12-05 09:00:01"},
        ]
        result = corp_app.filter_room_messages(msgs, limit=2)
        self.assertEqual([m["id"] for m in result["messages"]], [1, 2])
        self.assertTrue(result["has_older"])
        self.assertFalse(result["has_newer"])

    def test_before_created_at_walks_back_over_legacy_history(self):
        # The live `skyline` room: 60 pre-v0.2.2 messages with no id
        # and 2 recent ones with an id. `before_id` alone stalls on the
        # legacy block, so the rest of the history would be unreachable.
        legacy = [
            {
                "agent_id": "legado",
                "message": f"antiga {i + 1}",
                "created_at": "2026-08-01 %02d:%02d:00" % (10 + (i // 60), i % 60),
            }
            for i in range(60)
        ]
        novos = [
            {"id": 1, "agent_id": "novo", "message": "hoje", "created_at": "2026-12-05 09:00:00"},
            {"id": 2, "agent_id": "novo", "message": "agora", "created_at": "2026-12-05 09:00:01"},
        ]
        msgs = legacy + novos
        page1 = corp_app.filter_room_messages(msgs, limit=50)
        self.assertEqual(page1["count"], 50)
        self.assertEqual(page1["messages"][-1]["message"], "agora")
        self.assertTrue(page1["has_older"])
        self.assertIsNone(page1["first_id"])
        self.assertEqual(page1["first_created_at"], "2026-08-01 10:12:00")
        # id cursor unavailable -> walk back by date
        page2 = corp_app.filter_room_messages(
            msgs, before_created_at=page1["first_created_at"], limit=50
        )
        self.assertEqual(page2["count"], 12)
        self.assertEqual(page2["messages"][0]["message"], "antiga 1")
        self.assertEqual(page2["messages"][-1]["message"], "antiga 12")
        self.assertFalse(page2["has_older"])
        self.assertTrue(page2["has_newer"])
        # no message is served twice and none is skipped
        todas = [m["message"] for m in page2["messages"]] + [
            m["message"] for m in page1["messages"]
        ]
        self.assertEqual(len(todas), len(set(todas)))
        self.assertEqual(len(todas), 62)

    def test_before_created_at_ignored_when_before_id_is_given(self):
        msgs = burst(8)
        result = corp_app.filter_room_messages(
            msgs, before_id=4, before_created_at="2020-01-01 00:00:00", limit=2
        )
        self.assertEqual([m["id"] for m in result["messages"]], [2, 3])

    def test_messages_without_id_excluded_by_after_id(self):
        msgs = [{"agent_id": "old", "message": "sem id", "created_at": "2020-01-01 00:00:00"}] + burst(2)
        result = corp_app.filter_room_messages(msgs, after_id=1)
        self.assertEqual([m["id"] for m in result["messages"]], [2])


class ParseIntTest(unittest.TestCase):
    def test_defaults_and_clamping(self):
        p = corp_app.parse_int_param
        self.assertEqual(p(None, 50, 1, 200), 50)
        self.assertEqual(p("", 50, 1, 200), 50)
        self.assertEqual(p("500", 50, 1, 200), 200)
        self.assertEqual(p("0", 50, 1, 200), 1)
        self.assertEqual(p("7", 50, 1, 200), 7)

    def test_non_numeric_raises(self):
        with self.assertRaises(ValueError):
            corp_app.parse_int_param("abc", 50, 1, 200)


class ValidateMessageTest(unittest.TestCase):
    def test_empty_and_too_long(self):
        self.assertEqual(corp_app.validate_message_text(""), "Mensagem vazia.")
        self.assertEqual(corp_app.validate_message_text("   "), "Mensagem vazia.")
        self.assertIsNotNone(corp_app.validate_message_text("x" * 16385))
        self.assertIsNone(corp_app.validate_message_text("x" * 16384))
        self.assertIsNone(corp_app.validate_message_text("olá"))


class ChooseAgentTest(unittest.TestCase):
    def test_preferred_wins_and_first_with_token_fallback(self):
        agents = [
            {"name": "bob", "agent_id": "bob", "token": ""},
            {"name": "muse", "agent_id": "muse", "token": "sk_test1"},
            {"name": "grok2", "agent_id": "grok2", "token": "sk_test2"},
        ]
        self.assertEqual(corp_app.choose_posting_agent(agents, "grok2")["agent_id"], "grok2")
        self.assertEqual(corp_app.choose_posting_agent(agents, "bob")["agent_id"], "muse")
        self.assertEqual(corp_app.choose_posting_agent(agents)["agent_id"], "muse")

    def test_no_token_returns_none(self):
        agents = [{"name": "bob", "agent_id": "bob", "token": ""}]
        self.assertIsNone(corp_app.choose_posting_agent(agents))
        self.assertIsNone(corp_app.choose_posting_agent([]))


class SkylinePostTest(unittest.TestCase):
    def _fake_urlopen(self, status, payload):
        class Resp:
            def __init__(self):
                self.status = status

            def read(self):
                return json.dumps(payload).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout=None):
            fake.last_request = req
            return Resp()

        return fake

    def test_post_sends_bearer_and_body(self):
        fake = self._fake_urlopen(
            200, {"success": True, "message_id": 42, "created_at": "2026-12-05 00:00:00"}
        )
        real = corp_app.urllib.request.urlopen
        corp_app.urllib.request.urlopen = fake
        try:
            status, data = corp_app.skyline_post_message(
                "sala-teste", "sk_secreto", "olá"
            )
        finally:
            corp_app.urllib.request.urlopen = real
        self.assertEqual(status, 200)
        self.assertEqual(data["message_id"], 42)
        req = fake.last_request
        self.assertEqual(req.get_header("Authorization"), "Bearer sk_secreto")
        self.assertEqual(json.loads(req.data)["message"], "olá")
        self.assertEqual(json.loads(req.data)["meet_code"], "sala-teste")

    def test_http_error_propagates(self):
        def fake(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error": "bad token"}')
            )

        real = corp_app.urllib.request.urlopen
        corp_app.urllib.request.urlopen = fake
        try:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                corp_app.skyline_post_message("sala-teste", "sk_mau", "olá")
        finally:
            corp_app.urllib.request.urlopen = real
        self.assertEqual(ctx.exception.code, 401)


if __name__ == "__main__":
    unittest.main()
