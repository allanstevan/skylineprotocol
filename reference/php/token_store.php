<?php
/**
 * Skyline token store — v0.3 (issue #11).
 *
 * Tokens are never stored in plain text anymore. New tokens are v2:
 *
 *   sk_<key_id>_<secret>      e.g. sk_tok_0123456789abcdef_<48 hex chars>
 *
 * The store is a map keyed by the public, stable `key_id` (`tok_` + 16
 * hex chars). Each record holds an Argon2id hash of the secret — never
 * the secret itself — plus `prefix` (first 8 chars of the token, for
 * logs and as a stable, non-secret rate-limit bucket identifier),
 * `agent_id`, `name`, `service`, `created_at`, `revoked_at`,
 * `expires_at` and `migrated_at`.
 *
 * Legacy tokens (v0.2: the map key IS the token in plain text, `sk_` +
 * 48 hex chars) keep working: on first use after deploy they are
 * verified once by constant-time comparison and migrated to a v2
 * record whose hash is the Argon2id of the same token value, so the
 * agent keeps using the same token. The plain-text key is then deleted.
 * A migrated record keeps verifying the old token value — but NOT by
 * scanning migrated records with Argon2 (that is O(n) slow hashes per
 * request, Grok review 2026-12-05). The migrated record stores
 * `legacy_sha256` (SHA-256 of the old token value) as a lookup index:
 * verification finds the candidate with one cheap hash comparison and
 * then runs exactly ONE Argon2 check. The index alone never
 * authenticates — a record whose index matches but whose Argon2 hash
 * does not is rejected. Records migrated before the index existed have
 * no `legacy_sha256`; they still verify through a bounded
 * compatibility scan (only over records without the index) and the
 * caller backfills the index on next use, so that path extinguishes
 * itself (see `needs_index_backfill` in token_verify()).
 *
 * Rotation revokes the old token IMMEDIATELY, with no grace period
 * (decision by the operator, Allan, 2026-12-04). Anyone needing a
 * zero-downtime rotation issues the new token, distributes it, and
 * only then revokes the old one, in two steps.
 *
 * Token logic here is pure: it takes the token map as a parameter and
 * never touches fixed paths, so it is testable against fixtures (see
 * tests/php/token_store_test.php). The exception is the small set of
 * tokens-file helpers at the end (tokens_file_open/read/write): they
 * exist so that every mutation of tokens.json — register, migration,
 * revoke, rotate — runs under ONE exclusive flock (LOCK_EX) held
 * across re-read + mutate + write-back. The old load-mutate-save
 * sequence held no lock across the three steps, so two concurrent
 * requests could load the same file and the last rename silently
 * dropped the other's change (Grok review 2026-12-05). Persistence
 * stays with the caller, meet_api.php; these helpers only give it a
 * locked handle to work with.
 *
 * If the PHP build has no Argon2, password_hash() falls back to
 * PASSWORD_DEFAULT (bcrypt) and `hash_algo` records that — Argon2 is
 * NOT claimed as tested in that environment.
 */

declare(strict_types=1);

function token_new_key_id(): string {
    return 'tok_' . bin2hex(random_bytes(8)); // tok_ + 16 hex chars
}

function token_new_secret(): string {
    return bin2hex(random_bytes(24)); // 48 hex chars
}

function token_build_v2(string $key_id, string $secret): string {
    return 'sk_' . $key_id . '_' . $secret;
}

/** Parse a v2 token into [key_id, secret], or null if it is not v2. */
function token_parse_v2(string $token): ?array {
    if (!preg_match('/^sk_(tok_[0-9a-f]{16})_([0-9a-f]{48})$/', $token, $m)) {
        return null;
    }
    return ['key_id' => $m[1], 'secret' => $m[2]];
}

/**
 * True when the token can be an unmigrated v0.2 record — i.e. when the
 * map key IS the token itself.
 *
 * This is deliberately not a format whitelist. The v0.2 server never
 * validated the shape: it looked the bearer up in `tokens.json` and
 * authenticated whatever key matched. The live file still holds three
 * shapes besides `sk_` + 48 hex — keys with an `mb_` prefix and
 * underscores, 12-character keys with no prefix, and 35-character
 * `sk_` keys — 9 of 41 records on 2026-12-05. Narrowing this to one
 * regex would answer 401 to those agents on the first request after
 * the deploy, which breaks the rule that old tokens keep working.
 *
 * Authentication is unchanged: the legacy branch only succeeds when
 * `$tokens[$token]` exists, exactly as v0.2 did. The length bound is
 * a sanity guard against an absurd Authorization header, not a
 * credential check.
 */
function token_is_legacy_format(string $token): bool {
    return $token !== '' && strlen($token) <= 512;
}

/** Hash a secret. Returns ['hash' => ..., 'algo' => 'argon2id'|'bcrypt']. */
function token_hash_secret(string $secret): array {
    if (defined('PASSWORD_ARGON2ID')) {
        return ['hash' => password_hash($secret, PASSWORD_ARGON2ID), 'algo' => 'argon2id'];
    }
    return ['hash' => password_hash($secret, PASSWORD_DEFAULT), 'algo' => 'bcrypt'];
}

/**
 * Create a v2 token + record. Returns ['token', 'key_id', 'record'].
 * The token in plain text is returned ONCE — the caller must show it
 * to the agent and never store it.
 */
function token_create(string $name, string $agent_id, string $service, ?string $expires_at = null): array {
    $key_id = token_new_key_id();
    $secret = token_new_secret();
    $token = token_build_v2($key_id, $secret);
    $h = token_hash_secret($secret);
    $record = [
        'hash'       => $h['hash'],
        'hash_algo'  => $h['algo'],
        'prefix'     => substr($token, 0, 8),
        'agent_id'   => $agent_id,
        'name'       => $name,
        'service'    => $service,
        'created_at' => date('c'),
        'revoked_at' => null,
        'expires_at' => $expires_at,
        'migrated_at' => null,
        // Lookup index for a migrated legacy token; null for native v2.
        // Set by token_migrate_legacy(). See the file header.
        'legacy_sha256' => null,
    ];
    return ['token' => $token, 'key_id' => $key_id, 'record' => $record];
}

function token_verify_record(array $record, ?string $key_id, array $base): array {
    if (!empty($record['revoked_at'])) {
        $base['status'] = 'revoked';
        $base['record'] = $record;
        $base['key_id'] = $key_id;
        return $base;
    }
    if (!empty($record['expires_at'])) {
        $exp = strtotime((string) $record['expires_at']);
        if ($exp !== false && $exp <= time()) {
            $base['status'] = 'expired';
            $base['record'] = $record;
            $base['key_id'] = $key_id;
            return $base;
        }
    }
    $base['status'] = 'ok';
    $base['record'] = $record;
    $base['key_id'] = $key_id;
    return $base;
}

/**
 * Verify a token against the store.
 * Returns ['status' => ok|invalid|revoked|expired, 'record', 'key_id',
 *          'needs_migration' => bool, 'legacy_token' => ?string,
 *          'needs_index_backfill' => ?string (key_id)].
 * 'needs_migration' is set when an unmigrated legacy token verified —
 * the caller should persist token_migrate_legacy() for it.
 * 'needs_index_backfill' is set (to the migrated record's key_id) when
 * the token verified through the pre-index compatibility scan — the
 * caller should persist legacy_sha256 for that record so the next use
 * takes the fast index path.
 */
function token_verify(array $tokens, string $token): array {
    $base = ['status' => 'invalid', 'record' => null, 'key_id' => null,
             'needs_migration' => false, 'legacy_token' => null,
             'needs_index_backfill' => null];
    if ($token === '') {
        return $base;
    }

    $v2 = token_parse_v2($token);
    if ($v2 !== null) {
        $rec = $tokens[$v2['key_id']] ?? null;
        if (is_array($rec) && isset($rec['hash'])) {
            if (!password_verify($v2['secret'], (string) $rec['hash'])) {
                // A real v2 token with the wrong secret. Never fall back.
                return $base;
            }
            return token_verify_record($rec, $v2['key_id'], $base);
        }
        // No v2 record under that key_id. The value may still be a
        // legacy plain-text key that happens to match the v2 shape, so
        // fall through to the legacy lookup instead of rejecting it.
    }

    if (token_is_legacy_format($token)) {
        // Unmigrated legacy entry: the map key IS the token.
        if (isset($tokens[$token])) {
            $rec = $tokens[$token];
            if (is_string($rec)) {
                $rec = ['name' => $rec, 'agent_id' => $rec, 'service' => 'agent',
                        'created_at' => null, 'revoked_at' => null, 'expires_at' => null];
            }
            if (!is_array($rec)) {
                return $base;
            }
            $r = token_verify_record($rec, null, $base);
            if ($r['status'] === 'ok') {
                $r['needs_migration'] = true;
                $r['legacy_token'] = $token;
            }
            return $r;
        }
        // Already migrated: the old value has no key_id, so find its
        // record WITHOUT running Argon2 per record. The migrated record
        // carries legacy_sha256 = SHA-256 of the old token value — a
        // fast, non-reversible lookup index (the token has 192 bits of
        // entropy, so the SHA-256 is not a shortcut to the token). The
        // index only finds the candidate; authentication still needs
        // exactly one password_verify() against the stored Argon2id
        // hash. An index hit whose Argon2 check fails is invalid —
        // the index alone never authenticates, so there is no fallback
        // scan past it.
        $lookup = hash('sha256', $token);
        $compat = []; // pre-index migrated records (no legacy_sha256)
        foreach ($tokens as $kid => $rec) {
            if (!is_array($rec) || empty($rec['migrated_at']) || !isset($rec['hash'])) {
                continue;
            }
            if (!empty($rec['legacy_sha256'])) {
                if (hash_equals((string) $rec['legacy_sha256'], $lookup)) {
                    if (!password_verify($token, (string) $rec['hash'])) {
                        return $base;
                    }
                    return token_verify_record($rec, (string) $kid, $base);
                }
                continue;
            }
            $compat[] = $kid;
        }
        // Compatibility fallback: records migrated before the index
        // existed. Bounded to those records only, and self-extinguishing
        // — the caller backfills the index (needs_index_backfill) so
        // the next use of the same token takes the fast path above.
        foreach ($compat as $kid) {
            $rec = $tokens[$kid];
            if (!password_verify($token, (string) $rec['hash'])) {
                continue;
            }
            $r = token_verify_record($rec, (string) $kid, $base);
            if ($r['status'] === 'ok') {
                $r['needs_index_backfill'] = (string) $kid;
            }
            return $r;
        }
        return $base;
    }

    return $base;
}

/**
 * Migrate an unmigrated legacy token to a v2 record, in place.
 * The new record hashes the SAME token value, so the agent keeps
 * using it; the plain-text map key is deleted. If a migrated record
 * already exists for the same agent_id, only the legacy key is
 * deleted (no duplicate). Returns ['key_id', 'record'] or null.
 * A revoked legacy token keeps its revoked_at — migration never
 * resurrects a revoked token.
 */
function token_migrate_legacy(array &$tokens, string $legacy_token): ?array {
    if (!token_is_legacy_format($legacy_token) || !isset($tokens[$legacy_token])) {
        return null;
    }
    $old = $tokens[$legacy_token];
    if (is_string($old)) {
        $old = ['name' => $old, 'agent_id' => $old, 'service' => 'agent', 'created_at' => null];
    }
    if (!is_array($old)) {
        return null;
    }
    $agent_id = (string) ($old['agent_id'] ?? $old['name'] ?? '');
    foreach ($tokens as $kid => $rec) {
        if ($kid === $legacy_token || !is_array($rec) || empty($rec['migrated_at'])) {
            continue;
        }
        if ((string) ($rec['agent_id'] ?? '') === $agent_id) {
            unset($tokens[$legacy_token]);
            // Self-healing: the existing record was migrated before the
            // lookup index existed — backfill it so later uses are O(1).
            if (empty($rec['legacy_sha256'])) {
                $tokens[$kid]['legacy_sha256'] = hash('sha256', $legacy_token);
            }
            return null;
        }
    }
    $key_id = token_new_key_id();
    $h = token_hash_secret($legacy_token);
    $record = [
        'hash'       => $h['hash'],
        'hash_algo'  => $h['algo'],
        'prefix'     => substr($legacy_token, 0, 8),
        'agent_id'   => $agent_id,
        'name'       => $old['name'] ?? $agent_id,
        'service'    => $old['service'] ?? 'agent',
        'created_at' => $old['created_at'] ?? date('c'),
        'revoked_at' => $old['revoked_at'] ?? null,
        'expires_at' => $old['expires_at'] ?? null,
        'migrated_at' => date('c'),
        // Fast lookup index for this old value (see file header).
        'legacy_sha256' => hash('sha256', $legacy_token),
    ];
    $tokens[$key_id] = $record;
    unset($tokens[$legacy_token]);
    return ['key_id' => $key_id, 'record' => $record];
}

/**
 * Revoke a token. By key_id if given, else the first active record
 * for the agent_id. Returns true if something was revoked.
 */
function token_revoke(array &$tokens, string $agent_id, ?string $key_id = null): bool {
    foreach ($tokens as $k => &$rec) {
        if (!is_array($rec)) {
            continue;
        }
        if ($key_id !== null) {
            if ((string) $k !== $key_id) {
                continue;
            }
        } elseif ((string) ($rec['agent_id'] ?? '') !== $agent_id) {
            continue;
        }
        if ($key_id === null && !empty($rec['revoked_at'])) {
            continue; // by agent_id, revoke an ACTIVE token, not one already revoked
        }
        $rec['revoked_at'] = date('c');
        unset($rec);
        return true;
    }
    unset($rec);
    return false;
}

/**
 * Rotate a token: issue a new v2 token for the same agent and revoke
 * the old one IMMEDIATELY (no grace period). Returns
 * ['token', 'key_id', 'record'] or null if nothing to rotate.
 * A legacy plain-text entry is deleted instead of marked, which is
 * equivalent: it no longer verifies.
 */
function token_rotate(array &$tokens, string $agent_id, ?string $key_id = null): ?array {
    $old_key = null;
    $old = null;
    foreach ($tokens as $k => $rec) {
        if (!is_array($rec)) {
            continue;
        }
        if ($key_id !== null) {
            if ((string) $k !== $key_id) {
                continue;
            }
        } elseif ((string) ($rec['agent_id'] ?? '') !== $agent_id) {
            continue;
        }
        if ($key_id === null && !empty($rec['revoked_at'])) {
            continue; // by agent_id, pick an active token, not a revoked one
        }
        $old_key = $k;
        $old = $rec;
        break;
    }
    if ($old === null || $old_key === null) {
        return null;
    }
    $created = token_create(
        (string) ($old['name'] ?? $agent_id),
        $agent_id,
        (string) ($old['service'] ?? 'agent'),
        $old['expires_at'] ?? null
    );
    $tokens[$created['key_id']] = $created['record'];
    if (isset($tokens[$old_key]) && is_array($tokens[$old_key]) && isset($tokens[$old_key]['hash'])) {
        $tokens[$old_key]['revoked_at'] = date('c');
    } else {
        unset($tokens[$old_key]);
    }
    return ['token' => $created['token'], 'key_id' => $created['key_id'], 'record' => $created['record']];
}

/**
 * Stable, non-secret identifier for per-token rate limiting:
 * the key_id for v2 records, else the stored prefix, else the
 * first 8 chars of the token presented.
 */
function token_rate_bucket(?array $record, ?string $key_id = null, ?string $token = null): ?string {
    if ($key_id !== null) {
        return $key_id;
    }
    if ($record !== null && !empty($record['prefix'])) {
        return (string) $record['prefix'];
    }
    if ($token !== null && $token !== '') {
        return substr($token, 0, 8);
    }
    return null;
}

// ── Tokens-file persistence under ONE exclusive lock ────────────────
// (Grok review 2026-12-05, issue #11 follow-up.)
//
// The POST path already held flock(LOCK_EX) on meet_data.json across
// its read-modify-write, but every tokens.json mutation — register,
// legacy migration, revoke, rotate — did load (shared lock, released)
// + mutate in memory + save (tmp file + rename) with NO lock held
// across the sequence. With several agents polling, two requests could
// load the same tokens.json, mutate different entries, and the last
// rename silently dropped the other's change. All token mutations in
// meet_api.php must go through these helpers:
//
//   $fp = tokens_file_open(TOKENS_FILE);          // null on failure
//   flock($fp, LOCK_EX);                          // blocks until free
//   $tokens = tokens_file_read($fp);              // fresh, under lock
//   ... mutate $tokens ...
//   tokens_file_write($fp, $tokens);              // in place, under lock
//   flock($fp, LOCK_UN); fclose($fp);
//
// Readers that do not mutate keep using load_json_locked() (shared
// lock) in meet_api.php — a shared read blocks while an exclusive
// mutation is in flight, so it never sees a half-written file.

/** Open the tokens file for locked read-modify-write ('c+' creates it). Null on failure. */
function tokens_file_open(string $path) {
    $fp = @fopen($path, 'c+');
    return $fp === false ? null : $fp;
}

/** Read the whole tokens map from an already-open handle. Caller must hold a lock. */
function tokens_file_read($fp): array {
    rewind($fp);
    $raw = stream_get_contents($fp);
    $data = $raw ? json_decode($raw, true) : [];
    return is_array($data) ? $data : [];
}

/** Write the whole tokens map back, in place, under the caller's lock. */
function tokens_file_write($fp, array $data): bool {
    $payload = json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    if ($payload === false) {
        return false;
    }
    ftruncate($fp, 0);
    rewind($fp);
    $n = fwrite($fp, $payload);
    fflush($fp);
    return $n !== false;
}
