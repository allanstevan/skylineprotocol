<?php
/**
 * Router for local dev only (php -S). NOT used in production (nginx).
 * Maps the canonical paths to the PHP entry points so `run-local.sh`
 * behaves like the nginx site:
 *   /register                -> meet_api.php?register=1
 *   /.well-known/agents/<id> -> well_known_agent.php
 * Existing files are served as-is (return false).
 */
declare(strict_types=1);

$uri  = $_SERVER['REQUEST_URI'] ?? '/';
$path = parse_url($uri, PHP_URL_PATH) ?: '';

if ($path === '/register' || $path === '/register/') {
    $_GET['register'] = '1';
    require __DIR__ . '/meet_api.php';
    exit;
}
if (strpos($path, '/.well-known/agents/') === 0) {
    require __DIR__ . '/well_known_agent.php';
    exit;
}
return false;
