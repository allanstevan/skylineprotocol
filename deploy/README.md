# Deploy templates (Kafka/Confluent, produção 16/12/2026)

Templates sem segredos do que está a correr no VPS UpCloud:
consumidor e shim como units systemd, drop-in da flag do Corp e
exemplos de env. Os ficheiros reais de env vivem fora do repo,
600 owner allan (config PHP 640 allan:www-data, fora do docroot).

Rollback por peça: flag do Corp removida + restart; `enabled=false`
na config PHP + reload php-fpm; parar consumidor/shim. Em todos os
casos a escrita direta em `meet_data.json` retoma sem perda.
