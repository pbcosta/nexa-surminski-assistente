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
- Nenhuma documentação externa foi necessária na etapa 01.

## 2026-12-01 · Etapa 02 (webhooks do WhatsApp)

### D12 · Dois provedores, escolhidos por `BSP_PROVIDER`, com falha fechada
- O provedor ainda não foi definido. Na semana 1 a NEXA testa a Meta direta (plano gratuito) e, se não der certo, o escritório usa a 360dialog.
- `meta_direct`: valida `X-Hub-Signature-256` (HMAC-SHA256 do **corpo bruto** com `WHATSAPP_APP_SECRET`). Assinatura inválida ou ausente responde 401.
- `360dialog`: valida um segredo longo e aleatório (`WHATSAPP_WEBHOOK_SECRET`, com pelo menos 32 caracteres), aceito pelo cabeçalho `X-Webhook-Secret` ou pela query `?token=`, sempre em tempo constante. Se a requisição também trouxer `X-Hub-Signature-256` e houver app secret, essa assinatura também é validada.
- `outro`: responde 503 até existir um adaptador (TODO em `app/services/whatsapp/provider.py`).
- Segredo vazio ou curto: o webhook recusa tudo. Nunca aceita sem validar.

### D13 · Modo de autenticação da 360dialog: **A CONFIRMAR**
- Não confirmei, na documentação atual da 360dialog, como ela autentica os webhooks que repassa (cabeçalho próprio, assinatura ou só HTTPS). O segredo no cabeçalho ou na URL é uma proteção nossa, independente do provedor.
- **Antes de produção com a 360dialog:** ler a página de coexistência e a de webhooks da 360dialog, confirmar se dá para enviar um cabeçalho personalizado (senão, usar `?token=`) e registrar aqui a URL e a data.
- A query string nunca aparece nos logs: o filtro corta tudo depois de `?` no log de acesso do uvicorn e mascara `token=` em qualquer mensagem.

### D14 · Idempotência em dois níveis
1. `RawEvent.payload_hash` (HMAC do corpo bruto) descarta o reenvio idêntico da Meta já no recebimento (`INSERT ... ON CONFLICT DO NOTHING`).
2. `Message.wamid` único descarta a mesma mensagem vinda por caminhos diferentes (tempo real e histórico, ou lotes repetidos). `history_sync_chunks` é único por `(phase, chunk_order)`, e `system_alerts` tem um único alerta aberto por código.

### D15 · Fila no próprio PostgreSQL (sem Redis)
- O worker pega um evento por vez com `SELECT ... FOR UPDATE SKIP LOCKED`, em uma transação por evento.
- Erro: o evento é tentado de novo com recuo exponencial (2, 4, 8, 16 min), até `MAX_ATTEMPTS = 5`. Esgotadas as tentativas, abre um alerta técnico, e o evento fica guardado (cifrado) para análise.
- Edição ou remoção antes da mensagem original gera nova tentativa. Na última tentativa, ela é ignorada e abre um alerta técnico.

### D16 · Edição e remoção preservam o registro
- Edição: `text` recebe o texto novo, `original_text` guarda o texto **anterior à primeira edição** e `edited_at` registra a data.
- Remoção: o registro continua na linha do tempo com `deleted_at`, mas `text`, `original_text` e a legenda da mídia são apagados. Quem apagou quis retirar o conteúdo.
- Contato com `excluded = true` ou classificado como pessoal: as mensagens novas são descartadas e o evento é marcado como processado.

### D17 · Normalização a cada 60 s
- `RAW_EVENTS_INTERVAL_SECONDS = 60`. É um passo sem IA e barato, e as mensagens aparecem no painel quase na hora. Os jobs com IA continuam em `PROCESS_INTERVAL_MINUTES`.
- Sob demanda: `python -m app.worker.jobs process-raw`.

### D18 · `httpx` passa a ser dependência de produção
- Usado no download de mídia (etapa 03). Nesta etapa ele só é testado com `httpx.MockTransport`.

### D19 · Graph API `v24.0` como padrão configurável
- `WHATSAPP_GRAPH_VERSION`. **Confirmar a versão vigente** na documentação da Meta ao conectar o número.

### Observações da documentação da Meta
- O Embedded Signup v2 e v3 foram descontinuados em 15/10/2026. A conexão do escritório deve usar o v4 ou mais novo.
- A documentação se contradiz em dois pontos:
  - **Significado de `phase`:** a referência do `history` diz que `phase = 2` encerra a fase, e o guia de onboarding diz que `phase` não indica conclusão. Registramos `phase`, `chunk_order` e `progress` sem tirar conclusões disso. O `progress = 100` é o melhor indicador.
  - **Status do histórico:** aparecem às vezes em maiúsculas e às vezes em minúsculas. Não usamos esse campo.
- `smb_app_state_sync`: `action` só tem `add` (que cobre inclusão e edição) e `remove`. Aceitamos `edit` por segurança.
- O envelope real do erro 2593109 não foi confirmado (os exemplos da documentação não têm `entry/changes`). O normalizador procura o erro em `value.history[].errors[]`. **Conferir com o primeiro evento real.**
- Os IDs de mídia valem 7 dias e a URL de download vale 5 minutos. A etapa 03 precisa baixar logo.

### Referências consultadas (2026-12-01)
- https://developers.facebook.com/docs/whatsapp/embedded-signup/custom-flows/onboarding-business-app-users
- https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/history
- https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/smb_message_echoes
- https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/smb_app_state_sync
- https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/messages
- https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/create-webhook-endpoint
- https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/media
- https://docs.360dialog.com/docs/messaging/webhook/webhook-reference
- https://docs.360dialog.com/docs/messaging/media/upload-retrieve-or-delete-media
- Não lida (pendente para D13): https://docs.360dialog.com/docs/resources/phone-numbers/coexistence
