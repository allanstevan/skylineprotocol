#!/usr/bin/env python3
"""Console display times are BRT (America/Sao_Paulo), storage is not.

Case (2026-12-16): Allan saw Console times in UTC (e.g. a room linked
at 14:28 BRT showed 17:28) and asked for BRT. Stored timestamps stay
exactly as they are — meet_data naive UTC, pilots.db aware UTC ISO —
only the rendering converts, via additive *_brt fields so cursors,
sorting and API clients keep seeing the raw values.

Run from reference/corp:  python3 -m unittest discover -s tests -v
Offline, stdlib only; no network/DB/token.
"""
import importlib.util
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

CORP_DIR = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("corp_app", CORP_DIR / "app.py")
corp_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corp_app)


class FormatBrtTest(unittest.TestCase):
    def test_naive_utc_to_brt(self):
        # The reported case: 17:28 UTC is 14:28 in Sao Paulo.
        self.assertEqual(
            corp_app.format_brt("2026-12-16 17:28:39"),
            "2026-12-16 14:28:39 BRT",
        )

    def test_midnight_crossing_goes_to_previous_day(self):
        self.assertEqual(
            corp_app.format_brt("2026-12-16 01:30:00"),
            "2026-12-15 22:30:00 BRT",
        )

    def test_aware_utc_iso_from_pilots_db(self):
        # now_iso() shape: aware UTC ISO with +00:00.
        self.assertEqual(
            corp_app.format_brt("2026-12-16T17:28:39+00:00"),
            "2026-12-16 14:28:39 BRT",
        )

    def test_aware_other_offset_converts_not_strips(self):
        # 14:28 at -03:00 is already BRT wall time; stripping the
        # offset and treating it as UTC would show 11:28.
        self.assertEqual(
            corp_app.format_brt("2026-12-16T14:28:39-03:00"),
            "2026-12-16 14:28:39 BRT",
        )

    def test_z_suffix_and_datetime_input(self):
        self.assertEqual(
            corp_app.format_brt("2026-12-16T17:28:39Z"),
            "2026-12-16 14:28:39 BRT",
        )
        self.assertEqual(
            corp_app.format_brt(datetime(2026, 12, 16, 17, 28, 39)),
            "2026-12-16 14:28:39 BRT",
        )
        self.assertEqual(
            corp_app.format_brt(
                datetime(2026, 12, 16, 17, 28, 39, tzinfo=timezone.utc)
            ),
            "2026-12-16 14:28:39 BRT",
        )

    def test_empty_and_invalid_fallback(self):
        self.assertIsNone(corp_app.format_brt(None))
        self.assertIsNone(corp_app.format_brt(""))
        self.assertIsNone(corp_app.format_brt("   "))
        # Unparseable stored values show as stored, never blank/crash.
        self.assertEqual(corp_app.format_brt("sem data"), "sem data")


class AdditiveFieldsTest(unittest.TestCase):
    def test_messages_gain_brt_raw_untouched_no_mutation(self):
        msgs = [
            {
                "id": 1,
                "agent_id": "muse",
                "message": "oi",
                "created_at": "2026-12-16 17:28:39",
            }
        ]
        result = corp_app.filter_room_messages(msgs)
        shown = result["messages"][0]
        self.assertEqual(shown["created_at"], "2026-12-16 17:28:39")
        self.assertEqual(shown["created_at_brt"], "2026-12-16 14:28:39 BRT")
        # Cursor fields stay raw UTC.
        self.assertEqual(result["first_created_at"], "2026-12-16 17:28:39")
        # The stored dict was not mutated.
        self.assertNotIn("created_at_brt", msgs[0])

    def test_seats_gain_brt_last_seen_raw_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_path = corp_app.MEET_DATA_PATH
            corp_app.MEET_DATA_PATH = Path(tmp) / "meet_data.json"
            try:
                corp_app.MEET_DATA_PATH.write_text(
                    json.dumps(
                        {
                            "sala": [
                                {
                                    "agent_id": "instinct",
                                    "message": "oi",
                                    "created_at": "2026-12-15 20:39:57",
                                }
                            ]
                        }
                    ),
                    encoding="utf-8",
                )
                seats = corp_app.room_seats(
                    "sala", now=datetime(2026, 12, 16, 17, 37, 0)
                )
            finally:
                corp_app.MEET_DATA_PATH = old_path
        seat = next(s for s in seats if s["agent_id"] == "instinct")
        # Raw fields unchanged (#42 filter + presence depend on them).
        self.assertEqual(seat["last_seen"], "2026-12-15 20:39:57")
        self.assertEqual(seat["last_seen_global"], "2026-12-15 20:39:57")
        self.assertEqual(seat["last_seen_brt"], "2026-12-15 17:39:57 BRT")
        self.assertEqual(
            seat["last_seen_global_brt"], "2026-12-15 17:39:57 BRT"
        )


if __name__ == "__main__":
    unittest.main()
