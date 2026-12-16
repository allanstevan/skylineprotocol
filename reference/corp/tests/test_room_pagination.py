#!/usr/bin/env python3
"""Pagination of Mensagens view: latest 10, +25 older per click."""
import unittest
from pathlib import Path

CORP_DIR = Path(__file__).resolve().parent.parent
SALA = (CORP_DIR / "templates" / "sala.html").read_text(encoding="utf-8")
ROOM_JS = (CORP_DIR / "js" / "room.js").read_text(encoding="utf-8")
PILOT_CSS = (CORP_DIR / "css" / "pilot.css").read_text(encoding="utf-8")


class TestPaginationLimits(unittest.TestCase):
    def test_initial_latest_10_older_25(self):
        self.assertIn("var INITIAL_LIMIT = 10;", ROOM_JS)
        self.assertIn("var OLDER_LIMIT = 25;", ROOM_JS)
        self.assertIn("fetchMessages({ q: query }, INITIAL_LIMIT)", ROOM_JS)
        self.assertIn("fetchMessages(cursor, OLDER_LIMIT)", ROOM_JS)
        self.assertNotIn("messages?limit=50", ROOM_JS)

    def test_button_below_list_hidden_until_older_exist(self):
        # Newest first: older messages appear below, button below too.
        btn = SALA.index('id="room-load-older"')
        lst = SALA.index('id="room-messages"')
        self.assertGreater(btn, lst)
        self.assertIn('id="room-load-older" hidden', SALA)
        self.assertIn("Carregar mais mensagens anteriores", SALA)
        self.assertIn("loadOlderBtn.hidden = !hasMoreOlder;", ROOM_JS)

    def test_button_label_remaining_and_loading(self):
        self.assertIn('" (restam " + remaining + ")"', ROOM_JS)
        self.assertIn("A carregar mensagens anteriores", ROOM_JS)
        self.assertIn("loadOlderBtn.disabled = loading || !hasMoreOlder;", ROOM_JS)

    def test_status_shows_shown_of_total(self):
        self.assertIn('"A mostrar as últimas " + shownCount + " de " + totalCount', ROOM_JS)

    def test_newest_first_everywhere(self):
        # Initial, load-older and poll all render newest first.
        self.assertEqual(ROOM_JS.count("newestFirst(data.messages)"), 3)
        self.assertIn("return ib - ia;", ROOM_JS)

    def test_load_older_appends_below_poll_prepends_top(self):
        self.assertIn("list.appendChild(frag);", ROOM_JS)
        self.assertIn("if (added) list.insertBefore(frag, list.firstChild);", ROOM_JS)
        self.assertIn("function nearTop()", ROOM_JS)

    def test_no_duplicates_dedupe_by_id(self):
        self.assertIn("if (seen.has(k)) return;", ROOM_JS)
        self.assertIn('return "id:" + id;', ROOM_JS)

    def test_poll_appends_new_only_and_toggle_preserved(self):
        self.assertIn("setInterval(pollNew, 15000)", ROOM_JS)
        self.assertIn("params.after_id = maxId;", ROOM_JS)
        self.assertIn('id="view-btn-mensagens"', SALA)
        self.assertIn('id="view-btn-mesa"', SALA)
        self.assertIn('id="room-composer"', SALA)

    def test_button_mobile_full_width(self):
        self.assertIn(".room-load-older { display: block; width: 100%;", PILOT_CSS)
        self.assertIn(".room-load-older[hidden] { display: none; }", PILOT_CSS)


class TestNewestFirstFunction(unittest.TestCase):
    def test_sort_descending_by_id_and_legacy_timestamp(self):
        import json, shutil, subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        start = ROOM_JS.index("function newestFirst")
        end = ROOM_JS.index("function renderMessage")
        snippet = (
            "function messageId(m){var id=parseInt(m.id,10);return isNaN(id)?null:id;}"
            + ROOM_JS[start:end]
            + "var msgs=[{id:1,created_at:'2026-12-06 10:00:00'},"
              "{id:38,created_at:'2026-12-16 14:00:00'},"
              "{id:20,created_at:'2026-12-10 10:00:00'}];"
              "console.log(JSON.stringify(newestFirst(msgs).map(function(m){return m.id;})));"
        )
        out = subprocess.run([node, "-e", snippet], capture_output=True, text=True, timeout=10)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout.strip()), [38, 20, 1])


if __name__ == "__main__":
    unittest.main()
