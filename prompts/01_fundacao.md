# Etapa 01 · Fundação do projeto

Leia o CLAUDE.md. Monte a base do projeto:

1. Estrutura de pastas da seção 4 do CLAUDE.md, `pyproject.toml` (Python 3.12), `ruff`, `pytest` e `pre-commit`.
   - Ambiente local com **uv** (a máquina de desenvolvimento tem Python 3.14 no sistema; não use o Python do sistema): `uv python pin 3.12`, dependências no `pyproject.toml`, `uv sync` para criar o `.venv`, e comandos rodados como `uv run pytest`, `uv run ruff check`, `uv run alembic ...`. Versione `uv.lock` e `.python-version`.
   - Os containers usam a imagem `python:3.12-slim`, para a versão local e a do servidor serem a mesma.
2. `docker-compose.yml` com: `api` (FastAPI/uvicorn), `worker`, `db` (PostgreSQL 16 com pgvector) e `caddy` (HTTPS). Volumes persistentes para banco e mídia.
3. `app/core/config.py` com pydantic-settings. As variáveis vêm de `.env` (crie `.env.example` sem valores reais):
   - Banco e segurança: `DATABASE_URL`, `ENCRYPTION_KEY`.
   - WhatsApp: `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WABA_ID`, `BSP_PROVIDER` (`meta_direct` | `360dialog` | `outro`).
   - IA: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `MODEL_FAST=claude-haiku-5-5`, `MODEL_SMART=claude-sonnet-5-5`, `MODEL_TRANSCRIBE=gpt-4o-mini-transcribe`.
   - Google Drive (**OAuth da conta do escritório**, não conta de serviço): `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GOOGLE_OAUTH_REFRESH_TOKEN`, `GOOGLE_DRIVE_ROOT_NAME="Assistente Surminski"`.
   - Rotina: `PROCESS_INTERVAL_MINUTES=15`, `RETENTION_RAW_MEDIA_DAYS=30`.

   Não crie `GOOGLE_SERVICE_ACCOUNT_JSON` nem `DRIVE_FOLDER_ID`. A conta do escritório é um Gmail comum: conta de serviço não tem cota no "Meu Drive" e os uploads falham. Os IDs das pastas do Drive não vão no `.env`: o próprio sistema cria as pastas na etapa 09 e guarda os IDs no banco. Trate `GOOGLE_OAUTH_CLIENT_SECRET` e `GOOGLE_OAUTH_REFRESH_TOKEN` como segredos (nunca em log, nunca no repositório).
4. `app/core/crypto.py`: criptografia simétrica (Fernet/AES-GCM) para campos sensíveis (texto de mensagem, transcrição, CPF, e-mail, endereço), com helpers e um tipo SQLAlchemy `EncryptedText`.
5. `app/core/logging.py`: logging estruturado (JSON) com um **filtro que mascara** CPF, e-mail, telefone, corpo de mensagem e tokens OAuth. Escreva teste que prove o mascaramento.
6. Modelos iniciais e a primeira migração Alembic:
   - `Contact` (wa_id, nome no perfil, telefone, classificação, excluído, timestamps)
   - `Message` (wamid único, contact_id, direção in/out, origem `api|app_echo|history|export`, tipo, texto criptografado, timestamp, raw_event_id)
   - `Media` (message_id, mime, caminho criptografado, status de processamento, transcrição/extração criptografada)
   - `RawEvent` (payload criptografado, hash para idempotência, recebido_em, processado)
7. `scripts/check_pii.py`: procura padrões de CPF, e-mail e telefone reais fora de `tests/fixtures/`. Ligue-o ao pre-commit.
8. Endpoint `GET /health`.

Critério de aceite: `docker compose up` sobe tudo, `pytest` passa e a migração roda. O `.env.example` traz as três variáveis `GOOGLE_OAUTH_*` e nenhuma variável de conta de serviço. Termine com o resumo da sessão.
