#!/usr/bin/env python3
"""Presence regression: `online` is GLOBAL activity, not this room's.

Case (2026-12-16): instinct last posted in hermetica-instinct on
2026-12-12 but in fritadeira on 2026-12-15 20:39 UTC; at 2026-12-16
17:37 UTC the Console showed her Offline in the ADM room even though
global activity was ~21h old, inside the 24h window.

Run from reference/corp:  python3 -m unittest discover -s tests -v
Offline, stdlib only; meet_data is a temp file, no network/DB/token.
"""
import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

CORP_DIR = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("corp_app", CORP_DIR / "app.py")
corp_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corp_app)

NOW = datetime(2026, 12, 16, 17, 37, 0)  # naive UTC, complaint moment


def msg(aid, ts, text="oi"):
    return {"agent_id": aid, "message": text, "created_at": ts}


class PresenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_path = corp_app.MEET_DATA_PATH
        corp_app.MEET_DATA_PATH = Path(self.tmp.name) / "meet_data.json"

    def tearDown(self):
        corp_app.MEET_DATA_PATH = self.old_path
        self.tmp.cleanup()

    def write(self, data):
        corp_app.MEET_DATA_PATH.write_text(json.dumps(data), encoding="utf-8")

    def seat(self, seats, aid):
        return next(s for s in seats if s["agent_id"] == aid)

    def test_active_in_other_room_is_online_here(self):
        self.write({
            "hermetica-instinct": [
                msg("instinct", "2026-12-12 18:25:26", "adm antiga"),
            ],
            "fritadeira": [
                msg("instinct", "2026-12-15 20:39:57", "fritadeira"),
            ],
            "_meta": {"next_id": {"hermetica-instinct": 381}},
        })
        s = self.seat(corp_app.room_seats("hermetica-instinct", now=NOW), "instinct")
        self.assertTrue(s["online"])
        # last_seen stays THIS room (#42 participants filter depends on it)
        self.assertEqual(s["last_seen"], "2026-12-12 18:25:26")
        self.assertEqual(s["last_seen_global"], "2026-12-15 20:39:57")
        self.assertEqual(s["last_active_room"], "fritadeira")
        self.assertEqual(s["last_message"], "adm antiga")

    def test_stale_everywhere_is_offline(self):
        self.write({
            "sala": [msg("hermetica", "2026-10-25 10:00:00")],
            "outra": [msg("hermetica", "2026-10-26 10:00:00")],
        })
        s = self.seat(corp_app.room_seats("sala", now=NOW), "hermetica")
        self.assertFalse(s["online"])
        self.assertEqual(s["last_active_room"], "outra")

    def test_boundary_24h_exact_online_plus_one_second_offline(self):
        edge = NOW - timedelta(hours=24)
        self.write({"sala": [], "outra": [
            msg("edge", edge.strftime("%Y-%m-%d %H:%M:%S")),
            msg("past", (edge - timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S")),
        ]})
        seats = corp_app.room_seats("sala", ["edge", "past"], now=NOW)
        self.assertTrue(self.seat(seats, "edge")["online"])
        self.assertFalse(self.seat(seats, "past")["online"])

    def test_aware_timestamp_converted_to_utc_not_stripped(self):
        # 2026-12-16T15:37:00-03:00 == 18:37 UTC, i.e. AFTER NOW in UTC;
        # stripping tzinfo would make it look 2h old. Either way online,
        # so use a case that flips: 14:37-03:00 == 17:37 UTC == NOW.
        # Stripped it would be 3h old (still online); instead check the
        # stored global timestamp is the UTC conversion.
        self.write({"sala": [], "outra": [
            msg("tz", "2026-12-16T14:37:00-03:00"),
        ]})
        s = self.seat(corp_app.room_seats("sala", ["tz"], now=NOW), "tz")
        self.assertEqual(s["last_seen_global"], "2026-12-16 17:37:00")
        self.assertTrue(s["online"])

    def test_extra_agent_never_posted_offline_no_last_seen(self):
        self.write({"sala": [msg("alguem", "2026-12-16 17:00:00")]})
        s = self.seat(corp_app.room_seats("sala", ["fantasma"], now=NOW), "fantasma")
        self.assertFalse(s["online"])
        self.assertIsNone(s["last_seen"])
        self.assertIsNone(s["last_seen_global"])
        self.assertIsNone(s["last_active_room"])


if __name__ == "__main__":
    unittest.main()
