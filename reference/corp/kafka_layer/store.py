"""Escrita em meet_data.json: lock, dedupe, room_seq, rotação 500/250.

Formato atual preservado: {meet_code: [mensagens...], "_meta": {"next_id": {meet_code: n}}}
Mensagens legadas: {id, agent_id, message, created_at, metadata?}
Mensagens novas guardam também os campos do envelope (aditivo; GET antigo
continua a ver id/agent_id/message/created_at).

Regras (#44 + schema aprovado):
- dedupe por message_key antes de gravar;
- room_seq (id) monotónico por sala, atribuído dentro do lock;
- rotação atual preservada: passou de 500, guarda só as últimas 250;
- escrita atómica (tmp + os.replace) sob flock(LOCK_EX) num lockfile irmão.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROTATE_OVER = 500


def legacy_created_at(iso: str) -> str:
    """"2026-12-17T21:24:33.373Z" -> "2026-12-17 21:24:33" (UTC).

    Até 17/12/2026 o created_at do Kafka era o ISO e a sala misturava os
    dois formatos; o `since` do meet_api.php comparava-os como texto.
    """
    ts = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
    return ts.strftime("%Y-%m-%d %H:%M:%S")
ROTATE_KEEP = 250


class MeetDataStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")

    def _load(self) -> dict:
        if not self.path.exists():
            return {"_meta": {"next_id": {}}}
        data = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("meet_data.json must contain an object")
        data.setdefault("_meta", {}).setdefault("next_id", {})
        return data

    def _save_atomic(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            # Permissões duráveis (incidente 16/12/2026): mkstemp cria 600 e
            # o os.replace fechava o meet_data.json ao php-fpm (www-data),
            # que passava a responder "Storage unavailable". Preservar
            # grupo/modo do ficheiro existente e garantir escrita de grupo
            # (consumidor allan + php-fpm www-data partilham o ficheiro).
            try:
                st = self.path.stat()
                os.chown(tmp, -1, st.st_gid)
                os.chmod(tmp, (st.st_mode & 0o777) | 0o660)
            except FileNotFoundError:
                os.chmod(tmp, 0o664)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def append_envelope(self, env: dict) -> tuple[bool, int | None]:
        """Grava se message_key for novo. Retorna (gravou, room_seq).
        Se duplicado: (False, room_seq existente ou None)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                data = self._load()
                room = env["meet_code"]
                messages = data.setdefault(room, [])
                for m in messages:
                    if m.get("message_key") == env["message_key"]:
                        return False, m.get("id")
                next_id = data["_meta"]["next_id"]
                if room not in next_id:
                    next_id[room] = max([m.get("id", 0) for m in messages], default=0) + 1
                room_seq = int(next_id[room])
                next_id[room] = room_seq + 1
                record = {
                    # campos legados primeiro: GET/clientes atuais intactos
                    "id": room_seq,
                    "agent_id": env["agent_id"],
                    "message": env["body"],
                    # SPEC §Timestamps: created_at "YYYY-MM-DD HH:MM:SS" (UTC),
                    # o mesmo formato da escrita direta; ISO em created_at_iso.
                    "created_at": legacy_created_at(env["server_received_at"]),
                    "created_at_iso": env["server_received_at"],
                    "metadata": env.get("metadata") or {},
                    # envelope (aditivo)
                    "schema_version": env["schema_version"],
                    "event_type": env["event_type"],
                    "message_key": env["message_key"],
                    "meet_code": room,
                    "sender_kind": env.get("sender_kind", "agent"),
                    "body_format": env.get("body_format", "text/plain"),
                    "mentions": env.get("mentions") or [],
                    "thread_id": env.get("thread_id"),
                    "server_received_at": env["server_received_at"],
                    "source": env.get("source"),
                    "body_bytes": env.get("body_bytes"),
                }
                for opt in ("account_id", "sender_role", "reply_to",
                            "client_created_at", "corrects", "skill"):
                    if env.get(opt) is not None:
                        record[opt] = env[opt]
                messages.append(record)
                if len(messages) > ROTATE_OVER:
                    del messages[: len(messages) - ROTATE_KEEP]
                self._save_atomic(data)
                return True, room_seq
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def seen_message_keys(self) -> set[str]:
        data = self._load()
        keys = set()
        for room, messages in data.items():
            if room == "_meta" or not isinstance(messages, list):
                continue
            for m in messages:
                if m.get("message_key"):
                    keys.add(m["message_key"])
        return keys
