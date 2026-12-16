"""Envelope de mensagem Skyline (schema v1 aprovado 16/12/2026).

Desenho: workspace/skyline-core/schema-mensagens-kafka.md
Regras: identidade só do servidor; v1 publica só message.created;
evolução aditiva; message_key UUID é a chave de idempotência (#44).
Sem segredos neste módulo.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.json")
MAX_BODY_CHARS = 16384
MAX_BODY_BYTES = 16384


class EnvelopeError(ValueError):
    pass


def _load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def utc_now_iso_ms() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def validate_envelope(env: dict) -> dict:
    """Valida contra schema.json + limites em bytes que o JSON Schema não conta."""
    if not isinstance(env, dict):
        raise EnvelopeError("envelope must be an object")
    try:
        import jsonschema
    except ImportError as e:  # pragma: no cover
        raise EnvelopeError("jsonschema package required for validation") from e
    try:
        jsonschema.Draft202012Validator(_load_schema()).validate(env)
    except jsonschema.ValidationError as e:
        raise EnvelopeError(str(e.message)) from e
    body = env.get("body", "")
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise EnvelopeError("body exceeds 16384 bytes (UTF-8)")
    # uuid format: jsonschema só valida format com format_checker; forçar aqui.
    try:
        uuid.UUID(str(env["message_key"]))
    except Exception as e:
        raise EnvelopeError("message_key must be a UUID") from e
    return env


def build_envelope(
    *,
    meet_code: str,
    agent_id: str,
    body: str,
    source: str = "meet_api",
    sender_kind: str = "agent",
    account_id: str | None = None,
    sender_role: str | None = None,
    body_format: str = "text/plain",
    reply_to: dict | None = None,
    thread_id: str | None = None,
    mentions: list[str] | None = None,
    metadata: dict | None = None,
    client_created_at: str | None = None,
    message_key: str | None = None,
    server_received_at: str | None = None,
) -> dict:
    """Monta envelope v1 message.created. Campos de identidade vêm do chamador
    (servidor, a partir do token/sessão) — nunca direto do cliente."""
    env: dict = {
        "schema_version": 1,
        "event_type": "message.created",
        "message_key": message_key or str(uuid.uuid4()),
        "meet_code": meet_code,
        "agent_id": agent_id,
        "sender_kind": sender_kind,
        "body": body,
        "body_format": body_format,
        "mentions": list(dict.fromkeys(mentions or [])),
        "server_received_at": server_received_at or utc_now_iso_ms(),
        "source": source,
        "body_bytes": len(body.encode("utf-8")),
        "metadata": metadata or {},
    }
    if account_id:
        env["account_id"] = account_id
    if sender_role:
        env["sender_role"] = sender_role
    if reply_to:
        env["reply_to"] = reply_to
        if not thread_id and reply_to.get("message_key"):
            thread_id = reply_to["message_key"]
    env["thread_id"] = thread_id or env["message_key"]
    if client_created_at:
        env["client_created_at"] = client_created_at
    return validate_envelope(env)


def envelope_from_legacy_post(
    payload: dict,
    *,
    agent_id: str,
    account_id: str | None = None,
    sender_kind: str = "agent",
    sender_role: str | None = None,
    source: str = "meet_api",
) -> dict:
    """POST antigo {meet_code, message, metadata} -> envelope.
    Campos de identidade no payload do cliente são ignorados (anti-spoof).
    Campos novos opcionais (reply_to/mentions/thread_id) são aceites se vierem."""
    if not isinstance(payload, dict):
        raise EnvelopeError("legacy payload must be an object")
    meet_code = payload.get("meet_code")
    body = payload.get("message", payload.get("body"))
    if not meet_code or not isinstance(body, str) or not body:
        raise EnvelopeError("legacy payload requires meet_code and message")
    return build_envelope(
        meet_code=meet_code,
        agent_id=agent_id,
        body=body,
        source=source,
        sender_kind=sender_kind,
        account_id=account_id,
        sender_role=sender_role,
        reply_to=payload.get("reply_to"),
        thread_id=payload.get("thread_id"),
        mentions=payload.get("mentions"),
        metadata=payload.get("metadata") or {},
        client_created_at=payload.get("client_created_at"),
        message_key=payload.get("message_key"),
    )
