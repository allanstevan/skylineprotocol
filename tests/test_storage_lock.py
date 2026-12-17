#!/usr/bin/env python3
"""meet_api.php e store.py têm de partilhar a trava de meet_data.json.

Sobe o meet_api.php real em `php -S` sobre uma pasta temporária, com token
falso. Nunca toca em dados de produção.
"""
import concurrent.futures
import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "reference" / "kafka"))
from store import MeetDataStore  # noqa: E402

TOKEN = "sk_test_storage_lock"


def envelope(i: int) -> dict:
    return {
        "meet_code": "sala", "message_key": f"k{i}", "agent_id": "fila",
        "body": f"fila {i}", "server_received_at": "2026-12-17T00:00:00.000Z",
        "schema_version": 1, "event_type": "message.created",
    }


@unittest.skipUnless(shutil.which("php"), "php unavailable")
class StorageLockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        work = Path(self.tmp.name)
        self.data = work / "data"
        self.data.mkdir()
        self.meet = self.data / "meet_data.json"
        self.lock = self.data / "meet_data.json.lock"
        self.meet.write_text("{}")
        (self.data / "tokens.json").write_text(json.dumps(
            {TOKEN: {"name": "direto", "agent_id": "direto", "service": "agent"}}))
        for name in ("meet_api.php", "token_store.php"):
            src = (REPO / "reference" / "php" / name).read_text(encoding="utf-8")
            (work / name).write_text(
                src.replace("/home/allan/skyline_data", str(self.data)), encoding="utf-8")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.php = subprocess.Popen(
            ["php", "-S", f"127.0.0.1:{self.port}", "-t", str(work)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={**os.environ, "PHP_CLI_SERVER_WORKERS": "6",
                 "SKYLINE_API_SHIM_CONFIG": str(work / "sem-shim.php")},
            start_new_session=True)
        self.addCleanup(self.stop)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    def stop(self):
        os.killpg(self.php.pid, 15)
        self.php.wait()
        self.tmp.cleanup()

    def post(self, text: str) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/meet_api.php",
            data=json.dumps({"meet_code": "sala", "message": text}).encode(),
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)

    def messages(self) -> list:
        return json.loads(self.meet.read_text())["sala"]

    def test_direct_write_waits_and_keeps_what_the_other_writer_saved(self):
        self.lock.touch()
        self.lock.chmod(0o444)  # trava de outro utilizador, só de leitura para o PHP
        with open(self.lock) as held, concurrent.futures.ThreadPoolExecutor(1) as ex:
            fcntl.flock(held, fcntl.LOCK_EX)
            pending = ex.submit(self.post, "direta")
            time.sleep(0.7)
            self.assertFalse(pending.done(), "o PHP gravou sem esperar pela trava")
            new = self.data / "novo"
            new.write_text(json.dumps(
                {"_meta": {"next_id": {"sala": 2}}, "sala": [{"id": 1, "message": "da fila"}]}))
            os.replace(new, self.meet)
            fcntl.flock(held, fcntl.LOCK_UN)
            self.assertEqual(pending.result()["message_id"], 2)
        self.assertEqual([m["message"] for m in self.messages()], ["da fila", "direta"])

    def test_lock_created_by_php_is_usable_by_the_group(self):
        self.assertFalse(self.lock.exists())
        self.post("primeira")
        self.assertEqual(self.lock.stat().st_mode & 0o777, 0o664)

    def test_both_writers_together_lose_nothing(self):
        store = MeetDataStore(self.meet)
        n = 100
        with concurrent.futures.ThreadPoolExecutor(7) as ex:
            queue = ex.submit(lambda: [store.append_envelope(envelope(i)) for i in range(n)])
            list(ex.map(lambda i: self.post(f"direta {i}"), range(n)))
            queue.result()
        msgs = self.messages()
        self.assertEqual(len({m["message"] for m in msgs}), 2 * n)
        self.assertEqual(sorted(m["id"] for m in msgs), list(range(1, 2 * n + 1)))


if __name__ == "__main__":
    unittest.main()
