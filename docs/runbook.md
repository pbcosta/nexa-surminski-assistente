# Runbook

## Desenvolvimento local

```bash
cp .env.example .env          # preencha: POSTGRES_PASSWORD, ENCRYPTION_KEY, DATABASE_URL
uv sync                       # cria .venv com Python 3.12
uv run pre-commit install     # liga ruff + check_pii nos commits
docker compose up -d --build  # db, migrate, api, worker, caddy
curl -k https://localhost/health
uv run pytest                 # testes de banco precisam do serviço db no ar
```

Gerar uma chave de criptografia:

```bash
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

**Guarde a `ENCRYPTION_KEY` num cofre fora do servidor.** Sem ela, os dados cifrados não podem ser recuperados.

## Migrações

```bash
uv run alembic revision --autogenerate -m "descrição"   # revise o arquivo gerado
uv run alembic upgrade head
```

Nas migrações, as colunas cifradas aparecem como `sa.Text()`. Não importe código do app nelas.

## Webhooks do WhatsApp (etapa 02): DESLIGADOS (D40)

Nesta fase `WHATSAPP_CLOUD_ENABLED=false`: a rota não existe (404), o worker não agenda `process-raw` e os comandos `process-raw`, `download-media` e `purge-raw-events` recusam rodar. API e worker registram `whatsapp_cloud=disabled` ao subir. As instruções abaixo valem só se a API for religada.

### Como religar (só com decisão registrada em `docs/decisoes.md`)
1. Contratar a conta Meta (ou BSP) **em nome do escritório** e registrar a decisão.
2. No `.env`, descomentar e preencher o bloco "Desligado nesta fase" e pôr `WHATSAPP_CLOUD_ENABLED=true`.
3. `docker compose up -d --force-recreate api worker` e conferir `whatsapp_cloud=enabled` no log.
4. Seguir os passos do provedor abaixo. Rodar a suíte inteira: os testes da etapa 02 usam a fixture `whatsapp_enabled`.
5. Atualizar `docs/lgpd.md` (Meta/BSP voltam à lista de fornecedores).

URL pública: `https://<DOMAIN>/webhooks/whatsapp`. O sistema **só recebe**. Não existe rota de envio.

### Meta direta (`BSP_PROVIDER=meta_direct`)
1. No app da Meta, em WhatsApp → Configuração → Webhook, cadastre a URL acima e o `WHATSAPP_VERIFY_TOKEN`. A Meta faz um GET com `hub.challenge`, e a API responde com o desafio.
2. Assine os campos `messages`, `smb_message_echoes`, `history` e `smb_app_state_sync`.
3. Preencha `WHATSAPP_APP_SECRET`. Sem ele, todo POST recebe 401.

### 360dialog (`BSP_PROVIDER=360dialog`)
1. Gere o segredo: `python -c "import secrets; print(secrets.token_urlsafe(48))"` e coloque em `WHATSAPP_WEBHOOK_SECRET`.
2. Cadastre a URL de webhook na 360dialog. Se der para enviar um cabeçalho personalizado, use `X-Webhook-Secret: <segredo>`. Se não der, use `https://<DOMAIN>/webhooks/whatsapp?token=<segredo>`.
3. Preencha `D360_API_KEY` (usada no download de mídia).
4. **Ainda falta confirmar o modo de autenticação na documentação da 360dialog** (docs/decisoes.md, D13).

### Fila de eventos
- O webhook só grava o evento bruto cifrado. O worker normaliza a cada `RAW_EVENTS_INTERVAL_SECONDS`.
- Processar agora: `docker compose exec worker python -m app.worker.jobs process-raw`.
- Eventos com erro: `SELECT id, attempts, last_error_type, next_attempt_at FROM raw_events WHERE NOT processed;`. Depois de 5 tentativas, o evento sai da fila e aparece um alerta em `system_alerts`. Para tentar de novo, depois de corrigir a causa e **dentro de 72 h** da primeira falha (depois disso o payload é apagado; use a importação): `UPDATE raw_events SET attempts = 0, next_attempt_at = NULL WHERE id = <id>;`.
- Progresso do histórico: `SELECT phase, chunk_order, progress FROM history_sync_chunks ORDER BY 1, 2;`.

### Simulador (só dados fictícios)
```bash
uv run python scripts/simulate_webhook.py list
uv run python scripts/simulate_webhook.py write          # regenera tests/fixtures/webhooks/
WHATSAPP_APP_SECRET=<o mesmo da API> uv run python scripts/simulate_webhook.py post \
    --url http://localhost:8000/webhooks/whatsapp --mode meta_direct
WHATSAPP_WEBHOOK_SECRET=<o mesmo da API> uv run python scripts/simulate_webhook.py post \
    --url http://localhost:8000/webhooks/whatsapp --mode 360dialog
```
Nunca use o simulador contra a base de produção.

## Mídia, transcrição e leitura de documentos (etapa 03)

### Fluxo e jobs
| Job | Quando | O que faz |
|---|---|---|
| `process-raw` | a cada `RAW_EVENTS_INTERVAL_SECONDS` | normaliza webhooks e **baixa a mídia** logo em seguida (a URL da Meta vale 5 min; o ID, 7 dias) |
| `process-media` | a cada `PROCESS_INTERVAL_MINUTES` | aplica a classificação dos contatos à mídia e transcreve/lê a de clientes e leads |
| `purge-media` | diário, `RETENTION_PURGE_HOUR` (padrão 03:00) | apaga arquivos brutos processados há mais de `RETENTION_RAW_MEDIA_DAYS` dias |

Rodar sob demanda: `docker compose exec worker python -m app.worker.jobs <job>` (também existe `download-media`).

### Status da mídia
- `pending`: aguardando download. `awaiting_classification`: baixada e cifrada; contato ainda não é cliente/lead.
- `downloaded`: na fila de processamento. `processed`: texto extraído. `skipped`: guardado sem texto (vídeo, docx, planilha) ou não baixado (figurinha).
- `failed`: falhou (download: 6 tentativas; processamento: `MEDIA_MAX_ATTEMPTS`). Abre alerta em `system_alerts`.
- `purged`: arquivo apagado (retenção, ou contato pessoal/excluído).

Consultas úteis (só metadados):
```sql
SELECT status, count(*) FROM media GROUP BY 1;
SELECT id, status, attempts, last_error_type, next_attempt_at FROM media WHERE status IN ('pending','downloaded','failed');
SELECT date_trunc('month', created_at) AS mes, service, model, sum(input_tokens), sum(output_tokens),
       sum(audio_seconds), count(*) FILTER (WHERE NOT success) AS erros
  FROM usage_logs GROUP BY 1, 2, 3 ORDER BY 1;
```
Tentar de novo depois de corrigir a causa: `UPDATE media SET status = 'downloaded', attempts = 0, next_attempt_at = NULL WHERE id = <id> AND storage_path IS NOT NULL;` (ou `status = 'pending'` se o download falhou e o ID ainda vale).

### Configuração
- Chaves: `OPENAI_API_KEY` (áudio) e `ANTHROPIC_API_KEY` (PDF escaneado e imagens), ambas em nome do escritório. Sem chave, o processamento é **suspenso** sem gastar tentativas (aparece `mídia: processamento suspenso` no log).
- `ffmpeg`/`ffprobe` vêm na imagem Docker. Para rodar os testes reais de áudio no host: `sudo apt install ffmpeg` (sem ele, um teste é pulado).
- Ajustes: `MEDIA_MAX_ATTEMPTS`, `TRANSCRIBE_LANGUAGE`, `TRANSCRIBE_SEGMENT_SECONDS`, `PDF_MIN_CHARS_PER_PAGE`, `PDF_MAX_VISION_PAGES`, `RETENTION_RAW_MEDIA_DAYS`, `RETENTION_PURGE_HOUR`, `FFMPEG_BIN`, `FFPROBE_BIN`.
- Arquivos em `MEDIA_DIR/AAAA/MM/<uuid>.bin`, cifrados. Faça backup junto com o banco e com a `ENCRYPTION_KEY`; sem a chave, os arquivos são ilegíveis.

## Importação de conversas exportadas (etapa 04)

1. Preencha `PANEL_USER` e `PANEL_PASSWORD` (mínimo de 16 caracteres) no `.env` e recrie a API. Sem isso, o painel responde 503. **Provisório até a etapa 11 (D28).**
2. Abra `https://<DOMAIN>/painel/importar`, envie o `.zip` e, se pedido, confira contato, período e totais.
3. O worker importa a cada `IMPORT_INTERVAL_SECONDS` e, logo em seguida, roda a cadeia dos contatos importados. Agora: `docker compose exec worker python -m app.worker.jobs process-imports`.

- Limites: `IMPORT_MAX_ZIP_MB` (1024), `IMPORT_MAX_UNZIPPED_MB` (2048), 100 MB por anexo.
- Situação (só metadados): `SELECT id, status, attempts, last_error_type, n_new, n_duplicate, n_media FROM chat_imports ORDER BY id DESC;`. Falha: até 3 tentativas; depois o zip é apagado e abre alerta.
- Erro 429 no painel: aguarde o `Retry-After` (15 min por IP; até 60 s se o IP não for conhecido). Reiniciar a API zera os contadores.
- **A rede do compose mudou** (sub-rede fixa 172.30.42.0/24). Quem já tinha os serviços no ar precisa de `docker compose down` e `docker compose up -d` (sem `-v`, para não apagar os dados). Se a sub-rede conflitar, troque-a junto com o IP do Caddy e o `--forwarded-allow-ips`.

## Classificação e exclusão de contatos (etapa 05)

**Antes da migração 0005, faça backup.** A primeira varredura do worker apaga, sem volta, o payload dos eventos já processados (conforme `RAW_EVENT_PAYLOAD_RETENTION_HOURS`).

- Tela: `https://<DOMAIN>/painel/contatos`.
- Jobs: `classify-contacts` (antes de `process-media`, no mesmo ciclo), `purge-contacts` (a cada `PURGE_CONTACTS_INTERVAL_SECONDS`) e `purge-raw-events` (junto com `process-raw`).
- Variáveis (padrão): `CLASSIFY_MIN_CONFIDENCE` 0.8, `CLASSIFY_MIN_MESSAGES` 3, `CLASSIFY_MAX_WAIT_HOURS` 24, `CLASSIFY_QUIET_MINUTES` 10, `CLASSIFY_BATCH` 50, `CLASSIFY_MAX_ATTEMPTS` 3, `CLASSIFY_SAMPLE_FIRST` 10, `CLASSIFY_SAMPLE_LAST` 30, `CLASSIFY_SAMPLE_MAX_CHARS` 9000, `PERSONAL_PURGE_GRACE_HOURS` 72, `RAW_EVENT_PAYLOAD_RETENTION_HOURS` 0. As duas últimas não passam de 72: acima disso o sistema não inicia.
- **Semana de conexão do número:** para inspecionar os primeiros eventos reais, a NEXA pode subir `RAW_EVENT_PAYLOAD_RETENTION_HOURS` (até 72). Volte a 0 depois.
- Situação (só metadados): `SELECT classification, excluded, count(*) FROM contacts GROUP BY 1, 2;` e `SELECT id, purge_after, content_purged_at FROM contacts WHERE purge_after IS NOT NULL OR content_purged_at IS NOT NULL;`.
- Sem `ANTHROPIC_API_KEY`, a classificação fica suspensa sem gastar tentativas.

## Modo exportação (etapa 05b)

- Telas: `/painel/importar` (vários `.zip` de uma vez, progresso, Desfazer), `/painel/desatualizadas`, `/painel/aparelhos` (tokens do iPhone).
- App do Android: `/painel/manifest.webmanifest` e `/painel/sw.js` são públicos e precisam de HTTPS. O service worker não guarda cache: depois de um deploy, não há nada para limpar no celular.
- Atalho do iPhone: `POST /api/importacoes/atalho` (receita em `docs/atalho_iphone.md`).
- Variáveis (padrão): `UPLOAD_TOKEN_DAYS` 180, `UPLOAD_TOKEN_MAX_PER_HOUR` 30, `IMPORT_UNDO_DAYS` 7, `EXPORT_STALE_DAYS` 7.
- Migração 0006: preenche a cobertura dos contatos com as importações já feitas e marca essas importações como processadas.

### Uma importação falhou
1. Situação (só metadados): `SELECT id, status, channel, associated_by, attempts, last_error_type, n_new, processed_at FROM chat_imports ORDER BY id DESC LIMIT 20;`.
2. `failed` depois de 3 tentativas: o zip já foi apagado e há alerta em `system_alerts`. Corrija a causa (`last_error_type`) e peça à advogada para exportar e enviar de novo. A deduplicação evita duplicar.
3. Recusa na hora (422): a mensagem em português aparece na tela ou na notificação do iPhone. Nada fica guardado.
4. `awaiting_confirmation` vencida (`IMPORT_CONFIRM_HOURS`): é cancelada e o zip apagado; basta enviar de novo.
5. Atalho com 401: token vencido ou revogado (`SELECT id, device_name, expires_at, revoked_at, last_used_at FROM upload_tokens;`). Criar outro no painel.

### Reprocessar um contato
- Rodar a cadeia de novo para um contato: `UPDATE contacts SET pipeline_requested_at = now() WHERE id = <id>;` e depois `docker compose exec worker python -m app.worker.jobs run-pipeline`.
- Cadeia pendente: `SELECT id, pipeline_requested_at FROM contacts WHERE pipeline_requested_at IS NOT NULL;`.
- Mídia com falha: ver "Mídia, transcrição e leitura de documentos".

## Cadastro de clientes (etapa 06)

- Roda na cadeia pós-importação (passo `registration`) e no fim de `process-media` (varredura). Sob demanda: `docker compose exec worker python -m app.worker.jobs extract-registrations`.
- Variáveis (padrão): `REGISTRATION_MAX_CALLS_PER_RUN` 20, `REGISTRATION_CHUNK_MAX_CHARS` 12000, `REGISTRATION_CONTEXT_MESSAGES` 3, `REGISTRATION_BATCH` 20, `REGISTRATION_MAX_ATTEMPTS` 3.
- Migração 0007: tabelas `clients` e `field_evidences` e a coluna `media.registration_read_at`. Os cadastros nascem na primeira varredura depois do deploy, para todo cliente e lead (o histórico já importado é lido aos poucos, dentro do teto).
- Situação (só metadados): `SELECT c.contact_id, c.kind, c.reviewed, c.extracted_up_to_message_id, c.extract_attempts, c.extract_next_attempt_at FROM clients c ORDER BY c.contact_id;` e `SELECT field, status, invalid, source, count(*) FROM field_evidences GROUP BY 1, 2, 3, 4;`.
- Custo: `SELECT date_trunc('day', created_at), count(*), sum(input_tokens), sum(output_tokens) FROM usage_logs WHERE service = 'registration_extraction' GROUP BY 1 ORDER BY 1 DESC;`.
- Alerta `registration_failed:<contato>`: um bloco foi pulado depois de 3 falhas. Veja `usage_logs.error_type`. Para ler de novo o contato inteiro (as sugestões já gravadas não se duplicam): `UPDATE clients SET extracted_up_to_message_id = 0 WHERE contact_id = <id>; UPDATE media SET registration_read_at = NULL WHERE message_id IN (SELECT id FROM messages WHERE contact_id = <id>);` e rode o job.

## Ficha do caso e registro diário (etapa 07)

- Roda na cadeia pós-importação (passo `daily_log_and_case_sheet`, depois do cadastro) e no fim de `process-media` (varredura). Sob demanda: `docker compose exec worker python -m app.worker.jobs update-case-files`.
- Variáveis (padrão): `IMPORT_MAX_LLM_CALLS` 40, `DAILY_LOG_CHUNK_MAX_CHARS` 12000, `DAILY_LOG_MAX_DAYS_PER_CALL` 10, `DAILY_LOG_SMART_THRESHOLD` 40, `DAILY_LOG_MEDIA_WAIT_HOURS` 6, `CASE_FILES_BATCH` 20, `CASE_FILES_MAX_ATTEMPTS` 3, `LLM_DAILY_BUDGET_USD` 5.0 e `LLM_PRICES_USD` (JSON).
- E-mail de alerta: `ALERT_EMAIL_TO`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` e `SMTP_SECURITY` (`starttls` ou `ssl`). Sem `SMTP_HOST` ou `ALERT_EMAIL_TO`, o alerta fica só no painel e no log.
- Migração 0008: tabelas `daily_logs` e `case_sheets`, e as colunas `contact_id`, `chat_import_id`, `cache_read_tokens`, `cache_write_tokens` e `cost_usd` em `usage_logs`. As linhas antigas de `usage_logs` ficam sem custo. Depois do deploy, a varredura gera registros e fichas de todo cliente e lead aos poucos, dentro dos tetos.
- A imagem passa a copiar `templates/` (área, categoria e status vêm da aba `Listas`). Se a advogada pedir uma opção nova, amplie o intervalo do nome definido no template e recrie API e worker.
- Situação (só metadados): `SELECT contact_id, pending_days, dirty, attempts, next_attempt_at, generated_at, scanned_at FROM case_sheets ORDER BY contact_id;` e `SELECT contact_id, count(*), sum(audio_count), bool_and(sheet_applied) FROM daily_logs GROUP BY 1;`.
- Gasto do dia (São Paulo): `SELECT service, model, count(*), round(sum(cost_usd), 4) FROM usage_logs WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'America/Sao_Paulo') AT TIME ZONE 'America/Sao_Paulo' GROUP BY 1, 2;`. Custo por importação: `SELECT chat_import_id, count(*), round(sum(cost_usd), 4) FROM usage_logs WHERE chat_import_id IS NOT NULL GROUP BY 1 ORDER BY 1 DESC;`.
- Alertas:
  - `llm_budget:AAAA-MM-DD`: teto do dia atingido. Os resumos voltam sozinhos à meia-noite. Para liberar antes, suba `LLM_DAILY_BUDGET_USD` e recrie o worker.
  - `daily_logs_pending:<contato>`: dias antigos ainda sem resumo. Eles andam nas varreduras, do mais recente para o mais antigo.
  - `case_files_failed:<contato>`: a IA falhou 3 vezes. Veja `usage_logs.error_type`. A próxima varredura tenta de novo.
- Refazer todos os registros de um contato (custa chamadas): `DELETE FROM daily_logs WHERE contact_id = <id>; UPDATE case_sheets SET content = NULL, dirty = true WHERE contact_id = <id>;` e rode o job.

## Deploy na VPS
A definir na etapa 13.
