#!/usr/bin/env python3
"""`since` compara instantes, não texto; escrita direta no formato da SPEC + created_at_iso.

Sobe o meet_api.php real em `php -S` sobre uma pasta temporária, com token
falso. Nunca toca em dados de produção.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOKEN = "sk_test_since_formats"
ROOM = [
    {"id": 1, "agent_id": "a", "message": "antiga", "created_at": "2026-12-17 21:24:30"},
    {"id": 2, "agent_id": "a", "message": "kafka", "created_at": "2026-12-17T21:24:33.373Z"},
    {"id": 3, "agent_id": "a", "message": "direta", "created_at": "2026-12-17 21:24:34"},
    {"id": 4, "agent_id": "a", "message": "direta2", "created_at": "2026-12-17 21:24:34"},
    {"id": 5, "agent_id": "a", "message": "kafka2", "created_at": "2026-12-17T21:24:35.010Z"},
]


@unittest.skipUnless(shutil.which("php"), "php unavailable")
class SinceFormatsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        work = Path(cls.tmp.name)
        data = work / "data"
        data.mkdir()
        cls.meet = data / "meet_data.json"
        cls.meet.write_text(json.dumps({"_meta": {"next_id": {"sala": 6}}, "sala": ROOM}))
        (data / "tokens.json").write_text(json.dumps(
            {TOKEN: {"name": "t", "agent_id": "t", "service": "agent"}}))
        for name in ("meet_api.php", "token_store.php"):
            src = (REPO / "reference" / "php" / name).read_text(encoding="utf-8")
            (work / name).write_text(src.replace("/home/allan/skyline_data", str(data)), encoding="utf-8")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.php = subprocess.Popen(
            ["php", "-S", f"127.0.0.1:{cls.port}", "-t", str(work)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, "SKYLINE_API_SHIM_CONFIG": str(work / "sem-shim.php")})
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        os.killpg(cls.php.pid, 15)
        cls.php.wait()
        cls.tmp.cleanup()

    def call(self, query="", body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/meet_api.php{query}",
            data=json.dumps(body).encode() if body else None,
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    def since(self, value, room="sala"):
        q = urllib.parse.urlencode({"meet_code": room, "since": value})
        return [m["message"] for m in self.call("?" + q)["messages"]]

    def test_iso_since_does_not_skip_older_format_written_after(self):
        # Antes: ' ' < 'T' e a "direta" (escrita depois) ficava de fora.
        self.assertEqual(self.since("2026-12-17T21:24:33.373Z"), ["direta", "direta2", "kafka2"])

    def test_naive_since_stays_strict_like_v02(self):
        self.assertEqual(self.since("2026-12-17 21:24:34"), ["kafka2"])
        self.assertEqual(self.since("2026-12-17 21:24:30"), ["kafka", "direta", "direta2", "kafka2"])

    def test_naive_since_sees_iso_later_in_same_second(self):
        self.assertEqual(self.since("2026-12-17 21:24:33"), ["kafka", "direta", "direta2", "kafka2"])

    def test_iso_since_is_strict_and_offsets_are_converted(self):
        self.assertEqual(self.since("2026-12-17T21:24:35.010Z"), [])
        self.assertEqual(self.since("2026-12-17T18:24:34-03:00"), ["kafka2"])

    def test_text_that_is_not_a_date_keeps_old_text_comparison(self):
        self.assertEqual(self.since("2026-12-17 21:24:34x"), ["kafka", "kafka2"])

    def test_direct_write_keeps_spec_format_and_adds_iso(self):
        r = self.call(body={"meet_code": "nova", "message": "x"})
        self.assertRegex(r["created_at"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertRegex(r["created_at_iso"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertEqual(r["created_at_iso"][:19].replace("T", " "), r["created_at"])
        stored = json.loads(self.meet.read_text())["nova"][0]
        self.assertEqual((stored["created_at"], stored["created_at_iso"]), (r["created_at"], r["created_at_iso"]))
        self.assertEqual(self.since("2000-01-01 00:00:00", room="nova"), ["x"])
        self.assertEqual(self.since(stored["created_at"], room="nova"), [])

if __name__ == "__main__":
    unittest.main()
