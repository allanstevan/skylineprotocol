<?php
/**
 * Pagination tests (issue #13, server half) — pure PHP, no framework.
 *
 * Run:  php tests/php/meet_api_pagination_test.php
 * Exit 0 when all checks pass, 1 otherwise. Spins up the real
 * reference/meet_api.php under `php -S` against a temp data dir with
 * fake tokens — never against production tokens.json / meet_data.json.
 */
declare(strict_types=1);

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

function rrmdir(string $dir): void {
    if (!is_dir($dir)) return;
    foreach (scandir($dir) as $item) {
        if ($item === '.' || $item === '..') continue;
        $path = $dir . '/' . $item;
        is_dir($path) ? rrmdir($path) : unlink($path);
    }
    rmdir($dir);
}

// ── Lint the real file first ────────────────────────────────────────────
$repo_root = dirname(__DIR__, 2);
$src = $repo_root . '/reference/php/meet_api.php';
$lint = [];
exec('php -l ' . escapeshellarg($src) . ' 2>&1', $lint, $lint_code);
check($lint_code === 0, 'php -l meet_api.php: ' . implode(' ', $lint));

// ── Temp data dir + rewritten copy of meet_api.php ──────────────────────
$work = sys_get_temp_dir() . '/skyline_pag_test_' . bin2hex(random_bytes(4));
$data_dir = $work . '/data';
mkdir($data_dir, 0777, true);

$token = 'sk_test_pagination_' . bin2hex(random_bytes(8));
file_put_contents($data_dir . '/tokens.json', json_encode([
    $token => [
        'name' => 'tester', 'agent_id' => 'tester',
        'service' => 'agent', 'created_at' => date('c'),
    ],
]));
file_put_contents($data_dir . '/meet_data.json', '{}');

$rewritten = str_replace('/home/allan/skyline_data', $data_dir, (string) file_get_contents($src));
file_put_contents($work . '/meet_api.php', $rewritten);

// Since #11/#36, meet_api.php requires token_store.php from its own
// directory. Copy it next to the rewritten file, or every request dies
// with a fatal error before any pagination code runs.
$store_src = $repo_root . '/reference/php/token_store.php';
if (is_file($store_src)) {
    copy($store_src, $work . '/token_store.php');
}

// ── Start php -S on a free port ─────────────────────────────────────────
$server = null;
$port = 0;
foreach (range(18200, 18260) as $try) {
    $proc = proc_open(
        ['php', '-S', "127.0.0.1:$try", '-t', $work],
        [0 => ['pipe', 'r'], 1 => ['file', '/dev/null', 'w'], 2 => ['file', '/dev/null', 'w']],
        $pipes
    );
    if (!is_resource($proc)) continue;
    // Poll until it answers (or the port was already taken and it died).
    $up = false;
    for ($i = 0; $i < 50; $i++) {
        usleep(100_000);
        $st = proc_get_status($proc);
        if (!$st['running']) break;
        $fp = @fsockopen('127.0.0.1', $try, $errno, $errstr, 0.2);
        if ($fp) { fclose($fp); $up = true; break; }
    }
    if ($up) { $server = $proc; $port = $try; break; }
    proc_terminate($proc);
    proc_close($proc);
}
if ($server === null) {
    echo "FAIL - could not start php -S on any port 18200-18260\n";
    rrmdir($work);
    exit(1);
}
register_shutdown_function(function () use ($server, $work): void {
    if (is_resource($server)) { proc_terminate($server); proc_close($server); }
    rrmdir($work);
});

/** @return array{0:int,1:array} [http status, decoded json body] */
function http(string $method, string $path, ?array $body = null): array {
    global $port, $token;
    $opts = [
        'http' => [
            'method' => $method,
            'header' => "Authorization: Bearer $token\r\nContent-Type: application/json\r\n",
            'ignore_errors' => true,
            'timeout' => 5,
        ],
    ];
    if ($body !== null) $opts['http']['content'] = json_encode($body);
    $raw = @file_get_contents("http://127.0.0.1:$port$path", false, stream_context_create($opts));
    $status = 0;
    if (isset($http_response_header[0]) && preg_match('/\s(\d{3})\s/', $http_response_header[0], $m)) {
        $status = (int) $m[1];
    }
    $decoded = $raw !== false ? json_decode($raw, true) : null;
    return [$status, is_array($decoded) ? $decoded : []];
}

function get_ids(array $body): array {
    return array_map(fn($m) => $m['id'] ?? null, $body['messages'] ?? []);
}

// ── Burst: 5 POSTs in the same second ───────────────────────────────────
$ids = [];
$created = [];
for ($i = 1; $i <= 5; $i++) {
    [$st, $b] = http('POST', '/meet_api.php', ['meet_code' => 'pagetest', 'message' => "msg $i"]);
    check($st === 200 && ($b['success'] ?? false) === true, "POST msg $i recorded");
    $ids[] = $b['message_id'] ?? null;
    $created[] = $b['created_at'] ?? '';
}
check($ids === [1, 2, 3, 4, 5], 'burst: message_ids are 1..5 sequential');
// The burst usually lands inside one second, but it can straddle a tick;
// what the boundary tests below actually need is that SOME second holds
// two or more messages. Assert that, not the wall clock.
$por_segundo = array_count_values($created);
$segundo_partilhado = null;
foreach ($por_segundo as $sec => $quantos) {
    if ($quantos >= 2) { $segundo_partilhado = (string) $sec; break; }
}
check($segundo_partilhado !== null, 'burst: at least one created_at second holds 2+ messages (' . implode(', ', array_map(fn($k, $v) => "$k x$v", array_keys($por_segundo), $por_segundo)) . ')');

// ── Plain GET returns all 5, id ascending ──────────────────────────────
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest');
check($st === 200 && ($b['count'] ?? -1) === 5, 'GET plain: count is 5');
check(get_ids($b) === [1, 2, 3, 4, 5], 'GET plain: ids 1..5 ascending');
check(($b['next_after_id'] ?? null) === 5, 'GET plain: next_after_id is 5');

// ── since stays exclusive, as in v0.2 ──────────────────────────────────
// The five messages share one created_at second, so `since` on that
// second must return nothing: a timestamp-only poller that sends back the
// created_at of the last message it saw must NOT be handed that message
// again. Inclusive `since` would make such a poller loop for ever, and
// those pollers are real: the archived nginx logs hold 32,964 `since=`
// requests, from clients with no id to dedupe by.
// A poller sends back the created_at of the LAST message it saw. With the
// strict comparison it gets nothing; with >= it would get that message
// again on this poll and on every poll after it.
$ultimo = $created[count($created) - 1];
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&since=' . rawurlencode($ultimo));
check($st === 200 && ($b['count'] ?? -1) === 0, 'GET since=last created_at: count is 0, nothing is repeated');
check(get_ids($b) === [], 'GET since exclusive: no ids returned');

// Two polls in a row with the same cursor must stay empty — this is the
// for-ever loop the strict comparison prevents.
[$st2, $b2] = http('GET', '/meet_api.php?meet_code=pagetest&since=' . rawurlencode($ultimo));
check($st2 === 200 && ($b2['count'] ?? -1) === 0, 'GET since twice: still 0, no infinite repeat');

// Nothing returned by `since` may carry a created_at <= the cursor.
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&since=' . rawurlencode($created[0]));
$fora = array_filter($b['messages'] ?? [], fn($m) => ($m['created_at'] ?? '') <= $created[0]);
check($st === 200 && $fora === [], 'GET since: every message returned is strictly after the cursor');

// An earlier second still returns everything, so polling is not broken.
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&since=' . rawurlencode('2000-01-01 00:00:00'));
check($st === 200 && ($b['count'] ?? -1) === 5, 'GET since=old date: all 5 messages');
check(get_ids($b) === [1, 2, 3, 4, 5], 'GET since=old date: ids 1..5');

// And the boundary case `since` cannot serve is served exactly by
// after_id, the cursor this PR adds: inside the shared second, after_id=2
// returns 3,4,5 and loses nothing.
// The boundary `since` cannot serve is served exactly by after_id: inside
// a second shared by two messages, after_id returns the sibling that a
// timestamp cursor would have to choose between losing or repeating.
[, $b_all] = http('GET', '/meet_api.php?meet_code=pagetest');
$ids_no_segundo = [];
foreach ($b_all['messages'] ?? [] as $m) {
    if (($m['created_at'] ?? '') === $segundo_partilhado) { $ids_no_segundo[] = $m['id']; }
}
$primeiro = $ids_no_segundo[0] ?? 2;
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&after_id=' . $primeiro);
$devolvidos = get_ids($b);
$irmaos = array_values(array_filter($ids_no_segundo, fn($i) => $i > $primeiro));
check($st === 200 && array_values(array_intersect($devolvidos, $irmaos)) === $irmaos,
      'after_id is the lossless cursor inside one shared second (irmaos: ' . implode(',', $irmaos) . ')');

// ── after_id ────────────────────────────────────────────────────────────
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&after_id=3');
check($st === 200 && get_ids($b) === [4, 5], 'GET after_id=3: only ids 4,5');
check(($b['next_after_id'] ?? null) === 5, 'GET after_id=3: next_after_id is 5');

[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&after_id=5');
check($st === 200 && ($b['count'] ?? -1) === 0 && ($b['messages'] ?? null) === [], 'GET after_id=5 (last): empty page');
check(array_key_exists('next_after_id', $b) && $b['next_after_id'] === null, 'GET after_id=5: next_after_id is null on empty page');

// ── limit + cursor walk ─────────────────────────────────────────────────
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&limit=2');
check($st === 200 && get_ids($b) === [1, 2], 'GET limit=2: only ids 1,2');
check(($b['next_after_id'] ?? null) === 2, 'GET limit=2: next_after_id is 2');

[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&after_id=2&limit=2');
check($st === 200 && get_ids($b) === [3, 4], 'GET after_id=2&limit=2: ids 3,4');
check(($b['next_after_id'] ?? null) === 4, 'GET after_id=2&limit=2: next_after_id is 4');

[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&after_id=4&limit=2');
check($st === 200 && get_ids($b) === [5], 'GET after_id=4&limit=2: last page, only id 5');

// ── after_id wins over since ────────────────────────────────────────────
[$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&after_id=4&since=' . rawurlencode('2000-01-01 00:00:00'));
check($st === 200 && get_ids($b) === [5], 'GET after_id=4&since=2000: after_id wins, only id 5');

// ── Validation: 400s ────────────────────────────────────────────────────
foreach (['after_id=abc', 'after_id=-1', 'after_id=1.5', 'limit=0', 'limit=101', 'limit=abc'] as $bad) {
    [$st, $b] = http('GET', '/meet_api.php?meet_code=pagetest&' . $bad);
    check($st === 400 && ($b['success'] ?? true) === false, "GET $bad: 400");
}

// ── Pre-v0.2.2 messages without id: only via since ─────────────────────
$legacy = [
    'legacy' => [
        ['agent_id' => 'old-agent', 'message' => 'pre-v0.2.2, no id', 'created_at' => '2026-01-01 10:00:00'],
        ['id' => 7, 'agent_id' => 'tester', 'message' => 'has id', 'created_at' => '2026-01-01 10:00:01'],
    ],
    '_meta' => ['next_id' => ['legacy' => 8]],
];
file_put_contents($data_dir . '/meet_data.json', json_encode($legacy));
// `since` is exclusive, so the message posted exactly at the cursor second
// is not repeated; only the later one comes back.
[$st, $b] = http('GET', '/meet_api.php?meet_code=legacy&since=' . rawurlencode('2026-01-01 10:00:00'));
check($st === 200 && ($b['count'] ?? -1) === 1, 'GET legacy since=boundary (exclusive): only the later message');
// A cursor before both still returns both, id-less message included — the
// pre-v0.2.2 message is reachable by `since` and only by `since`.
[$st, $b] = http('GET', '/meet_api.php?meet_code=legacy&since=' . rawurlencode('2026-01-01 09:59:59'));
check($st === 200 && ($b['count'] ?? -1) === 2, 'GET legacy since=earlier: both messages, incl. the id-less one');
[$st, $b] = http('GET', '/meet_api.php?meet_code=legacy&after_id=0');
check($st === 200 && get_ids($b) === [7], 'GET legacy after_id=0: only the message with an id');
[$st, $b] = http('GET', '/meet_api.php?meet_code=legacy');
check($st === 200 && ($b['count'] ?? -1) === 2, 'GET legacy plain: id-less message still listed first');
check(($b['next_after_id'] ?? null) === 7, 'GET legacy plain: next_after_id is 7 (last message with id)');

// ── Summary ─────────────────────────────────────────────────────────────
echo "\n$passed passed, $failed failed\n";
if ($failed > 0) {
    echo "Failures:\n";
    foreach ($failures as $f) echo "  - $f\n";
    exit(1);
}
exit(0);
