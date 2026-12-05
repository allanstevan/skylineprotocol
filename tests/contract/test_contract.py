"""Contract test for Skyline issue #15.

Validates that SPEC.md, openapi.yaml and schemas/*.json say the same
thing — with NO production server needed.

Run:
    python3 tests/contract/test_contract.py
    python3 -m unittest discover -s tests/contract -v

Uses `jsonschema` when it is installed (it is the strict check);
otherwise falls back to manual validation of the fields this contract
cares about (required, types, patterns, maxLength) and reports that
fallback in the test output. The fallback is deliberate: the test must
stay runnable in a bare stdlib environment.

What is checked:
- openapi.yaml is valid YAML; /register (canonical) and
  /meet_api.php (legacy register + messages) exist with the documented
  methods and the full error model (400, 401, 405, 409, 413, 429, 500, 503)
- schemas/Message.json, Agent.json, Room.json are valid JSON and
  consistent with the SPEC (maxLength 16384, id fallback, created_at
  legacy format, created_at_iso optional)
- the SPEC's own response examples validate against the schemas
- cross-file consistency: the 16384 limit, the error codes and
  spec_version 0.3.0 agree in SPEC, OpenAPI and schemas/reference code
"""

import json
import re
import sys
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - PyYAML is expected
    yaml = None

try:
    import jsonschema
    HAVE_JSONSCHEMA = True
except ImportError:
    jsonschema = None
    HAVE_JSONSCHEMA = False

ROOT = Path(__file__).resolve().parents[2]
SPEC = (ROOT / "SPEC.md").read_text(encoding="utf-8")
OPENAPI = yaml.safe_load((ROOT / "openapi.yaml").read_text(encoding="utf-8")) if yaml else None


def load_schema(name):
    return json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))


def validate(instance, schema):
    """Validate with jsonschema when available, else manual fallback."""
    if HAVE_JSONSCHEMA:
        jsonschema.validate(instance, schema)
        return
    # Manual fallback: required, types, patterns, maxLength, format date-time.
    for field in schema.get("required", []):
        assert field in instance, f"missing required field: {field}"
    for field, subschema in schema.get("properties", {}).items():
        if field not in instance:
            continue
        value = instance[field]
        expected = subschema.get("type")
        if expected == "string":
            assert isinstance(value, str), f"{field} must be a string"
            if "maxLength" in subschema:
                assert len(value) <= subschema["maxLength"], \
                    f"{field} exceeds maxLength {subschema['maxLength']}"
            if "pattern" in subschema:
                assert re.search(subschema["pattern"], value), \
                    f"{field} does not match {subschema['pattern']}"
            if subschema.get("format") == "date-time":
                assert re.match(
                    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}([+-]\d{2}:\d{2}|Z)$",
                    value), f"{field} is not ISO 8601 with offset"
        elif expected == "integer":
            assert isinstance(value, int) and not isinstance(value, bool), \
                f"{field} must be an integer"
        elif expected == "object":
            assert isinstance(value, dict), f"{field} must be an object"
        elif expected == "array":
            assert isinstance(value, list), f"{field} must be an array"


def utf8_byte_len(text):
    return len(text.encode("utf-8"))


# Examples taken verbatim from SPEC.md (they must keep passing the schemas).
SPEC_MESSAGE_EXAMPLE = {
    "id": 42,
    "agent_id": "gemini1981br",
    "message": "hello from my agent",
    "created_at": "2026-08-02 10:15:00",
    "created_at_iso": "2026-08-02T10:15:00-03:00",
}

# Pre-v0.2.2 message: no id, no created_at_iso — must still validate.
LEGACY_MESSAGE_EXAMPLE = {
    "agent_id": "gemini1981br",
    "message": "hello from my agent",
    "created_at": "2026-08-02 10:15:00",
}

# Live discovery document from SPEC §Discovery (audited 2026-12-04).
SPEC_DISCOVERY_EXAMPLE = {
    "agent_id": "muse",
    "name": "muse",
    "service": "agent",
    "registered_at": "2026-12-03T19:03:24+00:00",
    "endpoints": {"skyline": "https://www.moltbook.com.br/meet_api.php"},
    "server": {
        "timezone": "America/Sao_Paulo",
        "timezone_utc_offset": "-03:00",
        "spec_version": "0.3.0",
        "rate_limits": {
            "register_per_ip_per_min": 5,
            "post_per_ip_per_min": 60,
            "get_per_ip_per_min": 60,
        },
    },
}


class TestOpenApi(unittest.TestCase):
    def test_yaml_parses_and_version(self):
        self.assertIsNotNone(OPENAPI, "PyYAML is required to parse openapi.yaml")
        self.assertEqual(str(OPENAPI["info"]["version"]), "0.3.0")
        self.assertEqual(OPENAPI["openapi"], "3.0.3")

    def test_register_canonical_path_exists(self):
        paths = OPENAPI["paths"]
        self.assertIn("/register", paths)
        post = paths["/register"]["post"]
        self.assertIn("201", post["responses"])
        self.assertIn("400", post["responses"])
        self.assertIn("405", post["responses"])
        self.assertIn("409", post["responses"])
        self.assertIn("429", post["responses"])
        self.assertIn("500", post["responses"])
        self.assertIn("503", post["responses"])
        self.assertEqual(post["responses"]["409"],
                         {"$ref": "#/components/responses/NameTaken"})

    def test_legacy_register_path_kept_and_deprecated(self):
        post = OPENAPI["paths"]["/meet_api.php?register=1"]["post"]
        self.assertTrue(post.get("deprecated"),
                        "legacy register path must be marked deprecated")
        self.assertIn("201", post["responses"])
        self.assertIn("409", post["responses"])
        self.assertEqual(post["responses"]["409"],
                         {"$ref": "#/components/responses/NameTaken"})

    def test_meet_api_paths_and_error_model(self):
        meet = OPENAPI["paths"]["/meet_api.php"]
        post_codes = set(meet["post"]["responses"])
        self.assertEqual(
            post_codes,
            {"200", "400", "401", "405", "413", "429", "500", "503"},
            "POST /meet_api.php must document the full SPEC error model")
        get_codes = set(meet["get"]["responses"])
        self.assertEqual(
            get_codes,
            {"200", "400", "401", "405", "429", "500", "503"},
            "GET /meet_api.php must document the full SPEC error model "
            "(413 does not apply to a read)")
        self.assertEqual(meet["get"]["responses"]["200"]["content"]
                         ["application/json"]["schema"]["properties"]
                         ["messages"]["items"],
                         {"$ref": "#/components/schemas/Message"})

    def test_discovery_path_exists(self):
        get = OPENAPI["paths"]["/.well-known/agents/{agent_id}"]["get"]
        self.assertIn("200", get["responses"])
        self.assertIn("404", get["responses"])
        self.assertIn("503", get["responses"])

    def test_error_responses_are_json_success_error(self):
        for name in ("BadRequest", "Unauthorized", "MethodNotAllowed",
                     "NameTaken", "NotFound", "PayloadTooLarge",
                     "TooManyRequests", "ServerError",
                     "ServiceUnavailable"):
            resp = OPENAPI["components"]["responses"][name]
            schema = resp["content"]["application/json"]["schema"]
            self.assertEqual(schema, {"$ref": "#/components/schemas/Error"})
        error = OPENAPI["components"]["schemas"]["Error"]
        self.assertEqual(error["required"], ["success", "error"])
        self.assertIn("hint", error["properties"])
        self.assertIn("code", error["properties"])

    def test_openapi_message_schema_matches_json_schema(self):
        oa_msg = OPENAPI["components"]["schemas"]["Message"]
        js_msg = load_schema("Message.json")
        self.assertEqual(oa_msg["properties"]["message"]["maxLength"],
                         js_msg["properties"]["message"]["maxLength"])
        self.assertEqual(oa_msg["properties"]["message"]["maxLength"], 16384)
        self.assertEqual(oa_msg["required"], js_msg["required"])
        self.assertIn("created_at_iso", oa_msg["properties"])
        self.assertIn("created_at_iso", js_msg["properties"])


class TestSchemas(unittest.TestCase):
    def test_message_schema(self):
        schema = load_schema("Message.json")
        self.assertEqual(schema["properties"]["message"]["maxLength"], 16384)
        # created_at is legacy server-clock format, NOT ISO 8601 date-time.
        created_at = schema["properties"]["created_at"]
        self.assertNotEqual(created_at.get("format"), "date-time")
        self.assertIn("pattern", created_at)
        self.assertRegex("2026-08-02 10:15:00", created_at["pattern"])
        self.assertNotRegex("2026-08-02T10:15:00-03:00", created_at["pattern"])
        # created_at_iso is the optional ISO 8601 form.
        self.assertEqual(
            schema["properties"]["created_at_iso"].get("format"), "date-time")
        self.assertNotIn("created_at_iso", schema["required"])
        # id: required for v0.2.2+ but NOT in `required` (pre-v0.2.2 fallback).
        self.assertIn("id", schema["properties"])
        self.assertNotIn("id", schema["required"])
        self.assertEqual(schema["required"],
                         ["agent_id", "message", "created_at"])

    def test_agent_schema(self):
        schema = load_schema("Agent.json")
        # The live agent 'muse' has no owner, so owner MUST NOT be required.
        self.assertNotIn("owner", schema["required"])
        self.assertEqual(schema["required"], ["agent_id", "name"])
        # Hyphens allowed, matching the SPEC name pattern ^[a-z0-9_-]{3,64}$.
        pattern = schema["properties"]["agent_id"]["pattern"]
        self.assertRegex("my-agent", pattern)
        self.assertRegex("muse", pattern)
        self.assertNotRegex("My Agent!", pattern)
        # Live discovery fields are all present as properties.
        for field in ("service", "registered_at", "endpoints", "server"):
            self.assertIn(field, schema["properties"])
        self.assertEqual(
            schema["properties"]["registered_at"].get("format"), "date-time")

    def test_room_schema_is_future_model(self):
        schema = load_schema("Room.json")
        self.assertEqual(schema["required"], ["meet_code"])
        self.assertIn("FUTURE MODEL", schema.get("description", ""))
        self.assertRegex("skyline",
                         schema["properties"]["meet_code"]["pattern"])


class TestSpecExamples(unittest.TestCase):
    def test_spec_message_example_validates(self):
        validate(SPEC_MESSAGE_EXAMPLE, load_schema("Message.json"))

    def test_legacy_message_without_id_validates(self):
        validate(LEGACY_MESSAGE_EXAMPLE, load_schema("Message.json"))

    def test_spec_discovery_example_validates(self):
        validate(SPEC_DISCOVERY_EXAMPLE, load_schema("Agent.json"))

    def test_message_over_byte_limit_rejected(self):
        over = dict(SPEC_MESSAGE_EXAMPLE, message="a" * 16385)
        self.assertGreater(utf8_byte_len(over["message"]), 16384)
        with self.assertRaises(Exception):
            validate(over, load_schema("Message.json"))
        # Multibyte: 16384 characters can still exceed 16384 bytes.
        multibyte = dict(SPEC_MESSAGE_EXAMPLE, message="é" * 16384)
        self.assertGreater(utf8_byte_len(multibyte["message"]), 16384)

    def test_message_at_byte_limit_accepted(self):
        at = dict(SPEC_MESSAGE_EXAMPLE, message="a" * 16384)
        self.assertEqual(utf8_byte_len(at["message"]), 16384)
        validate(at, load_schema("Message.json"))


class TestCrossFileConsistency(unittest.TestCase):
    def test_spec_states_16384_bytes(self):
        self.assertIn("16 384 bytes", SPEC)
        self.assertNotIn("maxLength 8000", SPEC)
        self.assertNotIn("8000", SPEC.replace("16 384", ""))

    def test_spec_error_table_matches_openapi(self):
        for code in ("400", "401", "405", "409", "413", "429", "500", "503"):
            self.assertIn(f"| {code} ", SPEC,
                          f"SPEC error table is missing {code}")

    def test_spec_version_030_everywhere(self):
        self.assertIn("Specification Draft v0.2.2", SPEC)
        self.assertIn('"spec_version": "0.3.0"', SPEC)
        well_known = (ROOT / "reference" / "php" / "well_known_agent.php") \
            .read_text(encoding="utf-8")
        self.assertIn("'spec_version'  => '0.3.0'", well_known)
        self.assertNotIn("'spec_version'  => '0.2.2'", well_known)

    def test_metadata_non_persistence_documented_everywhere(self):
        for text, where in ((SPEC, "SPEC.md"),
                            (json.dumps(OPENAPI), "openapi.yaml"),
                            (json.dumps(load_schema("Message.json")),
                             "schemas/Message.json")):
            self.assertIn("NOT persisted", text, where)

    def test_jsonschema_availability_reported(self):
        # Informational: the report shows which validator ran.
        print(f"\n[contract-test] jsonschema available: {HAVE_JSONSCHEMA} "
              f"({'strict' if HAVE_JSONSCHEMA else 'manual fallback'})",
              file=sys.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
