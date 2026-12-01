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
- Eventos com erro: `SELECT id, attempts, last_error_type, next_attempt_at FROM raw_events WHERE NOT processed;`. Depois de 5 tentativas, o evento sai da fila e aparece um alerta em `system_alerts`. Para tentar de novo, depois de corrigir a causa: `UPDATE raw_events SET attempts = 0, next_attempt_at = NULL WHERE id = <id>;`.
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

## Deploy na VPS
A definir na etapa 13.
