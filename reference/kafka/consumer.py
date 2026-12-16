"""Consumidor Kafka do Skyline — fila -> meet_data.json.

Regras (#44 + schema aprovado):
- dedupe por message_key (seen-set persistente + o próprio meet_data);
- grava sob flock, room_seq monotónico por sala, rotação 500/250 atual;
- commit do offset SÓ depois da gravação em disco (ack-after-write);
- evento desconhecido/inválido: regista e ignora, nunca rebenta o loop
  (mas só faz commit depois de decidir — poison message não trava a fila).

Config por ambiente: KAFKA_BOOTSTRAP, KAFKA_API_KEY, KAFKA_API_SECRET,
KAFKA_TOPIC (default skyline.room.messages), KAFKA_GROUP_ID
(default skyline-consumer), MEET_DATA_PATH, SEEN_KEYS_PATH
(default: <MEET_DATA_PATH>.seen_keys.jsonl).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

try:  # vendorizado como pacote
    from .envelope import EnvelopeError, validate_envelope
    from .producer import TOPIC_DEFAULT, kafka_config_from_env
    from .store import MeetDataStore
except ImportError:  # scripts soltos / testes
    from envelope import EnvelopeError, validate_envelope
    from producer import TOPIC_DEFAULT, kafka_config_from_env
    from store import MeetDataStore


class SeenKeys:
    """Seen-set persistente (JSONL, append + fsync). Sobrevive à rotação
    500/250 do meet_data: reentrega antiga continua reconhecida."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._keys: set[str] = set()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    self._keys.add(line)

    def __contains__(self, key: str) -> bool:
        return key in self._keys

    def add(self, key: str) -> None:
        if key in self._keys:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(key + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._keys.add(key)


class MessageConsumer:
    """Lógica de consumo separada do transporte (testável sem Kafka)."""

    def __init__(self, store: MeetDataStore, seen: SeenKeys):
        self.store = store
        self.seen = seen

    def handle(self, raw: bytes | str | dict) -> dict:
        """Processa uma mensagem. Retorna resultado; quem chama só faz
        commit do offset depois de handle() retornar sem exceção."""
        try:
            env = json.loads(raw) if isinstance(raw, (bytes, str)) else raw
            validate_envelope(env)
        except (ValueError, EnvelopeError) as e:
            return {"action": "ignored_invalid", "error": str(e)}
        if env.get("event_type") != "message.created":
            # v1 só publica message.created; futuro: registar e ignorar.
            self.seen.add(env["message_key"])
            return {"action": "ignored_event_type", "event_type": env.get("event_type")}
        if env["message_key"] in self.seen:
            return {"action": "duplicate", "message_key": env["message_key"]}
        wrote, room_seq = self.store.append_envelope(env)
        # seen só depois do disco; crash entre disco e seen é coberto
        # pelo dedupe dentro do próprio meet_data.
        self.seen.add(env["message_key"])
        return {
            "action": "written" if wrote else "duplicate",
            "message_key": env["message_key"],
            "room_seq": room_seq,
        }


def run_forever() -> int:  # pragma: no cover - precisa de credenciais reais
    conf = kafka_config_from_env()
    meet_data = os.environ.get("MEET_DATA_PATH")
    if conf is None or not meet_data:
        print("KAFKA_* and MEET_DATA_PATH env vars required", file=sys.stderr)
        return 2
    try:
        from confluent_kafka import Consumer
    except ImportError:
        print("confluent-kafka not installed", file=sys.stderr)
        return 2
    conf.update({
        "group.id": os.environ.get("KAFKA_GROUP_ID", "skyline-consumer"),
        "auto.offset.reset": os.environ.get("KAFKA_AUTO_OFFSET_RESET", "earliest"),
        "enable.auto.commit": False,
    })
    seen_path = os.environ.get("SEEN_KEYS_PATH", meet_data + ".seen_keys.jsonl")
    handler = MessageConsumer(MeetDataStore(meet_data), SeenKeys(seen_path))
    consumer = Consumer(conf)
    consumer.subscribe([os.environ.get("KAFKA_TOPIC", TOPIC_DEFAULT)])
    try:
        while True:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                print(f"kafka error: {msg.error()}", file=sys.stderr)
                continue
            result = handler.handle(msg.value())
            # ack-after-write: commit só aqui, depois do disco.
            consumer.commit(msg, asynchronous=False)
            print(json.dumps(result), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        consumer.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_forever())
