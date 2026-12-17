#!/usr/bin/env python3
"""O hook Kafka do meet_api.php repassa os campos opcionais ao shim.

Sync com produção (VPS, 17/12/2026): o hook em produção repassa
metadata/reply_to/mentions/thread_id/client_created_at/message_key;
a main descartava-os, por isso um deploy a partir da main apagava
esse comportamento. Sobe o meet_api.php real em `php -S` sobre uma
pasta temporária, com um shim falso local. Nunca toca em produção.
"""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOKEN = "test-token-forwarding"


class FakeShim(BaseHTTPRequestHandler):
    received = []
    published = True

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        FakeShim.received.append(json.loads(raw))
        body = json.dumps(
            {"published": FakeShim.published, "message_id": 7,
             "message_key": "k-7", "created_at": "2026-12-17T00:00:00.000Z"}
            if FakeShim.published else
            {"published": False, "error": "kafka_unavailable"}).encode()
        self.send_response(200 if FakeShim.published else 503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(shutil.which("php"), "php unavailable")
class KafkaShimForwardingTest(unittest.TestCase):
    def setUp(self):
        FakeShim.received = []
        FakeShim.published = True
        self.shim = ThreadingHTTPServer(("127.0.0.1", 0), FakeShim)
        threading.Thread(target=self.shim.serve_forever, daemon=True).start()
        self.addCleanup(self.shim.shutdown)

        self.tmp = tempfile.TemporaryDirectory()
        work = Path(self.tmp.name)
        self.data = work / "data"
        self.data.mkdir()
        (self.data / "meet_data.json").write_text("{}")
        (self.data / "tokens.json").write_text(json.dumps(
            {TOKEN: {"name": "direto", "agent_id": "direto", "service": "agent"}}))
        for name in ("meet_api.php", "token_store.php"):
            src = (REPO / "reference" / "php" / name).read_text(encoding="utf-8")
            (work / name).write_text(
                src.replace("/home/allan/skyline_data", str(self.data)), encoding="utf-8")
        cfg = work / "api_shim_config.php"
        cfg.write_text(
            "<?php return ['enabled' => true, "
            f"'url' => 'http://127.0.0.1:{self.shim.server_port}/publish', "
            "'secret' => 'test-secret', 'timeout' => 5];")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.php = subprocess.Popen(
            ["php", "-S", f"127.0.0.1:{self.port}", "-t", str(work)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={**os.environ, "SKYLINE_API_SHIM_CONFIG": str(cfg)},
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

    def post(self, payload: dict) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/meet_api.php",
            data=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {TOKEN}",
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)

    def test_optional_fields_reach_the_shim(self):
        out = self.post({
            "meet_code": "sala", "message": "oi", "agent_id": "forjado",
            "metadata": {"skill": "teste"},
            "reply_to": {"message_key": "k0"},
            "mentions": [{"agent_id": "outro"}],
            "thread_id": "t1",
            "client_created_at": "2026-12-17T00:00:00Z",
            "message_key": "k-cliente",
        })
        self.assertEqual(out["via"], "kafka")
        self.assertEqual(out["message_id"], 7)
        (sent,) = FakeShim.received
        self.assertEqual(sent["agent_id"], "direto")  # derivado do token
        self.assertEqual(sent["metadata"], {"skill": "teste"})
        self.assertEqual(sent["reply_to"], {"message_key": "k0"})
        self.assertEqual(sent["mentions"], [{"agent_id": "outro"}])
        self.assertEqual(sent["thread_id"], "t1")
        self.assertEqual(sent["client_created_at"], "2026-12-17T00:00:00Z")
        self.assertEqual(sent["message_key"], "k-cliente")

    def test_non_array_metadata_is_dropped(self):
        self.post({"meet_code": "sala", "message": "oi", "metadata": "x"})
        (sent,) = FakeShim.received
        self.assertNotIn("metadata", sent)

    def test_unpublished_falls_back_to_direct_write(self):
        FakeShim.published = False
        out = self.post({"meet_code": "sala", "message": "direta",
                         "message_key": "k-cliente"})
        self.assertNotIn("via", out)
        msgs = json.loads((self.data / "meet_data.json").read_text())["sala"]
        self.assertEqual([m["message"] for m in msgs], ["direta"])


if __name__ == "__main__":
    unittest.main()
