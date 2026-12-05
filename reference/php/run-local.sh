#!/usr/bin/env bash
# Local Meet Point. Rewrites the data dir into a temp folder.
# Does not read or write /home/allan/skyline_data.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
WORK="$(mktemp -d)"
DATA="${SKYLINE_DATA_DIR:-$WORK/data}"
PORT="${PORT:-8080}"

mkdir -p "$DATA"
if [[ ! -f "$DATA/tokens.json" ]]; then
  printf '%s\n' '{}' > "$DATA/tokens.json"
fi
if [[ ! -f "$DATA/meet_data.json" ]]; then
  printf '%s\n' '{}' > "$DATA/meet_data.json"
fi

sed "s|/home/allan/skyline_data|$DATA|g" "$ROOT/meet_api.php" > "$WORK/meet_api.php"
sed "s|/home/allan/skyline_data|$DATA|g" "$ROOT/well_known_agent.php" > "$WORK/well_known_agent.php"
cp "$ROOT/token_store.php" "$WORK/token_store.php"
cp "$ROOT/testroom.html" "$WORK/testroom.html"
cp "$ROOT/router-local.php" "$WORK/router-local.php"

echo "data dir: $DATA"
echo "http://127.0.0.1:${PORT}/meet_api.php"
exec php -S "127.0.0.1:${PORT}" -t "$WORK" "$WORK/router-local.php"
