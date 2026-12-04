#!/usr/bin/env python3
"""Tests for scripts/migrate_json_to_sqlite.py and scripts/export_audit_log.py.

Stdlib unittest only, no server, no production data: everything runs
against tests/fixtures/*.example.json (fake tokens, never real ones).

Run:
    python3 tests/migration/test_migrate_json_to_sqlite.py
    python3 -m unittest discover -s tests/migration -v
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MIGRATE = REPO / "scripts" / "migrate_json_to_sqlite.py"
EXPORT = REPO / "scripts" / "export_audit_log.py"
MEET = REPO / "tests" / "fixtures" / "meet_data.example.json"
TOKENS = REPO / "tests" / "fixtures" / "tokens.example.json"


def run(*args: str, expect_ok: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, *args], capture_output=True, text=True)
    if expect_ok and proc.returncode != 0:
        raise AssertionError(f"command failed ({proc.returncode}): {args}\n"
                             f"stdout: {proc.stdout}\nstderr: {proc.stderr}")
    return proc


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "skyline-test.db"

    def tearDown(self):
        self.tmp.cleanup()

    def migrate(self, *extra: str, expect_ok: bool = True) -> subprocess.CompletedProcess:
        return run(str(MIGRATE), "--meet-data", str(MEET), "--tokens", str(TOKENS),
                   "--out", str(self.db), *extra, expect_ok=expect_ok)

    def test_migrate_counts_and_counters(self):
        self.migrate("--verify")
        conn = sqlite3.connect(str(self.db))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0], 2)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0], 2)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM messages WHERE meet_code='skyline'").fetchone()[0], 3)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM messages WHERE meet_code='allan-projects'").fetchone()[0], 2)
            # _meta.next_id was 9 for skyline -> max(9, max_id=3, count=3) + 1 = 10.
            self.assertEqual(
                conn.execute("SELECT next_id FROM counters WHERE meet_code='skyline'").fetchone()[0], 10)
            # allan-projects: declared 3 -> max(3, 2, 2) + 1 = 4.
            self.assertEqual(
                conn.execute("SELECT next_id FROM counters WHERE meet_code='allan-projects'").fetchone()[0], 4)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(
                conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], "1")
        finally:
            conn.close()

    def test_backfill_pre_v022_message_gets_id(self):
        """The message without id gets the lowest free id (3), in file order."""
        self.migrate()
        conn = sqlite3.connect(str(self.db))
        try:
            row = conn.execute(
                "SELECT id, agent_id, created_at_iso FROM messages "
                "WHERE meet_code='skyline' AND message LIKE 'pre-v0.2.2%'").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], 3)
            self.assertEqual(row[1], "muse")
            self.assertEqual(row[2], "2026-12-04T10:02:00-03:00")
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM messages WHERE meet_code='skyline' ORDER BY id")]
            self.assertEqual(ids, [1, 2, 3])  # monotonic, no gap, no duplicate
        finally:
            conn.close()

    def test_tokens_never_stored_in_plaintext(self):
        self.migrate()
        raw = self.db.read_bytes()
        self.assertNotIn(b"sk_test_muse", raw)
        self.assertNotIn(b"sk_test_grok2", raw)
        conn = sqlite3.connect(str(self.db))
        try:
            scheme = conn.execute(
                "SELECT DISTINCT token_scheme FROM agents").fetchall()
            self.assertEqual(scheme, [("sha256-interim",)])
        finally:
            conn.close()

    def test_dry_run_writes_nothing(self):
        proc = self.migrate("--dry-run")
        self.assertIn("dry-run OK", proc.stdout)
        self.assertFalse(self.db.exists())
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_second_run_without_force_refuses(self):
        self.migrate()
        proc = self.migrate(expect_ok=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("exists", proc.stderr)

    def test_refuses_production_paths(self):
        proc = run(str(MIGRATE), "--meet-data", str(MEET), "--tokens", str(TOKENS),
                   "--out", "/home/allan/skyline_data/skyline.db", expect_ok=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("production", proc.stderr)

    def test_corrupt_json_fails_without_writing(self):
        bad = self.dir / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        proc = run(str(MIGRATE), "--meet-data", str(bad), "--tokens", str(TOKENS),
                   "--out", str(self.db), expect_ok=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(self.db.exists())

    def test_report_file(self):
        report = self.dir / "report.json"
        self.migrate("--verify", "--report", str(report))
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(data["rooms"]["skyline"]["messages"], 3)
        self.assertEqual(data["rooms"]["skyline"]["next_id"], 10)
        self.assertEqual(data["agents"], 2)


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "skyline-test.db"
        run(str(MIGRATE), "--meet-data", str(MEET), "--tokens", str(TOKENS),
            "--out", str(self.db))
        self.out = self.dir / "skyline.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_and_verify(self):
        run(str(EXPORT), "export", "--db", str(self.db),
            "--meet-code", "skyline", "--out", str(self.out))
        lines = self.out.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[0].startswith("# "))
        header = json.loads(lines[0][2:])
        self.assertEqual(header["message_count"], 3)
        self.assertEqual(header["meet_code"], "skyline")
        ids = [json.loads(ln)["id"] for ln in lines[1:]]
        self.assertEqual(ids, [1, 2, 3])
        proc = run(str(EXPORT), "verify", str(self.out))
        self.assertIn("verify OK", proc.stdout)

    def test_export_slice_by_id(self):
        run(str(EXPORT), "export", "--db", str(self.db), "--meet-code", "skyline",
            "--from-id", "2", "--to-id", "2", "--out", str(self.out))
        lines = self.out.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)  # header + 1 message
        self.assertEqual(json.loads(lines[1])["id"], 2)
        run(str(EXPORT), "verify", str(self.out))

    def test_tampered_export_fails_verify(self):
        run(str(EXPORT), "export", "--db", str(self.db),
            "--meet-code", "skyline", "--out", str(self.out))
        lines = self.out.read_text(encoding="utf-8").splitlines()
        body = json.loads(lines[1])
        body["message"] = "tampered"
        lines[1] = json.dumps(body, sort_keys=True)
        self.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        proc = run(str(EXPORT), "verify", str(self.out), expect_ok=False)
        self.assertNotEqual(proc.returncode, 0)

    def test_export_unknown_room_fails(self):
        proc = run(str(EXPORT), "export", "--db", str(self.db),
                   "--meet-code", "no-such-room", "--out", str(self.out),
                   expect_ok=False)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
