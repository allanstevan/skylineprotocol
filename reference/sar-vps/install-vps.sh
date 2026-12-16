#!/usr/bin/env bash
# Instala SAR + painel + check Confluent no VPS. Rodar como root no VPS.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

if ! command -v sar >/dev/null; then
  apt-get update -qq
  apt-get install -y -qq sysstat >/dev/null
fi
sed -i 's/^ENABLED=.*/ENABLED="true"/' /etc/default/sysstat || echo 'ENABLED="true"' >> /etc/default/sysstat
systemctl enable --now sysstat >/dev/null 2>&1 || true
# primeira coleta imediata pra nao esperar 10min
/usr/lib/sysstat/sa1 1 1 || true
ls -la /var/log/sysstat/ | tail -n 3

install -d -o allan -g allan /home/allan/sar_dashboard
install -o allan -g allan -m 755 /tmp/sar-vps/generate_sar.py /home/allan/sar_dashboard/generate_sar.py
install -o allan -g allan -m 755 /tmp/sar-vps/server.py /home/allan/sar_dashboard/server.py
install -o allan -g allan -m 755 /tmp/sar-vps/confluent_check.py /home/allan/sar_dashboard/confluent_check.py

cat > /etc/systemd/system/skyline-sar-panel.service <<'UNIT'
[Unit]
Description=Skyline SAR panel VPS (127.0.0.1:8080 only)
After=network.target

[Service]
Type=simple
User=allan
WorkingDirectory=/home/allan/sar_dashboard
ExecStart=/usr/bin/python3 /home/allan/sar_dashboard/server.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/skyline-sar-generate.service <<'UNIT'
[Unit]
Description=Gera painel SAR do VPS

[Service]
Type=oneshot
User=allan
ExecStart=/usr/bin/python3 /home/allan/sar_dashboard/generate_sar.py
UNIT

cat > /etc/systemd/system/skyline-sar-generate.timer <<'UNIT'
[Unit]
Description=Gera painel SAR do VPS a cada 5min

[Timer]
OnBootSec=1min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
UNIT

cat > /etc/systemd/system/skyline-confluent-check.service <<'UNIT'
[Unit]
Description=Check autenticacao Confluent (metadata, sem consumir)

[Service]
Type=oneshot
User=allan
EnvironmentFile=/home/allan/skyline_kafka/consumer.env
ExecStart=/home/allan/skyline_kafka/venv/bin/python /home/allan/sar_dashboard/confluent_check.py
UNIT

cat > /etc/systemd/system/skyline-confluent-check.timer <<'UNIT'
[Unit]
Description=Check Confluent a cada 2min

[Timer]
OnBootSec=30s
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now skyline-sar-panel.service skyline-sar-generate.timer skyline-confluent-check.timer >/dev/null
systemctl start skyline-confluent-check.service
systemctl start skyline-sar-generate.service
sleep 1
echo "--- health.json ---"
curl -s http://127.0.0.1:8080/health.json; echo
echo "--- panel ---"
curl -s -o /dev/null -w "%{http_code} %{size_download} bytes\n" http://127.0.0.1:8080/
ss -tlnp | grep 8080
systemctl is-active skyline-sar-panel skyline-sar-generate.timer skyline-confluent-check.timer sysstat
ps -o pid,rss,cmd -C python3 | grep -E "sar_dashboard|PID"
free -m | head -n 2
