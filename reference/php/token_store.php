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
 * A migrated record keeps verifying the old token value (scan of
 * migrated records only), so the second use works too.
 *
 * Rotation revokes the old token IMMEDIATELY, with no grace period
 * (decision by the operator, Allan, 2026-12-04). Anyone needing a
 * zero-downtime rotation issues the new token, distributes it, and
 * only then revokes the old one, in two steps.
 *
 * All functions here are pure: they take the token map as a parameter
 * and never touch the filesystem or fixed paths, so they are testable
 * against fixtures (see tests/php/token_store_test.php). Persistence
 * (atomic write) stays with the caller, meet_api.php.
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

/** True for a legacy (v0.2) token: sk_ + 48 hex chars, no key_id. */
function token_is_legacy_format(string $token): bool {
    return (bool) preg_match('/^sk_[0-9a-f]{48}$/', $token);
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
 *          'needs_migration' => bool, 'legacy_token' => ?string].
 * 'needs_migration' is set when an unmigrated legacy token verified —
 * the caller should persist token_migrate_legacy() for it.
 */
function token_verify(array $tokens, string $token): array {
    $base = ['status' => 'invalid', 'record' => null, 'key_id' => null,
             'needs_migration' => false, 'legacy_token' => null];
    if ($token === '') {
        return $base;
    }

    $v2 = token_parse_v2($token);
    if ($v2 !== null) {
        $rec = $tokens[$v2['key_id']] ?? null;
        if (!is_array($rec) || !isset($rec['hash'])) {
            return $base;
        }
        if (!password_verify($v2['secret'], (string) $rec['hash'])) {
            return $base;
        }
        return token_verify_record($rec, $v2['key_id'], $base);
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
        // Already migrated: the old value verifies against the hash of
        // the migrated record (scan of migrated records only).
        foreach ($tokens as $kid => $rec) {
            if (!is_array($rec) || empty($rec['migrated_at']) || !isset($rec['hash'])) {
                continue;
            }
            if (!password_verify($token, (string) $rec['hash'])) {
                continue;
            }
            return token_verify_record($rec, (string) $kid, $base);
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
