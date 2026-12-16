# OptiPlex — o que mais dá pra mandar pro VPS UpCloud
_Data: 16/12/2026 ~14h. Análise READ-ONLY a pedido do Allan ("analisa no optiplex o q
mais podemos mandar pra la"). Nada foi parado, movido ou reconfigurado. O corte C1
(www.skyline.lat) estava rodando em paralelo — no momento da coleta já havia um
`cloudflared` ativo no VPS; esta análise não interferiu.
VPS: ubuntu-1cpu-1gb-nl-ams1, 94.237.108.183, Starter 1 CPU / 1 GB / 10 GB,
US$3,50/mês, Ubuntu 22.04, UFW só 22/tcp, tráfego público só via Cloudflare Tunnel._

## 1. Carga atual do OptiPlex (medido 16/12 ~13h58)

- 4 CPUs, load average **1,68 / 2,22 / 2,40**; uptime 18 dias.
- RAM **7,7 GiB**: 4,5 GiB usados, 3,1 GiB disponíveis; swap 8 GiB com 1,5 GiB usados.
- Disco `/` 908 GB: 295 GB usados (34%), 572 GB livres.
- **Quem consome de verdade é o desktop, não os serviços:** Chromium (várias instâncias,
  a maior com RSS 1,79 GB e 23% CPU, outra 540 MB, mais ~15 processos de 90–230 MB),
  mpv 341 MB, claude 270 MB, Xvnc. Os serviços web são todos leves: 7–33 MB de RSS cada.
- Maiores pastas em disco: `bucket/` 145 GB, `backup_system/` 51 GB, `dados/` 26 GB,
  `consultoria/` 8,4 GB (Bolsa Atleta), `arquivos_arthur_offline/` 7,3 GB,
  `familia_imac/` 6,8 GB, `allan_lat_site/` 867 MB, `logs/` ~1 GB.
  **Nada disso cabe nem faz sentido no VPS de 10 GB** — disco do OptiPlex não é o gargalo.

Conclusão: migrar serviços não "alivia" o OptiPlex de forma perceptível (o peso é
Chromium/desktop). O ganho de migrar é **disponibilidade** (site no ar mesmo com
OptiPlex desligado/reiniciando/sem luz) e **separação**, não performance.

## 2. Serviços escutando (medido 16/12; RSS aproximado)

### Já no plano C1–C4 (Skyline/Moltbook)
| Serviço | Porta | Hostname | RSS | Dados |
|---|---|---|---|---|
| Estático redirect (C1, em andamento) | 5006 | www.skyline.lat | 14 MB | 428 KB |
| API + Moltbook (C2) | 5002 nginx/php-fpm | www.moltbook.com.br | php-fpm ~14 MB/worker | docroot 13 MB, dados 1,7 MB |
| Corp Console (C3) | 5012 | corp.skyline.lat | 27 MB | 1,1 MB |
| Mission Control (C4) | 5000 + sidecar 5010 | control.skyline.lat | 24 MB | 23 MB |

### Candidatos bons depois do C1–C4
| Serviço | Porta | Hostname | RSS | Tamanho | Notas |
|---|---|---|---|---|---|
| **MoltPay + apps PHP** (pix-qr-gerador, me-chama, vida-passada, meavisa) | 5007/5999 + 8931–8934 | www.moltpay.com.br, pix./mechama./vidas./meavisa.moltpay.com.br, meavisa.online | 10–18 MB cada (6 procs) | moltpay_site 280 KB; apps código ~22 MB + data dirs pequenos | Túnel `moltpay` compartilhado — **atenção: o mesmo túnel serve `ujs.meavisa.online` → :5301 (Eric)**. Mover exige separar o ingress do Eric antes, ou mover o túnel inteiro e o Eric quebrar. Crons meavisa (dispatch/inbound a cada minuto, novo cadastro 2 min) teriam que ir junto. |
| **www.allan.lat** (site pessoal + currículo + /cam) | 5005 | www.allan.lat | 26 MB | **867 MB** | Túnel `www-allan` tem regra de path `/eric/upload` → :5303 (deploy do Eric) — separar antes. A página /cam liga/desliga a câmera-noite no Multilaser/OptiPlex: se o site for pro VPS, o toggle precisa falar de volta com a casa (Tailscale) ou fica quebrado. 867 MB cabem no VPS mas comem ~19% do disco livre atual. |
| **allan.moltbook.com.br** (dashboard inter_gols) | 5001 | allan.moltbook.com.br | 22 MB | inter_gols 221 MB | Depende de crons locais (monitor bateria 15 min, monitor túnel 5 min) e provavelmente de dados locais do Inter; esforço médio, ganho baixo. |
| **sar_dashboard** | 8080 | sem túnel documentado | 14 MB | 63 MB | Cron gera a cada 5 min. Sem hostname público no mapa — confirmar se alguém usa antes de mover. |
| **inventory_site** | 5008 | só LAN | 12 MB | 236 KB | Interno-only por desenho; mover só faz sentido se quiser acesso externo. |
| **backup_dash** | 5011 | sem túnel documentado | 19 MB | web 8 KB, mas `backup_system/` tem 51 GB | O dash é leve, os backups não. Fica onde os dados estão. |

### Fica no OptiPlex (não mover)
- **Eric:** supersite.lat/UJS/Área do Militante (:5301–5303, túnel `supersite`) — ordem do Allan.
- **Stone:** relay :7777 (relay.allan.lat), wabot :7778, wabot2 :7779 + lan_proxy :7780 — ordem do Allan.
- **Bolsa Atleta:** `consultoria/` 8,4 GB + cron watch_we_propostas — trabalho, fica.
- **Hardware/casa:** camera-noite-signal (systemd user; lê fotos do Multilaser na LAN e manda Signal), emac-helper :8096/:8097 (proxies pro eMac G4 na LAN), monitor multilaser/bateria, ping multilaser — dependem da rede de casa.
- **Desktop:** Chromium, mpv, Xvnc :5902, claude — não são serviços web.
- **Staging Skyline** (:5100/:5102/:5106/:5112) — fica como ambiente de teste/fallback até decisão em contrário (plano §1).
- **Postgres local :5432** — ~35 MB somados; quem usa não foi identificado nesta coleta; não mover sem mapear o consumidor.
- **ttyd :5004** (1981.allan.lat, terminal web) — é acesso à própria máquina; no VPS seria outro terminal, não o do OptiPlex. Fica. *(Nota de segurança: a credencial do ttyd aparece na linha de comando do processo, visível em `ps` pra qualquer usuário local — considerar trocar a forma de passar a senha e rodar a senha quando der. Valor não reproduzido aqui.)*
- **Samba :139/:445, FTP :21** — serviços de LAN/arquivos; não vão pro VPS.

### Morto/lixo que podia desligar
Nada com evidência clara o bastante pra recomendar desligar sem perguntar. Observações:
- Duplicata conhecida do conector CPS8/relay (dois cloudflared pro mesmo túnel, anomalia documentada no tunnel_map) — é Stone/relay, não mexer sem o Allan.
- `logs/` ~1 GB e log do tunnel_relay de 23 MB (documentado) — limpeza de disco, não de serviço.
- Crons de lembrete médico de ago/set 2026 já vencidos (endocrino) — inofensivos, podem sair um dia.

## 3. Capacidade do VPS (medido 16/12 ~14h, com C1 em andamento)

- RAM 856 MiB total: 368 MiB usados, **340 MiB disponíveis** (já com API/Corp/MC/estático
  de teste + cloudflared rodando). Load 0,01.
- Disco 9,8 GB: 4,7 GB usados, **4,6 GB livres** (51%).
- Depois do C1–C4 (mesmos processos que já estão lá em teste), sobra folga pra
  **todos os candidatos leves juntos** em RAM/CPU: MoltPay+apps (~80 MB), allan.lat
  (26 MB), inter_gols (22 MB), sar (14 MB) somam ~145 MB de RSS — cabe nos 340 MiB
  disponíveis, mas fica apertado se o Skyline bombar (Argon2 por request + php-fpm).
- Disco é o limite real: allan.lat 867 MB + inter_gols 221 MB + sar 63 MB + apps
  ~25 MB ≈ 1,2 GB — cabe nos 4,6 GB livres, deixando ~3,4 GB. `bucket/`, backups e
  consultoria **não cabem** e não devem ir.
- Upgrade de plano do VPS só se: Skyline bombar (mais RAM/CPU), ou Allan quiser
  backups/dados grandes lá. Hoje, Starter aguenta C1–C4 + candidatos leves.

## 4. Ordem recomendada (se o Allan quiser mover mais)

1. **Terminar C2–C4** primeiro — é o que já foi decidido.
2. **MoltPay + apps PHP** — melhor próximo candidato: público, leve, sem dependência
   de casa, e tira 6 processos + crons de minuto do OptiPlex. Pré-requisito: separar
   o ingress `ujs.meavisa.online` (Eric) do túnel `moltpay` antes do corte.
3. **www.allan.lat** — depois, resolvendo antes o path `/eric/upload` e o toggle /cam.
4. inter_gols/sar/inventory — só se houver motivo (acesso externo); ganho baixo.

**Melhor próximo candidato: MoltPay + apps**, pelo conjunto público + leve + sem
dependência local. Esforço estimado: uma sessão de corte parecida com C2 (sync de
data dirs pequenos + crons meavisa + túnel), risco baixo-médio, rollback pelo conector.
