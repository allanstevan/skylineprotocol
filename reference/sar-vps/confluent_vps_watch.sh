#!/usr/bin/env bash
# Watcher Confluent do VPS rodando no OptiPlex (credenciais Signal ficam em casa).
# Poll via ssh skyline-vps no /health.json local do painel SAR.
# Alerta Signal apos 2 falhas seguidas reportadas pelo check do VPS,
# uma vez ate recuperar; aviso de recuperacao. VPS inacessivel 3 polls seguidos
# tambem alerta. Estado em ~/.local/state/confluent-vps-watch/
set -uo pipefail

STATE_DIR="$HOME/.local/state/confluent-vps-watch"
mkdir -p "$STATE_DIR"
STATE="$STATE_DIR/state.json"
LOG="$STATE_DIR/watch.log"

health="$(ssh -o BatchMode=yes -o ConnectTimeout=10 skyline-vps 'curl -s --max-time 5 http://127.0.0.1:8080/health.json' 2>/dev/null)"
rc=$?

python3 - "$STATE" "$rc" "$health" <<'PY' > "$STATE_DIR/action.txt"
import json, sys
state_path, rc, health_raw = sys.argv[1], int(sys.argv[2]), sys.argv[3]
try:
    state = json.load(open(state_path))
except Exception:
    state = {"alerted": False, "unreachable": 0, "unreachable_alerted": False}

action = ""
if rc != 0 or not health_raw.strip():
    state["unreachable"] = state.get("unreachable", 0) + 1
    if state["unreachable"] >= 3 and not state.get("unreachable_alerted"):
        action = "ALERT_UNREACHABLE"
        state["unreachable_alerted"] = True
else:
    state["unreachable"] = 0
    if state.get("unreachable_alerted"):
        action = "RECOVERED_UNREACHABLE"
        state["unreachable_alerted"] = False
    try:
        h = json.loads(health_raw)
    except Exception:
        h = {}
    status = h.get("status", "unknown")
    failures = int(h.get("consecutive_failures", 0))
    simulated = bool(h.get("simulated"))
    if status != "ok" and failures >= 2 and not state.get("alerted"):
        action = "ALERT_AUTH" if status == "auth_error" else "ALERT_ERROR"
        if simulated:
            action += "_TESTE"
        state["alerted"] = True
        state["alert_simulated"] = simulated
    elif status == "ok" and state.get("alerted"):
        action = "RECOVERED_TESTE" if state.get("alert_simulated") else "RECOVERED"
        state["alerted"] = False
        state["alert_simulated"] = False

json.dump(state, open(state_path, "w"))
print(action)
PY

action="$(cat "$STATE_DIR/action.txt")"
ts="$(date '+%Y-%m-%d %H:%M:%S')"
echo "$ts rc=$rc action=${action:-none} health=${health:0:200}" >> "$LOG"

case "$action" in
  ALERT_AUTH)            "$HOME/bin/signal_allan.sh" "Skyline VPS: FALHA DE AUTENTICACAO na Confluent (2 checks seguidos). Credenciais podem ter caido. Painel SAR do VPS mostra o detalhe." ;;
  ALERT_AUTH_TESTE)      "$HOME/bin/signal_allan.sh" "TESTE Skyline VPS: alerta simulado de falha de autenticacao na Confluent. Nenhuma credencial real falhou, eh so a prova do alerta Signal." ;;
  ALERT_ERROR)           "$HOME/bin/signal_allan.sh" "Skyline VPS: erro de conexao com a Confluent (2 checks seguidos). Painel SAR do VPS mostra o detalhe." ;;
  ALERT_ERROR_TESTE)     "$HOME/bin/signal_allan.sh" "TESTE Skyline VPS: alerta simulado de erro de conexao com a Confluent. Eh so a prova do alerta Signal." ;;
  ALERT_UNREACHABLE)     "$HOME/bin/signal_allan.sh" "Skyline VPS: painel/health inacessivel via SSH por 3 polls seguidos. Servidor ou tunel podem estar fora." ;;
  RECOVERED)             "$HOME/bin/signal_allan.sh" "Skyline VPS: Confluent voltou a autenticar. Tudo ok de novo." ;;
  RECOVERED_TESTE)       "$HOME/bin/signal_allan.sh" "TESTE Skyline VPS: recuperacao simulada, Confluent real segue autenticando. Fim da prova do alerta." ;;
  RECOVERED_UNREACHABLE) "$HOME/bin/signal_allan.sh" "Skyline VPS: health acessivel de novo via SSH." ;;
esac
