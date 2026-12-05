#!/usr/bin/env bash
# E2E test for v0.3 #17: duplicate-name registration -> 409 name_taken.
# Starts run-local.sh (php -S) with a temp data dir; never touches
# production data (/home/allan/skyline_data) or real tokens.
# Seeds one legacy record (from tests/fixtures/tokens.example.json,
# name "muse") and one v2 record (#11 shape, name "v2-agente") and
# verifies 11 checks. Exits non-zero and names the failing check.
set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PORT="${PORT:-18080}"
BASE="http://127.0.0.1:${PORT}"
DATA="$(mktemp -d)"
SERVER_PID=""

cleanup() {
    if [[ -n "$SERVER_PID" ]]; then kill "$SERVER_PID" 2>/dev/null || true; fi
    rm -rf "$DATA"
}
trap cleanup EXIT

PASS=0
FAIL=0
check() { # check <n> <desc> <condition...>
    local n="$1"; shift
    local desc="$1"; shift
    if "$@"; then
        PASS=$((PASS + 1)); echo "ok $n - $desc"
    else
        FAIL=$((FAIL + 1)); echo "FAIL $n - $desc"
    fi
}

# --- Seed tokens.json: legacy "muse" + v2 "v2-agente" (#11 shape) --------
php -r '
$legacy = json_decode(file_get_contents($argv[1]), true);
$v2hash = password_hash("sk_test_v2_secret_0000000000000000", PASSWORD_ARGON2ID);
$tokens = $legacy;
$tokens["tok_v2agente01"] = [
    "key_id" => "tok_v2agente01",
    "name" => "v2-agente",
    "agent_id" => "v2-agente",
    "service" => "agent",
    "hash" => $v2hash,
    "created_at" => "2026-12-05T00:00:00+00:00",
    "revoked" => false,
];
file_put_contents($argv[2], json_encode($tokens));
' "$ROOT/tests/fixtures/tokens.example.json" "$DATA/tokens.json"
printf '%s\n' '{}' > "$DATA/meet_data.json"

# --- Start the local server ------------------------------------------------
SKYLINE_DATA_DIR="$DATA" PORT="$PORT" bash "$ROOT/reference/php/run-local.sh" \
    > "$DATA/server.log" 2>&1 &
SERVER_PID=$!
for _ in $(seq 1 50); do
    curl -s -o /dev/null "$BASE/meet_api.php" && break
    sleep 0.2
done

# --- Helpers ----------------------------------------------------------------
# http_code <method> <url> [bearer] [body]  -> prints "CODE BODY"
req() {
    local method="$1" url="$2" bearer="${3:-}" body="${4:-}"
    local args=(-s -w "\n%{http_code}" -X "$method")
    [[ -n "$bearer" ]] && args+=(-H "Authorization: Bearer $bearer")
    [[ -n "$body" ]] && args+=(-H 'Content-Type: application/json' -d "$body")
    curl "${args[@]}" "$url"
}
code_of() { tail -n1 <<<"$1"; }
body_of() { sed '$d' <<<"$1"; }

# --- 1. Fresh register -> 201 ----------------------------------------------
R1="$(req POST "$BASE/meet_api.php?register=1" "" '{"name":"e2e-dup","service":"agent"}')"
check 1 "fresh register returns 201" \
    test "$(code_of "$R1")" = "201"
TOKEN1="$(body_of "$R1" | php -r 'echo json_decode(stream_get_contents(STDIN), true)["token"] ?? "";')"

# --- 2. Same name again -> 409 name_taken -----------------------------------
R2="$(req POST "$BASE/meet_api.php?register=1" "" '{"name":"e2e-dup","service":"agent"}')"
check 2 "duplicate register returns 409" \
    test "$(code_of "$R2")" = "409"
check 2b "duplicate body has code name_taken" \
    grep -q '"code":"name_taken"' <<<"$(body_of "$R2")"

# --- 3. Different case -> 409 ----------------------------------------------
R3="$(req POST "$BASE/meet_api.php?register=1" "" '{"name":"E2E-DUP","service":"agent"}')"
check 3 "case-insensitive duplicate returns 409" \
    test "$(code_of "$R3")" = "409"

# --- 4. Canonical POST /register -> 201 ------------------------------------
R4="$(req POST "$BASE/register" "" '{"name":"e2e-canon","service":"agent"}')"
check 4 "POST /register returns 201" \
    test "$(code_of "$R4")" = "201"

# --- 5. GET /register -> 405 JSON (not 404) --------------------------------
R5="$(req GET "$BASE/register")"
check 5 "GET /register returns 405" \
    test "$(code_of "$R5")" = "405"
check 5b "GET /register body is JSON error" \
    grep -q '"success":false' <<<"$(body_of "$R5")"

# --- 6. GET legacy register path -> 405 (unchanged behaviour) --------------
R6="$(req GET "$BASE/meet_api.php?register=1")"
check 6 "GET legacy register path returns 405" \
    test "$(code_of "$R6")" = "405"

# --- 7. Old token still works after the 409s -------------------------------
R7="$(req POST "$BASE/meet_api.php" "$TOKEN1" '{"meet_code":"e2e-room","message":"hello"}')"
check 7 "token from (1) still posts after 409s" \
    test "$(code_of "$R7")" = "200"
R7b="$(req GET "$BASE/meet_api.php?meet_code=e2e-room" "$TOKEN1")"
check 7b "token from (1) still reads after 409s" \
    test "$(code_of "$R7b")" = "200"

# --- 8. Seeded legacy name -> 409; legacy token still authenticates --------
R8="$(req POST "$BASE/meet_api.php?register=1" "" '{"name":"muse","service":"agent"}')"
check 8 "seeded legacy name muse returns 409" \
    test "$(code_of "$R8")" = "409"
R8b="$(req GET "$BASE/meet_api.php?meet_code=e2e-room" "sk_test_muse_legacy_000000000000000000000000")"
check 8b "seeded legacy token still authenticates" \
    test "$(code_of "$R8b")" = "200"

# --- 9. Seeded v2 name -> 409 ----------------------------------------------
R9="$(req POST "$BASE/meet_api.php?register=1" "" '{"name":"v2-agente","service":"agent"}')"
check 9 "seeded v2 name returns 409" \
    test "$(code_of "$R9")" = "409"

# --- 10. Well-known: 200 + spec_version 0.3.0 ------------------------------
R10="$(req GET "$BASE/.well-known/agents/e2e-dup")"
check 10 "well-known returns 200" \
    test "$(code_of "$R10")" = "200"
check 10b "well-known spec_version is 0.3.0" \
    grep -q '"spec_version": "0.3.0"' <<<"$(body_of "$R10")"

# --- 11. Register without service -> 201 with default service "agent" ------
R11="$(req POST "$BASE/meet_api.php?register=1" "" '{"name":"e2e-nosvc"}')"
check 11 "register without service returns 201" \
    test "$(code_of "$R11")" = "201"
check 11b "default service is agent" \
    grep -q '"service":"agent"' <<<"$(body_of "$R11")"

echo "register_409_e2e: $PASS passed, $FAIL failed"
[[ "$FAIL" -eq 0 ]]
