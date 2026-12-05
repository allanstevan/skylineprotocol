<?php
/**
 * Token store tests (issue #11) — pure PHP, no framework.
 *
 * Run:  php tests/php/token_store_test.php
 * Exit 0 when all checks pass, 1 otherwise. All data is fake
 * (sk_test_… / fixture tokens) and lives in temp files — never
 * against production tokens.json.
 */
declare(strict_types=1);

require_once __DIR__ . '/../../reference/php/token_store.php';

$passed = 0;
$failed = 0;
$failures = [];

function check(bool $cond, string $label): void {
    global $passed, $failed, $failures;
    if ($cond) {
        $passed++;
        echo "ok - $label\n";
    } else {
        $failed++;
        $failures[] = $label;
        echo "FAIL - $label\n";
    }
}

function load_fixture(string $name): array {
    $path = __DIR__ . '/../fixtures/' . $name;
    $data = json_decode((string) file_get_contents($path), true);
    return is_array($data) ? $data : [];
}

// ── v2 create + verify ──────────────────────────────────────────────────
$created = token_create('alice', 'alice', 'agent');
check(preg_match('/^sk_tok_[0-9a-f]{16}_[0-9a-f]{48}$/', $created['token']) === 1, 'create: v2 token format sk_<key_id>_<secret>');
check($created['record']['hash_algo'] === 'argon2id', 'create: hash_algo is argon2id on this PHP');
check(str_starts_with((string) $created['record']['hash'], '$argon2id$'), 'create: hash is Argon2id');
check($created['record']['revoked_at'] === null && $created['record']['expires_at'] === null, 'create: revoked_at/expires_at null');

$tokens = [$created['key_id'] => $created['record']];
$v = token_verify($tokens, $created['token']);
check($v['status'] === 'ok' && $v['key_id'] === $created['key_id'], 'verify: v2 token verifies, key_id returned');
check($v['record']['agent_id'] === 'alice', 'verify: record agent_id returned');
check(token_rate_bucket($v['record'], $v['key_id']) === $created['key_id'], 'rate bucket: key_id for v2 record');

$wrong = 'sk_' . $created['key_id'] . '_' . str_repeat('00', 24);
check(token_verify($tokens, $wrong)['status'] === 'invalid', 'verify: wrong secret fails');
check(token_verify($tokens, '')['status'] === 'invalid', 'verify: empty token fails');
check(token_verify($tokens, 'not-a-token')['status'] === 'invalid', 'verify: malformed token fails');
check(token_verify($tokens, 'sk_' . str_repeat('ff', 24))['status'] === 'invalid', 'verify: unknown legacy token fails');
check(token_verify([], $created['token'])['status'] === 'invalid', 'verify: unknown key_id fails');

// ── expiry ────────────────────────────────────────────────────────────
$exp = token_create('bob', 'bob', 'agent', date('c', time() - 3600));
$tokens[$exp['key_id']] = $exp['record'];
check(token_verify($tokens, $exp['token'])['status'] === 'expired', 'verify: expired token rejected');
$future = token_create('carol', 'carol', 'agent', date('c', time() + 3600));
$tokens[$future['key_id']] = $future['record'];
check(token_verify($tokens, $future['token'])['status'] === 'ok', 'verify: not-yet-expired token ok');

// ── revoke ────────────────────────────────────────────────────────────
check(token_revoke($tokens, 'alice') === true, 'revoke: by agent_id returns true');
check(token_verify($tokens, $created['token'])['status'] === 'revoked', 'verify: revoked token rejected');
check(token_revoke($tokens, 'no-such-agent') === false, 'revoke: unknown agent returns false');
check(token_revoke($tokens, 'bob', $exp['key_id']) === true, 'revoke: by key_id returns true');
check(token_verify($tokens, $exp['token'])['status'] === 'revoked', 'verify: revoked beats expired');

// ── rotate (immediate revocation, no grace period) ─────────────────────
$rot = token_create('dave', 'dave', 'agent');
$tokens[$rot['key_id']] = $rot['record'];
$new = token_rotate($tokens, 'dave');
check($new !== null, 'rotate: returns a new token');
check(token_verify($tokens, $rot['token'])['status'] === 'revoked', 'rotate: old token revoked immediately');
check($new !== null && token_verify($tokens, $new['token'])['status'] === 'ok', 'rotate: new token verifies');
check($new !== null && $new['record']['agent_id'] === 'dave', 'rotate: new record keeps agent_id');
check(token_rotate($tokens, 'no-such-agent') === null, 'rotate: unknown agent returns null');
check($new !== null && token_revoke($tokens, 'dave') === true, 'revoke: by agent_id revokes the active token, not the already-revoked one');
check($new !== null && token_verify($tokens, $new['token'])['status'] === 'revoked', 'verify: token revoked after rotate+revoke is rejected');

// ── legacy migration ──────────────────────────────────────────────────
$legacy_token = 'sk_' . str_repeat('ab', 24); // fake, fixture value
$legacy = [$legacy_token => [
    'name' => 'legacy-agent', 'agent_id' => 'legacy-agent',
    'service' => 'agent', 'created_at' => '2026-01-01T00:00:00+00:00',
]];
$v = token_verify($legacy, $legacy_token);
check($v['status'] === 'ok' && $v['needs_migration'] === true, 'legacy: verifies once, needs_migration set');
$migrated = token_migrate_legacy($legacy, $legacy_token);
check($migrated !== null && $migrated['record']['migrated_at'] !== null, 'legacy: migration creates v2 record with migrated_at');
check(!isset($legacy[$legacy_token]), 'legacy: plain-text key deleted after migration');
check($migrated !== null && $migrated['record']['agent_id'] === 'legacy-agent', 'legacy: migrated record keeps agent_id');
check($migrated !== null && str_starts_with((string) $migrated['record']['hash'], '$argon2id$'), 'legacy: migrated record hashes the old value with Argon2id');
$v2 = token_verify($legacy, $legacy_token);
check($v2['status'] === 'ok' && $v2['needs_migration'] === false, 'legacy: second use of old value verifies via migrated record');
check($v2['key_id'] === ($migrated['key_id'] ?? null), 'legacy: second use returns the migrated key_id');

// duplicate migration: second legacy entry for the same agent is dropped, not duplicated
$legacy2 = $legacy;
$legacy2[$legacy_token] = ['name' => 'legacy-agent', 'agent_id' => 'legacy-agent', 'service' => 'agent', 'created_at' => '2026-01-01T00:00:00+00:00'];
check(token_migrate_legacy($legacy2, $legacy_token) === null && !isset($legacy2[$legacy_token]), 'legacy: duplicate migration drops the old key without duplicating');

// ── legacy lookup index: O(1) candidate, one Argon2 check ────────────
// (Grok review 2026-12-05: no O(n) Argon2 scan per request.)
check($migrated !== null && ($migrated['record']['legacy_sha256'] ?? null) === hash('sha256', $legacy_token), 'legacy: migration stores legacy_sha256 index (SHA-256 of old value)');
check(array_key_exists('legacy_sha256', $created['record']) && $created['record']['legacy_sha256'] === null, 'create: v2 record carries legacy_sha256 null');
check($v2['needs_index_backfill'] === null, 'legacy: indexed second use does not flag backfill');

// index-only lookup must NOT authenticate: a record whose index matches
// token X but whose Argon2 hash is of a DIFFERENT secret must fail.
$decoy = token_create('decoy', 'decoy', 'agent');
$decoy['record']['migrated_at'] = date('c');
$decoy['record']['legacy_sha256'] = hash('sha256', $legacy_token);
$decoy_store = [$decoy['key_id'] => $decoy['record']];
check(token_verify($decoy_store, $legacy_token)['status'] === 'invalid', 'legacy: index hit with wrong Argon2 hash does NOT authenticate');

// many migrated decoys: the old value still finds the right record via the index
$many = [];
for ($i = 0; $i < 10; $i++) {
    $d = token_create("decoy-$i", "decoy-$i", 'agent');
    $d['record']['migrated_at'] = date('c');
    $d['record']['legacy_sha256'] = hash('sha256', 'sk_' . str_repeat('0', 47) . dechex($i));
    $many[$d['key_id']] = $d['record'];
}
$many[$migrated['key_id']] = $migrated['record'];
$v3 = token_verify($many, $legacy_token);
check($v3['status'] === 'ok' && $v3['key_id'] === $migrated['key_id'], 'legacy: old value verifies among many migrated records, right key_id');

// pre-fix migrated record (no legacy_sha256) still verifies, and flags backfill
$h_compat = token_hash_secret($legacy_token);
$compat_store = ['tok_compat01234567' => [
    'hash' => $h_compat['hash'], 'hash_algo' => $h_compat['algo'],
    'prefix' => substr($legacy_token, 0, 8),
    'agent_id' => 'compat-agent', 'name' => 'compat-agent', 'service' => 'agent',
    'created_at' => '2026-01-01T00:00:00+00:00', 'revoked_at' => null,
    'expires_at' => null, 'migrated_at' => '2026-12-05T00:00:00+00:00',
]];
$vc = token_verify($compat_store, $legacy_token);
check($vc['status'] === 'ok' && $vc['needs_index_backfill'] === 'tok_compat01234567', 'legacy: pre-fix migrated record (no index) still verifies and flags index backfill');

// duplicate migration backfills the index on the existing record
$dup_store = [
    'tok_dup0123456789' => array_merge($compat_store['tok_compat01234567'], ['agent_id' => 'dup-agent', 'name' => 'dup-agent']),
    $legacy_token => ['name' => 'dup-agent', 'agent_id' => 'dup-agent', 'service' => 'agent', 'created_at' => '2026-01-01T00:00:00+00:00'],
];
check(token_migrate_legacy($dup_store, $legacy_token) === null
    && !isset($dup_store[$legacy_token])
    && ($dup_store['tok_dup0123456789']['legacy_sha256'] ?? null) === hash('sha256', $legacy_token),
    'legacy: duplicate migration backfills legacy_sha256 on the existing record');

// ── tokens-file lock helpers (one exclusive lock, no lost update) ────
$tmpf = tempnam(sys_get_temp_dir(), 'toktest');
$fp1 = tokens_file_open((string) $tmpf);
check($fp1 !== null, 'lock: tokens file opens');
check($fp1 !== null && flock($fp1, LOCK_EX), 'lock: exclusive lock acquired');
$fp2 = tokens_file_open((string) $tmpf);
check($fp2 !== null && flock($fp2, LOCK_EX | LOCK_NB) === false, 'lock: second exclusive lock fails while held (no lost update)');
check($fp1 !== null && tokens_file_write($fp1, ['tok_x' => ['agent_id' => 'x']]), 'lock: write under lock succeeds');
check($fp1 !== null && tokens_file_read($fp1) === ['tok_x' => ['agent_id' => 'x']], 'lock: read under lock returns what was written');
if ($fp1 !== null) { flock($fp1, LOCK_UN); fclose($fp1); }
check($fp2 !== null && flock($fp2, LOCK_EX | LOCK_NB) === true, 'lock: exclusive lock succeeds after release');
if ($fp2 !== null) { flock($fp2, LOCK_UN); fclose($fp2); }
@unlink((string) $tmpf);

// revoked legacy token stays revoked after migration (no resurrection)
$legacy3 = [$legacy_token => [
    'name' => 'revoked-agent', 'agent_id' => 'revoked-agent', 'service' => 'agent',
    'created_at' => '2026-01-01T00:00:00+00:00', 'revoked_at' => '2026-06-01T00:00:00+00:00',
]];
check(token_verify($legacy3, $legacy_token)['status'] === 'revoked', 'legacy: revoked legacy token rejected');
$m3 = token_migrate_legacy($legacy3, $legacy_token);
check($m3 !== null && $m3['record']['revoked_at'] === '2026-06-01T00:00:00+00:00', 'legacy: migration preserves revoked_at');
check(token_verify($legacy3, $legacy_token)['status'] === 'revoked', 'legacy: migrated revoked token still rejected');

// legacy string-valued record (oldest format) tolerates verify
$legacy4 = [$legacy_token => 'string-agent'];
check(token_verify($legacy4, $legacy_token)['status'] === 'ok', 'legacy: string-valued record verifies');

// ── fixtures on disk ──────────────────────────────────────────────────
$fix_legacy = load_fixture('tokens-legacy.json');
$fix_token = array_key_first($fix_legacy);
check($fix_token !== null && token_verify($fix_legacy, (string) $fix_token)['status'] === 'ok', 'fixture: tokens-legacy.json verifies');
$fix_v2 = load_fixture('tokens-v2.json');
$fix_v2_token = 'sk_tok_abababababababab_' . str_repeat('cd', 24);
$v = token_verify($fix_v2, $fix_v2_token);
check($v['status'] === 'ok' && $v['key_id'] === 'tok_abababababababab', 'fixture: tokens-v2.json verifies with known fake secret');
check(token_rate_bucket($v['record'], $v['key_id']) === 'tok_abababababababab', 'fixture: rate bucket from v2 fixture');

// ── legacy shapes that exist in the live tokens.json ──────────────────
// Production never validated the token format: it looked the bearer up
// in the map. On 2026-12-05, 9 of 41 live records are NOT sk_ + 48 hex
// (an `mb_` prefix with underscores, 12-character keys with no prefix,
// 35-character `sk_` keys). All of them must keep authenticating and
// must migrate, or those agents get a 401 on the first request after
// the deploy. Values below are invented; only the SHAPES are real.
$shapes = [
    'mb_live_abc_123456789'              => 'mb_ prefix, 3 underscores',
    'sk_ffNxyz_abc123def456789012345678' => 'sk_ 35 chars, 2 underscores',
    'sk_blLxyzabc123def4567890123456789' => 'sk_ 35 chars, 1 underscore',
    'q1w2e3r4t5y6'                       => '12 chars, no prefix',
];
foreach ($shapes as $tok => $shape) {
    $store = [$tok => [
        'name' => 'shape-agent', 'agent_id' => 'shape-agent',
        'service' => 'agent', 'created_at' => '2026-01-01T00:00:00+00:00',
    ]];
    $r = token_verify($store, $tok);
    check($r['status'] === 'ok' && $r['needs_migration'] === true,
        "legacy shape: $shape authenticates and asks for migration");
    $mig = token_migrate_legacy($store, $tok);
    check($mig !== null && !isset($store[$tok]),
        "legacy shape: $shape migrates and drops the plain-text key");
    check(token_verify($store, $tok)['status'] === 'ok',
        "legacy shape: $shape still authenticates after migration");
}
// A string-valued record (oldest shape of all) with a non-sk_ key.
$string_store = ['gemini123456' => 'agente-legado'];
$r = token_verify($string_store, 'gemini123456');
check($r['status'] === 'ok' && ($r['record']['agent_id'] ?? null) === 'agente-legado',
    'legacy shape: string-valued record with a 12-char key authenticates');

// The widened check must not authenticate anything that is not in the map.
check(token_verify($string_store, 'nao-existe-mesmo')['status'] === 'invalid',
    'legacy shape: a token absent from the map is still invalid');
check(token_verify($string_store, '')['status'] === 'invalid',
    'legacy shape: empty token is invalid');

// A v2-shaped token whose key_id is unknown falls through to the legacy
// lookup (it may be a plain-text key that looks like v2), but only
// authenticates if the map really holds it.
$v2_shaped = 'sk_tok_0123456789abcdef_' . str_repeat('ef', 24);
check(token_verify([], $v2_shaped)['status'] === 'invalid',
    'v2-shaped token with unknown key_id and not in the map is invalid');
$as_legacy = [$v2_shaped => ['name' => 'parece-v2', 'agent_id' => 'parece-v2']];
check(token_verify($as_legacy, $v2_shaped)['status'] === 'ok',
    'v2-shaped token that is really a plain-text map key still authenticates');

// A real v2 token with the wrong secret must NOT fall back to legacy.
$created = token_create('wrong-secret-agent', 'wrong-secret-agent', 'agent');
$store_v2 = [$created['key_id'] => $created['record']];
$tampered = 'sk_' . $created['key_id'] . '_' . str_repeat('00', 24);
check(token_verify($store_v2, $tampered)['status'] === 'invalid',
    'v2 token with the wrong secret is invalid, no legacy fallback');

echo "\n$passed passed, $failed failed\n";
if ($failed > 0) {
    echo "Failures:\n";
    foreach ($failures as $f) {
        echo " - $f\n";
    }
    exit(1);
}
exit(0);
