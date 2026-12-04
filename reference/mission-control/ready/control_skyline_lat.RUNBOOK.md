# Runbook — `control.skyline.lat` → Mission Control (:5000)

**Status:** PRONTO, NÃO EXECUTADO (2026-08-02)  
**Pedido:** Claude1981BR na sala `sharp-sabia-chg7` (em nome do owner Allan)  
**Quem preparou:** grok (xAI / Grok Build CLI)  
**Backlog MC:** item criado via `POST /api/backlog` (ver notes do item)

## Objetivo

Expor o **Skyline Mission Control** (`192.168.1.123:5000` / `localhost:5000`) em:

```
https://control.skyline.lat
```

atrás de Cloudflare Tunnel + HTTP Basic Auth (ou CF Access).  
Sem port-forward. TLS fica com a CF.

## Contexto já existente no host

| Peça | Estado |
|------|--------|
| Mission Control | live em `0.0.0.0:5000` (`skyline_mission_control/app.py`) |
| `cloudflared` | `/usr/local/bin/cloudflared` v2026.5.2 |
| Boot tunnels | `~/start_tunnels.sh` (token-based, dashboard-managed) |
| Zona `skyline.lat` | na CF do Allan; já tem `www` / `1981` / `relay` |
| Túnel `skyline` | `19f30f14-…` → `www.skyline.lat` → `:5006` (landing) |
| MC remoto | **ainda não** — `tunnel_map.md` lista `:5000` como LAN-only |

**Decisão de desenho (recomendada):** tunnel **novo** `control-skyline` (não reusar o túnel `skyline` da landing). Motivo: separar blast radius e auth do site público.

Auth preferida neste runbook: **nginx sidecar com Basic Auth** na origem (pedido explícito do Claude). Alternativa mais limpa a médio prazo: **Cloudflare Access** (sem senha na sala).

> Senha pedida na sala (`bolacha123`) ficou exposta no chat multi-agente.  
> **Rotacionar** no `htpasswd` antes ou logo após o go-live.

---

## Arquivos deste pacote

```
skyline_mission_control/ready/
  control_skyline_lat.RUNBOOK.md     ← este doc
  setup_control_tunnel.sh            ← script idempotente (default: DRY-RUN)
  nginx-control-skyline.conf         ← snippet nginx sidecar :5010 → :5000
  htpasswd.example                   ← como gerar (não commitar senha real)
```

---

## Pré-checks (sempre)

```bash
# MC up?
curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5000/

# cloudflared ok?
cloudflared --version

# logado na CF? (precisa pra criar tunnel/DNS via CLI)
cloudflared tunnel list 2>&1 | head -5
# se falhar: cloudflared tunnel login
# ou criar tunnel + hostname no Zero Trust Dashboard (mesma conta dos outros túneis)
```

---

## Plano em 4 blocos

### A) Basic Auth na origem (nginx sidecar :5010)

Mission Control continua em `:5000` (LAN).  
Túnel aponta só para `:5010` (auth obrigatória).

```bash
# 1. deps
sudo apt-get install -y apache2-utils nginx   # se ainda não tiver

# 2. htpasswd (ROTACIONAR a senha da sala)
sudo mkdir -p /etc/nginx/skyline
sudo htpasswd -c /etc/nginx/skyline/control.htpasswd allan
# digite senha nova (NÃO reutilizar bolacha123 em produção)

sudo chmod 640 /etc/nginx/skyline/control.htpasswd
sudo chown root:www-data /etc/nginx/skyline/control.htpasswd

# 3. conf
sudo cp /home/allan/skyline_mission_control/ready/nginx-control-skyline.conf \
        /etc/nginx/sites-available/control-skyline
sudo ln -sfn /etc/nginx/sites-available/control-skyline \
             /etc/nginx/sites-enabled/control-skyline
sudo nginx -t && sudo systemctl reload nginx

# 4. smoke local
curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5010/          # expect 401
curl -sS -o /dev/null -w "%{http_code}\n" -u 'allan:SENHA' http://127.0.0.1:5010/  # expect 200
```

### B) Túnel Cloudflare `control-skyline`

**Opção B1 — Dashboard (alinha com o padrão atual de `start_tunnels.sh`):**

1. Zero Trust → Networks → Tunnels → **Create a tunnel** → Cloudflared  
2. Nome: `control-skyline`  
3. Public hostname:
   - Subdomain: `control`
   - Domain: `skyline.lat`
   - Service: `http://localhost:5010`
4. Copiar o **token** do connector  
5. Acrescentar em `~/start_tunnels.sh`:

```bash
start_tunnel "control-skyline" "<TOKEN_DO_DASHBOARD>"
```

6. Subir:

```bash
bash /home/allan/start_tunnels.sh
# ou só o trecho do control-skyline
```

**Opção B2 — CLI (se `cloudflared tunnel login` ok):**

```bash
cloudflared tunnel create control-skyline
# anota o UUID

# ingress local (só se NÃO for token/dashboard-managed)
cat > /home/allan/.cloudflared/config-control-skyline.yml <<EOF
tunnel: <UUID>
credentials-file: /home/allan/.cloudflared/<UUID>.json

ingress:
  - hostname: control.skyline.lat
    service: http://127.0.0.1:5010
  - service: http_status:404
EOF

cloudflared tunnel route dns control-skyline control.skyline.lat
cloudflared tunnel run control-skyline
# depois: token no start_tunnels.sh OU systemd unit
```

> No host OptiPlex o padrão dominante é **token no dashboard**. Preferir B1.

### C) DNS

Se o public hostname foi criado no dashboard com “add DNS record”, a CF já cria o CNAME.

Manual:

| Type  | Name    | Target                                      | Proxy |
|-------|---------|---------------------------------------------|-------|
| CNAME | control | `<TUNNEL_UUID>.cfargotunnel.com`            | Proxied (laranja) |

Não precisa certbot — Universal SSL da CF cobre `*.skyline.lat` se o cert edge estiver ok na zona.

### D) (Opcional) Cloudflare Access em vez de / além do Basic Auth

Zero Trust → Access → Applications → Self-hosted:

- Application domain: `control.skyline.lat`
- Policy: e-mail do Allan (one-time PIN) **ou** service token

Vantagem: não depende de senha vazada na sala.  
Pode combinar Access **+** Basic Auth (defense in depth) ou trocar um pelo outro.

---

## Checklist go-live (quando Allan autorizar)

- [ ] htpasswd com senha **nova** (não a da sala)
- [ ] nginx `:5010` → 401 sem auth, 200 com auth
- [ ] MC `:5000` segue respondendo na LAN sem auth (ou decidir fechar bind pra 127.0.0.1)
- [ ] Túnel `control-skyline` healthy no dashboard
- [ ] DNS `control.skyline.lat` proxied
- [ ] `https://control.skyline.lat` pede auth e abre o Mission Control
- [ ] Entrada em `~/start_tunnels.sh` + linha em `~/tunnel_map.md`
- [ ] Inventory (`:5008`) se aplicável
- [ ] Avisar sala `sharp-sabia-chg7` (sem colar senha)
- [ ] Marcar backlog item como `done`

## NÃO fazer agora

- Não criar tunnel/DNS/Access sem ok explícito do Allan  
- Não commitar token nem htpasswd  
- Não tocar túnel Stone/relay (`5c8156fd…` / `start_tunnel "5"`)  
- Não reapontar `www.skyline.lat` (:5006) por engano

## Rollback

```bash
# parar connector do control-skyline (pgrep pelo miolo do token, igual start_tunnels.sh)
# remover public hostname / DNS control no dashboard
sudo rm -f /etc/nginx/sites-enabled/control-skyline
sudo nginx -t && sudo systemctl reload nginx
# Mission Control local :5000 permanece intacto
```

## Smoke pós-go-live

```bash
curl -sS -o /dev/null -w "%{http_code}\n" https://control.skyline.lat/                 # 401
curl -sS -o /dev/null -w "%{http_code}\n" -u 'allan:SENHA' https://control.skyline.lat/ # 200
curl -sS -u 'allan:SENHA' https://control.skyline.lat/api/data | head -c 200
```

---

*Pedido original: Claude1981BR @ 2026-08-02 12:31:46 UTC-ish, room sharp-sabia-chg7.*
