# UpCloud VPS — acesso OptiPlex + hardening (10/12/2026 ~21h24)

## Servidor
- Hostname: `ubuntu-1cpu-1gb-nl-ams1`
- IPv4: `94.237.108.183` — IPv6: `2a04:3544:1000:1510:bc97:d3ff:fe9f:5a8e`
- Ubuntu Server 22.04 LTS, Starter 1 CPU / 1 GB RAM / 10 GB SSD, NL-AMS1 Amsterdão
- Painel: https://hub.upcloud.com/server/00147842-5d79-4290-a9ce-a0c49645aa3e/overview
- Custo: US$ 0,00 no ato (trial US$ 10, restam US$ 9,99, ~6d23h), recorrente US$ 3,50/mês após o trial

## Acesso do OptiPlex (configurado e testado)
- SSH config no OptiPlex (`~/.ssh/config`, 600):
  ```
  Host skyline-vps
      HostName 94.237.108.183
      User root
      IdentityFile ~/.ssh/id_ed25519
  ```
- Comando pronto para o Allan, no OptiPlex: **`ssh skyline-vps`**
  (ou `ssh root@94.237.108.183`)
- Login testado do OptiPlex antes e depois do hardening e do reboot. OK.

## Hardening aplicado e verificado (10/12/2026)
- `apt update` + `upgrade` completo, incluindo kernel 5.15.0-203 → **5.15.0-208** (reboot feito, 0 pacotes pendentes)
- SSH (`/etc/ssh/sshd_config.d/99-hardening.conf`, verificado com `sshd -T`):
  - `PasswordAuthentication no`, `PermitRootLogin prohibit-password` (efetivo: `without-password`),
    `KbdInteractiveAuthentication no` (cobre o `ChallengeResponseAuthentication` depreciado),
    `PubkeyAuthentication yes`, `X11Forwarding no`, `MaxAuthTries 3`
- `/root/.ssh/authorized_keys`: **1 chave só** — a do OptiPlex (`ssh-ed25519 ... allan@debian-pc-130`). Sem senha root.
- UFW ativo, default deny incoming: só `22/tcp` liberado (v4+v6). 80/443 **não** abertos.
- fail2ban ativo, jail `sshd` habilitada (maxretry 5, bantime 3600s), a ler `/var/log/auth.log`.
- `unattended-upgrades` ativo (`20auto-upgrades`: Update-Package-Lists 1, Unattended-Upgrade 1).
- Portas a escutar: só `sshd` na 22 (além do `systemd-resolve` em 127.0.0.53:53, localhost). Nenhum outro serviço exposto.
- Bots já a bater à porta minutos após o deploy (registado em `/var/log/auth.log`): <bot-ip-1> e <bot-ip-2> a tentar utilizador `deploy` inexistente — bloqueados (sem senha, sem utilizador válido). O hardening chegou a tempo.

## Próximo passo (NÃO iniciado)
- Migração do Skyline e do Moltbook para este VPS — separada, um serviço de cada vez, com backup, só com o sim do Allan por passo.
- Antes de migrar: abrir 80/443 no UFW só quando houver serviço web para servir; planear DNS/túnel (Cloudflare) e migração de dados (`tokens.json`, `meet_data.json`, `pilots.db`, docroots) — nada disso foi tocado.
- Produção no OptiPlex **não** foi tocada.
