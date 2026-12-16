#!/usr/bin/env python3
"""Check de saude Confluent: autentica com a chave do consumidor e le metadata
do topico, sem consumir mensagens de producao (grupo proprio, so metadata).

Grava estado atomico em confluent_health.json para o painel e para o
watcher do OptiPlex (alerta Signal). Falha de autenticacao eh classificada
separada de erro de conexao.

Teste sem quebrar credencial real: se existir o arquivo SIMULATE_FAIL no
diretorio do painel, reporta auth_error simulado.
"""
import json
import os
import time
from datetime import datetime, timezone

DASH_DIR = "/home/allan/sar_dashboard"
STATE = os.path.join(DASH_DIR, "confluent_health.json")
SIM_FLAG = os.path.join(DASH_DIR, "SIMULATE_FAIL")


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE)


def main():
    prev = load_state()
    state = {
        "checked_at": now_iso(),
        "status": "error",
        "detail": "",
        "latency_ms": None,
        "topic": os.environ.get("KAFKA_TOPIC", "skyline.room.messages"),
        "partitions": None,
        "last_ok_at": prev.get("last_ok_at"),
        "consecutive_failures": int(prev.get("consecutive_failures", 0)),
        "simulated": False,
    }

    if os.path.exists(SIM_FLAG):
        state["status"] = "auth_error"
        state["detail"] = "SIMULADO (arquivo SIMULATE_FAIL presente)"
        state["simulated"] = True
        state["consecutive_failures"] += 1
        save_state(state)
        print(json.dumps(state))
        return

    errors = []

    def on_error(err):
        errors.append(str(err))

    start = time.monotonic()
    try:
        from confluent_kafka import Consumer

        conf = {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"],
            "security.protocol": "SASL_SSL",
            "sasl.mechanisms": "PLAIN",
            "sasl.username": os.environ["KAFKA_API_KEY"],
            "sasl.password": os.environ["KAFKA_API_SECRET"],
            "group.id": "skyline-healthcheck",
            "enable.auto.commit": False,
            "auto.offset.reset": "latest",
            "socket.timeout.ms": 8000,
            "session.timeout.ms": 10000,
            "error_cb": on_error,
            "log_level": 3,
        }
        consumer = Consumer(conf)
        try:
            md = consumer.list_topics(state["topic"], timeout=12)
            topic_md = md.topics.get(state["topic"])
            if topic_md is None or topic_md.error is not None:
                raise RuntimeError(f"topic metadata error: {topic_md.error if topic_md else 'missing'}")
            state["partitions"] = len(topic_md.partitions)
            state["status"] = "ok"
            state["detail"] = "autenticado, metadata do topico ok"
            state["last_ok_at"] = state["checked_at"]
            state["consecutive_failures"] = 0
        finally:
            consumer.close()
    except Exception as ex:
        blob = (str(ex) + " " + " ".join(errors)).lower()
        if "sasl" in blob or "authentication" in blob or "auth" in blob:
            state["status"] = "auth_error"
        else:
            state["status"] = "error"
        state["detail"] = (str(ex)[:300] + (" | " + "; ".join(errors)[:300] if errors else "")).strip()
        state["consecutive_failures"] += 1

    state["latency_ms"] = round((time.monotonic() - start) * 1000)
    save_state(state)
    print(json.dumps(state))


if __name__ == "__main__":
    main()
