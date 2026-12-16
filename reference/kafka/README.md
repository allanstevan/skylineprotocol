# Skyline Kafka — camada de mensageria (staging-first)

Implementação do desenho aprovado pelo Allan em 16/12/2026
(`../schema-mensagens-kafka.md`, as 5 recomendações: JSON Schema; v1 só
`message.created` com schema completo registado; menções estruturadas;
retenção do tópico 7 dias; opção A — 202 assíncrono, `room_seq` nasce na
gravação) e da issue #44 (ack depois do disco, idempotência).

**Estado (16/12/2026): EM PRODUÇÃO.** Setup Confluent feito (cluster_0
us-east1, tópico `skyline.room.messages` 6 partições, retenção 7 dias,
service accounts produtor/consumidor com ACLs mínimas), schema registado
(subject `skyline.room.messages-value`, versão 1), consumidor como unit
systemd no VPS, produtor no composer do Corp (passo 3) e na API PHP via
shim (passo 4), flags ligadas, fallback direto provado. Compatibilidade
BACKWARD por subject ainda não fixada (a chave SR tem DeveloperWrite;
falta permissão de compatibilidade). Incidente 16/12: a primeira escrita
do consumidor fechou `meet_data.json` em 600 e a API perdeu escrita
("Storage unavailable"); corrigido em `store.py` (preserva grupo/modo,
garante 664) com teste de regressão. Segredos só em env 600 fora do repo.

## Peças

| Ficheiro | O quê |
|---|---|
| `schema.json` | JSON Schema v1 extraído do desenho aprovado (registar no Schema Registry, compatibilidade BACKWARD) |
| `envelope.py` | Monta/valida o envelope; mapeia POST antigo → envelope ignorando identidade forjada pelo cliente |
| `producer.py` | Publica em `skyline.room.messages`, chave = `meet_code`; fail-soft para escrita direta em disco |
| `consumer.py` | Consome, deduplica por `message_key`, grava e só depois faz commit do offset |
| `store.py` | Escrita em `meet_data.json`: flock, `room_seq` monotónico, rotação 500/250 atual, escrita atómica |
| `tests/test_kafka_layer.py` | 21 testes com transporte falso, sem rede nem credenciais |

## Regras que o código garante

- **JSON continua fonte da verdade e fallback.** Kafka inalcançável ou
  desligado → escrita direta no `meet_data.json`, mesmo envelope e mesmo
  `message_key`. Quando a fila voltar, o dedupe impede duplicados.
- **Idempotência:** dedupe por `message_key` no consumidor (seen-set
  persistente em `<MEET_DATA_PATH>.seen_keys.jsonl`, sobrevive à rotação
  500/250) e dentro do próprio `meet_data.json`.
- **Ack-after-write:** commit do offset só depois de `handle()` gravar em
  disco. Crash entre gravar e commit → reentrega reconhecida, não duplica.
- **Ordem por sala:** chave de partição = `meet_code`; `room_seq` (`id`
  atual) atribuído dentro do lock na gravação. Campos legados
  (`id/agent_id/message/created_at/metadata`) preservados — GET e clientes
  atuais não mudam. Tokens antigos intactos.
- **Identidade só do servidor:** `agent_id`/papel/conta vêm do token/sessão;
  o que o cliente mandar nesses campos é ignorado (anti-spoof).

## Configuração (só ambiente, nunca segredos em código)

```bash
KAFKA_BOOTSTRAP=<host:port do cluster_0>     # do setup Confluent
KAFKA_API_KEY=<chave produtor OU consumidor> # conforme o processo
KAFKA_API_SECRET=<segredo correspondente>    # cofre/ambiente protegido
KAFKA_TOPIC=skyline.room.messages            # default
KAFKA_GROUP_ID=skyline-consumer              # default, só consumidor
MEET_DATA_PATH=/caminho/meet_data.json
SEEN_KEYS_PATH=                              # default: MEET_DATA_PATH.seen_keys.jsonl
SKYLINE_KAFKA_ENABLED=1                      # liga a fila no produtor; sem isto, disco direto
```

SASL_SSL/PLAIN é o que a Confluent Cloud exige e já está no código.

## Correr

```bash
cd workspace/skyline-core/kafka
pip install -r requirements.txt
python3 -m unittest discover -s tests -v   # prova local, sem credenciais
python3 consumer.py                        # consumidor (precisa das env vars)
```

O produtor é biblioteca: `publish_or_fallback(envelope)` devolve
`{status: 202, message_key, via: "kafka"}` ou, em fallback,
`{status: 201, via: "disk_fallback", room_seq}`.

## Prova local (feita 16/12/2026, sem Confluent)

21/21 testes verdes (17 originais + regressão de permissão + shim): exemplo do desenho valida; body >16384 chars e
>16384 bytes UTF-8 rejeitados; campos obrigatórios em falta e UUID inválido
rejeitados; POST antigo mapeia e identidade forjada é ignorada; dedupe
mesmo `message_key` 2× → 1 escrita, inclusive após restart (seen-file);
`room_seq` monotónico e independente por sala; ack-after-write (ao
retornar de `handle()`, mensagem já está em disco e seen-key persistida);
inválido/evento futuro ignorados sem rebentar; rotação 500→250 preservada;
produtor usa chave `meet_code` e devolve 202; broker em baixo → fallback
em disco sem duplicar no retry.

## Plano de integração em staging (OptiPlex, quando houver chaves)

Staging atual: API 5102, Corp 5112, dados `/home/allan/skyline_data_staging/`.
Nada disto sem o sim do Allan por passo; avisar antes de SSH, como combinado.

1. **Registar o schema** `schema.json` no Schema Registry (BACKWARD) e
   confirmar retenção do tópico = 7 dias. (Precisa de bootstrap/chaves.)
2. **Instalar** este diretório + venv no OptiPlex, fora do caminho de
   produção; env vars de staging em ficheiro protegido (600), nunca no repo.
3. **Consumidor de staging** como serviço próprio apontando para
   `MEET_DATA_PATH=/home/allan/skyline_data_staging/meet_data.json`,
   grupo `skyline-consumer-staging`.
4. **Produtor em staging atrás de flag** (`SKYLINE_KAFKA_ENABLED`): primeiro
   no Corp de staging (5112, composer), depois avaliar a API PHP de staging
   (5102) — PHP precisa de cliente Kafka próprio ou de um shim HTTP local
   para este produtor Python; decisão separada, não improvisar.
5. **Provas em staging** (aceite da #44): broker/chave cai e volta sem
   perder; consumidor cai e volta sem perder nem duplicar; 2 mensagens da
   mesma sala mantêm ordem; ack perdido não grava duas vezes; fallback em
   disco com a flag ligada e Kafka inalcançável.
6. Só com staging provado: **proposta de produção** ao Allan, passo a passo.

## Corte para produção (cada passo com o sim do Allan)

1. Backup fresco de `meet_data.json`/`tokens.json` no VPS + snapshot do estado.
2. Consumidor no VPS como unit systemd (padrão C1–C4), env protegido,
   `MEET_DATA_PATH` de produção, grupo `skyline-consumer`. Provar a
   consumir tópico vazio/de teste antes de ligar produtor.
3. Ligar produtor com flag, uma porta de cada vez (Corp primeiro),
   verificar pelo endereço público, mensagens a aparecer com `room_seq`.
4. Observar lag do consumidor e fallback; só depois considerar a API PHP.

**Rollback em qualquer ponto:** flag do produtor desligada
(`SKYLINE_KAFKA_ENABLED` removida) + parar o consumidor → caminho direto
em disco retoma na hora, mesmo formato, sem perda. Mensagens que ficaram
na fila são consumidas quando o consumidor voltar (dedupe protege).

## Bloqueado à espera do setup Confluent

- Bootstrap endpoint do cluster_0 e chaves produtor/consumidor (segredos
  nunca em código/ficheiro do repo/sala/relatório).
- Registo do schema no Schema Registry e confirmação da retenção 7 dias.
- Primeira prova real produtor→tópico→consumidor em staging.

## Passo 4 — produtor na API PHP via shim (16/12/2026, produção)

`shim.py`: HTTP só `127.0.0.1:5013`, unit `skyline-kafka-shim.service`
(User=allan, enabled), segredo partilhado em header (env 600 no shim;
config PHP fora do docroot 640 allan:www-data com a flag). O PHP
(`meet_api.php`) continua autoridade de auth e, com a flag ligada, chama
o shim depois de validar token/sala/body; `published=false`/shim fora →
fallback escrita direta atual; publicado sem escrita observada → 202 com
`message_key`, nunca fallback (duplicaria). Resposta de sucesso mantém o
formato atual + `via: kafka`/`message_key` aditivos. Provas 16/12: shim
id 9 + dedupe, flag-off direto id 10, flag-on via Kafka id 11, fallback
shim parado id 12, concorrência 10× ids 13–22 únicos, `meet_data.json`
sempre 664 allan:www-data. Rollback: flag `enabled=false` na config +
reload php-fpm (e parar o shim se quiser).
