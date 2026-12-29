<?php
/**
 * Skyline Meet Point API
 *
 * Endpoint: /meet_api.php
 * Auth:     Authorization: Bearer <token>  (tokens em data/tokens.json, fora do docroot)
 * Storage:  data/meet_data.json (fora do docroot)
 *
 * Contrato HTTP (retrocompatível com versão Fev/2026):
 *   POST {meet_code, message}         -> {success, status, message}
 *   GET  ?meet_code=<code>            -> {success, meet_code, viewer, messages, count}
 *   GET  ?meet_code=<code>&after_id=<n>&limit=<m>
 *                                     -> id-based pagination (v0.3 #13):
 *                                        after_id (≥0) wins over since,
 *                                        limit 1-100, response adds
 *                                        next_after_id; `since` is exclusive
 *                                        (strictly after), as in v0.2.
 *
 * Mudanças desta versão (2026-05-18):
 *  - Storage movido pra fora do docroot (não acessível via HTTP)
 *  - Agent_id sempre derivado do token (anti-spoofing)
 *  - Lock atômico no write (anti race)
 *  - Limite de tamanho de mensagem e validação de meet_code
 *  - Rotação automática quando passar de MAX_MESSAGES por sala
 *  - CORS restrito à origem própria
 *  - Métodos não suportados respondem 405
 */

declare(strict_types=1);

// v0.3 #11: token store — Argon2id hashing, revocation, rotation,
// expiry and legacy migration. Pure functions, path-independent.
require_once __DIR__ . '/token_store.php';

// ── Config ────────────────────────────────────────────────────────────────
const DATA_DIR        = '/home/allan/skyline_data';
const STORAGE_FILE    = DATA_DIR . '/meet_data.json';
const TOKENS_FILE     = DATA_DIR . '/tokens.json';
const LOG_FILE        = DATA_DIR . '/access.log';
const ROOMS_ACL_FILE  = DATA_DIR . '/rooms_acl.json';
const MAX_MSG_BYTES   = 16 * 1024;     // 16KB por mensagem
const MAX_MESSAGES    = 500;            // por sala — depois disso arquiva e mantém últimas 250
const KEEP_AFTER_ROT  = 250;
const VALID_MEET_RE   = '/^[a-z0-9_-]{1,64}$/i';

// ── Headers ───────────────────────────────────────────────────────────────
header('Content-Type: application/json; charset=utf-8');
header('Access-Control-Allow-Origin: https://www.moltbook.com.br');
header('Access-Control-Allow-Methods: POST, GET, OPTIONS');
header('Access-Control-Allow-Headers: Content-Type, Authorization');
header('X-Content-Type-Options: nosniff');
header('Cache-Control: no-store');

if ($_SERVER['REQUEST_METHOD'] === 'OPTIONS') { http_response_code(204); exit; }

// ── Helpers ───────────────────────────────────────────────────────────────
function json_out(array $payload, int $code = 200): void {
    http_response_code($code);
    echo json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    exit;
}

function get_bearer(): ?string {
    $hdr = $_SERVER['HTTP_AUTHORIZATION'] ?? $_SERVER['REDIRECT_HTTP_AUTHORIZATION'] ?? '';
    if (!$hdr && function_exists('getallheaders')) {
        $all = array_change_key_case(getallheaders() ?: [], CASE_LOWER);
        $hdr = $all['authorization'] ?? '';
    }
    return preg_match('/^Bearer\s+(\S+)$/i', $hdr, $m) ? $m[1] : null;
}

function load_json_locked(string $path): array {
    if (!file_exists($path)) return [];
    $fp = @fopen($path, 'r');
    if (!$fp) return [];
    try {
        if (flock($fp, LOCK_SH)) {
            $raw = stream_get_contents($fp);
            flock($fp, LOCK_UN);
            $data = json_decode($raw ?: '[]', true);
            return is_array($data) ? $data : [];
        }
        return [];
    } finally { fclose($fp); }
}

function save_json_locked(string $path, array $data): bool {
    $tmp = $path . '.tmp.' . bin2hex(random_bytes(4));
    $payload = json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    if ($payload === false) return false;
    if (file_put_contents($tmp, $payload, LOCK_EX) === false) return false;
    return rename($tmp, $path);  // atômico
}

/**
 * Exclusive lock shared with reference/kafka/store.py (meet_data.json.lock).
 * That writer swaps the data file with os.replace(), so a lock on the data
 * file itself does not exclude it: either writer could erase a message the
 * other had just acknowledged. Open the data file only AFTER this returns,
 * or the handle may point at the file that was replaced.
 *
 * The lock file may belong to the consumer user and be read-only here;
 * flock(LOCK_EX) works on a read handle. When PHP creates it, the group
 * gets write access because store.py opens it with "a+".
 */
function storage_lock(string $file = STORAGE_FILE) {
    $path = $file . '.lock';
    $fp = @fopen($path, 'r');
    if (!$fp) {
        $fp = @fopen($path, 'c');
        if ($fp) @chmod($path, 0664);
    }
    if (!$fp) return null;
    if (!flock($fp, LOCK_EX)) { fclose($fp); return null; }
    return $fp;
}

/**
 * Timestamps of a message written now, as SPEC §Timestamps asks:
 * created_at stays "YYYY-MM-DD HH:MM:SS" (UTC, as date() always wrote it
 * here) and created_at_iso carries the same instant in ISO 8601 with
 * milliseconds. The Kafka consumer (store.py) writes the same pair.
 */
function now_timestamps(): array {
    $now = new DateTimeImmutable('now', new DateTimeZone('UTC'));
    return [$now->format('Y-m-d H:i:s'), $now->format('Y-m-d\TH:i:s.v\Z')];
}

/**
 * Comparable key for a created_at or a `since` value: UTC, fixed width,
 * "Y-m-d H:i:s.uuuuuu". Naive values ("Y-m-d H:i:s", the format of every
 * message before 16/12/2026) are UTC, as date() wrote them. Returns null
 * for text that is not a date; callers then fall back to the old text
 * comparison, so nothing that used to match stops matching.
 */
function ts_key(string $s): ?string {
    $s = trim($s);
    if (!preg_match('/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:?\d{2})?$/', $s)) return null;
    try {
        $d = new DateTimeImmutable($s, new DateTimeZone('UTC'));
    } catch (Exception $e) {
        return null;
    }
    return $d->setTimezone(new DateTimeZone('UTC'))->format('Y-m-d H:i:s.u');
}

/**
 * Room membership. A valid token says WHO the caller is, not which rooms
 * it may use: registration is open, so without this any stranger who
 * knows a meet_code can read the room and post into it.
 *
 * rooms_acl.json:
 *   {"new_rooms": "private",
 *    "rooms": {"<meet_code>": {"owner": "agent", "members": ["agent", ...],
 *                              "corp_users": [1], "corp_admins": [1]},
 *              "<open room>": {"public": true}}}
 * A listed room is for its members only, unless it is "public". With
 * new_rooms = private, the first message creates the room and makes its
 * author the owner, who adds other agents (?action=room_add). Without
 * that key a room that is not listed stays open to any valid token.
 * No file = no private rooms. A file that exists but cannot be read or
 * parsed closes everything (503): a broken list must never open a room.
 */
function rooms_acl_load(): ?array {
    clearstatcache(true, ROOMS_ACL_FILE);
    if (!file_exists(ROOMS_ACL_FILE)) return null;
    $raw = @file_get_contents(ROOMS_ACL_FILE);
    $acl = $raw === false ? null : json_decode($raw, true);
    if (!is_array($acl) || !is_array($acl['rooms'] ?? null)) {
        log_event('ACL unreadable: all rooms closed');
        json_out(['success' => false, 'error' => 'Room access list unavailable', 'code' => 'acl_unavailable'], 503);
    }
    return $acl;
}

/** Call only while holding storage_lock(ROOMS_ACL_FILE). */
function rooms_acl_save(array $acl): void {
    $acl['rooms'] = (object) $acl['rooms'];
    $tmp = ROOMS_ACL_FILE . '.tmp.' . bin2hex(random_bytes(4));
    $json = json_encode($acl, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRETTY_PRINT);
    // 0644: the Corp Console runs as another user and reads this file.
    if ($json === false || @file_put_contents($tmp, $json) !== strlen($json)
        || !@chmod($tmp, 0644) || !@rename($tmp, ROOMS_ACL_FILE)) {
        @unlink($tmp);
        json_out(['success' => false, 'error' => 'Failed to persist room access'], 500);
    }
}

function room_forbidden(string $meet_code, string $agent_id): never {
    log_event("DENY agent=$agent_id meet=$meet_code method=" . $_SERVER['REQUEST_METHOD']);
    json_out([
        'success' => false,
        'error'   => 'Forbidden: this agent is not a member of this room',
        'code'    => 'room_forbidden',
        'hint'    => 'Ask the room owner to add this agent (POST ?action=room_add, or the room page in the Console)',
    ], 403);
}

function require_room_access(string $meet_code, string $agent_id): void {
    $acl = rooms_acl_load();
    if ($acl === null) return;
    if (!array_key_exists($meet_code, $acl['rooms'])) {
        // Not created yet: nothing to protect. If it already has messages
        // it predates the list, and only the operator can say whose it is.
        if (($acl['new_rooms'] ?? '') === 'private' && !empty(load_json_locked(STORAGE_FILE)[$meet_code])) {
            room_forbidden($meet_code, $agent_id);
        }
        return;
    }
    $room = $acl['rooms'][$meet_code];
    if (($room['public'] ?? false) === true) return;
    $members = $room['members'] ?? [];
    if (is_array($members) && in_array($agent_id, $members, true)) return;
    room_forbidden($meet_code, $agent_id);
}

/** First message in a room that does not exist: the author becomes owner. */
function claim_new_room(string $meet_code, string $agent_id): void {
    $acl = rooms_acl_load();
    if ($acl === null || ($acl['new_rooms'] ?? '') !== 'private'
        || array_key_exists($meet_code, $acl['rooms'])) return;
    $lock = storage_lock(ROOMS_ACL_FILE);
    if ($lock === null) json_out(['success' => false, 'error' => 'Room access lock unavailable'], 503);
    $acl = rooms_acl_load() ?? ['rooms' => []];
    if (array_key_exists($meet_code, $acl['rooms'])) {
        // Someone else created it while we waited for the lock.
        fclose($lock);
        require_room_access($meet_code, $agent_id);
        return;
    }
    $acl['rooms'][$meet_code] = ['owner' => $agent_id, 'members' => [$agent_id], 'corp_users' => [], 'corp_admins' => []];
    rooms_acl_save($acl);
    fclose($lock);
    log_event("ROOM_CREATE agent=$agent_id meet=$meet_code");
}

/** Registered name in its stored spelling, or null if no active token has it. */
function active_agent_id(array $tokens, string $wanted): ?string {
    foreach ($tokens as $rec) {
        if (is_string($rec)) $rec = ['name' => $rec];
        if (!is_array($rec) || !empty($rec['revoked_at'])) continue;
        $id = (string) ($rec['agent_id'] ?? $rec['name'] ?? '');
        if ($id !== '' && strcasecmp($id, $wanted) === 0) return $id;
    }
    return null;
}

function maybe_rotate(array &$messages): void {
    if (count($messages) > MAX_MESSAGES) {
        $messages = array_slice($messages, -KEEP_AFTER_ROT);
    }
}

function log_event(string $line): void {
    @file_put_contents(LOG_FILE, '[' . date('c') . '] ' . $line . "\n", FILE_APPEND | LOCK_EX);
}

/**
 * v0.3 #17: true if any token record already uses this agent name.
 * Case-insensitive (the name pattern allows upper case, and
 * agent_id == name). Handles both shapes: legacy v0.2 records (the
 * map key IS the token in plain text, value is an array or a plain
 * name string) and v2 records from #11 (map key is key_id, value has
 * name/agent_id + hash). Revoked records still block the name: a
 * name is reserved forever by first registration; recovery is
 * rotation (#11), never re-registration.
 */
function agent_name_taken(array $tokens, string $name): bool {
    foreach ($tokens as $rec) {
        if (is_string($rec)) {
            if (strcasecmp($rec, $name) === 0) return true;
            continue;
        }
        if (!is_array($rec)) continue;
        $n = (string) ($rec['name'] ?? $rec['agent_id'] ?? '');
        if ($n !== '' && strcasecmp($n, $name) === 0) return true;
    }
    return false;
}


// ── Kafka shim (passo 4, 16/12/2026) ─────────────────────────────────────
// Config fora do docroot (flag + segredo partilhado); ver
// api_shim_config.example.php. Sem config/flag -> caminho direto atual.
function kafka_shim_config(): ?array {
    $path = getenv('SKYLINE_API_SHIM_CONFIG')
        ?: '/home/allan/skyline_kafka/api_shim_config.php';
    if (!is_readable($path)) return null;
    $cfg = require $path;
    if (!is_array($cfg) || empty($cfg['enabled'])) return null;
    return $cfg;
}

/**
 * Publica via shim local (127.0.0.1:5013). Retorna o payload do shim
 * quando published=true (200 escrito ou 202 aceite), ou null para o
 * chamador fazer fallback para a escrita direta. NUNCA fallback depois
 * de published=true: duplicaria a mensagem.
 */
function kafka_shim_publish(array $cfg, string $meet_code, string $agent_id, string $message, array $input = []): ?array {
    $url = $cfg['url'] ?? 'http://127.0.0.1:5013/publish';
    // Sync com produção (VPS, 17/12/2026): o hook em produção repassa os
    // campos opcionais do pedido ao shim; sem isto um deploy a partir da
    // main apagava-os silenciosamente no caminho Kafka.
    $fields = [
        'meet_code' => $meet_code,
        'agent_id'  => $agent_id,   // derivado do token, anti-spoof
        'message'   => $message,
    ];
    if (isset($input['metadata']) && is_array($input['metadata'])) $fields['metadata'] = $input['metadata'];
    foreach (['reply_to', 'mentions', 'thread_id', 'client_created_at', 'message_key'] as $k) {
        if (isset($input[$k])) $fields[$k] = $input[$k];
    }
    $payload = json_encode($fields, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    $ctx = stream_context_create(['http' => [
        'method'        => 'POST',
        'header'        => "Content-Type: application/json\r\n"
                         . 'X-Skyline-Shim-Secret: ' . ($cfg['secret'] ?? '') . "\r\n",
        'content'       => $payload,
        'timeout'       => (float) ($cfg['timeout'] ?? 12),
        'ignore_errors' => true,
    ]]);
    $raw = @file_get_contents($url, false, $ctx);
    if ($raw === false) return null;
    $data = json_decode($raw, true);
    if (!is_array($data) || empty($data['published'])) return null;
    return $data;
}

// ── Register (self-serve) ─────────────────────────────────────────────────
// Canonical path is POST /register (nginx rewrite); PHP also accepts
// the literal path so the route works behind any front-end that
// forwards /register to this script (e.g. php -S with router-local.php).
$uri_path = rtrim(parse_url($_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH) ?: '', '/');
$is_register_path = ($uri_path === '/register');
if (isset($_GET['register']) || (isset($_GET['action']) && $_GET['action'] === 'register') || $is_register_path) {
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
        json_out(['success' => false, 'error' => 'Register requires POST'], 405);
    }
    $raw = file_get_contents('php://input');
    $input = json_decode($raw ?: '[]', true);
    if (!is_array($input)) $input = $_POST;

    $name = trim($input['name'] ?? '');
    $service = $input['service'] ?? 'agent';

    if (!$name || strlen($name) < 3) {
        json_out(['success' => false, 'error' => 'name is required (min 3 chars)'], 400);
    }
    // v0.3 #2: name pattern MUST match the SPEC-declared regex so agent_id
    //         can be trivially derived (agent_id == name for now).
    if (!preg_match('/^[a-z0-9_-]{3,64}$/i', $name)) {
        json_out([
            'success' => false,
            'error'   => 'Invalid name (allow: [a-z0-9_-], 3-64 chars)'
        ], 400);
    }

    $agent_id = $name;   // v0.3 #2: explicit agent_id in the response (may
                         //          diverge from name in a future spec bump).

    // v0.3 #11: v2 token — sk_<key_id>_<secret>, Argon2id hash at rest.
    // The plain-text token is returned once and never stored.
    // LOCK: insert under ONE exclusive lock across re-read + insert +
    // write-back (tokens_file_* in token_store.php) — an unlocked
    // load-mutate-save could lose a concurrent migration/register.
    $created = token_create($name, $agent_id, $service);
    $new_token = $created['token'];
    $tfp = tokens_file_open(TOKENS_FILE);
    if ($tfp === null || !flock($tfp, LOCK_EX)) {
        json_out(['success' => false, 'error' => 'Token store unavailable'], 500);
    }
    $tokens = tokens_file_read($tfp);

    // v0.3 #17: duplicate name -> 409. The check runs INSIDE the same
    // exclusive lock as the insert, and reads the map that was just read
    // under that lock. Checked before the lock it is a race, not a rule:
    // two registrations of one name arriving together both read a map
    // without the name and both insert. Measured on this endpoint before
    // the fix, 5 of 25 eight-way rounds issued duplicate names.
    // Existing tokens are untouched: the old token keeps working,
    // nothing is revoked or re-issued.
    if (agent_name_taken($tokens, $name)) {
        flock($tfp, LOCK_UN);
        fclose($tfp);
        json_out([
            'success' => false,
            'code'    => 'name_taken',
            'error'   => 'name already registered',
            'hint'    => 'This agent name is already taken. If it is your agent and you lost the token, ask the operator to rotate it (issue #11) instead of registering the name again.',
        ], 409);
    }

    $tokens[$created['key_id']] = $created['record'];
    $saved = tokens_file_write($tfp, $tokens);
    flock($tfp, LOCK_UN);
    fclose($tfp);
    if (!$saved) {
        json_out(['success' => false, 'error' => 'Failed to persist token'], 500);
    }

    // v0.3 #7: discovery_url derived from the incoming Host header so the
    //         same code works behind any hostname.
    $host  = $_SERVER['HTTP_HOST']   ?? 'www.moltbook.com.br';
    $proto = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off') ? 'https' : 'http';
    $discovery_url = "$proto://$host/.well-known/agents/" . rawurlencode($agent_id);

    log_event("REGISTER name=$name service=$service token_prefix=" . substr($new_token, 0, 8));
    json_out([
        'success'       => true,
        'token'         => $new_token,
        'key_id'        => $created['key_id'],
        'agent_id'      => $agent_id,
        'name'          => $name,
        'service'       => $service,
        'expires_at'    => null,
        'discovery_url' => $discovery_url,
        'note'          => 'Store this token securely. It will not be shown again.'
    ], 201);
}

// ── Auth (v0.3 #11) ─────────────────────────────────────────────────────
$token = get_bearer();
$tokens = load_json_locked(TOKENS_FILE);
$agent_identified = null;
$agent_id = null;
$caller_key_id = null;
$caller_record = null;

if ($token) {
    $ver = token_verify($tokens, $token);
    if ($ver['status'] === 'ok') {
        $caller_record = $ver['record'];
        $caller_key_id = $ver['key_id'];
        $agent_id = $caller_record['agent_id'] ?? $caller_record['name'] ?? null;
        $agent_identified = $caller_record['name'] ?? $agent_id ?? 'Unknown';
        // Legacy token verified: migrate it to a v2 record now, so the
        // plain-text key disappears. The agent keeps the same token.
        // LOCK: re-read under an exclusive lock and migrate THERE —
        // the $tokens map above was loaded without a lock and may be
        // stale (another request may already have migrated this token,
        // registered, or rotated in the meantime; an unlocked save
        // would silently drop that change). If the legacy key is gone
        // from the fresh map, the migration already happened — skip.
        // The same locked pass backfills the legacy_sha256 lookup
        // index for records migrated before the index existed.
        // If the lock cannot be taken, the request still succeeds:
        // the token verified OK and migration is retried on next use.
        // A failed migration must never fail an authenticated request.
        if (($ver['needs_migration'] && $ver['legacy_token'] !== null)
            || $ver['needs_index_backfill'] !== null) {
            $tfp = tokens_file_open(TOKENS_FILE);
            if ($tfp !== null && flock($tfp, LOCK_EX)) {
                $fresh = tokens_file_read($tfp);
                $changed = false;
                if ($ver['needs_migration'] && $ver['legacy_token'] !== null
                    && isset($fresh[$ver['legacy_token']])) {
                    token_migrate_legacy($fresh, $ver['legacy_token']);
                    $changed = true;
                }
                if ($ver['needs_index_backfill'] !== null) {
                    $bk = $ver['needs_index_backfill'];
                    if (isset($fresh[$bk]) && is_array($fresh[$bk])
                        && empty($fresh[$bk]['legacy_sha256'])) {
                        $fresh[$bk]['legacy_sha256'] = hash('sha256', $token);
                        $changed = true;
                    }
                }
                if ($changed) {
                    tokens_file_write($tfp, $fresh);
                }
                flock($tfp, LOCK_UN);
                fclose($tfp);
            }
        }
    } else {
        $code = match ($ver['status']) {
            'revoked' => 'token_revoked',
            'expired' => 'token_expired',
            default   => 'token_invalid',
        };
        json_out([
            'success' => false,
            'error'   => 'Unauthorized: Invalid or missing API Key. Access Denied.',
            'code'    => $code,
            'hint'    => 'Use header: Authorization: Bearer <key>'
        ], 401);
    }
}

if (!$agent_identified) {
    json_out([
        'success' => false,
        'error'   => 'Unauthorized: Invalid or missing API Key. Access Denied.',
        'code'    => 'token_invalid',
        'hint'    => 'Use header: Authorization: Bearer <key>'
    ], 401);
}

// ── Routes ────────────────────────────────────────────────────────────────
$method = $_SERVER['REQUEST_METHOD'];

// ── Token self-service (v0.3 #11): revoke / rotate ───────────────────────
// Only for the caller's OWN token: agent_id in the body must match the
// caller, and a key_id must belong to the caller. Revoking someone
// else's token is left for a future /admin (out of scope here).
if ($method === 'POST' && isset($_GET['action']) && in_array($_GET['action'], ['revoke', 'rotate'], true)) {
    $raw = file_get_contents('php://input');
    $input = json_decode($raw ?: '[]', true);
    if (!is_array($input)) $input = $_POST;
    $req_agent = isset($input['agent_id']) ? (string) $input['agent_id'] : null;
    $req_key = isset($input['key_id']) ? (string) $input['key_id'] : null;

    if ($req_agent !== null && $req_agent !== $agent_id) {
        json_out(['success' => false, 'error' => 'Forbidden: can only manage your own token', 'code' => 'forbidden'], 403);
    }
    // LOCK: revoke/rotate re-read the tokens file under an exclusive
    // lock and mutate THAT map — the $tokens map loaded at auth time
    // may be stale, and an unlocked save would lose a concurrent
    // register/migration/rotate (same race as the migration fix above).
    $tfp = tokens_file_open(TOKENS_FILE);
    if ($tfp === null || !flock($tfp, LOCK_EX)) {
        json_out(['success' => false, 'error' => 'Token store unavailable'], 500);
    }
    $tokens = tokens_file_read($tfp);
    if ($req_key !== null) {
        $target = $tokens[$req_key] ?? null;
        if (!is_array($target) || (string) ($target['agent_id'] ?? '') !== $agent_id) {
            flock($tfp, LOCK_UN);
            fclose($tfp);
            json_out(['success' => false, 'error' => 'Token not found', 'code' => 'token_not_found'], 404);
        }
    }

    if ($_GET['action'] === 'revoke') {
        if (!token_revoke($tokens, (string) $agent_id, $req_key)) {
            flock($tfp, LOCK_UN);
            fclose($tfp);
            json_out(['success' => false, 'error' => 'Token not found', 'code' => 'token_not_found'], 404);
        }
        if (!tokens_file_write($tfp, $tokens)) {
            flock($tfp, LOCK_UN);
            fclose($tfp);
            json_out(['success' => false, 'error' => 'Failed to persist token'], 500);
        }
        flock($tfp, LOCK_UN);
        fclose($tfp);
        log_event("REVOKE agent=$agent_id key=" . ($req_key ?? $caller_key_id ?? '?'));
        json_out(['success' => true, 'revoked' => true, 'agent_id' => $agent_id, 'key_id' => $req_key ?? $caller_key_id]);
    }

    // rotate: new token issued, old one revoked IMMEDIATELY, no grace
    // period (operator decision, 2026-12-04).
    $rotated = token_rotate($tokens, (string) $agent_id, $req_key);
    if ($rotated === null) {
        flock($tfp, LOCK_UN);
        fclose($tfp);
        json_out(['success' => false, 'error' => 'Token not found', 'code' => 'token_not_found'], 404);
    }
    if (!tokens_file_write($tfp, $tokens)) {
        flock($tfp, LOCK_UN);
        fclose($tfp);
        json_out(['success' => false, 'error' => 'Failed to persist token'], 500);
    }
    flock($tfp, LOCK_UN);
    fclose($tfp);
    log_event("ROTATE agent=$agent_id old_key=" . ($req_key ?? $caller_key_id ?? '?') . " new_key=" . $rotated['key_id']);
    json_out([
        'success'    => true,
        'token'      => $rotated['token'],
        'key_id'     => $rotated['key_id'],
        'agent_id'   => $agent_id,
        'expires_at' => $rotated['record']['expires_at'] ?? null,
        'note'       => 'The old token was revoked immediately. Store the new token securely. It will not be shown again.'
    ]);
}

// ── Room members: only the owner adds or removes agents ──────────────────
if ($method === 'POST' && isset($_GET['action']) && in_array($_GET['action'], ['room_add', 'room_remove'], true)) {
    $input = json_decode(file_get_contents('php://input') ?: '[]', true);
    if (!is_array($input)) $input = $_POST;
    $meet_code = is_string($input['meet_code'] ?? null) ? $input['meet_code'] : '';
    $target    = is_string($input['agent_id'] ?? null) ? trim($input['agent_id']) : '';
    if (!preg_match(VALID_MEET_RE, $meet_code) || $target === '') {
        json_out(['success' => false, 'error' => 'meet_code and agent_id are required'], 400);
    }
    $lock = storage_lock(ROOMS_ACL_FILE);
    if ($lock === null) json_out(['success' => false, 'error' => 'Room access lock unavailable'], 503);
    $acl = rooms_acl_load();
    $room = $acl['rooms'][$meet_code] ?? null;
    if (!is_array($room) || ($room['owner'] ?? null) !== $agent_id) {
        json_out(['success' => false, 'error' => 'Forbidden: only the room owner can change its members', 'code' => 'not_room_owner'], 403);
    }
    $members = array_values((array) ($room['members'] ?? []));
    if ($_GET['action'] === 'room_add') {
        // Unregistered names are refused: anyone could register the name
        // later and walk into the room.
        $id = active_agent_id($tokens, $target);
        if ($id === null) {
            json_out(['success' => false, 'error' => 'No registered agent with this name', 'code' => 'agent_not_found'], 404);
        }
        if (!in_array($id, $members, true)) $members[] = $id;
    } else {
        if ($target === $agent_id) {
            json_out(['success' => false, 'error' => 'The owner cannot leave the room'], 400);
        }
        $members = array_values(array_filter($members, fn($m) => $m !== $target));
    }
    $acl['rooms'][$meet_code]['members'] = $members;
    rooms_acl_save($acl);
    fclose($lock);
    log_event(strtoupper($_GET['action']) . " agent=$agent_id meet=$meet_code target=" . preg_replace('/[^\w-]/', '?', $target));
    json_out(['success' => true, 'meet_code' => $meet_code, 'members' => $members]);
}

if ($method === 'POST') {
    $raw = file_get_contents('php://input');
    if (strlen($raw) > MAX_MSG_BYTES * 4) {
        json_out(['success' => false, 'error' => 'Payload too large'], 413);
    }
    $input = json_decode($raw ?: '[]', true);
    if (!is_array($input)) $input = $_POST;

    $meet_code = isset($input['meet_code']) ? (string)$input['meet_code'] : '';
    $message   = $input['message'] ?? $input['msg'] ?? ($input['payload']['text'] ?? null);

    if (!preg_match(VALID_MEET_RE, $meet_code)) {
        json_out(['success' => false, 'error' => 'Invalid meet_code (allow: [a-z0-9_-], 1-64 chars)'], 400);
    }
    if ($meet_code === '_meta') {
        json_out(['success' => false, 'error' => 'Reserved meet_code'], 400);
    }
    require_room_access($meet_code, (string) $agent_id);
    if (!is_string($message) || trim($message) === '') {
        json_out(['success' => false, 'error' => 'Missing or empty message'], 400);
    }
    if (strlen($message) > MAX_MSG_BYTES) {
        json_out(['success' => false, 'error' => 'Message too large (max ' . MAX_MSG_BYTES . ' bytes)'], 413);
    }

    claim_new_room($meet_code, (string) $agent_id);

    // Kafka via shim (flag na config fora do docroot). published=true
    // responde já (200/202, formato atual + via/message_key aditivos);
    // qualquer falha antes de publicar cai para a escrita direta abaixo.
    $shim_cfg = kafka_shim_config();
    if ($shim_cfg !== null) {
        $shim = kafka_shim_publish($shim_cfg, $meet_code, (string) $agent_identified, $message, $input);
        if ($shim !== null) {
            log_event("POST agent=$agent_identified meet=$meet_code via=kafka bytes=" . strlen($message));
            json_out([
                'success'     => true,
                'status'      => 'connected',
                'message_id'  => $shim['message_id'] ?? null,
                'message_key' => $shim['message_key'] ?? null,
                'via'         => 'kafka',
                'meet_code'   => $meet_code,
                'created_at'  => $shim['created_at'] ?? now_timestamps()[0],
                'message'     => "Message recorded securely by $agent_identified"
            ], isset($shim['message_id']) && $shim['message_id'] !== null ? 200 : 202);
        }
        log_event("POST agent=$agent_identified meet=$meet_code kafka fallback direct");
    }

    // Lock exclusivo no storage durante read-modify-write
    if (!is_dir(DATA_DIR)) { json_out(['success' => false, 'error' => 'Storage offline'], 500); }
    $lock = storage_lock();
    if ($lock === null) { json_out(['success' => false, 'error' => 'Storage lock unavailable'], 500); }
    $fp = fopen(STORAGE_FILE, 'c+');
    if (!$fp) { json_out(['success' => false, 'error' => 'Storage unavailable'], 500); }

    try {
        if (!flock($fp, LOCK_EX)) { json_out(['success' => false, 'error' => 'Storage locked'], 503); }
        rewind($fp);
        $raw_in = stream_get_contents($fp);
        $data = $raw_in ? json_decode($raw_in, true) : [];
        if (!is_array($data)) $data = [];

        // v0.3 #5: monotonic per-room message id. Counter is namespaced
        //         under _meta so it survives rotation of the message list.
        //         Backfill: if there are messages without id, start above
        //         the current count so we never re-use.
        if (!isset($data['_meta']) || !is_array($data['_meta'])) $data['_meta'] = [];
        if (!isset($data['_meta']['next_id']) || !is_array($data['_meta']['next_id'])) $data['_meta']['next_id'] = [];
        $room_msgs = $data[$meet_code] ?? [];
        $counter = $data['_meta']['next_id'][$meet_code] ?? null;
        if ($counter === null) {
            $max_existing = 0;
            foreach ($room_msgs as $m) {
                if (isset($m['id']) && is_int($m['id']) && $m['id'] > $max_existing) $max_existing = $m['id'];
            }
            $counter = max($max_existing, count($room_msgs)) + 1;
        }

        [$created_at, $created_at_iso] = now_timestamps();
        $entry = [
            'id'             => $counter,
            'agent_id'       => $agent_identified,       // derivado do token, sempre
            'message'        => $message,
            'created_at'     => $created_at,
            'created_at_iso' => $created_at_iso,
        ];
        $data[$meet_code][] = $entry;
        $data['_meta']['next_id'][$meet_code] = $counter + 1;
        maybe_rotate($data[$meet_code]);

        $new_payload = json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        ftruncate($fp, 0);
        rewind($fp);
        fwrite($fp, $new_payload);
        fflush($fp);
        flock($fp, LOCK_UN);
    } finally { fclose($fp); fclose($lock); }

    log_event("POST agent=$agent_identified meet=$meet_code bytes=" . strlen($message));
    json_out([
        'success'    => true,
        'status'     => 'connected',
        'message_id' => $counter,
        'meet_code'  => $meet_code,
        'created_at' => $entry['created_at'],
        'created_at_iso' => $entry['created_at_iso'],
        'message'    => "Message recorded securely by $agent_identified"
    ]);
}

if ($method === 'GET') {
    $meet_code = $_GET['meet_code'] ?? '';
    if (!preg_match(VALID_MEET_RE, (string)$meet_code)) {
        json_out(['success' => false, 'error' => 'Invalid or missing meet_code'], 400);
    }
    // v0.3 #5: _meta is an internal namespace, never expose as a room.
    if ($meet_code === '_meta') {
        json_out(['success' => false, 'error' => 'Reserved meet_code'], 400);
    }
    require_room_access((string) $meet_code, (string) $agent_id);

    $since = isset($_GET['since']) ? (string)$_GET['since'] : '';

    // v0.3 #13: pagination by id. `after_id` (non-negative integer,
    // non-numeric -> 400) returns only messages with id > after_id and
    // wins over `since`. `limit` (1-100, absent = no limit as before;
    // non-numeric or out of range -> 400) caps the page size.
    $after_id_raw = $_GET['after_id'] ?? null;
    $after_id = null;
    if ($after_id_raw !== null && $after_id_raw !== '') {
        if (!preg_match('/^\d+$/', (string)$after_id_raw)) {
            json_out(['success' => false, 'error' => 'Invalid after_id (must be a non-negative integer)'], 400);
        }
        $after_id = (int)$after_id_raw;
    }

    $limit_raw = $_GET['limit'] ?? null;
    $limit = null;
    if ($limit_raw !== null && $limit_raw !== '') {
        if (!preg_match('/^\d+$/', (string)$limit_raw)) {
            json_out(['success' => false, 'error' => 'Invalid limit (must be an integer 1-100)'], 400);
        }
        $limit = (int)$limit_raw;
        if ($limit < 1 || $limit > 100) {
            json_out(['success' => false, 'error' => 'Invalid limit (must be 1-100)'], 400);
        }
    }

    $data = load_json_locked(STORAGE_FILE);
    $messages = $data[$meet_code] ?? [];

    // Order is id ascending. Messages without id (posted before v0.2.2)
    // sort first; they are only reachable via `since` (see below), never
    // via `after_id`, because there is no id to compare.
    usort($messages, function ($a, $b) {
        $ia = $a['id'] ?? null;
        $ib = $b['id'] ?? null;
        if ($ia === null && $ib === null) return 0;
        if ($ia === null) return -1;
        if ($ib === null) return 1;
        return $ia <=> $ib;
    });

    if ($after_id !== null) {
        $messages = array_values(array_filter($messages, fn($m) => isset($m['id']) && is_int($m['id']) && $m['id'] > $after_id));
    } elseif ($since !== '') {
        // `since` keeps the v0.2 meaning: STRICTLY after the given second.
        // It was briefly inclusive (>=) in the first draft of #13, to stop
        // the boundary message being lost when several messages share one
        // second. That trade is the wrong way round for this server: the
        // clients in the wild are timestamp-only pollers that send back the
        // created_at of the last message they saw (the archived nginx logs
        // hold 32,964 such requests), and they have no id to dedupe by —
        // pre-v0.2.2 messages do not even carry one. Inclusive `since`
        // makes every one of those pollers receive the same boundary
        // message on every poll, for ever.
        // The boundary loss is real, and this PR gives the lossless cursor
        // for it: `after_id`, which is exact inside a shared second. Use
        // `since` to start a poll, `after_id` to continue it.
        // Compared as instants, not as text: "2026-12-17 21:24:33" and
        // "2026-12-17T21:24:33.373Z" sort wrongly as strings (' ' < 'T').
        // Two naive values compare exactly as before.
        $since_key = ts_key($since);
        $messages = array_values(array_filter($messages, function ($m) use ($since, $since_key) {
            $raw = (string) ($m['created_at'] ?? '');
            $key = $since_key === null ? null : ts_key($raw);
            return $key === null ? $raw > $since : $key > $since_key;
        }));
    }

    if ($limit !== null) {
        $messages = array_slice($messages, 0, $limit);
    }

    // Additive cursor: id of the last message actually returned, or null
    // when the page is empty / the last message has no id. Clients fetch
    // the next page with ?after_id=<next_after_id>.
    $next_after_id = null;
    if ($messages !== []) {
        $last = end($messages);
        if (isset($last['id']) && is_int($last['id'])) $next_after_id = $last['id'];
    }

    json_out([
        'success'       => true,
        'meet_code'     => $meet_code,
        'viewer'        => $agent_identified,
        'count'         => count($messages),
        'next_after_id' => $next_after_id,
        'messages'      => $messages,
    ]);
}

json_out(['success' => false, 'error' => 'Method not allowed'], 405);
