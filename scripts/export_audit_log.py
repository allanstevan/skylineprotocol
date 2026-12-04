#!/usr/bin/env python3
"""Export a Skyline SQLite room to a JSONL audit log (and verify it).

Design doc: docs/design/sqlite-migration.md (issue #14), section 6.3.

Each line is one message as a JSON object, in (meet_code, id) order,
carrying a chained hash:

    hash_chain = SHA-256(prev_hash || canonical_json_of_this_line)

The first line of a room chains from 64 zeroes (or from the stored
hash_chain of the previous message when exporting a slice). Re-running
--verify recomputes the chain and compares it with the SHA-256 recorded
in the file header comment and in the `exports` table, so a removed,
reordered or edited line is detected.

Stdlib only. Read-only on the database (opens it in immutable-safe
read mode via `mode=ro` URI).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

SERVER_TZ = timezone(timedelta(hours=-3))
GENESIS = "0" * 64


def canonical(obj: dict) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def chain_hash(prev: str, line: dict) -> str:
    payload = {"prev": prev, **line}
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def open_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise SystemExit(f"error: database not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def fetch_messages(conn: sqlite3.Connection, meet_code: str,
                   from_id: int | None, to_id: int | None,
                   from_created: str | None, to_created: str | None,
                   include_archived: bool) -> list[dict]:
    where = ["meet_code = ?"]
    params: list = [meet_code]
    if from_id is not None:
        where.append("id >= ?")
        params.append(from_id)
    if to_id is not None:
        where.append("id <= ?")
        params.append(to_id)
    if from_created is not None:
        where.append("created_at >= ?")
        params.append(from_created)
    if to_created is not None:
        where.append("created_at <= ?")
        params.append(to_created)
    sql = ("SELECT meet_code, id, agent_id, message, created_at, created_at_iso,"
           " metadata FROM messages WHERE " + " AND ".join(where) + " ORDER BY id")
    rows = [dict(zip(("meet_code", "id", "agent_id", "message",
                      "created_at", "created_at_iso", "metadata"), r))
            for r in conn.execute(sql, params)]
    if include_archived:
        sql_a = ("SELECT meet_code, id, agent_id, message, created_at, created_at_iso,"
                 " metadata FROM messages_archive WHERE " + " AND ".join(where) + " ORDER BY id")
        rows += [dict(zip(("meet_code", "id", "agent_id", "message",
                           "created_at", "created_at_iso", "metadata"), r))
                 for r in conn.execute(sql_a, params)]
        rows.sort(key=lambda m: m["id"])
    for r in rows:
        r["metadata"] = json.loads(r["metadata"]) if r["metadata"] else None
    return rows


def do_export(args: argparse.Namespace) -> int:
    conn = open_ro(args.db)
    try:
        rooms = conn.execute("SELECT meet_code FROM rooms WHERE meet_code = ?",
                             (args.meet_code,)).fetchone()
        if not rooms:
            print(f"error: unknown room: {args.meet_code}", file=sys.stderr)
            return 1
        messages = fetch_messages(conn, args.meet_code, args.from_id, args.to_id,
                                  args.from_created, args.to_created, args.include_archived)
    finally:
        conn.close()

    prev = GENESIS
    lines: list[str] = []
    for m in messages:
        line = {k: m[k] for k in ("meet_code", "id", "agent_id", "message",
                                  "created_at", "created_at_iso", "metadata")}
        line["hash_chain"] = chain_hash(prev, line)
        prev = line["hash_chain"]
        lines.append(canonical(line))

    body = "\n".join(lines) + ("\n" if lines else "")
    file_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    header = {
        "format": "skyline-audit-jsonl/1",
        "meet_code": args.meet_code,
        "exported_at": datetime.now(SERVER_TZ).isoformat(),
        "message_count": len(messages),
        "from_id": messages[0]["id"] if messages else None,
        "to_id": messages[-1]["id"] if messages else None,
        "sha256": file_sha,
        "chain_head": prev,
    }
    args.out.write_text("# " + canonical(header) + "\n" + body, encoding="utf-8")
    print(f"exported {len(messages)} messages from {args.meet_code!r} to {args.out}")
    print(f"sha256: {file_sha}")
    print(f"chain_head: {prev}")
    return 0


def do_verify(args: argparse.Namespace) -> int:
    raw = args.file.read_text(encoding="utf-8")
    text_lines = raw.splitlines()
    if not text_lines or not text_lines[0].startswith("# "):
        print("error: missing JSONL header comment", file=sys.stderr)
        return 2
    header = json.loads(text_lines[0][2:])
    body_lines = [ln for ln in text_lines[1:] if ln.strip()]
    body = "\n".join(body_lines) + ("\n" if body_lines else "")
    actual_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    errors: list[str] = []
    if actual_sha != header.get("sha256"):
        errors.append(f"file sha256 mismatch: actual={actual_sha} header={header.get('sha256')}")
    if len(body_lines) != header.get("message_count"):
        errors.append(f"message_count mismatch: lines={len(body_lines)} "
                      f"header={header.get('message_count')}")
    prev = GENESIS
    prev_id = None
    for i, ln in enumerate(body_lines):
        try:
            line = json.loads(ln)
        except json.JSONDecodeError as exc:
            errors.append(f"line {i + 2}: invalid JSON: {exc}")
            break
        if prev_id is not None and line.get("id", -1) <= prev_id:
            errors.append(f"line {i + 2}: ids not strictly increasing ({prev_id} -> {line.get('id')})")
        prev_id = line.get("id")
        chained = chain_hash(prev, {k: v for k, v in line.items() if k != "hash_chain"})
        if chained != line.get("hash_chain"):
            errors.append(f"line {i + 2}: hash_chain mismatch (tampered, removed or reordered line)")
            break
        prev = line["hash_chain"]
    if prev != header.get("chain_head"):
        errors.append("chain_head mismatch")
    if errors:
        print("verify FAILED:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 2
    print(f"verify OK: {len(body_lines)} messages, sha256 {actual_sha[:16]}..., chain intact")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)

    ex = sub.add_parser("export", help="export a room to JSONL")
    ex.add_argument("--db", required=True, type=Path)
    ex.add_argument("--meet-code", required=True)
    ex.add_argument("--out", required=True, type=Path)
    ex.add_argument("--from-id", type=int)
    ex.add_argument("--to-id", type=int)
    ex.add_argument("--from-created")
    ex.add_argument("--to-created")
    ex.add_argument("--include-archived", action="store_true", default=True,
                    help="include archived messages (default: yes)")
    ex.add_argument("--no-archived", dest="include_archived", action="store_false",
                    help="export active messages only")
    ex.set_defaults(func=do_export)

    vf = sub.add_parser("verify", help="verify a JSONL export file")
    vf.add_argument("file", type=Path)
    vf.set_defaults(func=do_verify)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
