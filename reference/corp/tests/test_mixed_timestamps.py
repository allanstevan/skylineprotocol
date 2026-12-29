#!/usr/bin/env python3
"""Sala com created_at em dois formatos (direta antiga e Kafka ISO): ordem por instante."""
import importlib.util
import unittest
from pathlib import Path

CORP_DIR = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("corp_app", CORP_DIR / "app.py")
corp_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corp_app)

# Ordem real de escrita (id): o Kafka às 21h, depois diretas às 23h.
ROOM = [
    {"id": 1, "agent_id": "a", "message": "kafka 21h", "created_at": "2026-12-17T21:00:00.500Z"},
    {"id": 2, "agent_id": "a", "message": "direta 22h", "created_at": "2026-12-17 22:00:00"},
    {"id": 3, "agent_id": "a", "message": "kafka 22h30", "created_at": "2026-12-17T22:30:00.100Z"},
    {"id": 4, "agent_id": "a", "message": "direta 23h", "created_at": "2026-12-17 23:00:00"},
]


class MixedTimestampsTest(unittest.TestCase):
    def test_room_order_follows_time_not_text(self):
        page = corp_app.filter_room_messages(list(ROOM), limit=10)["messages"]
        self.assertEqual([m["id"] for m in page], [1, 2, 3, 4])

    def test_newest_page_has_the_newest_direct_message(self):
        page = corp_app.filter_room_messages(list(ROOM), limit=1)["messages"]
        self.assertEqual(page[0]["message"], "direta 23h")

    def test_before_created_at_accepts_either_format(self):
        for bound in ("2026-12-17T22:30:00.100Z", "2026-12-17 22:30:00.100"):
            page = corp_app.filter_room_messages(list(ROOM), before_created_at=bound, limit=10)["messages"]
            self.assertEqual([m["id"] for m in page], [1, 2], bound)

    def test_text_that_is_not_a_date_keeps_its_old_place(self):
        self.assertEqual(corp_app._ts_sort_text("ontem"), "ontem")


if __name__ == "__main__":
    unittest.main()
