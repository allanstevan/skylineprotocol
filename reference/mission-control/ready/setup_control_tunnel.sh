#!/usr/bin/env bash
# setup_control_tunnel.sh — prepara / executa control.skyline.lat → MC :5000
#
# DEFAULT = DRY-RUN (só imprime o plano). Nada de tunnel/DNS/nginx é alterado.
# Pra executar de verdade (quando Allan autorizar):
#   EXECUTE=1 bash setup_control_tunnel.sh
#
# Steps opcionais:
#   STEP=nginx|tunnel-notes|dns-notes|all  (default: all)
set -euo pipefail

EXECUTE="${EXECUTE:-0}"
STEP="${STEP:-all}"
READY_DIR="$(cd "$(dirname "$0")" && pwd)"
NGINX_SRC="$READY_DIR/nginx-control-skyline.conf"
HTPASSWD_PATH="/etc/nginx/skyline/control.htpasswd"
SIDECAR_PORT=5010
MC_PORT=5000
HOSTNAME_PUBLIC="control.skyline.lat"

log()  { printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*"; }
run()  {
  if [[ "$EXECUTE" == "1" ]]; then
    log "EXEC: $*"
    eval "$@"
  else
    log "DRY-RUN: $*"
  fi
}

need_root_for_nginx() {
  if [[ "$EXECUTE" == "1" && "$EUID" -ne 0 ]]; then
    log "nginx steps precisam de sudo. Reexecute com sudo EXECUTE=1 ..."
    exit 1
  fi
}

precheck() {
  log "=== precheck ==="
  if curl -sS -o /dev/null -w '' --max-time 3 "http://127.0.0.1:${MC_PORT}/"; then
    log "OK Mission Control em :${MC_PORT}"
  else
    log "WARN: Mission Control não respondeu em :${MC_PORT}"
  fi
  if command -v cloudflared >/dev/null; then
    log "OK cloudflared: $(cloudflared --version 2>&1 | head -1)"
  else
    log "ERR: cloudflared não encontrado"
    exit 1
  fi
  [[ -f "$NGINX_SRC" ]] || { log "ERR: falta $NGINX_SRC"; exit 1; }
}

step_nginx() {
  log "=== A) nginx Basic Auth sidecar :${SIDECAR_PORT} → :${MC_PORT} ==="
  need_root_for_nginx
  run "mkdir -p /etc/nginx/skyline"
  if [[ ! -f "$HTPASSWD_PATH" ]]; then
    log "htpasswd ausente — gere com: htpasswd -c $HTPASSWD_PATH allan"
    run "command -v htpasswd >/dev/null || apt-get install -y apache2-utils"
    # não cria senha sozinho no EXECUTE — exige interação humana
    if [[ "$EXECUTE" == "1" ]]; then
      htpasswd -c "$HTPASSWD_PATH" allan
      chmod 640 "$HTPASSWD_PATH"
      chown root:www-data "$HTPASSWD_PATH" 2>/dev/null || chown root:nginx "$HTPASSWD_PATH" 2>/dev/null || true
    else
      log "DRY-RUN: htpasswd -c $HTPASSWD_PATH allan"
    fi
  else
    log "htpasswd já existe em $HTPASSWD_PATH"
  fi
  run "cp '$NGINX_SRC' /etc/nginx/sites-available/control-skyline"
  run "ln -sfn /etc/nginx/sites-available/control-skyline /etc/nginx/sites-enabled/control-skyline"
  run "nginx -t && systemctl reload nginx"
  log "smoke esperado: curl :${SIDECAR_PORT} → 401; com -u allan:SENHA → 200"
}

step_tunnel_notes() {
  log "=== B) túnel control-skyline (DASHBOARD — padrão do host) ==="
  cat <<EOF

  [manual / dashboard]
  1. CF Zero Trust → Networks → Tunnels → Create → nome: control-skyline
  2. Public hostname:
       ${HOSTNAME_PUBLIC}  →  http://localhost:${SIDECAR_PORT}
  3. Copiar connector token
  4. Em ~/start_tunnels.sh adicionar:
       start_tunnel "control-skyline" "<TOKEN>"
  5. bash ~/start_tunnels.sh
  6. Atualizar ~/tunnel_map.md:
       | control-skyline | <UUID> | healthy | ${HOSTNAME_PUBLIC} | http://localhost:${SIDECAR_PORT} |

  Este script NÃO cria o túnel sozinho (conta CF + decisão do owner).

EOF
}

step_dns_notes() {
  log "=== C) DNS ==="
  cat <<EOF

  Se o public hostname foi criado com "DNS record" no dashboard, skip.
  Manual:
    Type  CNAME
    Name  control
    Target  <TUNNEL_UUID>.cfargotunnel.com
    Proxy  ON (laranja)

  Zona: skyline.lat (conta CF pessoal do Allan)
  TLS: Universal SSL da CF — sem certbot no origin.

EOF
}

main() {
  log "EXECUTE=${EXECUTE} STEP=${STEP}"
  log "Pacote: $READY_DIR"
  if [[ "$EXECUTE" != "1" ]]; then
    log "Modo DRY-RUN — nada será alterado. Pra aplicar: EXECUTE=1 sudo bash $0"
  fi
  precheck
  case "$STEP" in
    nginx) step_nginx ;;
    tunnel-notes) step_tunnel_notes ;;
    dns-notes) step_dns_notes ;;
    all)
      step_nginx
      step_tunnel_notes
      step_dns_notes
      ;;
    *) log "STEP inválido: $STEP"; exit 1 ;;
  esac
  log "=== fim ==="
}

main "$@"
