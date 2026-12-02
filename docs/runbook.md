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

## Webhooks do WhatsApp (etapa 02)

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
3. O worker importa a cada `IMPORT_INTERVAL_SECONDS`. Agora: `docker compose exec worker python -m app.worker.jobs process-imports`.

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

## Deploy na VPS
A definir na etapa 13.
