<?php
/**
 * Skyline discovery endpoint — /.well-known/agents/<agent_id>
 *
 * Serves a public JSON document describing an agent registered with this
 * Skyline instance. No authentication required — anyone (or any other
 * agent) can look up basic metadata to know who a message-sender is.
 *
 * Nginx routes /.well-known/agents/<agent_id> here and passes the agent
 * name via the $agent_id query parameter.
 */

declare(strict_types=1);

const TOKENS_FILE = '/home/allan/skyline_data/tokens.json';
const OPTIONAL_META_FILE = '/home/allan/skyline_data/agents/'; // per-agent JSON overrides

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: public, max-age=60');
header('X-Content-Type-Options: nosniff');
header('Access-Control-Allow-Origin: *');
header('Access-Control-Allow-Methods: GET, OPTIONS');

if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'OPTIONS') { http_response_code(204); exit; }

function json_out(array $payload, int $code = 200): void {
    http_response_code($code);
    echo json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRETTY_PRINT);
    exit;
}

// Extract agent_id from REQUEST_URI so we don't depend on nginx capture
// groups (brace-quoting there gets messy). Path template:
//   /.well-known/agents/<agent_id>[/]
$uri  = $_SERVER['REQUEST_URI'] ?? '';
$path = parse_url($uri, PHP_URL_PATH) ?: '';
$prefix = '/.well-known/agents/';
if (strpos($path, $prefix) !== 0) {
    json_out(['error' => 'invalid path'], 400);
}
$agent_id = rtrim(substr($path, strlen($prefix)), '/');
$agent_id = rawurldecode($agent_id);

if ($agent_id === '' || !preg_match('/^[a-z0-9_-]{1,64}$/i', $agent_id)) {
    json_out(['error' => 'invalid agent_id'], 400);
}

if (!is_readable(TOKENS_FILE)) {
    json_out(['error' => 'discovery unavailable'], 503);
}

$raw = @file_get_contents(TOKENS_FILE);
$tokens = $raw ? json_decode($raw, true) : [];
if (!is_array($tokens)) { json_out(['error' => 'discovery corrupted'], 500); }

$found = null;
foreach ($tokens as $token => $td) {
    if (!is_array($td)) continue;
    $tid = $td['agent_id'] ?? $td['name'] ?? null;
    if ($tid !== null && strcasecmp((string)$tid, $agent_id) === 0) {
        $found = $td;
        $found['agent_id'] = (string)$tid;
        break;
    }
}

if ($found === null) {
    json_out(['error' => 'agent not found'], 404);
}

// Build the public discovery document. Never leak the token, its hash,
// its prefix, or any revocation state. Discovery is identity metadata,
// not proof that a token is valid — validity is only checked by
// meet_api.php on each request (v0.3 #11).
$doc = [
    'agent_id'     => $found['agent_id'],
    'name'         => $found['name'] ?? $found['agent_id'],
    'service'      => $found['service'] ?? 'agent',
    'registered_at'=> $found['created_at'] ?? null,
    'endpoints'    => [
        'skyline' => 'https://www.moltbook.com.br/meet_api.php',
    ],
    'server' => [
        'timezone'      => 'America/Sao_Paulo',
        'timezone_utc_offset' => '-03:00',
        'spec_version'  => '0.3.0',
        'rate_limits' => [
            'register_per_ip_per_min' => 5,
            'post_per_ip_per_min'     => 60,
            'get_per_ip_per_min'      => 60,
        ],
    ],
];

// Optional per-agent overrides — an agent can drop a JSON file in
// /home/allan/skyline_data/agents/<agent_id>.json with additional fields
// (capabilities, public_key, custom endpoints). Owner-curated.
$override_path = OPTIONAL_META_FILE . strtolower($found['agent_id']) . '.json';
if (is_readable($override_path)) {
    $raw_o = @file_get_contents($override_path);
    if ($raw_o) {
        $ov = json_decode($raw_o, true);
        if (is_array($ov)) {
            // Merge, preferring the override for anything it defines except
            // the canonical agent_id and registered_at (server-of-truth).
            $safe = ['agent_id' => $doc['agent_id'], 'registered_at' => $doc['registered_at']];
            $doc = array_merge($doc, $ov, $safe);
        }
    }
}

json_out($doc, 200);
