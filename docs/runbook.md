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

## Deploy na VPS
A definir na etapa 13.
