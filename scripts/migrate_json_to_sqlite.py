#!/usr/bin/env python3
"""Migrate Skyline JSON storage (meet_data.json + tokens.json) to SQLite.

Design doc: docs/design/sqlite-migration.md (issue #14).

Reads the v0.2.2 JSON files and writes a SQLite database with the schema
proposed in the design doc (agents / rooms / messages / counters /
messages_archive / exports / meta), in WAL mode with foreign keys.

Safety rules (by design, not by accident):
  * read-only on the sources -- never writes, moves or deletes them;
  * refuses to run with a source or destination inside the production
    data dir (/home/allan/skyline_data);
  * refuses to overwrite an existing destination unless --force;
  * --dry-run builds everything in a temp file, reports counts and
    leaves no file behind;
  * --verify re-opens the written database and checks integrity,
    foreign keys and every count/counter against the sources.
    Any mismatch fails with exit code 2 and the destination is removed.

Stdlib only. Never run against production: migrate COPIES of the JSONs,
on a test machine, in a maintenance window (see the design doc, section 9).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCHEMA_VERSION = "1"

# Production data dir: never touch it. The migration runs on copies.
PROD_DATA_DIR = Path("/home/allan/skyline_data")

MEET_CODE_RE = re.compile(r"^[a-z0-9_-]{1,64}$", re.IGNORECASE)
AGENT_ID_RE = re.compile(r"^[a-z0-9_-]{3,64}$", re.IGNORECASE)
# Server clock: America/Sao_Paulo, UTC-3, no DST since 2019.
SERVER_TZ = timezone(timedelta(hours=-3))
LEGACY_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id      TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    service       TEXT NOT NULL DEFAULT 'agent',
    owner         TEXT,
    token_hash    TEXT NOT NULL,
    token_salt    TEXT NOT NULL,
    token_scheme  TEXT NOT NULL DEFAULT 'sha256-interim',
    created_at    TEXT NOT NULL,
    created_at_iso TEXT,
    revoked_at    TEXT,
    CHECK (agent_id GLOB '[a-z0-9_-]*' AND length(agent_id) BETWEEN 3 AND 64)
);
CREATE TABLE IF NOT EXISTS rooms (
    meet_code        TEXT PRIMARY KEY,
    created_at       TEXT NOT NULL,
    created_at_iso   TEXT,
    owner            TEXT,
    retention_policy TEXT CHECK (retention_policy IN ('archive', 'delete-after-export'))
);
CREATE TABLE IF NOT EXISTS messages (
    meet_code      TEXT NOT NULL REFERENCES rooms(meet_code),
    id             INTEGER NOT NULL,
    agent_id       TEXT NOT NULL REFERENCES agents(agent_id),
    message        TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    created_at_iso TEXT,
    metadata       TEXT,
    retracted_at   TEXT,
    hash_chain     TEXT,
    PRIMARY KEY (meet_code, id),
    CHECK (length(message) <= 16384)
);
CREATE TABLE IF NOT EXISTS counters (
    meet_code TEXT PRIMARY KEY REFERENCES rooms(meet_code),
    next_id   INTEGER NOT NULL CHECK (next_id >= 1)
);
CREATE TABLE IF NOT EXISTS messages_archive (
    meet_code      TEXT NOT NULL,
    id             INTEGER NOT NULL,
    agent_id       TEXT NOT NULL,
    message        TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    created_at_iso TEXT,
    metadata       TEXT,
    retracted_at   TEXT,
    hash_chain     TEXT,
    archived_at    TEXT NOT NULL,
    archive_batch  TEXT NOT NULL,
    export_sha256  TEXT NOT NULL,
    PRIMARY KEY (meet_code, id)
);
CREATE TABLE IF NOT EXISTS exports (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    meet_code     TEXT NOT NULL,
    exported_at   TEXT NOT NULL,
    from_id       INTEGER,
    to_id         INTEGER,
    from_created  TEXT,
    to_created    TEXT,
    format        TEXT NOT NULL DEFAULT 'jsonl',
    sha256        TEXT NOT NULL,
    path          TEXT NOT NULL,
    message_count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_room_id
    ON messages (meet_code, id);
CREATE INDEX IF NOT EXISTS idx_messages_room_created
    ON messages (meet_code, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_agent
    ON messages (agent_id, created_at);
CREATE INDEX IF NOT EXISTS idx_archive_room_id
    ON messages_archive (meet_code, id);
CREATE INDEX IF NOT EXISTS idx_agents_token_hash
    ON agents (token_hash);
"""


class MigrationError(Exception):
    """Fatal migration problem: nothing is written."""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def to_iso(legacy: str) -> str:
    """'YYYY-MM-DD HH:MM:SS' (server clock) -> ISO 8601 with -03:00."""
    if not LEGACY_TS_RE.match(legacy):
        raise MigrationError(f"invalid legacy timestamp: {legacy!r}")
    dt = datetime.strptime(legacy, "%Y-%m-%d %H:%M:%S").replace(tzinfo=SERVER_TZ)
    return dt.isoformat()


def load_sources(meet_path: Path, tokens_path: Path) -> tuple[dict, dict]:
    try:
        data = json.loads(meet_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MigrationError(f"cannot read {meet_path}: {exc}") from exc
    try:
        tokens = json.loads(tokens_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MigrationError(f"cannot read {tokens_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise MigrationError(f"{meet_path}: top level must be an object")
    if not isinstance(tokens, dict):
        raise MigrationError(f"{tokens_path}: top level must be an object")
    return data, tokens


def validate_and_plan(data: dict, tokens: dict) -> dict:
    """Validate everything BEFORE writing a single row. Returns a plan."""
    meta = data.get("_meta", {})
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise MigrationError("_meta must be an object")
    next_ids = meta.get("next_id", {}) or {}
    if not isinstance(next_ids, dict):
        raise MigrationError("_meta.next_id must be an object")

    agents = []
    seen_agent_ids: set[str] = set()
    for token, reg in tokens.items():
        if not isinstance(reg, dict):
            raise MigrationError(f"token entry {token[:8]}...: must be an object")
        agent_id = reg.get("agent_id") or reg.get("name")
        name = reg.get("name")
        if not agent_id or not isinstance(agent_id, str):
            raise MigrationError(f"token entry {token[:8]}...: missing agent_id/name")
        if not AGENT_ID_RE.match(agent_id):
            raise MigrationError(f"agent_id {agent_id!r}: invalid pattern")
        if agent_id in seen_agent_ids:
            raise MigrationError(f"duplicate agent_id: {agent_id!r}")
        seen_agent_ids.add(agent_id)
        if not name or not isinstance(name, str):
            raise MigrationError(f"agent {agent_id!r}: missing name")
        created_at = reg.get("created_at") or "1970-01-01 00:00:00"
        if not LEGACY_TS_RE.match(str(created_at)):
            raise MigrationError(f"agent {agent_id!r}: invalid created_at {created_at!r}")
        agents.append({
            "token": token,
            "agent_id": agent_id,
            "name": name,
            "service": reg.get("service") or "agent",
            "created_at": created_at,
        })

    rooms = []
    for meet_code, msgs in data.items():
        if meet_code == "_meta":
            continue
        if not MEET_CODE_RE.match(meet_code):
            raise MigrationError(f"invalid meet_code: {meet_code!r}")
        if not isinstance(msgs, list):
            raise MigrationError(f"room {meet_code!r}: must be a list")
        planned: list[dict] = []
        used_ids: set[int] = set()
        for pos, m in enumerate(msgs):
            if not isinstance(m, dict):
                raise MigrationError(f"room {meet_code!r} message #{pos}: must be an object")
            agent_id = m.get("agent_id")
            if agent_id not in seen_agent_ids:
                raise MigrationError(
                    f"room {meet_code!r} message #{pos}: unknown agent_id {agent_id!r} "
                    "(no matching token -- migrate tokens first or fix the source)"
                )
            text = m.get("message")
            if not isinstance(text, str) or text == "":
                raise MigrationError(f"room {meet_code!r} message #{pos}: empty message")
            if len(text.encode("utf-8")) > 16384:
                raise MigrationError(f"room {meet_code!r} message #{pos}: over 16384 bytes")
            created_at = m.get("created_at")
            if not isinstance(created_at, str) or not LEGACY_TS_RE.match(created_at):
                raise MigrationError(
                    f"room {meet_code!r} message #{pos}: invalid created_at {created_at!r}")
            mid = m.get("id")
            if mid is not None and (not isinstance(mid, int) or isinstance(mid, bool) or mid < 1):
                raise MigrationError(f"room {meet_code!r} message #{pos}: invalid id {mid!r}")
            if mid is not None:
                if mid in used_ids:
                    raise MigrationError(f"room {meet_code!r}: duplicate id {mid}")
                used_ids.add(mid)
            planned.append({"id": mid, "agent_id": agent_id,
                            "message": text, "created_at": created_at,
                            "metadata": m.get("metadata")})
        # Backfill ids for pre-v0.2.2 messages without id, in file order.
        # They take the lowest free ids, never colliding with existing ones.
        next_free = 1
        for p in planned:
            if p["id"] is None:
                while next_free in used_ids:
                    next_free += 1
                p["id"] = next_free
                p["backfilled"] = True
                used_ids.add(next_free)
                next_free += 1
        max_id = max((p["id"] for p in planned), default=0)
        declared = next_ids.get(meet_code)
        if declared is not None and (not isinstance(declared, int) or declared < 1):
            raise MigrationError(f"_meta.next_id[{meet_code!r}]: invalid value {declared!r}")
        # Same backfill rule as meet_api.php: max(existing max, count) + 1.
        next_id = max(declared or 0, max_id, len(planned)) + 1
        rooms.append({
            "meet_code": meet_code,
            "messages": planned,
            "next_id": next_id,
            "created_at": min((p["created_at"] for p in planned), default="1970-01-01 00:00:00"),
        })
    return {"agents": agents, "rooms": rooms}


def build_db(db_path: Path, plan: dict, source_hashes: dict) -> dict:
    """Create the SQLite file from the plan. Returns the verification report."""
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.executescript(SCHEMA_SQL)
        now_iso = datetime.now(SERVER_TZ).isoformat()
        with conn:
            conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                         ("schema_version", SCHEMA_VERSION))
            conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                         ("migrated_from", json.dumps(source_hashes, sort_keys=True)))
            conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                         ("migrated_at", now_iso))
            for a in plan["agents"]:
                salt = os.urandom(16).hex()
                # INTERIM scheme (see design doc §4.1): SHA-256(salt || token).
                # #11 upgrades this to Argon2id; plaintext tokens never land here.
                token_hash = hashlib.sha256((salt + a["token"]).encode("utf-8")).hexdigest()
                conn.execute(
                    "INSERT INTO agents (agent_id, name, service, token_hash,"
                    " token_salt, token_scheme, created_at, created_at_iso)"
                    " VALUES (?, ?, ?, ?, ?, 'sha256-interim', ?, ?)",
                    (a["agent_id"], a["name"], a["service"], token_hash, salt,
                     a["created_at"], to_iso(a["created_at"])))
            for r in plan["rooms"]:
                conn.execute(
                    "INSERT INTO rooms (meet_code, created_at, created_at_iso,"
                    " retention_policy) VALUES (?, ?, ?, 'archive')",
                    (r["meet_code"], r["created_at"], to_iso(r["created_at"])))
                for p in r["messages"]:
                    conn.execute(
                        "INSERT INTO messages (meet_code, id, agent_id, message,"
                        " created_at, created_at_iso, metadata)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (r["meet_code"], p["id"], p["agent_id"], p["message"],
                         p["created_at"], to_iso(p["created_at"]),
                         json.dumps(p["metadata"], ensure_ascii=False)
                         if p["metadata"] is not None else None))
                conn.execute("INSERT INTO counters (meet_code, next_id) VALUES (?, ?)",
                             (r["meet_code"], r["next_id"]))
        return verify_db(conn, plan)
    finally:
        conn.close()


def verify_db(conn: sqlite3.Connection, plan: dict) -> dict:
    """Re-check the written database against the plan. Raises on mismatch."""
    errors: list[str] = []
    report: dict = {"rooms": {}, "agents": len(plan["agents"])}

    row = conn.execute("PRAGMA integrity_check").fetchone()
    if not row or row[0] != "ok":
        errors.append(f"integrity_check failed: {row}")
    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        errors.append(f"foreign_key_check failed: {fk}")

    n_agents = conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
    if n_agents != len(plan["agents"]):
        errors.append(f"agents: db={n_agents} expected={len(plan['agents'])}")
    n_rooms = conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
    if n_rooms != len(plan["rooms"]):
        errors.append(f"rooms: db={n_rooms} expected={len(plan['rooms'])}")

    for r in plan["rooms"]:
        mc = r["meet_code"]
        n = conn.execute("SELECT COUNT(*) FROM messages WHERE meet_code = ?", (mc,)).fetchone()[0]
        max_id = conn.execute("SELECT MAX(id) FROM messages WHERE meet_code = ?", (mc,)).fetchone()[0]
        nxt = conn.execute("SELECT next_id FROM counters WHERE meet_code = ?", (mc,)).fetchone()
        dupes = conn.execute(
            "SELECT id, COUNT(*) c FROM messages WHERE meet_code = ? GROUP BY id HAVING c > 1",
            (mc,)).fetchall()
        room_report = {"messages": n, "expected": len(r["messages"]),
                       "max_id": max_id, "next_id": nxt[0] if nxt else None,
                       "expected_next_id": r["next_id"]}
        report["rooms"][mc] = room_report
        if n != len(r["messages"]):
            errors.append(f"room {mc!r}: messages db={n} expected={len(r['messages'])}")
        if nxt is None or nxt[0] != r["next_id"]:
            errors.append(f"room {mc!r}: next_id db={nxt} expected={r['next_id']}")
        if dupes:
            errors.append(f"room {mc!r}: duplicate ids {dupes}")
        if max_id is not None and nxt is not None and nxt[0] <= max_id:
            errors.append(f"room {mc!r}: next_id {nxt[0]} <= max_id {max_id}")
    if errors:
        raise MigrationError("verification failed: " + "; ".join(errors))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--meet-data", required=True, type=Path)
    ap.add_argument("--tokens", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--dry-run", action="store_true",
                    help="build in a temp file, report counts, leave no file")
    ap.add_argument("--verify", action="store_true",
                    help="re-open the written DB and verify it (default when not --dry-run)")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an existing destination file")
    ap.add_argument("--report", type=Path, help="write the verification report as JSON")
    args = ap.parse_args(argv)

    created_dest = False
    try:
        for src in (args.meet_data, args.tokens):
            if is_under(src, PROD_DATA_DIR):
                raise MigrationError(
                    f"refusing to read production file {src} -- migrate COPIES, never production")
        if is_under(args.out, PROD_DATA_DIR):
            raise MigrationError(
                f"refusing to write into production dir: {args.out}")
        if not args.dry_run and args.out.exists() and not args.force:
            raise MigrationError(f"destination exists, use --force to overwrite: {args.out}")

        data, tokens = load_sources(args.meet_data, args.tokens)
        plan = validate_and_plan(data, tokens)
        source_hashes = {
            "meet_data.json": sha256_file(args.meet_data),
            "tokens.json": sha256_file(args.tokens),
        }

        if args.dry_run:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td) / "dry-run.db"
                report = build_db(tmp, plan, source_hashes)
            print("dry-run OK (no file written)")
        else:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            created_dest = True  # build_db unlinks/recreates it from here on
            report = build_db(args.out, plan, source_hashes)
            if args.verify:
                # Independent re-open, exactly as a fresh process would see it.
                conn = sqlite3.connect(str(args.out))
                try:
                    conn.execute("PRAGMA foreign_keys = ON")
                    verify_db(conn, plan)
                finally:
                    conn.close()
            print(f"wrote {args.out}")

        full_report = {"schema_version": SCHEMA_VERSION,
                       "sources": source_hashes,
                       "dry_run": args.dry_run, **report}
        if args.report:
            args.report.write_text(json.dumps(full_report, indent=2, ensure_ascii=False),
                                   encoding="utf-8")
        print(json.dumps(full_report, indent=2, ensure_ascii=False))
        return 0
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if created_dest and args.out.exists():
            # Never leave a half-written destination behind: the file at
            # --out is ours (build_db unlinked any previous one first).
            args.out.unlink()
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(args.out) + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            print(f"removed partial destination {args.out}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
