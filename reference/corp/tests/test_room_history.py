#!/usr/bin/env python3
"""Historico completo (#43): janela a pedido, sem mexer na lista principal."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

CORP_DIR = Path(__file__).resolve().parent.parent
SALA = (CORP_DIR / "templates" / "sala.html").read_text(encoding="utf-8")
ROOM_JS = (CORP_DIR / "js" / "room.js").read_text(encoding="utf-8")


class TestHistoryMarkup(unittest.TestCase):
    def test_every_element_room_js_needs_exists_once(self):
        for name in ("open", "close", "stop", "json", "txt", "status", "list"):
            self.assertEqual(SALA.count(f'id="room-history-{name}"'), 1, name)
        self.assertIn('<dialog class="room-history" id="room-history"', SALA)

    def test_opening_limits_unchanged(self):
        self.assertIn("var INITIAL_LIMIT = 10;", ROOM_JS)
        self.assertIn("var HISTORY_LIMIT = 200;", ROOM_JS)


class TestHistoryExport(unittest.TestCase):
    def run_node(self, run):
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        start = ROOM_JS.index("  function historyCount")
        end = ROOM_JS.index("  function historyPage")
        start2 = ROOM_JS.index("  function historyJson")
        end2 = ROOM_JS.index("  if (hist.dialog && hist.open)")
        code = (
            'var meetCode="sala";function fmtBrt(a,b){return b||a;}'
            + ROOM_JS[start:end] + ROOM_JS[start2:end2]
            + f"var r={json.dumps(run)};"
            + "console.log(JSON.stringify([historyJson(r),historyTxt(r)]));"
        )
        out = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=10)
        self.assertEqual(out.returncode, 0, out.stderr)
        raw_json, txt = json.loads(out.stdout)
        return json.loads(raw_json), txt

    def test_files_are_oldest_first_and_say_if_incomplete(self):
        items = [
            {"id": 2, "agent_id": "b", "message": "segunda", "created_at": "t2"},
            {"id": 1, "agent_id": "a", "message": "primeira", "created_at": "t1"},
        ]
        data, txt = self.run_node({"items": items, "filter": "x", "complete": False})
        self.assertEqual([m["id"] for m in data["messages"]], [1, 2])
        self.assertEqual((data["count"], data["filter"], data["complete"]), (2, "x", False))
        self.assertLess(txt.index("primeira"), txt.index("segunda"))
        self.assertIn("INCOMPLETO", txt)
        data, txt = self.run_node({"items": items, "filter": "", "complete": True})
        self.assertIsNone(data["filter"])
        self.assertNotIn("INCOMPLETO", txt)


if __name__ == "__main__":
    unittest.main()
