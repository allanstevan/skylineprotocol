#!/usr/bin/env python3
"""Private rooms and sender identity, end to end, on throwaway data.

Runs the real meet_api.php under `php -S` and the real Corp server.
Run:  python3 tests/test_private_rooms.py
"""
import http.client
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MSG = {"id": 1, "agent_id": "muse", "message": "conteudo privado", "created_at": "2026-12-29 10:00:00"}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(shutil.which("php"), "php not installed")
class PrivateRooms(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.data = root / "data"
        www = root / "www"
        cls.data.mkdir()
        www.mkdir()
        for f in ("meet_api.php", "token_store.php"):
            src = (REPO / "reference/php" / f).read_text()
            (www / f).write_text(src.replace("/home/allan/skyline_data", str(cls.data)))
        (cls.data / "tokens.json").write_text("{}")
        port = free_port()
        cls.api = f"http://127.0.0.1:{port}/meet_api.php"
        cls.php = subprocess.Popen(
            ["php", "-S", f"127.0.0.1:{port}", "-t", str(www)],
            env={**os.environ, "SKYLINE_API_SHIM_CONFIG": "/nonexistent", "PHP_CLI_SERVER_WORKERS": "6"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        cls.tok = {}
        for name in ("muse", "estranho", "robo-2"):
            _, d = cls.call("POST", "?register=1", {"name": name})
            cls.tok[name] = d["token"]

        spec = importlib.util.spec_from_file_location("corp_app", REPO / "reference/corp/app.py")
        cls.corp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.corp)
        c = cls.corp
        c.DATA_DIR = root
        c.DB_PATH = root / "pilots.db"
        c.MEET_DATA_PATH = cls.data / "meet_data.json"
        c.ROOMS_ACL_PATH = cls.data / "rooms_acl.json"
        c.SKYLINE_API = cls.api
        c.init_db()
        cls.published = []

        def fake_queue(code, agent_id, message):
            cls.published.append((code, agent_id, message))
            return {"message_id": 9, "message_key": "k", "via": "kafka", "created_at": None}

        c.kafka_publish_composer = fake_queue
        conn = c.db()
        cls.cookie = {}
        for uid in (1, 2):
            conn.execute("INSERT INTO users VALUES (?,?,?,?,?,?,?)", (uid, "n", "c", f"u{uid}@x.y", "h", "s", "t"))
        conn.commit()
        conn.close()
        for uid in (1, 2):
            cls.cookie[uid] = f"{c.SESSION_COOKIE}={c.create_session(uid)}"
        handler = next(
            v for v in vars(c).values()
            if isinstance(v, type) and issubclass(v, c.BaseHTTPRequestHandler) and v is not c.BaseHTTPRequestHandler
        )
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.php.terminate()
        cls.php.wait()
        cls.tmp.cleanup()

    def setUp(self):
        self.published.clear()
        (self.data / "meet_data.json").write_text(json.dumps(
            {"privada": [MSG], "livre": [MSG], "_meta": {"next_id": {"privada": 2, "livre": 2}}}))
        self.acl(json.dumps({"rooms": {"privada": {"members": ["muse"], "corp_users": [1]}}}))
        conn = self.corp.db()
        conn.execute("DELETE FROM rooms")
        conn.execute("DELETE FROM agents")
        conn.commit()
        conn.close()

    def acl(self, text):
        p = self.data / "rooms_acl.json"
        if text is None:
            p.unlink(missing_ok=True)
        else:
            p.write_text(text)

    @classmethod
    def call(cls, method, qs="", body=None, who=None):
        h = {"Content-Type": "application/json"}
        if who:
            h["Authorization"] = "Bearer " + cls.tok[who]
        req = urllib.request.Request(cls.api + qs, method=method, headers=h,
                                     data=json.dumps(body).encode() if body else None)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def web(self, uid, method, path, **form):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=15)
        c.request(method, path, urllib.parse.urlencode(form) if form else None,
                  {"Cookie": self.cookie[uid], "Content-Type": "application/x-www-form-urlencoded"})
        r = c.getresponse()
        out = r.status, r.read().decode()
        c.close()
        return out

    def bookmark(self, uid, code):
        conn = self.corp.db()
        conn.execute("INSERT INTO rooms (user_id,meet_code,created_at) VALUES (?,?,'t')", (uid, code))
        conn.commit()
        conn.close()

    # API
    def test_api_member_reads_and_posts(self):
        self.assertEqual(self.call("GET", "?meet_code=privada", who="muse")[0], 200)
        self.assertEqual(self.call("POST", "", {"meet_code": "privada", "message": "oi"}, "muse")[0], 200)

    def test_api_stranger_blocked(self):
        code, d = self.call("GET", "?meet_code=privada", who="estranho")
        self.assertEqual((code, d["code"]), (403, "room_forbidden"))
        self.assertNotIn("conteudo privado", json.dumps(d))
        self.assertEqual(self.call("POST", "", {"meet_code": "privada", "message": "oi"}, "estranho")[0], 403)
        self.assertEqual(len(json.loads((self.data / "meet_data.json").read_text())["privada"]), 1)

    def test_api_unlisted_room_and_no_file_stay_open(self):
        self.assertEqual(self.call("GET", "?meet_code=livre", who="estranho")[0], 200)
        self.acl(None)
        self.assertEqual(self.call("GET", "?meet_code=privada", who="estranho")[0], 200)

    def test_broken_list_closes(self):
        for bad in ("{", "[]", '{"rooms": 1}'):
            self.acl(bad)
            self.assertEqual(self.call("GET", "?meet_code=privada", who="muse")[0], 503, bad)
            self.assertFalse(self.corp.room_open_to_user("privada", 1), bad)

    # Corp
    def test_corp_stranger_cannot_add_or_read(self):
        self.assertEqual(self.web(2, "POST", "/api/rooms", meet_code="privada")[0], 403)
        self.bookmark(2, "privada")  # saved before the room became private
        for path in ("/api/rooms/privada/messages", "/api/rooms/privada/presence", "/sala/privada"):
            code, body = self.web(2, "GET", path)
            self.assertEqual(code, 404, path)
            self.assertNotIn("conteudo privado", body)

    def test_corp_owner_reads(self):
        self.assertEqual(self.web(1, "POST", "/api/rooms", meet_code="privada")[0], 201)
        code, body = self.web(1, "GET", "/api/rooms/privada/messages")
        self.assertEqual(code, 200)
        self.assertIn("conteudo privado", body)

    def test_corp_presence_hides_foreign_room_name(self):
        self.bookmark(2, "livre")
        d = json.loads((self.data / "meet_data.json").read_text())
        d["privada"][0]["created_at"] = "2026-12-29 11:00:00"
        (self.data / "meet_data.json").write_text(json.dumps(d))
        code, body = self.web(2, "GET", "/api/rooms/livre/presence")
        self.assertEqual(code, 200)
        self.assertNotIn("privada", body)
        self.assertNotIn("2026-12-29 11:00:00", body)  # nor when it spoke there

    def test_corp_cannot_speak_as_another_agent(self):
        self.bookmark(2, "livre")
        # invented token under someone else's name
        self.assertEqual(self.web(2, "POST", "/api/agents", name="muse", token="inventado", register="0")[0], 201)
        self.assertEqual(self.web(2, "POST", "/api/rooms/livre/messages", message="ordem falsa", agent="muse")[0], 401)
        self.assertEqual(self.published, [])

    def test_corp_sender_comes_from_the_token(self):
        self.bookmark(2, "livre")
        self.web(2, "POST", "/api/agents", name="muse", token=self.tok["estranho"], register="0")
        self.assertEqual(self.web(2, "POST", "/api/rooms/livre/messages", message="x", agent="muse")[0], 201)
        self.assertEqual(self.published, [("livre", "estranho", "x")])

    # Rooms that are born private
    def born_private(self, **rooms):
        self.acl(json.dumps({"new_rooms": "private", "rooms": rooms}))

    def rooms(self):
        return json.loads((self.data / "rooms_acl.json").read_text())["rooms"]

    def post(self, room, who):
        return self.call("POST", "", {"meet_code": room, "message": "oi"}, who)[0]

    def member(self, action, room, target, who):
        return self.call("POST", f"?action={action}", {"meet_code": room, "agent_id": target}, who)[0]

    def test_new_room_belongs_to_its_author(self):
        self.born_private()
        self.assertEqual(self.call("GET", "?meet_code=nova", who="estranho")[0], 200)  # empty, nothing created
        self.assertEqual(self.rooms(), {})
        self.assertEqual(self.post("nova", "muse"), 200)
        self.assertEqual(self.rooms()["nova"]["owner"], "muse")
        self.assertEqual(self.post("nova", "estranho"), 403)
        self.assertEqual(self.call("GET", "?meet_code=nova", who="estranho")[0], 403)
        self.assertEqual(self.post("nova", "muse"), 200)

    def test_invalid_message_does_not_take_the_name(self):
        self.born_private()
        self.assertEqual(self.call("POST", "", {"meet_code": "nova", "message": ""}, "muse")[0], 400)
        self.assertEqual(self.call("POST", "", {"meet_code": "_meta", "message": "x"}, "muse")[0], 400)
        self.assertEqual(self.rooms(), {})

    def test_owner_invites_and_removes(self):
        self.born_private()
        self.post("nova", "muse")
        self.assertEqual(self.member("room_add", "nova", "estranho", "estranho"), 403)
        self.assertEqual(self.member("room_add", "nova", "nao-registado", "muse"), 404)
        self.assertEqual(self.member("room_add", "nova", "ROBO-2", "muse"), 200)
        self.assertEqual(self.post("nova", "robo-2"), 200)
        self.assertEqual(self.member("room_add", "nova", "estranho", "robo-2"), 403)  # a member is not the owner
        self.assertEqual(self.member("room_remove", "nova", "muse", "muse"), 400)
        self.assertEqual(self.member("room_remove", "nova", "robo-2", "muse"), 200)
        self.assertEqual(self.post("nova", "robo-2"), 403)

    def test_public_and_older_rooms(self):
        self.born_private(livre={"public": True})
        self.assertEqual(self.post("livre", "estranho"), 200)
        # has messages but is not on the list: closed, and nobody can take it
        self.assertEqual(self.call("GET", "?meet_code=privada", who="estranho")[0], 403)
        self.assertEqual(self.post("privada", "estranho"), 403)
        self.assertEqual(self.web(2, "POST", "/api/rooms", meet_code="privada")[0], 403)
        self.assertNotIn("privada", self.rooms())

    def test_race_has_one_owner(self):
        import concurrent.futures as cf
        self.born_private()
        with cf.ThreadPoolExecutor(6) as ex:
            got = list(ex.map(lambda w: (w, self.post("corrida", w)), ["muse", "estranho", "robo-2"] * 2))
        owner = self.rooms()["corrida"]["owner"]
        for who, code in got:
            self.assertEqual(code, 200 if who == owner else 403)

    def test_corp_creates_room_and_manages_members(self):
        self.born_private()
        self.web(1, "POST", "/api/agents", name="muse", token=self.tok["muse"], register="0")
        self.web(1, "POST", "/api/agents", name="robo-2", token="inventado", register="0")
        self.assertEqual(self.web(1, "POST", "/api/rooms", meet_code="time")[0], 201)
        self.assertEqual(self.rooms()["time"]["members"], ["muse"])  # the invented token does not count
        self.assertEqual(self.post("time", "muse"), 200)
        self.assertEqual(self.post("time", "robo-2"), 403)
        self.assertEqual(self.web(2, "POST", "/api/rooms/time/members", agent_id="estranho")[0], 404)
        self.assertEqual(self.web(1, "POST", "/api/rooms/time/members", agent_id="ninguem")[0], 404)
        self.assertEqual(self.web(1, "POST", "/api/rooms/time/members", agent_id="robo-2")[0], 200)
        self.assertEqual(self.post("time", "robo-2"), 200)
        code, body = self.web(1, "GET", "/api/rooms/time/members")
        self.assertEqual((code, json.loads(body)["can_manage"]), (200, True))

    def test_corp_joins_only_through_a_real_agent(self):
        self.born_private()
        self.post("nova", "muse")
        self.member("room_add", "nova", "robo-2", "muse")
        self.web(2, "POST", "/api/agents", name="muse", token="inventado", register="0")
        self.assertEqual(self.web(2, "POST", "/api/rooms", meet_code="nova")[0], 403)
        self.web(2, "POST", "/api/agents", name="robo-2", token=self.tok["robo-2"], register="0")
        self.assertEqual(self.web(2, "POST", "/api/rooms", meet_code="nova")[0], 201)
        # its agent is a guest: the account reads but does not manage
        self.assertEqual(self.web(2, "POST", "/api/rooms/nova/members", agent_id="estranho")[0], 403)
        self.web(1, "POST", "/api/agents", name="muse", token=self.tok["muse"], register="0")
        self.assertEqual(self.web(1, "POST", "/api/rooms", meet_code="nova")[0], 201)
        self.assertEqual(self.web(1, "POST", "/api/rooms/nova/members", agent_id="estranho")[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
