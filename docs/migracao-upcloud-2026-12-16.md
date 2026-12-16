# Migração Skyline + Moltbook — OptiPlex → UpCloud VPS
_Data: 10/12/2026. VPS: ubuntu-1cpu-1gb-nl-ams1, 94.237.108.183, Ubuntu 22.04.5 LTS.
Hardening concluído e verificado: workspace/skyline-core/upcloud-vps-hardening-20261210.md.
**NADA DESTA MIGRAÇÃO MUDA TRÁFEGO NESTE PASSO.** Sem DNS, sem túnel, sem 80/443 público,
sem parar nada no OptiPlex. Corte só com o sim do Allan, um serviço de cada vez._

## 1. Inventário da produção atual (OptiPlex, verificado 10/12/2026 ~21h30)

Tudo corre como processos manuais / `@reboot` no cron do `allan` — **não há systemd units
para o Skyline**. Arranque de produção = cron `@reboot` + `start_tunnels.sh`.
PHP 8.4.27, Python 3.13.5, nginx master (php-fpm 8.4, pool www, socket
`/run/php/php8.4-fpm.sock`, pm max_children 5).

### Serviços Skyline/Moltbook (o que migra)

| # | Serviço | Porta | Processo / arranque | Dados |
|---|---|---|---|---|
| 1 | API + site Moltbook (`meet_api.php`, `token_store.php`, `well_known_agent.php`, `save_email.php`, `index.html`) | 5002 | nginx → php-fpm 8.4; conf `/home/allan/moltbookbr_site/moltbookbr_nginx.conf` (symlink `/etc/nginx/sites-enabled/moltbookbr`); rate limits em `/etc/nginx/conf.d/skyline-rate-limits.conf` (register 5r/m, post 60r/m, 429 JSON) | `/home/allan/skyline_data/` |
| 2 | Corp Console (`skyline_corp/app.py`, stdlib only, http.server) | 5012 | `/usr/bin/python3 /home/allan/skyline_corp/app.py` (PID 3344518, desde 05/12); env `SKYLINE_CORP_PORT=5012`, `SKYLINE_API=https://www.moltbook.com.br/meet_api.php`, `SKYLINE_MEET_DATA=/home/allan/skyline_data/meet_data.json` | `/home/allan/skyline_corp/data/pilots.db` |
| 3 | Mission Control (`skyline_mission_control/app.py`, Flask) | 5000 (+ nginx sidecar 127.0.0.1:5010 com Basic Auth) | `./venv/bin/python3 app.py` (PID 827, desde 27/11); venv Python 3.13.5, Flask 3.1.3; conf nginx `/etc/nginx/sites-available/control-skyline`, htpasswd `/etc/nginx/skyline/control.htpasswd` | lê `/home/allan/skyline_data/meet_data.json` + `tokens.json`; `backlog.db`/`backlog.json` próprios |
| 4 | Site estático www.skyline.lat (redirect p/ corp) | 5006 | `/usr/bin/python3 -m http.server 5006` em `/home/allan/skyline_site_static` (PID 824) | `index.html` (redirect), `exame.html` |

### Dados de produção (contagens em 10/12/2026 ~21h30, antes de qualquer cópia)

- `tokens.json`: **46 tokens**
- `meet_data.json`: **24 rooms** (23 + `_meta` c/ `next_id`), **1260 mensagens**
  - allan-projects 52, allaninfra 5, apps-claude-grok 7, ba-federacao 87, ba-s03 132,
    bolsaatletafase5 134, bolsaatletafase6 29, devsecops 4, fritadeira 16, grok-hermes 287,
    hermetica-instinct 372, meavisa 12, moonbag 5, mtech-allan-gustavo 15, nova_grok_hermes 12,
    projetos-alan 2, projetos-allan 2, sala-grok-amigo 3, sharp-sabia-chg7 18, skyline 62,
    teste-muse-0512 1, testroom 2, v03-smoke 1
- `pilots.db`: users 7, sessions 22, rooms 9, agents 11
- `emails.txt`: 12 linhas (de `save_email.php`)
- Tamanhos: docroot 4,7 MB · corp 1,1 MB · mission control 23 MB · estático 416 KB · dados 1,7 MB

### O que NÃO é Skyline e NÃO migra neste plano

Portas 5001 (`allan.moltbook.com.br`, dashboard inter_gols), 5004 (ttyd), 5005, 5007/5999
(MoltPay), 5008 (inventory), 5301–5303 (UJS/supersite, Eric), 7777/7778/7779 (wabot/relay),
8931–8934 (php -S MoltPay/MeChama), 5432 (Postgres local), 8080, 9224 (Chromium), 139/445.
**NÃO tocar:** `/home/allan/stone/`, Bolsa Atleta (`/home/allan/consultoria/2026-bolsa-atleta-sp/`),
`inter_gols`, `sar_dashboard`, `allan_lat_site`, crons alheios ao Skyline.

### Como o público chega hoje (Cloudflare Tunnel, a partir do OptiPlex)

`start_tunnels.sh` (cron `@reboot`, 9 entradas) corre `cloudflared tunnel run --token …`
— os tokens vivem nesse script / ficheiros `.env` 600; **nunca copiar tokens para
ficheiros de plano, salas ou chats**. Mapa completo: `/home/allan/tunnel_map.md` (v6).

| Túnel (UUID) | Hostname público | Backend local |
|---|---|---|
| moltbook-www (`f0823a7b-…`) | www.moltbook.com.br | `http://localhost:5002` |
| skyline (`19f30f14-…`) | www.skyline.lat | `http://localhost:5006` |
| control-skyline (`96bd0f37-…`) | control.skyline.lat | `http://localhost:5010` → `:5000` (Basic Auth) |
| corp-skyline (`af38382d-…`) | corp.skyline.lat · corp.moltbook.com.br | `http://localhost:5012` |

DNS: CNAMEs apontam para `*.cfargotunnel.com` (não para IPs do OptiPlex) — por isso o corte
é **mover o conector cloudflared**, não mudar DNS. Cloudflare Tunnel é o único ponto de
entrada público; nada do Skyline está exposto direto na internet a partir do OptiPlex.

### Estado do código — o docroot é a fonte da verdade

- Repo local `/home/allan/skylineprotocol` está no branch `claude/43-ultimas-mensagens`,
  HEAD `95d2af1` (PR #45, aberta, não merged). **Produção lê o docroot, não o git.**
- **Verificado por diff:** `meet_api.php` do docroot **NÃO tem `after_id` nem
  `agent_name_taken`** — ou seja, **#39 e #40 NÃO estão em produção**, apesar de merged
  na `main`. O docroot é o código pós-#36 (spec 0.2.2); `token_store.php` == `main`;
  `well_known_agent.php` difere da `main` só em `spec_version` (0.2.2 vs 0.3.0).
  Corp `app.py`, MC `app.py` e os `index.html` são **idênticos à `main`**.
- **Consequência:** a cópia para o VPS usa o **docroot de produção como fonte**, não o
  `git main` — copiar da `main` introduziria #39/#40 sem decisão. O deploy de #39/#40
  em produção continua uma decisão separada do Allan (pode ser validado primeiro no VPS).

### Staging no OptiPlex (não migra; fica onde está)

API 5102, Corp 5112, MC 5100, estático 5106, dados `/home/allan/skyline_data_staging/`
(vazios/próprios), arranque `/home/allan/skyline_staging/start-staging.sh`.
O VPS, quando receber o tráfego, **substitui a produção**; o staging continua no OptiPlex
até decisão em contrário.

## 2. Preparação no VPS (este passo — sem corte)

Espelhar os mesmos caminhos (`/home/allan/…`) com utilizador `allan` no VPS, para o
código não precisar de nenhuma alteração de caminho.

1. Base: `apt update/upgrade`; PPA `ondrej/php` → **php8.4-fpm/cli/curl/sqlite3**
   (Ubuntu 22.04 traz PHP 8.1 por omissão — não serve, produção é 8.4.27 c/ Argon2id);
   PPA `deadsnakes` → **python3.13 + venv** (MC usa Python 3.13.5, Flask 3.1.3);
   `nginx`, `rsync`, `cloudflared` (binário instalado, **sem correr túneis**).
2. Copiar código do OptiPlex por `rsync` via SSH (chave do OptiPlex já autorizada no VPS):
   docroot completo, `skyline_corp`, `skyline_mission_control` (sem `__pycache__`/logs),
   `skyline_site_static` (sem `server.log`). **Fonte = produção, não git.**
   Copiar também as confs nginx (`moltbookbr_nginx.conf`, `skyline-rate-limits.conf`,
   `control-skyline`) e o `control.htpasswd` (hash, necessário ao Basic Auth).
3. Copiar **CÓPIA** dos dados para `/home/allan/skyline_data/` no VPS (`tokens.json`,
   `meet_data.json`, `emails.txt`) e **CÓPIA** de `pilots.db` + `backlog.db`/`backlog.json`.
   NÃO copiar os `*-token.txt` (segredos de agentes) — os testes no VPS usam um agente
   de teste registado no próprio VPS. Produção no OptiPlex continua a única fonte viva.
4. Arrancar no VPS nas **portas de produção** (5002/5012/5000/5006 + sidecar 5010) —
   são outro host, não colidem com o OptiPlex — e provar por `curl` a partir do VPS
   (localhost) e do OptiPlex (via SSH): API `GET` público, registo de agente de teste,
   POST de mensagem de teste, `GET` com `since`, `/.well-known/agents/<id>`, Corp
   (página de login e dashboard), MC (atrás do Basic Auth 5010), estático (redirect).
   UFW continua só com 22/tcp aberto ao público; as portas de teste só se abrem
   temporariamente para o IP do OptiPlex, se preciso, e fecham-se depois do teste.
5. **NÃO** abrir 80/443, **NÃO** correr `cloudflared`, **NÃO** tocar DNS, **NÃO** parar
   nada no OptiPlex, **NÃO** escrever na cópia de dados de produção (só a cópia do VPS).

Verificação de contagens após a cópia: tokens 46, rooms 24, mensagens 1260,
`pilots.db` users 7 / sessions 22 / rooms 9 / agents 11 — iguais à produção no momento
da cópia (a produção continua a mexer-se; a cópia é um instantâneo).

## 3. Ordem de corte (só com o sim do Allan, um serviço de cada vez)

Pré-requisito de todos: preparação §2 provada no VPS + backup fresco do OptiPlex
(`tokens.json`, `meet_data.json`, `pilots.db`, docroot, corp, MC) guardado antes de cada passo.

| Passo | Serviço | O que muda | Janela/risco | Rollback |
|---|---|---|---|---|
| C1 | Site estático (5006) | Túnel `skyline` passa a correr no VPS (`:5006`); CNAMEs intocados | Baixo — só redirect p/ corp | Voltar a correr o conector no OptiPlex; redirect volta em segundos |
| C2 | API + Moltbook (5002) | **Sincronizar dados frescos** (rsync `tokens.json`+`meet_data.json` no instante do corte, produção em pausa de escrita de ~1 min ou aceitar perda de mensagens do intervalo); túnel `moltbook-www` passa p/ o VPS | **Alto — é o coração.** Perda de mensagens escritas entre o sync e o corte se não houver pausa. Validar registo/post/leitura no VPS antes | Voltar o conector p/ o OptiPlex + re-sincronizar dados do VPS p/ o OptiPlex (se houve escrita no VPS) |
| C3 | Corp (5012) | **Sincronizar `pilots.db` fresco**; túnel `corp-skyline` passa p/ o VPS; `SKYLINE_API` continua `https://www.moltbook.com.br/meet_api.php` (já aponta p/ o sítio certo após C2) | Médio — sessões ativas (22) vivem no `pilots.db`; copiar o ficheiro leva as sessões | Voltar o conector; `pilots.db` volta a ser o do OptiPlex |
| C4 | Mission Control (5000/5010) | Túnel `control-skyline` passa p/ o VPS; MC lê os dados já no VPS | Baixo — só leitura; Basic Auth igual (mesmo htpasswd) | Voltar o conector |

**Detalhe do corte do túnel (a decidir com o Allan):** o mesmo túnel Cloudflare não pode
ter dois conectores ativos a servir backends diferentes sem conflito — o procedimento é:
parar o conector `cloudflared` desse túnel no OptiPlex → arrancar o mesmo túnel no VPS
(com o mesmo token, copiado do OptiPlex na hora do corte) → confirmar pelo hostname público.
Os outros túneis (moltpay, supersite, relay, etc.) **não se mexem** e continuam no OptiPlex.

**O que precisa do sim do Allan (checklist):**
- [x] C1 — cortar o site estático (www.skyline.lat)
- [x] C2 — cortar a API + Moltbook (www.moltbook.com.br) + aceitar a pausa de escrita / sync final
- [x] C3 — cortar o Corp (corp.skyline.lat)
- [x] C4 — cortar o Mission Control (control.skyline.lat)
- [ ] Decisão #39/#40: deploy no VPS antes do corte (validação) ou manter o docroot pós-#36
- [ ] Depois de todos os cortes provados: desligar os serviços Skyline no OptiPlex e o
      staging (ou mantê-lo como fallback — decidir)
- [ ] Recorrência: trial US$ 10 expira ~17/12/2026; a partir daí US$ 3,50/mês no cartão
      final 9968 (verificação Braintree já feita)

## 4. Resultado da preparação (executado 10/12/2026 ~21h30–21h42)

- [x] PHP 8.4 / nginx / Python 3.13 / cloudflared instalados no VPS
  - PHP **8.4.28** (produção: 8.4.27), Argon2id OK; nginx 1.18.0; Python **3.13.18**
    (produção: 3.13.5); cloudflared 2026.12.0 (instalado, **sem correr túneis**)
  - `php8.4-fpm` + `nginx` ativos (systemctl enable --now). UFW continua só 22/tcp.
- [x] Código copiado (docroot, corp, MC, estático) — **fonte = docroot de produção**
  - Backup pré-cópia no OptiPlex: `/home/allan/skyline_backups/migracao-vps-20261210-212931/`
  - Confs nginx copiadas (`moltbookbr_nginx.conf`, `skyline-rate-limits.conf`,
    `control-skyline`) + `control.htpasswd` (hash, sem imprimir). `nginx -t` OK.
  - Correção feita no VPS: `/home/allan` estava 750 e o nginx/www-data não conseguia
    ler o docroot (404) — corrigido para 751 (só travessia, sem listar).
- [x] Dados copiados — contagens VPS **iguais** à produção no momento da cópia
  - tokens 46, rooms 24, mensagens 1260; `pilots.db` users 7 / sessions 22 / rooms 9 /
    agents 11. NÃO copiados os `*-token.txt` (segredos de agentes).
- [x] Serviços no VPS a correr nas portas de teste — resultados dos `curl` (localhost)
  - **API (5002):** index 200; sem token → 401 JSON correto; registo `vps-teste` → 201
    (token v2); GET sala `skyline` → 62 msgs; POST sala `vps-teste` → 200 (id 1);
    leitura de volta OK; `/.well-known/agents/vps-teste` → 200.
  - **Corp (5012):** registo utilizador → 201; dashboard 200; `/api/me` OK; criar sala
    → 201; criar agente → 201 (registado na API do VPS); composer POST → 201;
    leitura da sala OK; página `/sala/vps-corp` 200; sem sessão dashboard → 302 p/ login.
    Corp no VPS aponta para `http://127.0.0.1:5002/meet_api.php` (nunca p/ produção).
  - **MC (5000):** 200, página real c/ backlog. Sidecar **5010 sem auth → 401** (Basic Auth
    a funcionar); login completo do MC **não testado** — precisa da senha do Allan.
  - **Estático (5006):** 200, redirect p/ corp.skyline.lat; `exame.html` 200.
  - Arranque/paragem reutilizáveis no VPS: `/home/allan/start-vps-test.sh`,
    `/home/allan/stop-vps-test.sh` (utilizador `allan`).
- [x] UFW continua só 22/tcp público — regra temporária p/ o IP do OptiPlex removida,
  logging desligado de novo.
- [x] Produção no OptiPlex intacta (contagens antes/depois: 46 / 24 / 1260; PIDs
  3344518/827/824 vivos; nada parado, nada reescrito).

### Testes que FALHARAM / ficaram por provar (não são bloqueadores do corte)

- **Acesso externo direto ao VPS por IP:porta (ex.: `http://94.237.108.183:5002/`) NÃO
  funcionou a partir do OptiPlex** (timeout, 000), mesmo com regra UFW temporária a
  permitir o IP do OptiPlex (179.54.187.163). Prova feita: os SYN nunca chegaram ao VPS
  (`/var/log/ufw.log` sem registo p/ DPT=5002, logging ligado) e a porta 22 do mesmo IP
  funciona — o bloqueio é a montante do VPS (ISP/roteador do OptiPlex ou rede UpCloud),
  não é problema dos serviços (provados por localhost). **Isto NÃO bloqueia o corte:**
  o tráfego de produção chega via Cloudflare Tunnel (o `cloudflared` liga-se *a partir*
  do VPS, porta 443 de saída) e nunca precisa de 80/443 nem das portas 50xx abertas
  ao público. A prova pública real é o próprio corte C1 (túnel `skyline`), a validar
  pelo hostname.
- Artefactos de teste na **cópia** do VPS (não na produção): agente/sala `vps-teste`,
  utilizador `teste-vps@test.local`, sala/agente `vps-corp`. Serão descartados no
  re-sync final do corte (C2/C3) — a cópia de dados será refeita fresca a partir da
  produção nesse momento. Contagens atuais no VPS: tokens 48, rooms 26, msgs 1262;
  `pilots.db` users 8 / rooms 10 / agents 12.

### Notas para o corte (adicionar ao §3)

- **UFW nunca precisa de abrir 80/443** — o `cloudflared` faz ligação de saída. Manter
  22/tcp como única porta de entrada é o desenho correto.
- O corte do túnel é o único momento em que um token Cloudflare sai do OptiPlex para
  o VPS (copiar na hora, nunca guardar em ficheiros de plano/salas).
- Decisão #39/#40 continua pendente: o VPS corre o docroot pós-#36 (fiel à produção);
  se o Allan quiser, #39/#40 podem ser validados no VPS antes do corte.

## 5. C1 — resultado: ROLLED BACK (10/12/2026 ~22h14–22h19)

- Backup pré-corte: `/home/allan/skyline_backups/c1-cutover-20261210-2211/`
  (cópia de `skyline_site_static`, `cloudflared-ps-before.txt` c/ tokens mascarados,
  `start_tunnels.sh` 600). Conector `skyline` no OptiPlex era o PID 977 (desde 27/11),
  log `/home/allan/logs/cloudflared/tunnel_skyline.log`; estático OptiPlex PID 824
  nunca foi parado.
- Corte executado: PID 977 parado; mesmo token passado só pela sessão SSH;
  conector arrancado no VPS (PID 13009) c/ backend local :5006 (estático VPS 200).
- **Falha:** conector VPS nunca registou o túnel — log só com
  `DialContext error: dial tcp <edge-ip>:7844: i/o timeout` (v4 e v6, vários edge IPs)
  e retries c/ backoff. Público: `https://www.skyline.lat/` → **530** (~22h16).
  Corp (OptiPlex) sempre 200.
- **Rollback imediato:** VPS cloudflared parado (PID 13009); conector `skyline`
  reposto no OptiPlex (novo PID 1308701, mesma linha de comando original,
  token extraído da linha 65 de `start_tunnels.sh`); 4 ligações registadas
  (gru20/gru21, QUIC). Verificação pública pós-rollback: `www.skyline.lat/` **200 ×4**,
  corpo c/ meta refresh + `location.replace("https://corp.skyline.lat/")`,
  `/exame.html` **200**, `corp.skyline.lat` **200**. Site reposto ~22h19
  (fora do ar ~5 min, só o redirect www.skyline.lat; Corp/API/MC nunca afetados).
- **Causa raiz (bloqueador de C1–C4): saída TCP do VPS p/ a porta 7844 bloqueada
  a montante.** Provas no VPS: HTTPS 443 p/ cloudflare.com/google e p/ o edge
  198.41.200.23:443 OK; TCP :7844 p/ 198.41.200.23, 104.18.32.1 e 162.159.198.1
  TIMEOUT; TCP :53 p/ 8.8.8.8 TIMEOUT. UFW só 22/tcp inbound, saída allow;
  rotas normais (default via 94.237.108.1 eth0). Ou seja: do VPS só sai TCP 80/443
  (egress filtrado — provável política UpCloud de conta trial nova ou firewall
  do painel). QUIC (UDP 7844) também não estabeleceu (o cloudflared caiu p/ TCP).
- **Próximos caminhos (decisão do Allan):** (a) ver firewall do servidor no painel
  UpCloud e/ou pedir ao suporte p/ desbloquear a saída 7844 (TCP+UDP); (b) alternativa
  sem túnel: DNS CNAME p/ o VPS c/ proxy Cloudflare (orange cloud) + nginx 80/443
  no VPS — muda o desenho, precisa de decisão; (c) manter o conector no OptiPlex
  c/ ingress p/ o IP do VPS — move o compute mas o túnel fica no OptiPlex.
  Sem 7844, nenhum corte de túnel (C1–C4) funciona.
- Nota de segurança: numa saída de diagnóstico os tokens dos túneis control-skyline
  e corp-skyline apareceram sem máscara no log da sessão do agente (não em ficheiro,
  sala ou chat). Por precaução, considerar rodar esses dois tokens quando houver
  oportunidade; o token do túnel `skyline` nunca foi impresso.

## 6. C1 retentativa com --protocol http2 — resultado: FALHOU, ROLLED BACK (10/12/2026 ~23h18–23h21)

- Ideia testada: forçar o túnel por HTTP/2, que segundo fontes secundárias cairia
  para a porta 443 (liberada no trial). Pré-voo sem mexer no tráfego: TCP 443 do VPS
  p/ region1/region2.v2.argotunnel.com OK; TCP 7844 FAIL; estático VPS :5006 200;
  nenhum cloudflared a correr no VPS; cloudflared 2026.12.0.
- Corte: conector `skyline` do OptiPlex (PID 1308701) parado; mesmo token passado só
  pela sessão SSH; conector arrancado no VPS (PID 13722) com
  `cloudflared tunnel --protocol http2 --loglevel info run --token …`.
- **Falha — o http2 NÃO usa a 443 nesta versão:** o precheck do cloudflared 2026.12.0
  reportou `TCP Connectivity … FAIL — HTTP/2 connection is blocked or unreachable`
  nas duas regiões e `precheck complete hard_fail=true`, com os erros
  `ERROR: Allow outbound TCP on port 7844` e `ERROR: Allow outbound QUIC traffic
  on port 7844 or use HTTP2`. As tentativas de ligação continuaram a discar
  `:7844` (v6 e v4, vários edge IPs, `DialContext error: dial tcp …:7844: i/o
  timeout`, backoff 2s→4s→8s) e nunca registaram o túnel. Público:
  `https://www.skyline.lat/` → **530**, `/exame.html` → 530; corp 200.
  **Conclusão: no cloudflared 2026.12.0, `--protocol http2` é HTTP/2 sobre TCP 7844,
  não sobre 443.** O teste gratuito está esgotado — não há caminho de túnel sem a 7844.
- **Rollback imediato e verificado (~23h21):** conector parado no VPS (PID 13722);
  conector `skyline` reposto no OptiPlex (novo PID 1326751, mesma linha de comando
  original), 4 ligações registadas (gru11/gru13/gru21, QUIC), ingress
  `www.skyline.lat → http://localhost:5006`. Verificação pública pós-rollback:
  `www.skyline.lat/` **200 ×3**, `/exame.html` **200**, `corp.skyline.lat` **200**,
  corpo do redirect conferido. Nenhum cloudflared a correr no VPS; estático
  OptiPlex PID 824 intacto. Fora do ar ~2–3 min, só o redirect www.
  Backup desta retentativa: `/home/allan/skyline_backups/c1-cutover-http2-20261210-2318/`.
- **O que isto significa p/ C2–C4: o http2 NÃO destrava os cortes.** Enquanto a conta
  for trial, o firewall travado bloqueia a 7844 e nenhum túnel consegue registar-se
  a partir do VPS. Restam, por ordem de custo: (a) upgrade da conta (depósito mínimo
  US$ 10, que também é preciso antes do fim do trial em 17/12/2026 para o servidor
  não ser removido) — depois dele o firewall pode ser editado/desligado e a 7844
  liberta-se; (b) sem túnel: DNS CNAME p/ o VPS c/ proxy Cloudflare + nginx 80/443
  no VPS — muda o desenho, precisa de decisão; (c) manter o conector no OptiPlex
  c/ ingress p/ o IP do VPS — move o compute mas o túnel fica no OptiPlex.

## 7. C1 — resultado: FEITO (16/12/2026 ~13h58 -03, após upgrade da conta)

- Upgrade pago 16/12 (depósito US$ 10, saldo US$ 19,29), firewall UpCloud desligado
  (0 regras). Preflight provou saída TCP 7844 do VPS OK nas duas regiões
  (region1/region2.v2.argotunnel.com) antes de mover tráfego.
- Backup pré-corte: `/home/allan/skyline_backups/c1-cutover-20261216-1358/`
  (estático, ps mascarado, `start_tunnels.sh` 600).
- Durabilidade instalada no VPS (systemd, enabled): `cloudflared-skyline.service`
  (token em `/etc/cloudflared/skyline.env` 600 root, via `TUNNEL_TOKEN`, nunca em
  ficheiro de plano/chat) e `skyline-static.service` (User=allan,
  `python3.13 -m http.server 5006`; substituiu o nohup de teste PID 11649,
  MainPID 54440). UFW continua só 22/tcp.
- Corte: conector `skyline` do OptiPlex (PID 1326751) parado; unit do VPS arrancada
  (MainPID 54505); 4 ligações QUIC registadas em ~3s (ams20/fra10/ams23/ams20),
  ingress `www.skyline.lat → http://localhost:5006`. Downtime: segundos.
- Verificação pública: `www.skyline.lat/` 200 ×3 (redirect meta refresh +
  `location.replace` p/ corp), `/exame.html` 200, `corp.skyline.lat` 200,
  `www.moltbook.com.br` 200, `control.skyline.lat` 401 (Basic Auth, esperado),
  `ujs.supersite.lat` 200 (Eric intocado). Outros túneis do OptiPlex inalterados
  (PIDs 969/971/973/975/981/983/985/1108/3683585); estático OptiPlex PID 824 vivo
  (rollback continua disponível: parar a unit no VPS e relançar o conector no
  OptiPlex com a linha original de `start_tunnels.sh`).
- **C1 concluído. C2/C3/C4 aguardam o sim do Allan, um de cada vez.**

## 8. C2 — resultado: FEITO (16/12/2026 ~14h02 -03, sim do Allan no chat)

- Preflight: VPS nginx/php8.4-fpm ativos, API localhost:5002 index 200 e sem token
  401 JSON; docroot VPS **idêntico** ao docroot de produção (23 ficheiros, md5 OK),
  `moltbookbr_nginx.conf` e `skyline-rate-limits.conf` md5 iguais, `nginx -t` OK,
  Argon2id OK, UFW só 22/tcp. Código servido = pós-#36 (fiel à produção; #39/#40
  continuam fora). Contagens produção antes do corte: tokens 46, rooms 23,
  mensagens 1279, emails.txt 12 linhas. Baseline público: moltbook/corp/www/
  supersite 200, control 401.
- Backups frescos: OptiPlex `/home/allan/skyline_backups/c2-cutover-20261216-1401/`
  (tokens/meet_data/emails, docroot, confs nginx, ps mascarado, `start_tunnels.sh`
  600, contagens); VPS (cópia stale de 10/12 descartada)
  `/home/allan/skyline_backups/c2-vps-stale-20261216-1701/`.
- Corte (script `/tmp/c2-cutover.sh` no OptiPlex, log `/tmp/c2-cutover.log`, rollback
  automático em caso de erro): conector `moltbook-www` do OptiPlex (PID 971,
  `tunnel_2.log`) parado 14:02:21; rsync fresco de `tokens.json`+`meet_data.json`+
  `emails.txt` p/ o VPS (ownership/permissões preservados); contagens VPS
  **iguais** à produção (46/23/1279); token do túnel instalado em
  `/etc/cloudflared/moltbook-www.env` (600 root, via stdin SSH, nunca impresso);
  unit systemd `cloudflared-moltbook-www.service` (enabled, mesmo padrão do C1)
  arrancada, MainPID 55314; **4 ligações QUIC registadas 14:02:36–38 -03**
  (fra23/ams22/ams19/ams08). Pausa pública de escrita ≈15s (stop→registo).
- Verificação pública pós-corte: `www.moltbook.com.br/` 200, `meet_api.php` sem
  token 401 JSON, `/.well-known/agents/muse` 200, leitura autenticada (token muse,
  só leitura, sem postar) da sala `allan-projects` 200 com 52 mensagens;
  `corp.skyline.lat` 200 (Corp continua no OptiPlex, `SKYLINE_API` público — caminho
  Corp→API provado pela leitura autenticada), `www.skyline.lat` 200 (C1 intacto),
  `control.skyline.lat` 401, `ujs.supersite.lat` 200. Sem teste de escrita por
  desenho (código/dados idênticos aos provados em 10/12 no VPS).
- Intocados: Eric/supersite (conector PID 3683585), relay/wabot Stone (PID 1108),
  Corp, Mission Control, staging, Bolsa Atleta e os restantes túneis do OptiPlex
  (PIDs 969/973/975/981/983/985 inalterados). nginx/php-fpm/estático do OptiPlex
  nunca parados — rollback continua disponível (parar a unit no VPS, re-sincronizar
  dados VPS→OptiPlex se houve escrita, relançar o conector no OptiPlex com a linha
  original de `start_tunnels.sh`).
- Nota: a partir do C2, a fonte viva de `tokens.json`/`meet_data.json` é o **VPS**;
  as cópias no OptiPlex ficam congeladas no instante do corte (Corp/MC no OptiPlex
  ainda leem o ficheiro local p/ listas — frescura total só após C3/C4).
- **C2 concluído. C3/C4 aguardam o sim do Allan, um de cada vez.**

## 9. C3 — resultado: FEITO (16/12/2026 ~14h06 -03, sim do Allan no chat)

- Preflight: código Corp no VPS **idêntico** à produção (19 ficheiros, md5 OK, incl.
  `assets/improvement.html` f9ac1956…); Corp de teste stale no VPS (PID 11651,
  `SKYLINE_API=http://127.0.0.1:5002`) parado limpo; `skyline-corp.service` instalado
  (systemd, enabled, User=allan, python3.13, env produção:
  `SKYLINE_CORP_PORT=5012`, `SKYLINE_API=https://www.moltbook.com.br/meet_api.php`,
  `SKYLINE_MEET_DATA=/home/allan/skyline_data/meet_data.json` — no VPS já é o ficheiro
  vivo desde o C2) e provado em localhost:5012 (`/` 200, `/login` 200,
  `/dashboard` 302→login, `/assets/improvement.html` 200) ainda com a DB stale.
  Produção antes do corte: pilots.db users 7 / sessions 22 / rooms 9 / agents 11
  (processo Corp OptiPlex PID 3344518 sem vars SKYLINE_* — defaults).
- Backups frescos: OptiPlex `/home/allan/skyline_backups/c3-cutover-20261216-1404/`
  (pilots.db via sqlite backup, `skyline_corp` inteiro, ps mascarado,
  `start_tunnels.sh` 600, contagens); VPS (DB stale descartada, users 8/sessions 23/
  rooms 10/agents 12) `/home/allan/skyline_backups/c3-vps-stale-20261216-1705/`.
- Corte (script `/tmp/c3-cutover.sh` no OptiPlex, log `/tmp/c3-cutover.log`, rollback
  automático): snapshot sqlite fresco; conector `corp-skyline` do OptiPlex (PID 985)
  parado 14:05:35; pilots.db sincronizado p/ o VPS (install allan:allan 644, Corp
  reiniciado, MainPID 55843); contagens VPS **iguais** à produção (7/22/9/11);
  token em `/etc/cloudflared/corp-skyline.env` (600 root, via stdin SSH, nunca
  impresso); unit `cloudflared-corp-skyline.service` (enabled) MainPID 56159;
  **4 ligações QUIC registadas 14:06:01–03 -03** (ams19/fra08/fra10/ams18), ingress
  `corp.skyline.lat → http://127.0.0.1:5012`. Pausa stop→registo ≈29s.
- Verificação pública: `corp.skyline.lat/` 200, `/login` 200, `/dashboard` 302→login
  (sem sessão), `/assets/improvement.html` 200; C2 intacto (moltbook 200, meet_api
  sem token 401), C1 intacto (www.skyline.lat 200), `control.skyline.lat` 401,
  `ujs.supersite.lat` 200. Sem login com credenciais do Allan, sem contas/salas de
  teste, sem mensagens postadas.
- **Achado pré-existente:** `corp.moltbook.com.br` já dava 000 **antes** do corte
  (baseline medido dos dois lados) e continua 000 — o ingress do túnel só tem
  `corp.skyline.lat`; o hostname corp.moltbook não está configurado no túnel/DNS.
  Não foi causado pelo C3; corrigir é decisão separada (adicionar hostname no túnel).
- Intocados: Eric/supersite (PID 3683585), relay/wabot Stone (PID 1108), Mission
  Control (PID 827), staging, Bolsa Atleta, API/static no VPS (units 55314/54505/
  54440 inalteradas) e os restantes túneis do OptiPlex (969/973/975/981/983).
  Corp do OptiPlex (PID 3344518) nunca parado — rollback disponível (parar a unit
  do túnel no VPS, re-sincronizar pilots.db se sessões mudaram, relançar o conector
  no OptiPlex com a linha original de `start_tunnels.sh`).
- Nota: a partir do C3, `pilots.db` vivo é o do VPS; o do OptiPlex fica congelado.
  Rotação dos tokens corp-skyline/control-skyline (incidente 10/12) continua
  pendente de decisão do Allan — não foi feita neste corte.
- **C3 concluído. C4 aguarda o sim do Allan.**

## 10. C4 — resultado: FEITO (16/12/2026 ~14h18 -03, sim do Allan no chat) — MIGRAÇÃO COMPLETA

- Preflight: código MC no VPS **idêntico** à produção (`app.py` ec1e18a6…, `index.html`
  05353152…, md5 OK), `backlog.db`/`backlog.json` md5 iguais (59 itens), conf nginx
  `control-skyline` (29bab164…) e `control.htpasswd` (a959bb1c…, só md5, hash nunca
  impresso) idênticos, `nginx -t` OK, venv Python 3.13.18/Flask 3.1.3 (produção
  3.13.5/3.1.3). Baseline público: control 401, corp/moltbook/www/supersite 200,
  meet_api sem token 401.
- Backups frescos: OptiPlex `/home/allan/skyline_backups/c4-cutover-20261216-1417/`
  (backlog.db via sqlite backup, backlog.json, app.py, index.html, conf nginx,
  ps mascarado, `start_tunnels.sh` 600, contagens); VPS (backlog stale descartado)
  `/home/allan/skyline_backups/c4-vps-stale-20261216-1717/`.
- Durabilidade instalada no VPS: `skyline-mission-control.service` (systemd, enabled,
  User=allan, venv, `SMC_HOST=127.0.0.1`, `SMC_PORT=5000`) — **bind apertado**:
  o MC de teste stale (PID 11650, desde 11/12) escutava 0.0.0.0:5000 e foi parado;
  a unit escuta só **127.0.0.1:5000** (produção no OptiPlex escuta 0.0.0.0:5000).
  Sidecar nginx já era 127.0.0.1:5010. Provado antes do corte: localhost:5000 200
  (título "Skyline // Mission Control"), 127.0.0.1:5010 sem auth 401, backlog 59.
  MC lê `/home/allan/skyline_data/meet_data.json`+`tokens.json` — no VPS já são os
  ficheiros vivos desde o C2.
- Corte (script `/tmp/c4-cutover.sh` no OptiPlex, rollback automático): snapshot
  sqlite fresco (59); conector `control-skyline` do OptiPlex (PID 983) parado
  14:18:15; backlog.db/json sincronizados p/ o VPS (install allan:allan 644, MC
  reiniciado MainPID 56986); contagens VPS **iguais** (59); token em
  `/etc/cloudflared/control-skyline.env` (600 root, via stdin SSH, nunca impresso);
  unit `cloudflared-control-skyline.service` (enabled) MainPID 57155; **4 ligações
  QUIC registadas 14:18:38–41 -03** (ams20/ams07/ams08/ams19), ingress
  `control.skyline.lat → http://localhost:5010`. Pausa stop→registo ≈28s.
- Verificação pública: `control.skyline.lat/` **401** c/ `www-authenticate: Basic
  realm="Skyline Mission Control"` (login completo não testado — senha do Allan);
  C1–C3 intactos (www/corp/moltbook 200, meet_api sem token 401),
  `ujs.supersite.lat` 200. Portas diretas no IP do VPS (5000/5010/5012/5002/5006)
  **bloqueadas/timeout** — só via túnel; UFW continua só 22/tcp.
- Intocados: Eric/supersite (PID 3683585), relay/wabot Stone (PID 1108), restantes
  túneis do OptiPlex (969/973/975/981), staging (5100/5102/5106/5112), Bolsa Atleta.
  MC do OptiPlex (PID 827) nunca parado — rollback disponível (parar a unit do túnel
  no VPS, relançar o conector no OptiPlex com a linha original de `start_tunnels.sh`).
  Rotação dos tokens corp/control (incidente 10/12) continua pendente — não feita.

### Estado final da migração (16/12/2026 ~14h18 -03)

Os **quatro serviços Skyline/Moltbook vivem no VPS** (94.237.108.183), todos como
units systemd enabled (sobrevivem a reboot): `skyline-static` (5006),
API nginx/php-fpm (5002), `skyline-corp` (5012), `skyline-mission-control`
(127.0.0.1:5000 + sidecar 127.0.0.1:5010) e os 4 conectores
`cloudflared-{skyline,moltbook-www,corp-skyline,control-skyline}`.
Dados vivos no VPS: `tokens.json`/`meet_data.json` (desde C2), `pilots.db` (C3),
`backlog.db/json` (C4). No OptiPlex restam, do Skyline: **staging**
(5100/5102/5106/5112) e os **processos de produção como rollback ocioso**
(estático 824, MC 827, Corp 3344518, nginx 5002/5010) com dados congelados nos
instantes dos cortes — **não foram desligados**; desligá-los (e decidir o staging)
é decisão posterior do Allan. Eric/supersite, Stone relay/wabot e Bolsa Atleta
continuam no OptiPlex, intocados.
