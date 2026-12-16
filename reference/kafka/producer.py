"""Produtor Kafka do Skyline — publica envelope em skyline.room.messages.

Config só por variáveis de ambiente (nunca segredos em código):
  KAFKA_BOOTSTRAP, KAFKA_API_KEY, KAFKA_API_SECRET
  KAFKA_TOPIC (default skyline.room.messages)
  MEET_DATA_PATH (fallback direto em disco)
  SKYLINE_KAFKA_ENABLED=1 liga a fila; sem isso, caminho direto (rollback).

Fail-soft (regra do desenho): se o Kafka estiver inalcançável ou sem
configuração, o chamador cai para escrita direta no meet_data.json com o
mesmo envelope/message_key — JSON continua fonte da verdade e fallback.
Opção A (#44): sucesso na fila devolve referência message_key (202);
room_seq só nasce na gravação pelo consumidor.
"""
from __future__ import annotations

import json
import os

try:  # vendorizado como pacote (Corp: kafka_layer.producer)
    from .envelope import validate_envelope
    from .store import MeetDataStore
except ImportError:  # scripts soltos / testes
    from envelope import validate_envelope
    from store import MeetDataStore

TOPIC_DEFAULT = "skyline.room.messages"


class ProducerUnavailable(RuntimeError):
    pass


def kafka_config_from_env() -> dict | None:
    bootstrap = os.environ.get("KAFKA_BOOTSTRAP")
    key = os.environ.get("KAFKA_API_KEY")
    secret = os.environ.get("KAFKA_API_SECRET")
    if not (bootstrap and key and secret):
        return None
    return {
        "bootstrap.servers": bootstrap,
        "security.protocol": "SASL_SSL",
        "sasl.mechanisms": "PLAIN",
        "sasl.username": key,
        "sasl.password": secret,
        "acks": "all",
        "enable.idempotence": True,
    }


class KafkaProducer:
    """Wrapper fino sobre confluent-kafka; transport injetável para testes."""

    def __init__(self, transport=None, topic: str | None = None):
        self.topic = topic or os.environ.get("KAFKA_TOPIC", TOPIC_DEFAULT)
        self._transport = transport
        if self._transport is None:
            conf = kafka_config_from_env()
            if conf is None:
                raise ProducerUnavailable("KAFKA_* env vars not set")
            try:
                from confluent_kafka import Producer
            except ImportError as e:
                raise ProducerUnavailable("confluent-kafka not installed") from e
            self._transport = Producer(conf)

    def publish(self, env: dict) -> dict:
        validate_envelope(env)
        delivered: dict = {}

        def _cb(err, _msg):
            delivered["err"] = err

        try:
            self._transport.produce(
                self.topic,
                key=env["meet_code"].encode("utf-8"),
                value=json.dumps(env, ensure_ascii=False).encode("utf-8"),
                callback=_cb,
            )
            flush_timeout = float(os.environ.get("KAFKA_FLUSH_TIMEOUT", "10"))
            remaining = self._transport.flush(flush_timeout)
        except Exception as e:
            raise ProducerUnavailable(str(e)) from e
        if remaining:
            raise ProducerUnavailable("kafka flush timed out")
        if delivered.get("err") is not None:
            raise ProducerUnavailable(str(delivered["err"]))
        return {"status": 202, "message_key": env["message_key"], "via": "kafka"}


def publish_or_fallback(env: dict, *, producer=None, meet_data_path: str | None = None) -> dict:
    """Publica na fila se ligada e saudável; senão grava direto em disco.
    Retorna {status, message_key, via, room_seq?}."""
    validate_envelope(env)
    enabled = os.environ.get("SKYLINE_KAFKA_ENABLED") == "1"
    if enabled or producer is not None:
        try:
            p = producer or KafkaProducer()
            return p.publish(env)
        except ProducerUnavailable:
            pass  # cai para o disco, mesmo envelope/message_key
    path = meet_data_path or os.environ.get("MEET_DATA_PATH")
    if not path:
        raise ProducerUnavailable("kafka unavailable and MEET_DATA_PATH not set")
    wrote, room_seq = MeetDataStore(path).append_envelope(env)
    return {
        "status": 201 if wrote else 200,
        "message_key": env["message_key"],
        "via": "disk_fallback",
        "room_seq": room_seq,
        "duplicate": not wrote,
    }
