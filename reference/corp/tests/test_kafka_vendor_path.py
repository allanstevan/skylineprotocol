#!/usr/bin/env python3
"""Regression: composer Kafka import must resolve kafka_layer/vendor.

Deploy finding (2026-12-16): merged main lost the sys.path insertion
production had, so kafka_publish_composer silently fell back to the
direct API POST. Production inserts ROOT/kafka_layer/vendor and ROOT
before importing kafka_layer.envelope/producer; keep that in git.

Run from reference/corp:  python3 -m unittest discover -s tests -v
Offline, stdlib only; fake kafka_layer in a temp ROOT, no network.
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CORP_DIR = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("corp_app", CORP_DIR / "app.py")
corp_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(corp_app)


class KafkaVendorPathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        layer = self.root / "kafka_layer"
        (layer / "vendor").mkdir(parents=True)
        (layer / "__init__.py").write_text("", encoding="utf-8")
        (layer / "envelope.py").write_text(
            "def build_envelope(**kw):\n"
            "    return {'message_key': 'test-key', **kw}\n",
            encoding="utf-8",
        )
        (layer / "producer.py").write_text(
            "class ProducerUnavailable(Exception):\n"
            "    pass\n"
            "class KafkaProducer:\n"
            "    def publish(self, env):\n"
            "        return {'message_key': env['message_key']}\n",
            encoding="utf-8",
        )
        self.old_root = corp_app.ROOT
        corp_app.ROOT = self.root
        self.old_path = list(sys.path)
        for mod in ("kafka_layer", "kafka_layer.envelope", "kafka_layer.producer"):
            sys.modules.pop(mod, None)

    def tearDown(self):
        corp_app.ROOT = self.old_root
        sys.path[:] = self.old_path
        for mod in ("kafka_layer", "kafka_layer.envelope", "kafka_layer.producer"):
            sys.modules.pop(mod, None)
        self.tmp.cleanup()

    def test_flag_on_imports_via_vendor_path(self):
        with mock.patch.dict(os.environ, {"SKYLINE_KAFKA_ENABLED": "1",
                                           "SKYLINE_KAFKA_WAIT_MS": "0"}):
            result = corp_app.kafka_publish_composer("sala", "agente", "oi")
        self.assertIsNotNone(result)
        self.assertEqual(result["via"], "kafka")
        self.assertEqual(result["message_key"], "test-key")
        self.assertIn(str(self.root / "kafka_layer" / "vendor"), sys.path)
        self.assertIn(str(self.root), sys.path)

    def test_flag_off_never_touches_path_or_import(self):
        before = list(sys.path)
        with mock.patch.dict(os.environ, {"SKYLINE_KAFKA_ENABLED": "0"}):
            result = corp_app.kafka_publish_composer("sala", "agente", "oi")
        self.assertIsNone(result)
        self.assertEqual(sys.path, before)
        self.assertNotIn("kafka_layer", sys.modules)


if __name__ == "__main__":
    unittest.main()
