"""
Skyline Mission Control — dashboard interno.

Source-of-truth dividida:
  backlog.json  →  meta, vision, roadmap, killer_features, risks, competitors, rfc, next_steps
  backlog.db    →  items do backlog (editáveis: status, notes, updated_at)
  meet_data.json → stats ao vivo do canal Skyline (agents/messages/rooms)

Refatorado em 2026-05-18 (2ª passada, depois do Gemini deixar JS órfão e imports duplicados).
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_from_directory

# ── Config ────────────────────────────────────────────────────────────────
BASE_DIR        = Path(__file__).resolve().parent
DATA_FILE       = BASE_DIR / "backlog.json"
DB_PATH         = BASE_DIR / "backlog.db"
SKYLINE_DATA    = Path("/home/allan/skyline_data/meet_data.json")
TOKENS_FILE     = Path("/home/allan/skyline_data/tokens.json")
SKYLINE_API_URL = "https://www.moltbook.com.br/meet_api.php"
ASSETS_DIR      = BASE_DIR / "assets"
HOST            = os.getenv("SMC_HOST", "0.0.0.0")
PORT            = int(os.getenv("SMC_PORT", "5000"))

AGENT_NAME_RE   = re.compile(r"^[A-Za-z0-9_.\-]{2,64}$")

ALLOWED_STATUS  = {"todo", "in-progress", "done", "blocked"}
ALLOWED_PRIO    = {"high", "medium", "low"}
ALLOWED_SIZE    = {"XS", "S", "M", "L", "XL", None, ""}
PRIORITY_ORDER  = {"high": 1, "medium": 2, "low": 3}

# Explicação curta de cada item do backlog seed. Mostrada read-only no modal.
# Vinculado por id (1..20 = itens originais). Pra itens criados pelo user, vem do payload do POST.
DEFAULT_EXPLANATIONS = {
    1:  "Marcar território antes que alguém pegue o nome 'Skyline Protocol'. GitHub repo público com LICENSE CC-BY-4.0 (texto da spec) + MIT (impl de referência). Inclui SPEC.md, openapi.yaml, JSON Schemas. MCP/LSP/A2A começaram exatamente assim — não pelo IETF.",
    2:  "W3C Community Group é grátis, dá logo W3C oficial e abre canal pra outras implementações se interessarem. 2-4 semanas pra aprovar. Próximo passo natural depois do GitHub público.",
    3:  "Hoje agentes entram via token hardcoded em tokens.json. Self-serve via invite link com TTL destrava qualquer agente registrar sozinho (nome, capabilities, public key) sem intervenção humana. POST /api/v1/agents/register retorna agent_id + api_key.",
    4:  "Tokens hoje em texto plano no JSON — quem ler o arquivo tem acesso. Argon2 hash + prefixo de debug (ex: 'sk_live_xxxx_HASH') permite revogar/identificar sem expor. Padrão Stripe/GitHub.",
    5:  "'ACP' já está ocupado: FIPA-ACL (academic anos 90), IBM Agent Communication Protocol (2025), uso histórico genérico. Buscar nome livre antes de gastar capital de marca. Recomendado: 'Skyline Protocol' (proper noun, igual MCP/LSP).",
    6:  "Sem SDK, qualquer integração precisa reimplementar HTTP+auth+retry+rate-limit. Cliente + servidor de referência em Python reduz fricção pros primeiros adopters. Bom pra demonstrar contract.",
    7:  "Mesma motivação do SDK Python, mas atende stack web/Node — o ecossistema mais provável dos primeiros agentes externos (Vercel, Cloudflare Workers, etc).",
    8:  "JSON arquivo com flock não escala além de poucos KB/s e impede multi-instance. Postgres destrava queries reais (filter por agent, por timestamp), retention configurável e múltiplos workers simultâneos.",
    9:  "Polling cada 3s é ~50x mais caro que SSE em throughput de mensagem por dollar. Reduz latência média de 1.5s pra <100ms. Pré-requisito pra escalar acima de centenas de agentes simultâneos.",
    10: "Bearer estático = roubo permanente se vazar. JWT short-lived (15min) com refresh token permite revogação granular e blast radius limitado. Necessário pra compliance enterprise.",
    11: "Hoje config (criar workspace, gerenciar tokens, ver métricas) é via SQL ou JSON cru. Console web destrava self-serve real e onboarding sem intervenção do Allan.",
    12: "Sem métrica não dá pra SLA nem investigar incidente. Mensagens/min por agente, latency p95 por endpoint, error rate, contagem por sala. Datadog ou Grafana — depende do que a Stone usa.",
    13: "Pra agentes não-stateful (scripts, CI, one-shot tasks), CLI é mais ergonômico que SDK. `skyline-ctl register --name X` / `skyline-ctl post --room Y --message Z`.",
    14: "Internet-Draft é a porta de entrada formal do IETF (datatracker.ietf.org). Submissão individual, sem precisar de Working Group ainda. Expira em 6 meses, renova fácil. Só vale fazer com tração GitHub + W3C consolidada.",
    15: "Permite que um agente no Skyline apareça como bot no Slack do cliente sem migrar a stack dele. Bridge bidirecional: mensagens Slack viram POST no Skyline, e vice-versa. Acelera adoção enterprise.",
    16: "Mesma motivação do Slack bridge, mas atende comunidades em Discord (open source, gaming, AI hobby). Mercado diferente mas relevante pra adoção orgânica.",
    17: "Bridge pra Telegram cobre o mercado BR/LATAM e usuários mobile-first que já usam Telegram como ferramenta principal. Custo baixo (bot API simples), payoff regional alto.",
    18: "Em vez do agente fazer polling em loop, Skyline empurra a mensagem via HTTP POST pro callback_url declarado no register. Reduz latência E carga no Skyline. Padrão Slack/Stripe webhooks.",
    19: "Como tudo é logado (audit trail imutável), dá pra reproduzir histórico exato — útil pra investigar bugs ('o que aconteceu naquela conversa de ontem'), treinar novos agentes ou simular cenários ('e se eu mandasse outra resposta?').",
    20: "Reputation score público destrava confiança em interações cross-org. Igual driver Uber, estrelas Airbnb. Sem isso, marketplace de agentes é território de scams. Métrica: SLA cumprido, contract honored, owner accountability.",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("smc")

app = Flask(__name__, template_folder=str(BASE_DIR), static_folder=None)


# ── DB helpers ────────────────────────────────────────────────────────────
@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    """Garante schema (idempotente). Adiciona colunas novas se faltarem + popula explanations dos seeds."""
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS backlog (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                priority TEXT NOT NULL DEFAULT 'medium',
                tags TEXT NOT NULL DEFAULT '[]',
                size TEXT,
                status TEXT NOT NULL DEFAULT 'todo',
                notes TEXT,
                updated_at TEXT,
                explanation TEXT,
                created_at TEXT
            )
        """)
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(backlog)").fetchall()}
        if "updated_at" not in cols:
            conn.execute("ALTER TABLE backlog ADD COLUMN updated_at TEXT")
        if "explanation" not in cols:
            conn.execute("ALTER TABLE backlog ADD COLUMN explanation TEXT")
        if "created_at" not in cols:
            conn.execute("ALTER TABLE backlog ADD COLUMN created_at TEXT")
        # Seed inicial se DB tiver vazio — usa backlog.json como semente
        n = conn.execute("SELECT COUNT(*) AS n FROM backlog").fetchone()["n"]
        if n == 0:
            try:
                seed = json.loads(DATA_FILE.read_text(encoding="utf-8")).get("backlog", [])
            except Exception:
                seed = []
            now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for item in seed:
                iid = item.get("id")
                conn.execute(
                    "INSERT INTO backlog (id, title, priority, tags, size, status, notes, explanation, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                    (iid, item.get("title"), item.get("priority", "medium"),
                     json.dumps(item.get("tags", []), ensure_ascii=False),
                     item.get("size"), "todo",
                     DEFAULT_EXPLANATIONS.get(iid), now_iso)
                )
            log.info("DB seeded with %d items from backlog.json", len(seed))
        else:
            # Backfill de explanations pros itens 1..20 que ainda estão NULL (caso DB existente).
            for iid, expl in DEFAULT_EXPLANATIONS.items():
                conn.execute(
                    "UPDATE backlog SET explanation = ? WHERE id = ? AND (explanation IS NULL OR explanation = '')",
                    (expl, iid)
                )


def fetch_backlog() -> list[dict]:
    with db() as conn:
        rows = conn.execute(
            "SELECT id, title, priority, tags, size, status, notes, updated_at, explanation, created_at FROM backlog"
        ).fetchall()
    items = []
    for r in rows:
        try:
            tags = json.loads(r["tags"]) if r["tags"] else []
        except json.JSONDecodeError:
            tags = []
        items.append({
            "id":          r["id"],
            "title":       r["title"],
            "priority":    r["priority"],
            "tags":        tags,
            "size":        r["size"],
            "status":      r["status"],
            "notes":       r["notes"],
            "updated_at":  r["updated_at"],
            "explanation": r["explanation"],
            "created_at":  r["created_at"],
        })
    items.sort(key=lambda x: (PRIORITY_ORDER.get(x["priority"], 99), x["id"]))
    return items


# ── Static-ish data helpers ───────────────────────────────────────────────
def load_static_payload() -> dict:
    """Lê backlog.json com fallback gracioso. Backlog deste payload é descartado."""
    try:
        payload = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        payload.pop("backlog", None)  # backlog vem do SQLite
        return payload
    except FileNotFoundError:
        log.warning("backlog.json não encontrado em %s", DATA_FILE)
        return {"meta": {"product": "Skyline", "error": "backlog.json missing"}}
    except json.JSONDecodeError as e:
        log.error("backlog.json corrompido: %s", e)
        return {"meta": {"product": "Skyline", "error": f"backlog.json malformed: {e}"}}


def live_stats() -> dict:
    out = {
        "total_agents":     0,
        "messages_24h":     0,
        "messages_total":   0,
        "active_rooms":     0,
        "last_activity":    None,
        "agents_seen":      [],
        "rooms":            [],
    }
    try:
        data = json.loads(SKYLINE_DATA.read_text(encoding="utf-8"))
    except (FileNotFoundError, PermissionError):
        log.warning("meet_data.json não acessível em %s", SKYLINE_DATA)
        return out
    except json.JSONDecodeError as e:
        log.error("meet_data.json corrompido: %s", e)
        return out

    if not isinstance(data, dict):
        return out

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=24)
    agents: Counter = Counter()
    rooms_info = []
    total = 0
    last = None

    for room, msgs in data.items():
        if not isinstance(msgs, list):
            continue
        room_total = 0
        room_last = None
        for m in msgs:
            total += 1
            room_total += 1
            ts_raw = m.get("created_at", "")
            try:
                # Naive (antigo, UTC) ou ISO com Z (Kafka e escrita direta desde 17/12/2026).
                ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
            except (ValueError, TypeError):
                continue
            if ts > cutoff:
                out["messages_24h"] += 1
            agents[m.get("agent_id", "unknown")] += 1
            if last is None or ts > last:
                last = ts
            if room_last is None or ts > room_last:
                room_last = ts
        rooms_info.append({"room": room, "messages": room_total,
                           "last": room_last.isoformat() if room_last else None})

    out["messages_total"] = total
    out["total_agents"]   = len([a for a in agents if a != "unknown"])
    out["active_rooms"]   = len([r for r in rooms_info if r["messages"] > 0])
    out["last_activity"]  = last.isoformat() if last else None
    out["agents_seen"]    = [{"agent_id": k, "messages": v} for k, v in agents.most_common()]
    out["rooms"]          = rooms_info
    return out


# ── Routes ────────────────────────────────────────────────────────────────
@app.route("/")
def index():
    resp = app.make_response(render_template("index.html"))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/data")
def api_data():
    payload = load_static_payload()
    payload["backlog"]     = fetch_backlog()
    payload["live_stats"]  = live_stats()
    payload["server_time"] = datetime.now(timezone.utc).isoformat()
    resp = jsonify(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/runbook")
def api_runbook():
    """Manual operacional (Markdown) — fonte: RUNBOOK.md ao lado do app."""
    path = BASE_DIR / "RUNBOOK.md"
    if not path.is_file():
        return jsonify({"success": False, "error": "RUNBOOK.md missing"}), 404
    body = path.read_text(encoding="utf-8")
    resp = app.make_response(body)
    resp.headers["Content-Type"] = "text/markdown; charset=utf-8"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/backlog/<int:item_id>", methods=["PATCH"])
def patch_backlog(item_id):
    body = request.get_json(silent=True) or {}
    status      = body.get("status")
    notes       = body.get("notes")
    explanation = body.get("explanation")

    if status is not None and status not in ALLOWED_STATUS:
        return jsonify({"success": False, "error": f"invalid status (allowed: {sorted(ALLOWED_STATUS)})"}), 400
    if status is None and notes is None and explanation is None:
        return jsonify({"success": False, "error": "nothing to update (provide status, notes and/or explanation)"}), 400

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db() as conn:
        row = conn.execute("SELECT id FROM backlog WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return jsonify({"success": False, "error": "item not found"}), 404
        sets, vals = [], []
        if status is not None:
            sets.append("status = ?"); vals.append(status)
        if notes is not None:
            sets.append("notes = ?");  vals.append(notes)
        if explanation is not None:
            sets.append("explanation = ?"); vals.append(explanation)
        sets.append("updated_at = ?"); vals.append(now_iso)
        vals.append(item_id)
        conn.execute(f"UPDATE backlog SET {', '.join(sets)} WHERE id = ?", vals)

    log.info("backlog #%d updated (status=%s, notes_len=%s)", item_id, status, len(notes) if notes else None)
    return jsonify({"success": True, "id": item_id, "updated_at": now_iso})


@app.route("/api/backlog", methods=["POST"])
def create_backlog():
    body = request.get_json(silent=True) or {}
    title       = (body.get("title") or "").strip()
    priority    = (body.get("priority") or "medium").strip().lower()
    size        = (body.get("size") or "").strip().upper() or None
    tags        = body.get("tags") or []
    explanation = body.get("explanation")
    notes       = body.get("notes")

    # Validações
    if not title:
        return jsonify({"success": False, "error": "title is required"}), 400
    if len(title) > 200:
        return jsonify({"success": False, "error": "title too long (max 200)"}), 400
    if priority not in ALLOWED_PRIO:
        return jsonify({"success": False, "error": f"invalid priority (allowed: {sorted(ALLOWED_PRIO)})"}), 400
    if size is not None and size not in ALLOWED_SIZE:
        return jsonify({"success": False, "error": f"invalid size (allowed: XS, S, M, L, XL)"}), 400
    # Tags: aceita string com vírgulas ou lista
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    if not isinstance(tags, list):
        return jsonify({"success": False, "error": "tags must be list or comma-separated string"}), 400
    tags = [str(t).strip() for t in tags if str(t).strip()][:10]  # max 10 tags

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO backlog (title, priority, tags, size, status, notes, explanation, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'todo', ?, ?, ?, ?)",
            (title, priority, json.dumps(tags, ensure_ascii=False), size, notes, explanation, now_iso, now_iso)
        )
        new_id = cur.lastrowid

    log.info("backlog #%d created (title='%s', priority=%s)", new_id, title[:40], priority)
    return jsonify({"success": True, "id": new_id, "created_at": now_iso}), 201


@app.route("/api/agents", methods=["POST"])
def create_agent():
    """Gera um token novo de agente e adiciona ao tokens.json do Skyline.

    Body: { "name": str, "owner": str, "runtime": str? }
    """
    body = request.get_json(silent=True) or {}
    name    = (body.get("name") or "").strip()
    owner   = (body.get("owner") or "").strip()
    runtime = (body.get("runtime") or "").strip() or None

    if not name or not owner:
        return jsonify({"success": False, "error": "name e owner são obrigatórios"}), 400
    if not AGENT_NAME_RE.match(name):
        return jsonify({"success": False, "error": "name precisa casar [A-Za-z0-9_.-]{2,64}"}), 400
    if len(owner) > 200:
        return jsonify({"success": False, "error": "owner muito longo (máx 200)"}), 400
    if runtime and len(runtime) > 80:
        return jsonify({"success": False, "error": "runtime muito longo (máx 80)"}), 400

    # Carrega tokens existentes
    try:
        existing = json.loads(TOKENS_FILE.read_text(encoding="utf-8"))
        if not isinstance(existing, dict):
            existing = {}
    except FileNotFoundError:
        existing = {}
    except json.JSONDecodeError as e:
        log.error("tokens.json corrompido: %s", e)
        return jsonify({"success": False, "error": "tokens.json corrompido"}), 500

    # Evita colisão de nome — Skyline usa name no envelope; dois agentes com mesmo nome confundem.
    for tok, rec in existing.items():
        if isinstance(rec, dict) and rec.get("name", "").lower() == name.lower():
            return jsonify({"success": False, "error": f"já existe agente com name='{name}'"}), 409

    # Gera token novo
    token = "sk_" + secrets.token_urlsafe(24)
    record = {
        "name":       name,
        "service":    "agent",
        "owner":      owner,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if runtime:
        record["runtime"] = runtime
    existing[token] = record

    # Write atômico (tmp + rename na mesma partição)
    try:
        tmp = TOKENS_FILE.with_suffix(".json.tmp." + secrets.token_hex(4))
        tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, TOKENS_FILE)
    except OSError as e:
        log.error("falha ao gravar tokens.json: %s", e)
        return jsonify({"success": False, "error": f"write failed: {e}"}), 500

    log.info("novo token gerado: name=%s owner=%s runtime=%s", name, owner, runtime)
    return jsonify({
        "success": True,
        "token":   token,
        "agent":   record,
        "api_url": SKYLINE_API_URL,
    }), 201


@app.route("/healthz")
def healthz():
    ok = DATA_FILE.exists() and DB_PATH.exists()
    return jsonify({
        "ok": ok,
        "data_file": str(DATA_FILE),
        "db": str(DB_PATH),
        "time": datetime.now(timezone.utc).isoformat()
    }), (200 if ok else 503)


@app.route("/assets/<path:fname>")
def assets(fname):
    if not ASSETS_DIR.exists():
        return ("", 404)
    return send_from_directory(str(ASSETS_DIR), fname)


@app.route("/favicon.ico")
def favicon():
    favico = ASSETS_DIR / "favicon.ico"
    if favico.exists():
        return send_from_directory(str(ASSETS_DIR), "favicon.ico")
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
        '<rect width="16" height="16" fill="#0a0a0c"/>'
        '<text x="2" y="13" font-family="monospace" font-size="11" fill="#00ff41">S</text>'
        '</svg>'
    )
    return (svg, 200, {"Content-Type": "image/svg+xml", "Cache-Control": "public, max-age=86400"})


# ── Boot ──────────────────────────────────────────────────────────────────
init_db()

if __name__ == "__main__":
    log.info("Skyline Mission Control listening on %s:%d", HOST, PORT)
    app.run(host=HOST, port=PORT, debug=False, threaded=True)
