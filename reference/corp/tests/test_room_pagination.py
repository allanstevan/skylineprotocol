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

    def test_button_above_list_hidden_until_older_exist(self):
        btn = SALA.index('id="room-load-older"')
        lst = SALA.index('id="room-messages"')
        self.assertLess(btn, lst)
        self.assertIn('id="room-load-older" hidden', SALA)
        self.assertIn("Carregar mensagens anteriores", SALA)
        self.assertIn("loadOlderBtn.hidden = !hasMoreOlder;", ROOM_JS)

    def test_button_label_remaining_and_loading(self):
        self.assertIn('" (restam " + remaining + ")"', ROOM_JS)
        self.assertIn("A carregar mensagens anteriores", ROOM_JS)
        self.assertIn("loadOlderBtn.disabled = loading || !hasMoreOlder;", ROOM_JS)

    def test_status_shows_shown_of_total(self):
        self.assertIn('"A mostrar as últimas " + shownCount + " de " + totalCount', ROOM_JS)

    def test_prepend_preserves_scroll_position(self):
        self.assertIn("var beforeHeight = document.body.scrollHeight;", ROOM_JS)
        self.assertIn(
            "window.scrollTo(0, beforeY + (document.body.scrollHeight - beforeHeight));",
            ROOM_JS,
        )
        self.assertIn("list.insertBefore(frag, list.firstChild);", ROOM_JS)

    def test_poll_appends_new_only_and_toggle_preserved(self):
        self.assertIn("setInterval(pollNew, 15000)", ROOM_JS)
        self.assertIn("params.after_id = maxId;", ROOM_JS)
        self.assertIn('id="view-btn-mensagens"', SALA)
        self.assertIn('id="view-btn-mesa"', SALA)
        self.assertIn('id="room-composer"', SALA)

    def test_button_mobile_full_width(self):
        self.assertIn(".room-load-older { display: block; width: 100%;", PILOT_CSS)
        self.assertIn(".room-load-older[hidden] { display: none; }", PILOT_CSS)


if __name__ == "__main__":
    unittest.main()
