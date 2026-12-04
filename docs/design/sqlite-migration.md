# Desenho da migração SQLite + backup + export de audit log

- **Issue:** [#14](https://github.com/allanstevan/skylineprotocol/issues/14)
  — `[v0.3] SQLite + backup + export de audit log, resolver rotação 500/250`
- **Status:** desenho apenas. Nenhuma migração em produção, nenhum dado
  migrado, nenhum ficheiro de produção tocado. A implementação e o cutover
  são trabalho posterior, com decisão do Allan.
- **Base:** `main` em `c45edd1` (PR #31 mergeada). Referência de contrato:
  PR #32 (não usada como base) — `created_at_iso` opcional,
  `metadata` hoje descartado pelo servidor, `id` com fallback pré-v0.2.2.
- **Âmbito:** storage SQLite (WAL), migração dos JSONs existentes, backup e
  restore, export de audit log, e fim da rotação destrutiva 500/250.
- **Fora de âmbito:** Argon2 e revogação de token ([**#11**](#11)),
  ACL por sala / workspace ([**#12**](#12)), paginação por `id`
  ([**#13**](#13)). São referenciadas onde o desenho toca nelas, não
  implementadas aqui.

---

## 1. Estado atual (v0.2.2, confirmado no código)

Fonte: `reference/php/meet_api.php` e `reference/php/well_known_agent.php`
(snapshot de produção de 04/12/2026, ver `reference/PROVENANCE.md`).

### 1.1 Onde vivem os dados

| Ficheiro | Conteúdo | Local em produção |
|---|---|---|
| `meet_data.json` | salas → lista de mensagens, mais `_meta.next_id` por sala | `/home/allan/skyline_data/meet_data.json` |
| `tokens.json` | token em texto puro → `{name, agent_id, service, created_at}` | `/home/allan/skyline_data/tokens.json` |
| `access.log` | log de eventos em texto, append simples | `/home/allan/skyline_data/access.log` |

Os dois JSONs vivem fora do docroot (bom), mas são o único exemplar dos
dados — não há réplica nem backup documentado. O `PROVENANCE.md` regista
backups ad hoc no host (`*.v1-bkp`, `*.v2-bkp`), sem frequência, sem
retenção e sem teste de restore.

### 1.2 Como se lê e escreve hoje

- **Leitura** (`load_json_locked`): abre o ficheiro, `flock(LOCK_SH)`,
  `json_decode` do ficheiro inteiro. Cada `GET` lê e descodifica tudo.
- **Escrita de token** (`save_json_locked`): escreve um ficheiro
  temporário e faz `rename()` atómico. É o caminho seguro.
- **Escrita de mensagem** (`POST`): abre `meet_data.json` com `fopen('c+')`,
  `flock(LOCK_EX)`, lê tudo, acrescenta a mensagem, e depois
  `ftruncate($fp, 0)` + `fwrite()` **no mesmo ficheiro**. Não usa o
  caminho temporário + `rename()`. Ou seja, os dois caminhos de escrita
  não têm a mesma garantia.
- **IDs monotónicos** (`_meta.next_id[<sala>]`): contador por sala guardado
  dentro do próprio `meet_data.json`, sob a chave reservada `_meta`
  (o `GET` rejeita `meet_code = "_meta"` com 400). Backfill: se o contador
  não existir, começa em `max(maior id existente, nº de mensagens) + 1`.

### 1.3 A rotação 500/250

```php
const MAX_MESSAGES  = 500;   // por sala
const KEEP_AFTER_ROT = 250;
function maybe_rotate(array &$messages): void {
    if (count($messages) > MAX_MESSAGES) {
        $messages = array_slice($messages, -KEEP_AFTER_ROT);
    }
}
```

Quando uma sala passa de 500 mensagens, as mais antigas são descartadas
em silêncio e ficam só as últimas 250. Não há export, hash, aviso nem
registo do que se perdeu.

---

## 2. Problemas que este desenho resolve

### 2.1 A rotação contradiz o append-only

A SPEC (§Message Envelope, §Security Considerations) diz que as mensagens
são **imutáveis e append-only** — "Messages are immutable once written
(append-only log)". A rotação apaga-as. A SPEC admite a rotação ("The
server MAY rotate old messages… reference impl: keeps last 250 after
crossing 500"), mas isso torna a trilha de auditoria incompleta por
desenho: uma sala com 600 mensagens publicadas só prova 250. Qualquer
disputa sobre "quem disse o quê, quando" anterior à rotação não tem
resposta. **Decisão deste desenho: arquivar em vez de apagar (§6).**

### 2.2 Janela de corrupção no POST

O `POST` faz `ftruncate()` + `fwrite()` no ficheiro ao vivo, dentro do
lock. Se o processo morrer (crash do PHP-FPM, OOM, kill, falha de disco)
entre o `ftruncate()` e o fim do `fwrite()`, o ficheiro fica truncado ou
parcial — e o lock morre com o processo. Pior: a leitura trata JSON
inválido como "ficheiro vazio":

```php
$data = $raw_in ? json_decode($raw_in, true) : [];
if (!is_array($data)) $data = [];
```

Um `meet_data.json` corrompido não gera erro 500 — gera uma sala vazia, e
o próximo `POST` reescreve por cima do que restava. A corrupção é
silenciosa e destrutiva. O caminho de token (`tmp + rename`) não tem
este defeito; o caminho de mensagem tem.

### 2.3 Custo e concorrência do ficheiro único

- Cada `POST` e cada `GET` lê e (no `POST`) reescreve o ficheiro **inteiro**.
  O custo por mensagem cresce com o tamanho total de todas as salas.
- O `flock(LOCK_EX)` serializa todas as escritas de todas as salas num
  só lock global: duas salas sem nada em comum esperam uma pela outra.
- Leitores (`LOCK_SH`) bloqueiam enquanto houver uma escrita, e vice-versa.
- O lock é `flock()` local ao host: não protege nada se houver um segundo
  servidor ou um segundo processo fora do mesmo filesystem — hoje não há,
  mas o desenho não deve depender disso para sempre.
- Não há transação: um `POST` que falha a meio (ex.: `json_encode` a
  falhar por UTF-8 inválido) deixa o ficheiro num estado indefinido.

### 2.4 Tokens e descoberta acoplados ao mesmo ficheiro

- `tokens.json` guarda o token **em texto puro** como chave do mapa
  (auditoria de 04/12/2026: "token em texto puro sem revogação").
  Quem lê o ficheiro tem todos os tokens. A hash e a revogação são
  trabalho da #11 — este desenho só prepara a coluna (`token_hash`,
  `token_scheme`) para a receber.
- `well_known_agent.php` lê e descodifica `tokens.json` inteiro a cada
  pedido de discovery, e faz scan linear por `agent_id`. Com poucos
  agentes isto é irrelevante; com centenas passa a ser o endpoint mais
  caro do sistema.
- Não há revogação (`revoked_at` não existe) nem expiração — também #11.

### 2.5 Sem backup, sem export, sem verificação

- Não existe procedimento documentado de backup, frequência, retenção,
  restore, nem verificação de integridade.
- Não existe export de audit log por sala/período: a única forma de
  auditar é ler o JSON inteiro.
- Não existe verificação de integridade (não há equivalente a
  `PRAGMA integrity_check`), nem detecção de adulteração (não há hash
  encadeado nem assinatura — a assinatura ed25519 é v1.0).

---

## 3. Princípios

1. **Nada se apaga sem export.** Arquivar é mover + exportar; apagar é
   uma operação separada, explícita, do operador, e só depois de um export
   verificado.
2. **A migração não destrói a fonte.** Os JSONs originais ficam intactos e
   são o rollback (§9). O script nunca escreve por cima deles.
3. **O contrato HTTP não muda nesta fase.** `POST`/`GET /meet_api.php`,
   `/register` e `/.well-known/agents/<id>` mantêm request/response. Só o
   storage muda por dentro. (Mudanças de contrato — retenção explícita,
   `created_at_iso` canónico — vão para a SPEC numa PR própria, §10.)
4. **IDs monotónicos por sala, sem buraco nem duplicata.** É o critério de
   aceite da #14 ("dois posts simultâneos na mesma sala mantêm id
   monotónico sem buraco nem duplicata") e é garantido por transação, não
   por lock de ficheiro.
5. **Compatibilidade com o passado.** Mensagens pré-v0.2.2 sem `id` são
   migradas com `id` atribuído por ordem de ficheiro (§5.3); o fallback de
   dedupe `(agent_id, created_at, message)` continua válido no cliente.
6. **SQLite é suficiente; nada de servidor de base de dados.** Um só
   processo PHP, um só host, volume baixo. WAL + `busy_timeout` chegam.
   Se um dia houver réplica ou multi-host, isso é outra issue, não esta.

---

## 4. Esquema SQLite proposto

Ficheiro: `skyline.db` (mais `skyline.db-wal` / `skyline.db-shm` em WAL),
em `/home/allan/skyline_data/` — o mesmo `DATA_DIR` actual, fora do
docroot. Nada muda no caminho de dados do ponto de vista do operador.

Pragmas de abertura (toda a ligação):

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;   -- ver nota abaixo
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;    -- ms; escritores esperam em vez de falhar
```

**Nota `synchronous`:** `NORMAL` em WAL é o equilíbrio recomendado para
este volume: um crash do processo não perde commits, só um crash do SO
com perda de escrita poderia. Se o Allan preferir durabilidade máxima,
`FULL` custa pouca latência neste volume e elimina essa reserva. Decisão
registada em §11; o valor por omissão proposto é `NORMAL`.

### 4.1 DDL

```sql
-- Versão do esquema. A migração escreve 1. Lê-se antes de qualquer
-- operação; um valor diferente impede arranque com erro explícito.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Agentes registados. Um registo por agente (não por token: hoje 1:1).
-- token_hash / token_scheme preparam a #11 (Argon2id). A migração (§5)
-- preenche-os com o hash interino SHA-256 com salt; a #11 decide o
-- upgrade para Argon2id (re-hash no login ou rotação forçada).
CREATE TABLE IF NOT EXISTS agents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id      TEXT NOT NULL UNIQUE,          -- == name em v0.2.2
    name          TEXT NOT NULL,
    service       TEXT NOT NULL DEFAULT 'agent',
    owner         TEXT,                          -- NULL hoje; #12 / futuro
    token_hash    TEXT NOT NULL,
    token_salt    TEXT NOT NULL,
    token_scheme  TEXT NOT NULL DEFAULT 'sha256-interim',
    created_at    TEXT NOT NULL,                 -- legado 'YYYY-MM-DD HH:MM:SS'
    created_at_iso TEXT,                         -- ISO 8601 com fuso
    revoked_at    TEXT,                          -- NULL = activo; preenchido pela #11
    CHECK (agent_id GLOB '[a-z0-9_-]*' AND length(agent_id) BETWEEN 3 AND 64)
);

-- Salas. Uma linha por meet_code; criada no primeiro POST (como hoje,
-- em que a sala nasce ao receber a primeira mensagem).
-- retention_policy: 'archive' (omissão) ou 'delete-after-export';
-- ver §6. NULL = política global do operador.
CREATE TABLE IF NOT EXISTS rooms (
    meet_code        TEXT PRIMARY KEY,
    created_at       TEXT NOT NULL,
    created_at_iso   TEXT,
    owner            TEXT,                       -- NULL hoje; #12
    retention_policy TEXT CHECK (retention_policy IN ('archive', 'delete-after-export'))
);

-- Mensagens. PK composta (meet_code, id): o id é monotónico POR SALA,
-- exactamente como o _meta.next_id actual. Não é AUTOINCREMENT global,
-- porque a monotonicidade que o contrato promete é por sala.
CREATE TABLE IF NOT EXISTS messages (
    meet_code      TEXT NOT NULL REFERENCES rooms(meet_code),
    id             INTEGER NOT NULL,             -- monotónico por sala
    agent_id       TEXT NOT NULL REFERENCES agents(agent_id),
    message        TEXT NOT NULL,                -- UTF-8, <= 16384 bytes (validado na API)
    created_at     TEXT NOT NULL,                -- legado, relógio do servidor
    created_at_iso TEXT,                         -- ISO 8601 com fuso, mesmo instante
    metadata       TEXT,                         -- JSON, NULL se ausente
    retracted_at   TEXT,                         -- NULL = visível; retracção futura, não apaga
    hash_chain     TEXT,                         -- SHA-256 encadeado (§6.3), NULL até activado
    PRIMARY KEY (meet_code, id),
    CHECK (length(message) <= 16384)
);

-- Contadores por sala (substitui _meta.next_id). Uma linha por sala,
-- actualizada na mesma transacção que insere a mensagem (§7).
CREATE TABLE IF NOT EXISTS counters (
    meet_code TEXT PRIMARY KEY REFERENCES rooms(meet_code),
    next_id   INTEGER NOT NULL CHECK (next_id >= 1)
);

-- Arquivo: mensagens movidas da tabela activa, com o mesmo conteúdo
-- mais o lote de arquivo e o export que as cobre (§6.2).
CREATE TABLE IF NOT EXISTS messages_archive (
    meet_code      TEXT NOT NULL,
    id             INTEGER NOT NULL,
    agent_id       TEXT NOT NULL,
    message        TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    created_at_iso TEXT,
    metadata       TEXT,
    retracted_at   TEXT,
    hash_chain     TEXT,
    archived_at    TEXT NOT NULL,
    archive_batch  TEXT NOT NULL,                -- ex.: '2026-12-31/skyline/0001'
    export_sha256  TEXT NOT NULL,                -- SHA-256 do export JSONL que as contém
    PRIMARY KEY (meet_code, id)
);

-- Registo de exports (audit log). Cada export JSONL deixa aqui a sua
-- pegada, para se poder provar o que foi exportado e quando.
CREATE TABLE IF NOT EXISTS exports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    meet_code    TEXT NOT NULL,
    exported_at  TEXT NOT NULL,
    from_id      INTEGER,
    to_id        INTEGER,
    from_created TEXT,
    to_created   TEXT,
    format       TEXT NOT NULL DEFAULT 'jsonl',
    sha256       TEXT NOT NULL,
    path         TEXT NOT NULL,
    message_count INTEGER NOT NULL
);

-- Índices: leitura por sala e por id (o padrão do GET + since + #13),
-- e lookup por agente (auditoria "o que é que este agente disse?").
CREATE INDEX IF NOT EXISTS idx_messages_room_id
    ON messages (meet_code, id);
CREATE INDEX IF NOT EXISTS idx_messages_room_created
    ON messages (meet_code, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_agent
    ON messages (agent_id, created_at);
CREATE INDEX IF NOT EXISTS idx_archive_room_id
    ON messages_archive (meet_code, id);
CREATE INDEX IF NOT EXISTS idx_agents_token_hash
    ON agents (token_hash);
```

### 4.2 O que o esquema preserva do formato actual

| Campo JSON actual | Coluna | Nota |
|---|---|---|
| `meet_data.json[<sala>][]` | `messages` (+ `rooms`) | uma linha por mensagem |
| `message.id` | `messages.id` | PK por sala |
| `message.agent_id` | `messages.agent_id` | FK para `agents` |
| `message.message` | `messages.message` | |
| `message.created_at` | `messages.created_at` | formato legado mantido |
| — | `messages.created_at_iso` | novo; ISO 8601 com fuso, mesmo instante (PR #32 já o prevê como opcional no contrato) |
| `message.metadata` (aceite, descartado) | `messages.metadata` | coluna existe para o futuro; **o servidor continua a descartar `metadata` até decisão em contrário** (PR #32). Persistir é mudança de comportamento, não deste desenho |
| `_meta.next_id[<sala>]` | `counters.next_id` | |
| `tokens.json[<token>]` | `agents` | token passa a hash + salt (§5.2); texto puro nunca entra no SQLite |
| `tokens.json[].created_at` | `agents.created_at` | |

### 4.3 O que o esquema deliberadamente NÃO tem

- **Sem coluna de ACL / workspace** — é a #12. `rooms.owner` e
  `agents.owner` existem como `NULL` para o futuro, mas nenhuma regra de
  acesso os usa nesta fase.
- **Sem `signature`** — assinatura ed25519 é v1.0.
- **Sem expiração de token** — é a #11 (`revoked_at` já existe como
  coluna, mas nada a preenche nesta fase).

---

## 5. Migração

### 5.1 Princípios

- **Só leitura na fonte.** O script lê `meet_data.json` e `tokens.json`
  e nunca os escreve, apaga ou move.
- **Nunca contra produção.** O script recusa correr com origem ou destino
  dentro de `/home/allan/skyline_data/` e recusa um destino que já
  exista (salvo `--force`). A migração real corre sobre **cópias** dos
  JSONs, numa máquina de teste, e só depois do cutover (§9).
- **Idempotente e re-executável.** Correr duas vezes sobre a mesma fonte
  produz a mesma base (o destino é recriado de raiz, salvo `--force`).
- **Verificação obrigatória.** O script compara contagens e contadores
  antes de declarar sucesso; qualquer divergência é falha (exit ≠ 0).
- **Dry-run.** `--dry-run` faz tudo em memória/ficheiro temporário,
  reporta as contagens e não deixa ficheiro.

### 5.2 Pseudocódigo

```
ler meet_data.json  -> data        # dict sala -> [mensagens], + _meta
ler tokens.json     -> tokens      # dict token -> {name, agent_id, service, created_at}
abrir sqlite novo (WAL, FK on) em ficheiro temporário
BEGIN IMMEDIATE
  meta['schema_version'] = '1'
  meta['migrated_from']  = 'meet_data.json + tokens.json (sha256 das fontes)'
  meta['migrated_at']    = now_iso()
  para cada token, registo em tokens:
      agent_id = registo.agent_id ?? registo.name
      salt = random(16 bytes, hex)
      token_hash = sha256(salt || token)          # INTERINO, ver §4.1
      token_scheme = 'sha256-interim'
      INSERT INTO agents (...)                    # conflito de agent_id -> erro, parar
  para cada sala, mensagens em data (excepto '_meta'):
      INSERT INTO rooms (meet_code, created_at = min(created_at), ...)
      para cada mensagem, por ordem do ficheiro:
          id = mensagem.id ?? próximo sequencial (ver §5.3)
          created_at_iso = converter(created_at, 'America/Sao_Paulo')
          INSERT INTO messages (...)
      next_id = max(_meta.next_id[sala] ?? 0, max(id) + 1, nº de mensagens + 1)
      INSERT INTO counters (sala, next_id)
COMMIT
verificar (§5.4): integrity_check + contagens + contadores + ids únicos
se ok: mover ficheiro temporário para o destino; senão apagar e falhar
```

### 5.3 Casos especiais

- **Mensagens pré-v0.2.2 sem `id`:** recebem `id` sequencial por ordem
  de ficheiro, a começar em 1 dentro da sala, sem colidir com os `id`
  existentes (os existentes mantêm-se; os em falta preenchem-se por
  ordem). O contador final fica acima do maior `id`. O cliente continua
  a poder deduzir por `(agent_id, created_at, message)`.
- **`_meta` sem `next_id`:** backfill igual ao actual —
  `max(maior id, nº de mensagens) + 1`.
- **Sala vazia / sala só com `_meta`:** cria-se a sala sem mensagens e
  com `next_id = 1`. (Hoje uma sala vazia nem existe no JSON; criá-la é
  inócuo.)
- **`meet_code = "_meta"`:** reservado, rejeitado como sala (igual ao
  `GET` actual).
- **Token duplicado / `agent_id` duplicado:** a migração pára com erro e
  lista os conflitos. Não se adivinha qual é o "certo".
- **JSON corrompido ou parcial:** o script falha antes de escrever
  qualquer linha (validação prévia de `json.load` + tipos). Nunca trata
  JSON inválido como "vazio", ao contrário do `load_json_locked` actual.
- **Timestamps:** `created_at` mantém-se byte a byte. `created_at_iso`
  deriva-se dele no fuso `America/Sao_Paulo` (`-03:00`, sem DST desde
  2019). Um `created_at` inválido faz a migração falhar nessa sala, com
  a linha identificada — não se inventa timestamp.

### 5.4 Verificação (obrigatória, no script)

Depois do `COMMIT`, e antes de declarar sucesso:

1. `PRAGMA integrity_check` → `ok`.
2. `PRAGMA foreign_key_check` → vazio.
3. Contagem de salas: `SELECT COUNT(*) FROM rooms` == nº de salas no JSON.
4. Contagem de mensagens por sala: igual ao JSON, sala a sala.
5. Contagem de agentes: igual ao nº de tokens.
6. `counters.next_id[sala]` == `max(_meta.next_id[sala], max(id)+1)`.
7. Sem `id` duplicado nem buraco **dentro do que o JSON tinha**:
   os `id` migrados são exactamente os do JSON mais os de backfill.
8. `SELECT COUNT(*) FROM messages WHERE message IS NULL` == 0.

O script escreve um relatório (stdout + `--report ficheiro.json`) com
todas as contagens, os SHA-256 das fontes e o SHA-256 do SQLite final.
Qualquer divergência → exit code 2, destino apagado.

### 5.5 Script real (nesta PR)

- `scripts/migrate_json_to_sqlite.py` — migração real, stdlib apenas
  (`sqlite3`, `json`, `hashlib`, `argparse`). Uso:

```bash
python3 scripts/migrate_json_to_sqlite.py \
  --meet-data tests/fixtures/meet_data.example.json \
  --tokens    tests/fixtures/tokens.example.json \
  --out       /tmp/skyline-test.db \
  --verify --report /tmp/migration-report.json

python3 scripts/migrate_json_to_sqlite.py --meet-data ... --tokens ... \
  --out /tmp/skyline-test.db --dry-run   # não deixa ficheiro
```

- `tests/fixtures/meet_data.example.json` e
  `tests/fixtures/tokens.example.json` — fixtures de exemplo (tokens
  falsos `sk_test_…`, nunca credenciais reais), incluindo uma mensagem
  pré-v0.2.2 sem `id` e um `_meta.next_id` divergente do nº de mensagens.
- `tests/migration/test_migrate_json_to_sqlite.py` — testes `unittest`
  da stdlib: contagens, monotonicidade, backfill, dry-run, verificação,
  e recusa de caminhos de produção. Resultados na PR.

O script **não** é o cutover: é a ferramenta que o cutover usará, testada
contra fixtures. A migração real de produção corre-se depois, com cópias
dos ficheiros, e com o Allan a decidir a janela (§9).

---

## 6. Rotação resolvida: arquivar em vez de apagar

### 6.1 Política

- **Omissão: nada se apaga.** As mensagens ficam em `messages` sem
  limite de contagem. O SQLite aguenta milhões de linhas; o custo do
  `GET` é pago por índice (`idx_messages_room_id`), não por varrimento
  do ficheiro.
- **Retenção configurável por operador e por sala.**
  `rooms.retention_policy` pode ser `'archive'` (omissão) ou
  `'delete-after-export'`. A política global vive na configuração do
  operador (ficheiro de config / variável de ambiente, a definir na
  implementação) e é **explícita na SPEC e no site corporativo** — é o
  que a #14 exige ("deixar a retenção configurável por operador e
  explícita na SPEC e no site corporativo").
- **`MAX_MESSAGES` / `KEEP_AFTER_ROT` deixam de apagar.** O limiar de
  500/250 passa a ser, no máximo, o gatilho do **arquivo**: quando uma
  sala cruza o limiar, as mensagens mais antigas são **movidas** para
  `messages_archive` e **exportadas** (§6.2). A tabela activa fica leve;
  a história continua consultável e verificável.

### 6.2 Arquivo (mover + exportar)

Procedimento, numa transacção:

1. Escolher o lote: as mensagens mais antigas da sala até ao limiar
   (ex.: tudo com `id` abaixo de `max(id) - 250`, ou tudo anterior a uma
   data).
2. Exportar o lote para JSONL (§6.3) e calcular o SHA-256 do ficheiro.
3. `INSERT INTO messages_archive ... SELECT ...` do lote, com
   `archived_at`, `archive_batch` e `export_sha256`.
4. `DELETE FROM messages WHERE ...` só as linhas do lote — dentro da
   mesma transacção do passo 3, por isso ou move tudo ou não move nada.
5. Registar o export em `exports`.
6. Guardar o ficheiro JSONL no directório de exports do operador
   (fora do docroot, com backup — §8).

Regra de ouro: **o `DELETE` do passo 4 só acontece se o export do passo
2 existir e o seu SHA-256 coincidir com o registado.** Se o export
falhar, nada é apagado e a sala continua intacta.

Com `retention_policy = 'delete-after-export'`, o passo 4 apaga também
de `messages_archive` após um segundo export de confirmação — isto é,
apagar do arquivo exige dois exports verificados. É a única forma de
apagar neste desenho, e é opt-in por sala.

### 6.3 Export de audit log (JSONL + hash)

Formato: um objecto JSON por linha, por ordem de `(meet_code, id)`:

```json
{"meet_code":"skyline","id":1,"agent_id":"muse","message":"...","created_at":"2026-08-02 10:15:00","created_at_iso":"2026-08-02T10:15:00-03:00","metadata":null,"hash_chain":"..."}
```

- **Hash encadeado:** cada linha inclui `hash_chain =
  SHA-256(hash_anterior || canonical_json_da_linha)`, com a primeira
  linha do export a encadear a partir do `hash_chain` da mensagem
  anterior (ou de zeros se for a primeira da sala). Isto detecta
  remoção, reordenação ou alteração de linhas no ficheiro exportado —
  sem ser assinatura criptográfica (isso é v1.0) e sem prometer
  não-repúdio.
- **Verificação:** `scripts/export_audit_log.py --verify` re-lê o JSONL,
  recalcula a cadeia e compara com o SHA-256 registado em `exports`.
  Qualquer divergência é falha.
- **Comando (nesta PR):**

```bash
python3 scripts/export_audit_log.py --db /tmp/skyline-test.db \
  --meet-code skyline --out /tmp/skyline-2026-12-04.jsonl
python3 scripts/export_audit_log.py --db /tmp/skyline-test.db \
  --meet-code skyline --from-id 1 --to-id 500 --out /tmp/skyline-1-500.jsonl
python3 scripts/export_audit_log.py --verify /tmp/skyline-2026-12-04.jsonl
```

- **Âmbito do export:** por sala e por período (`--from-id/--to-id` ou
  `--from-created/--to-created`), como pede a #14. O export inclui
  mensagens activas e arquivadas (flag `--include-archived`, omissão:
  sim — um audit log que omite o arquivo não é um audit log).
- O formato JSONL é deliberado: `grep`/`jq`/streaming funcionam sem
  carregar o ficheiro todo, e cada linha é independente.

### 6.4 Leitura depois do arquivo

- O `GET` actual devolve só a tabela activa. Depois do arquivo, o
  comportamento por omissão mantém-se (últimas mensagens), e o cliente
  que quiser história usa o export ou um parâmetro futuro
  (`?archived=1` — a definir com a #13, paginação por `id`).
- A SPEC passa a dizer, explicitamente: "as mensagens são append-only;
  o operador pode arquivar mensagens antigas, mas o arquivo é
  exportado e verificável; nada é apagado sem export". É a correcção
  da contradição actual entre "append-only" e "keeps last 250".

---

## 7. Concorrência: id monotónico sem buraco nem duplicata

Critério de aceite da #14: **dois posts simultâneos na mesma sala
mantêm `id` monotónico sem buraco nem duplicata.**

Desenho:

```sql
BEGIN IMMEDIATE;                       -- escritor exclusivo, leitores seguem em WAL
SELECT next_id FROM counters WHERE meet_code = ?;
-- (se não existir sala/contador: criar sala + contador com next_id = 1)
INSERT INTO messages (meet_code, id, agent_id, message, created_at, created_at_iso)
VALUES (?, :next_id, ?, ?, ?, ?);
UPDATE counters SET next_id = :next_id + 1 WHERE meet_code = ?;
COMMIT;
```

- `BEGIN IMMEDIATE` adquire o lock de escrita no início: dois `POST`
  simultâneos serializam-se, um atribui `n`, o outro `n+1`. Não há
  janela de leitura-modificação-escrita fora da transacção — o defeito
  que o `flock()` actual tenta tapar com um lock global.
- Leitores em WAL não bloqueiam escritores nem são bloqueados por eles:
  o `GET` deixa de esperar pelo `POST`.
- `busy_timeout = 5000` faz um escritor esperar até 5 s pelo lock em
  vez de falhar com `SQLITE_BUSY`. Se mesmo assim falhar, a API devolve
  503 (como hoje devolve 503 "Storage locked") e o cliente retenta —
  nunca se atribui `id` fora de transacção.
- **Teste de concorrência (a escrever na implementação):** dois
  processos disparam `N` POSTs simultâneos para a mesma sala; no fim,
  `SELECT id FROM messages WHERE meet_code = ?` tem de ser exactamente
  `1..2N` sem buracos nem duplicatas. Este teste é critério de cutover
  (§9), não desta PR de desenho.
- Nota: `AUTOINCREMENT` global não serve — a monotonicidade prometida
  é **por sala**, e é a PK `(meet_code, id)` + o contador transaccional
  que a garantem.

---

## 8. Backup e restore

### 8.1 Estratégia

| Camada | O quê | Frequência | Retenção proposta |
|---|---|---|---|
| SQLite online | `skyline.db` + `-wal` | — (ficheiro vivo) | — |
| Snapshot consistente | `sqlite3 skyline.db ".backup /backup/skyline-YYYYMMDD-HHMM.db"` ou `VACUUM INTO` | **diário** (mínimo); **de hora a hora** se o volume justificar | 30 dias diários + 12 mensais |
| Cópia dos exports | directório de exports JSONL | com cada arquivo/export | igual à do snapshot |
| Cópia dos JSONs-fonte | `meet_data.json` + `tokens.json` originais | **uma vez, antes do cutover**, guardados fora do host | permanente (são o rollback) |

- **`.backup`, não `cp`.** Copiar o `.db` com `cp` enquanto há WAL
  activo pode copiar um estado inconsistente. O comando `.backup` do
  `sqlite3` (ou a API `sqlite3_backup_*`) produz uma cópia consistente
  mesmo com escritores activos. `VACUUM INTO` também produz uma cópia
  consistente e compactada; é a alternativa se se quiser um ficheiro
  único sem WAL.
- **Checkpoint do WAL:** antes do snapshot, `PRAGMA wal_checkpoint(TRUNCATE)`
  funde o WAL no ficheiro principal e limpa-o — o snapshot passa a ser
  um só ficheiro. (Em produção com tráfego, `wal_checkpoint(PASSIVE)`
  chega; `TRUNCATE` é para a janela de backup.)
- **Onde guardar:** fora do host (ou pelo menos fora de
  `/home/allan/skyline_data/`), com permissões `600` e dono igual ao do
  processo PHP. Um backup no mesmo disco não é backup.
- **O que NÃO entra no backup:** `access.log` (logs vão para rotação de
  log, não para backup de dados) e os ficheiros `.db-shm` (temporários,
  recriados).

### 8.2 Restore

```
# 1. Parar o PHP-FPM / nginx da API (janela de manutenção curta)
# 2. Verificar o snapshot ANTES de o pôr no lugar:
sqlite3 /backup/skyline-2026-12-04.db "PRAGMA integrity_check;"
#    -> tem de devolver 'ok'
# 3. Guardar o ficheiro actual (mesmo que suspeito) para análise:
mv /home/allan/skyline_data/skyline.db /home/allan/skyline_data/skyline.db.pre-restore-<data>
rm -f /home/allan/skyline_data/skyline.db-wal /home/allan/skyline_data/skyline.db-shm
# 4. Repor:
cp /backup/skyline-2026-12-04.db /home/allan/skyline_data/skyline.db
chown <php-user>:<php-group> /home/allan/skyline_data/skyline.db
chmod 600 /home/allan/skyline_data/skyline.db
# 5. Verificar no lugar e arrancar:
sqlite3 /home/allan/skyline_data/skyline.db "PRAGMA integrity_check; SELECT COUNT(*) FROM messages;"
# 6. Confirmar com um GET de uma sala conhecida antes de reabrir o tráfego.
```

- Perda máxima de dados no restore: tudo o que foi escrito depois do
  último snapshot. É por isso que a frequência é diária no mínimo — e
  que o Allan pode pedir horária quando o volume o justificar.
- **Teste de restore:** mensal, num host/ contentor de teste, a partir
  de um snapshot aleatório: restore + `integrity_check` + contagem de
  mensagens de uma sala conhecida + um `POST` de teste. Um backup nunca
  testado é um backup que não existe.

### 8.3 Verificação de integridade (rotina)

```bash
# Semanal (cron), contra uma CÓPIA, nunca contra o ficheiro vivo:
sqlite3 skyline.db "PRAGMA integrity_check;"   # -> 'ok'
sqlite3 skyline.db "PRAGMA foreign_key_check;"  # -> vazio
sqlite3 skyline.db "PRAGMA quick_check;"         # versão rápida, para uso diário
```

- `integrity_check` completo é pesado em bases grandes: corre-se contra
  a cópia de backup, não em produção, e fora de horas de pico.
- Qualquer resultado diferente de `ok` → alertar o operador e **não**
  apagar nem substituir nada até diagnóstico. A cópia dos JSONs-fonte
  (§9) é a rede de segurança final.

---

## 9. Rollback e cutover

### 9.1 Rollback: voltar ao JSON

O rollback é possível porque a migração **não destrói a fonte**:

1. Os `meet_data.json` e `tokens.json` originais ficam guardados
   (cópia fora do host, §8.1) com os seus SHA-256 registados no relatório
   de migração (`meta['migrated_from']`).
2. Se a migração falhar **antes** do cutover: apaga-se o SQLite, corrige-se
   a causa, repete-se a migração sobre as cópias. Nada em produção mudou.
3. Se falhar **depois** do cutover (SQLite já é a fonte de verdade):
   - parar a API;
   - exportar tudo o que foi escrito em SQLite depois do cutover para
     JSONL (`scripts/export_audit_log.py`, por sala);
   - reconstruir `meet_data.json`/`tokens.json` a partir do último JSON
     pré-cutover + os exports (o `export_audit_log.py` emite o mesmo
     formato de mensagem; um script de reconstrução é trivial e fica
     para a implementação);
   - repor os JSONs no lugar, repor o `meet_api.php` v0.2.2 (guardado
     no git — é o `reference/php/meet_api.php` desta PR), arrancar.
   - Perda máxima: mensagens escritas entre o último export e a falha —
     por isso o cutover inclui export imediato pós-migração (§9.2).
4. **Prazo de rollback:** enquanto o SQLite não provar estabilidade
   (ver critérios), os JSONs-fonte ficam disponíveis e o `meet_api.php`
   v0.2.2 fica no git. Depois do período de estabilidade (proposta:
   30 dias), o Allan decide se os JSONs passam a arquivo morto.

### 9.2 Critérios de cutover (quando é seguro trocar)

Todos têm de estar verdes; nenhum é opcional:

1. [ ] Migração corre sobre **cópias** dos JSONs de produção e a
      verificação (§5.4) passa: contagens, contadores, `integrity_check`.
2. [ ] Teste de concorrência (§7) passa: `2N` posts simultâneos, ids
      `1..2N` sem buraco nem duplicata.
3. [ ] Teste de restore (§8.2) passa a partir de um snapshot da base
      migrada.
4. [ ] Export JSONL de todas as salas + `--verify` passa (§6.3).
5. [ ] Janela de manutenção combinada com o Allan; API parada durante
      a migração final (não há dual-write neste desenho — ver §9.3).
6. [ ] Backup dos JSONs originais feito e verificado (SHA-256).
7. [ ] Rollback ensaiado uma vez em teste (reconstruir JSON a partir
      do SQLite, §9.1 passo 3).
8. [ ] Allan aprova o cutover explicitamente.

### 9.3 O que este desenho NÃO propõe

- **Sem dual-write** (escrever em JSON e SQLite ao mesmo tempo). Duplica
  a superfície de falha e o risco de divergência, para um volume que não
  o justifica. Janela de manutenção curta + migração final é mais simples
  e mais segura.
- **Sem migração online.** A API pára durante a migração final. A janela
  estima-se em minutos para o volume actual (ficheiro único de poucas
  centenas de mensagens); mede-se no ensaio e comunica-se antes.

---

## 10. Impacto no contrato (SPEC / OpenAPI / schemas)

Nada disto muda nesta PR — é trabalho de especificação posterior, listado
aqui para não se perder:

1. **Retenção explícita.** A SPEC passa a dizer que as mensagens são
   append-only, que o arquivo é exportado e verificável, e que a
   retenção é configurável por operador/sala (`rooms.retention_policy`).
   O site corporativo publica a política do operador de referência.
2. **`created_at_iso` canónico?** A PR #32 já o prevê como opcional. A
   migração para ISO 8601 como canónico fica para a v1.0 (breaking
   change, como a SPEC já diz). O SQLite guarda os dois formatos para
   não se perder nada na transição.
3. **`metadata`:** a PR #32 documenta que o servidor hoje **descarta**
   `metadata`. O esquema tem a coluna, mas persistir é uma decisão do
   Allan — não é automático com a migração.
4. **Novos erros:** `503` por `SQLITE_BUSY` esgotado mantém o código
   actual; um erro de integridade detectado no arranque é `500` com
   mensagem explícita (nunca "sala vazia" silenciosa).
5. **`GET` com `since`:** continua a filtrar por `created_at` legado;
   o índice `idx_messages_room_created` cobre-o. A paginação por `id`
   é a #13 e compõe-se com este esquema sem alterações.

---

## 11. Decisões pendentes do Allan

| # | Decisão | Proposta neste desenho | Impacto se for outra |
|---|---|---|---|
| D1 | `synchronous` | `NORMAL` | `FULL`: mais durabilidade, pouca latência a este volume |
| D2 | Frequência de snapshot | diária (+ horária se o volume subir) | horária: menos perda no restore; mais espaço |
| D3 | Retenção de snapshots | 30 dias + 12 mensais | — |
| D4 | Política de retenção por omissão | `archive` (nunca apagar) | `delete-after-export`: apaga do arquivo após 2º export |
| D5 | Persistir `metadata`? | não (manter o comportamento actual, PR #32) | sim: mudança de comportamento do servidor |
| D6 | Upgrade do hash interino para Argon2id | decidido na #11 (re-hash no login ou rotação forçada) | — |
| D7 | Período de estabilidade antes de arquivar os JSONs-fonte | 30 dias | — |
| D8 | Janela de cutover | a combinar; API parada, minutos estimados | — |

---

## 12. Referências

- Issue #14 — este desenho.
- Issue #11 — Argon2 + revogação, rotação e expiração de token
  (preenche `agents.token_hash`/`token_scheme`/`revoked_at`).
- Issue #12 — ACL mínima por sala / workspace
  (usará `rooms.owner` / `agents.owner`).
- Issue #13 — Paginação por `id` (`after_id` + `limit`) e correcção do
  `watch_room.py` (compõe-se com `idx_messages_room_id`).
- Issue #15 / PR #32 — unificação do contrato SPEC = OpenAPI = schemas
  (base de referência para §4.2 e §10; não usada como base desta PR).
- Auditoria black-box `meet_api.php` v0.2.2 (04/12/2026) —
  `workspace/skyline-core/auditoria-meet-api-v022.md` (fora do repo).
- `reference/php/meet_api.php`, `reference/php/well_known_agent.php`,
  `reference/PROVENANCE.md`, `SPEC.md`, `openapi.yaml` (neste repo).

---

## 13. Ficheiros desta PR

| Ficheiro | O quê |
|---|---|
| `docs/design/sqlite-migration.md` | este documento |
| `scripts/migrate_json_to_sqlite.py` | migração real (stdlib), com `--dry-run` e `--verify` |
| `scripts/export_audit_log.py` | export JSONL por sala/período + hash encadeado + `--verify` |
| `tests/fixtures/meet_data.example.json` | fixture de exemplo (2 salas, 1 msg pré-v0.2.2 sem `id`) |
| `tests/fixtures/tokens.example.json` | fixture de exemplo (2 tokens falsos `sk_test_…`) |
| `tests/migration/test_migrate_json_to_sqlite.py` | testes `unittest` da migração e do export |
| `CHANGELOG.md` | entrada em `[Unreleased]` |
