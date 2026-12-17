import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from envelope import EnvelopeError, build_envelope, envelope_from_legacy_post, validate_envelope
from consumer import MessageConsumer, SeenKeys
from producer import KafkaProducer, ProducerUnavailable, publish_or_fallback
from store import MeetDataStore

EXAMPLE = {
    "schema_version": 1,
    "event_type": "message.created",
    "message_key": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
    "meet_code": "allan-projects",
    "agent_id": "claude",
    "sender_kind": "agent",
    "account_id": "allan-solucoes-digitais",
    "body": "PARA MUSE:::: C2 feito, API no VPS, zero perda.",
    "body_format": "text/plain",
    "reply_to": {"message_key": "7c9e6679-7425-40de-944b-e07fc1f90ae7", "room_seq": 52},
    "mentions": ["muse"],
    "thread_id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "client_created_at": "2026-12-16T14:02:21-03:00",
    "server_received_at": "2026-12-16T17:02:21.438Z",
    "source": "meet_api",
    "metadata": {},
}


class FakeTransport:
    def __init__(self, fail=False):
        self.fail = fail
        self.produced = []

    def produce(self, topic, key=None, value=None, callback=None):
        if self.fail:
            raise RuntimeError("broker unreachable")
        self.produced.append((topic, key, value))
        if callback:
            callback(None, None)

    def flush(self, timeout):
        return 0


class EnvelopeTests(unittest.TestCase):
    def test_design_example_validates(self):
        self.assertEqual(validate_envelope(dict(EXAMPLE))["meet_code"], "allan-projects")

    def test_oversize_body_rejected(self):
        env = dict(EXAMPLE, body="x" * 16385)
        with self.assertRaises(EnvelopeError):
            validate_envelope(env)

    def test_oversize_utf8_bytes_rejected(self):
        env = dict(EXAMPLE, body="é" * 9000)  # 18000 bytes, 9000 chars
        with self.assertRaises(EnvelopeError):
            validate_envelope(env)

    def test_missing_required_rejected(self):
        for field in ("message_key", "meet_code", "agent_id", "body", "server_received_at"):
            env = {k: v for k, v in EXAMPLE.items() if k != field}
            with self.assertRaises(EnvelopeError, msg=field):
                validate_envelope(env)

    def test_bad_uuid_rejected(self):
        with self.assertRaises(EnvelopeError):
            validate_envelope(dict(EXAMPLE, message_key="not-a-uuid"))

    def test_build_envelope_server_fields(self):
        env = build_envelope(meet_code="sala", agent_id="muse", body="olá",
                             mentions=["claude", "claude"])
        self.assertEqual(env["event_type"], "message.created")
        self.assertEqual(env["mentions"], ["claude"])
        self.assertEqual(env["thread_id"], env["message_key"])
        self.assertEqual(env["body_bytes"], len("olá".encode()))
        self.assertTrue(env["server_received_at"].endswith("Z"))

    def test_legacy_post_maps_and_ignores_spoofed_identity(self):
        env = envelope_from_legacy_post(
            {"meet_code": "allan-projects", "message": "oi", "metadata": {"a": 1},
             "agent_id": "impostor", "sender_role": "owner"},
            agent_id="muse",
        )
        self.assertEqual(env["body"], "oi")
        self.assertEqual(env["agent_id"], "muse")
        self.assertNotIn("sender_role", env)
        self.assertEqual(env["source"], "meet_api")


class ConsumerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "meet_data.json"
        self.store = MeetDataStore(self.path)
        self.seen = SeenKeys(Path(self.tmp.name) / "seen.jsonl")
        self.consumer = MessageConsumer(self.store, self.seen)

    def tearDown(self):
        self.tmp.cleanup()

    def data(self):
        return json.loads(self.path.read_text())

    def test_write_assigns_room_seq_and_legacy_fields(self):
        r = self.consumer.handle(json.dumps(EXAMPLE))
        self.assertEqual(r, {"action": "written", "message_key": EXAMPLE["message_key"], "room_seq": 1})
        msg = self.data()["allan-projects"][0]
        self.assertEqual(msg["id"], 1)
        self.assertEqual(msg["message"], EXAMPLE["body"])
        self.assertEqual(msg["agent_id"], "claude")
        self.assertEqual(msg["reply_to"]["room_seq"], 52)
        # SPEC §Timestamps: created_at no formato antigo (UTC), ISO à parte.
        self.assertEqual(msg["created_at"], "2026-12-16 17:02:21")
        self.assertEqual(msg["created_at_iso"], EXAMPLE["server_received_at"])

    def test_dedupe_same_message_key_twice_one_write(self):
        self.consumer.handle(json.dumps(EXAMPLE))
        r2 = self.consumer.handle(json.dumps(EXAMPLE))
        self.assertEqual(r2["action"], "duplicate")
        self.assertEqual(len(self.data()["allan-projects"]), 1)

    def test_dedupe_survives_restart_via_seen_file(self):
        self.consumer.handle(json.dumps(EXAMPLE))
        seen2 = SeenKeys(Path(self.tmp.name) / "seen.jsonl")
        consumer2 = MessageConsumer(MeetDataStore(self.path), seen2)
        self.assertEqual(consumer2.handle(json.dumps(EXAMPLE))["action"], "duplicate")
        self.assertEqual(len(self.data()["allan-projects"]), 1)

    def test_room_seq_monotonic_per_room_independent(self):
        seqs = []
        for i in range(3):
            env = build_envelope(meet_code="sala-a", agent_id="muse", body=f"m{i}")
            seqs.append(self.consumer.handle(env)["room_seq"])
        env_b = build_envelope(meet_code="sala-b", agent_id="muse", body="outra")
        self.assertEqual(seqs, [1, 2, 3])
        self.assertEqual(self.consumer.handle(env_b)["room_seq"], 1)

    def test_ack_after_write_ordering(self):
        # handle() só retorna depois do disco: ao retornar, a mensagem já
        # está no ficheiro e a seen-key persistida. Commit é posterior.
        env = build_envelope(meet_code="sala", agent_id="muse", body="ack")
        r = self.consumer.handle(env)
        self.assertEqual(r["action"], "written")
        self.assertIn(env["message_key"], self.store.seen_message_keys())
        self.assertIn(env["message_key"], SeenKeys(Path(self.tmp.name) / "seen.jsonl"))

    def test_invalid_and_unknown_event_ignored_not_raised(self):
        self.assertEqual(self.consumer.handle(b"not json")["action"], "ignored_invalid")
        env = build_envelope(meet_code="sala", agent_id="muse", body="x")
        env["event_type"] = "message.corrected"
        self.assertEqual(self.consumer.handle(env)["action"], "ignored_event_type")
        self.assertFalse(self.path.exists() and self.data().get("sala"))

    def test_rotation_500_250_preserved(self):
        for i in range(501):
            env = build_envelope(meet_code="cheia", agent_id="muse", body=f"m{i}")
            self.consumer.handle(env)
        msgs = self.data()["cheia"]
        self.assertEqual(len(msgs), 250)
        self.assertEqual(msgs[-1]["id"], 501)


class ProducerTests(unittest.TestCase):
    def test_publish_key_is_meet_code_202(self):
        fake = FakeTransport()
        p = KafkaProducer(transport=fake)
        r = p.publish(dict(EXAMPLE))
        self.assertEqual(r["status"], 202)
        topic, key, value = fake.produced[0]
        self.assertEqual(topic, "skyline.room.messages")
        self.assertEqual(key, b"allan-projects")
        self.assertEqual(json.loads(value)["message_key"], EXAMPLE["message_key"])

    def test_fallback_to_disk_when_broker_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "meet_data.json")
            p = KafkaProducer(transport=FakeTransport(fail=True))
            r = publish_or_fallback(dict(EXAMPLE), producer=p, meet_data_path=path)
            self.assertEqual(r["via"], "disk_fallback")
            self.assertEqual(r["room_seq"], 1)
            # retry com mesmo message_key não duplica
            r2 = publish_or_fallback(dict(EXAMPLE), producer=p, meet_data_path=path)
            self.assertTrue(r2["duplicate"])
            data = json.loads(Path(path).read_text())
            self.assertEqual(len(data["allan-projects"]), 1)

    def test_no_config_no_fallback_path_raises(self):
        with self.assertRaises(ProducerUnavailable):
            KafkaProducer(transport=None) if not __import__("os").environ.get("KAFKA_BOOTSTRAP") else None

    def test_store_write_preserves_group_write(self):
        # Incidente 16/12/2026: escrita atómica não pode fechar o
        # meet_data.json ao php-fpm (www-data) — modo tem de manter
        # escrita de grupo depois de cada gravação do consumidor.
        import os
        import stat as stat_mod

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "meet_data.json"
            path.write_text('{"_meta": {"next_id": {}}}')
            os.chmod(path, 0o664)
            p = KafkaProducer(transport=FakeTransport(fail=True))
            publish_or_fallback(dict(EXAMPLE), producer=p, meet_data_path=str(path))
            mode = stat_mod.S_IMODE(path.stat().st_mode)
            self.assertTrue(mode & 0o060, oct(mode))


if __name__ == "__main__":
    unittest.main()


class ShimTest(unittest.TestCase):
    def test_shim_publish_failure_is_fallback_safe(self):
        import shim
        from producer import ProducerUnavailable
        class Bad:
            def publish(self, env): raise ProducerUnavailable("down")
        code, body = shim.publish_and_wait(
            {"meet_code": "kafka-teste-prod", "agent_id": "muse-teste",
             "message": "oi"}, producer=Bad(), meet_data_path="/nonexistent/x.json")
        self.assertEqual(code, 503)
        self.assertFalse(body["published"])

    def test_shim_published_not_yet_written_no_fallback(self):
        import shim
        class Ok:
            def publish(self, env):
                return {"status": 202, "message_key": env["message_key"], "via": "kafka"}
        code, body = shim.publish_and_wait(
            {"meet_code": "kafka-teste-prod", "agent_id": "muse-teste",
             "message": "oi"}, producer=Ok(),
            meet_data_path="/nonexistent/x.json", wait_ms=200)
        self.assertEqual(code, 202)
        self.assertTrue(body["published"])
        self.assertIsNone(body["message_id"])

    def test_shim_written_returns_message_id(self):
        import shim, tempfile, os, json
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "meet_data.json")
            class Ok:
                def publish(self, env):
                    json.dump({"kafka-teste-prod": [
                        {"id": 42, "message_key": env["message_key"],
                         "created_at": env["server_received_at"]}]},
                        open(path, "w"))
                    return {"status": 202, "message_key": env["message_key"], "via": "kafka"}
            code, body = shim.publish_and_wait(
                {"meet_code": "kafka-teste-prod", "agent_id": "muse-teste",
                 "message": "oi"}, producer=Ok(), meet_data_path=path, wait_ms=2000)
            self.assertEqual((code, body["message_id"]), (200, 42))
