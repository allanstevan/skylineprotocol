"""Shim HTTP local: meet_api.php -> produtor Kafka (passo 4, 16/12/2026).

Só localhost (127.0.0.1:5013), segredo partilhado em header
X-Skyline-Shim-Secret (env SKYLINE_SHIM_SECRET, ficheiro 600).
O PHP continua a autoridade de auth: só chama o shim depois de validar
token/room/body, passando o agent_id derivado do token (anti-spoof).
O shim monta/valida o envelope (source=meet_api), publica na Confluent
e espera breve pela escrita do consumidor para devolver message_id.

Semântica de falha (crítica para não duplicar):
- publish falhou (nada na fila)  -> 503 {published:false} -> PHP faz
  fallback para a escrita direta atual, em segurança.
- publish ok mas escrita ainda não observada -> 202 {published:true,
  message_key} -> PHP NÃO faz fallback (duplicaria); responde sucesso
  com message_key (opção A) e o consumidor grava a seguir.
- publish ok + escrita observada -> 200 {published:true, message_id}.

Env: KAFKA_* (producer.env), MEET_DATA_PATH, SKYLINE_SHIM_SECRET,
SKYLINE_SHIM_PORT (default 5013), SKYLINE_SHIM_WAIT_MS (default 8000).
Sem segredos em código/log.
"""
from __future__ import annotations

import hmac
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from .envelope import EnvelopeError, build_envelope
    from .producer import KafkaProducer, ProducerUnavailable
except ImportError:
    from envelope import EnvelopeError, build_envelope
    from producer import KafkaProducer, ProducerUnavailable

MAX_BODY = 64 * 1024


def find_written(meet_data_path: str, meet_code: str, message_key: str):
    try:
        with open(meet_data_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    for m in data.get(meet_code, []) if isinstance(data, dict) else []:
        if isinstance(m, dict) and m.get("message_key") == message_key:
            return m
    return None


def publish_and_wait(payload: dict, *, producer=None, meet_data_path=None,
                     wait_ms=None) -> tuple[int, dict]:
    """Núcleo testável. Retorna (http_status, body)."""
    try:
        env = build_envelope(
            meet_code=str(payload.get("meet_code") or ""),
            agent_id=str(payload.get("agent_id") or ""),
            body=payload.get("message") if isinstance(payload.get("message"), str) else "",
            source="meet_api",
            sender_kind="agent",
            metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
            reply_to=payload.get("reply_to") if isinstance(payload.get("reply_to"), dict) else None,
            thread_id=payload.get("thread_id"),
            mentions=payload.get("mentions") if isinstance(payload.get("mentions"), list) else None,
            client_created_at=payload.get("client_created_at"),
            message_key=payload.get("message_key"),
        )
    except EnvelopeError as e:
        return 400, {"success": False, "published": False, "error": f"envelope: {e}"}
    try:
        p = producer or KafkaProducer()
        result = p.publish(env)
    except ProducerUnavailable as e:
        return 503, {"success": False, "published": False,
                     "error": "kafka_unavailable", "detail": str(e)[:200]}
    path = meet_data_path or os.environ.get("MEET_DATA_PATH", "")
    wait = (wait_ms if wait_ms is not None
            else int(os.environ.get("SKYLINE_SHIM_WAIT_MS", "8000"))) / 1000.0
    deadline = time.monotonic() + wait
    while path:
        rec = find_written(path, env["meet_code"], env["message_key"])
        if rec is not None:
            return 200, {"success": True, "published": True, "via": "kafka",
                         "message_key": env["message_key"],
                         "message_id": rec.get("id"),
                         "created_at": rec.get("created_at")}
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    return 202, {"success": True, "published": True, "via": "kafka",
                 "message_key": result["message_key"], "message_id": None}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):  # sem corpos/segredos no log
        print(f"shim {self.command} {self.path} {args[1] if len(args) > 1 else ''}",
              flush=True)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"success": True, "service": "skyline-kafka-shim"})
        else:
            self._send(404, {"success": False, "error": "not_found"})

    def do_POST(self):
        if self.path != "/publish":
            return self._send(404, {"success": False, "published": False,
                                    "error": "not_found"})
        secret = os.environ.get("SKYLINE_SHIM_SECRET", "")
        given = self.headers.get("X-Skyline-Shim-Secret", "")
        if not secret or not hmac.compare_digest(given, secret):
            return self._send(403, {"success": False, "published": False,
                                    "error": "forbidden"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return self._send(413, {"success": False, "published": False,
                                    "error": "payload_size"})
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("object required")
        except Exception:
            return self._send(400, {"success": False, "published": False,
                                    "error": "invalid_json"})
        code, body = publish_and_wait(payload)
        self._send(code, body)


def main() -> None:
    port = int(os.environ.get("SKYLINE_SHIM_PORT", "5013"))
    if not os.environ.get("SKYLINE_SHIM_SECRET"):
        raise SystemExit("SKYLINE_SHIM_SECRET not set")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"skyline-kafka-shim listening 127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
