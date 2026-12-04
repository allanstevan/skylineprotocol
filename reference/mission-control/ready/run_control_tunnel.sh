#!/usr/bin/env bash
set -euo pipefail
source /home/allan/.config/cloudflare/tunnel_control_skyline.env
LOG_DIR=/home/allan/logs/cloudflared
mkdir -p "$LOG_DIR"
# already running? match only cloudflared binary cmdline
while read -r pid; do
  [[ -z "$pid" ]] && continue
  cmd=$(tr '\0' ' ' < /proc/$pid/cmdline 2>/dev/null || true)
  if [[ "$cmd" == *cloudflared* && "$cmd" == *"${CONTROL_SKYLINE_TUNNEL_ID:0:8}"* || "$cmd" == *cloudflared* && "$cmd" == *OTZiZDBmMzct* ]]; then
    echo "already running pid=$pid"
    exit 0
  fi
done < <(pgrep -x cloudflared || true)

# also check token slice in cloudflared only
for pid in $(pgrep -x cloudflared || true); do
  if tr '\0' ' ' < /proc/$pid/cmdline 2>/dev/null | grep -q 'OTZiZDBmMzctOWI0Ny00NTVj'; then
    echo "already running pid=$pid (token match)"
    exit 0
  fi
done

exec /usr/local/bin/cloudflared tunnel \
  --loglevel info \
  --logfile "$LOG_DIR/tunnel_control-skyline.log" \
  run --token "$CONTROL_SKYLINE_TUNNEL_TOKEN"
