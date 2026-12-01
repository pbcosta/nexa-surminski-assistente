# Registro de decisões

Formato: data · decisão · motivo · alternativas descartadas.

## 2026-12-01 · Etapa 01 (fundação)

### D01 · Ambiente com uv e Python 3.12 fixo
- `.python-version` = 3.12, `requires-python = ">=3.12,<3.13"`, `uv.lock` versionado.
- Containers usam `python:3.12-slim` com o mesmo `uv.lock` (`uv sync --frozen`).
- Motivo: a máquina de desenvolvimento tem Python 3.14 no sistema. Fixar a versão garante que o ambiente local e o servidor sejam iguais.

### D02 · SQLAlchemy síncrono (psycopg 3)
- Motivo: volume baixo (um escritório com uma advogada). O código síncrono é mais simples de ler, testar e depurar. O FastAPI roda rotas `def` num pool de threads.
- Alternativa descartada: asyncpg/SQLAlchemy async, que traz mais complexidade sem ganho real nesse volume.

### D03 · Criptografia com Fernet (`MultiFernet`)
- `ENCRYPTION_KEY` aceita várias chaves separadas por vírgula. A primeira cifra e todas decifram, o que permite trocar a chave sem migração imediata.
- Alternativa descartada: AES-GCM manual, que exigiria tratar o número único (nonce) de cada cifragem e a versão da chave à mão. O Fernet já é autenticado (HMAC) e é amplamente usado.
- Custo: o Fernet ocupa cerca de 1,4× o tamanho do texto. Para mídias grandes, isso deve ser revisto na etapa 03, se necessário.

### D04 · Índice cego (HMAC) para valores buscáveis
- `hmac_digest()` = HMAC-SHA256 com subchave derivada (HKDF, `info="surminski/blind-index/v1"`) da **primeira** chave de `ENCRYPTION_KEY`.
- Usado em `RawEvent.payload_hash` (idempotência) e `Contact.wa_id_hash` (busca por contato).
- Motivo: um SHA-256 puro de um telefone pode ser revertido por força bruta (o espaço de telefones é pequeno). Já o HMAC exige a chave.
- **Atenção:** ao trocar a chave principal, os índices `*_hash` precisam ser recalculados. Isso será documentado no runbook (etapa 13).

### D05 · `wa_id`, telefone e nome do perfil cifrados
- Aprovado pela advogada/responsável em 2026-12-01. São dados pessoais. A busca é feita pelo `wa_id_hash`.

### D06 · Variável extra `DOMAIN`
- Domínio público usado pelo Caddy para emitir o certificado HTTPS. O padrão é `localhost`, com certificado interno do Caddy em desenvolvimento. Aprovado em 2026-12-01.
- Também foram adicionadas `POSTGRES_USER/PASSWORD/DB` (usadas pelo container do banco), `MEDIA_DIR` e `LOG_LEVEL`.

### D07 · Migrações num serviço `migrate` dedicado
- O `docker compose` roda `alembic upgrade head` uma vez. Os serviços `api` e `worker` só sobem depois que ele termina com sucesso.
- Motivo: evita condição de corrida entre `api` e `worker` migrando ao mesmo tempo.

### D08 · Postgres exposto só no loopback
- `127.0.0.1:5432` permite rodar `alembic` e `pytest` no host. Na VPS, revisar na etapa 13 (pode ser removido).

### D09 · Logging JSON próprio, com filtro de PII
- Sem biblioteca extra. Mascara pelo nome do campo e por padrão de texto (CPF, e-mail, telefone, Bearer, tokens Google/Meta/Anthropic/OpenAI, `verify_token=` em URLs).
- Campos `*_id` (IDs técnicos) não passam pelos padrões, para continuarem legíveis. Exceção: `wa_id`, que é sempre removido.
- Efeito colateral aceito: números longos no texto livre do log (ex.: timestamp de 10 dígitos) podem ser mascarados como telefone. Para metadados, use campos `extra` numéricos.

### D10 · Testes de banco em base descartável
- `tests/test_db.py` cria e apaga `<banco>_test`. Nunca roda `downgrade` no banco de trabalho. É pulado se o Postgres estiver fora do ar.

### D11 · `/docs` e `/openapi.json` desligados
- O painel é privado. Não há motivo para expor o esquema da API.

### Pendências conhecidas
- Aviso de descontinuação do Starlette (`httpx` → `httpx2` no `TestClient`). Não instalei o `httpx2` nesta sessão: o pacote não foi verificado e a instalação foi bloqueada. Reavaliar quando o FastAPI mudar a dependência oficialmente.

### Referências consultadas
- Nenhuma documentação externa foi necessária nesta etapa (a etapa 02 consulta a da Meta).
