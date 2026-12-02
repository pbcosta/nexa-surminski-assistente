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

## 2026-12-01 · Etapa 03 (mídia, transcrição e leitura de documentos)

### D20 · Mídia só é processada para cliente ou lead (decisão da usuária)
- Toda mídia é baixada e cifrada assim que o evento é processado, para todos os contatos (a URL da Meta expira).
- Transcrição e leitura (envio a OpenAI/Anthropic) só para contatos `client` ou `lead`. Os demais ficam com status `awaiting_classification`.
- Quando o contato vira cliente ou lead, a varredura `sync_media_with_classification` (início de cada `process-media`) põe as mídias na fila automaticamente. A etapa 05 e o painel só precisam mudar `classification`/`excluded`.
- Contato pessoal ou na lista de exclusão: arquivo cifrado e textos extraídos são apagados (`purged`). Mídia pendente desses contatos nem é baixada.
- Mensagem apagada (D16): a mídia dela recebe o mesmo tratamento (arquivo e textos apagados).
- **Para a etapa 05:** a classificação usa só o texto das mensagens e o nome do perfil, nunca transcrições. Casos duvidosos vão para a fila "Revisar contatos", e não para a transcrição.

### D21 · Retenção conta a partir do fim do processamento
- `processed_at` marca o fim: sucesso, falha definitiva ou tipo ignorado. `purge-media` apaga só o arquivo bruto de `processed`, `failed` e `skipped` com `processed_at` mais antigo que `RETENTION_RAW_MEDIA_DAYS`. Os textos ficam.
- Nunca apaga mídia `pending`, `awaiting_classification` ou `downloaded`.
- Arquivos são apagados do disco só **depois** do commit no banco. Se o commit falhar, o registro continua apontando para o arquivo.

### D22 · Fernet mantido para arquivos de mídia (revisão da D03)
- O maior arquivo do WhatsApp tem 100 MB; ~140 MB cifrado cabe na memória do worker. Ganho de um esquema por blocos (AES-GCM em streaming) não compensa a complexidade agora. Rever se o volume crescer.

### D23 · Vídeo, figurinha e outros documentos
- Vídeo: **só guardado** (decisão da usuária, 2026-12-02). É baixado e cifrado como qualquer mídia, fica `skipped`, sem texto, e segue a retenção. Nada vai para a OpenAI ou a Anthropic.
- Figurinha: não é baixada (`skipped`).
- Documentos sem leitor (docx, planilhas etc.): baixados e cifrados, mas sem texto (`skipped`). O arquivo segue a retenção.

### D24 · PDF: pypdf + pypdfium2
- Texto com `pypdf` (sem IA). Se a média ficar abaixo de `PDF_MIN_CHARS_PER_PAGE` (100), as páginas são renderizadas com `pypdfium2` (wheel própria, sem poppler no sistema) até `PDF_MAX_VISION_PAGES` (20) e enviadas ao `MODEL_FAST`. O excedente fica anotado no texto.
- Imagens (e páginas) são reduzidas a 1568 px no lado maior e recodificadas em JPEG sem EXIF.

### D25 · Transcrição e visão: detalhes das APIs
- OpenAI: formatos aceitos flac, mp3, mp4, mpeg, mpga, m4a, ogg, wav, webm; limite de 25 MB por arquivo; `gpt-4o-mini-transcribe` só aceita `response_format=json`; `language` ISO-639-1 (`pt`). O uso pode vir em tokens ou em segundos; gravamos o que vier.
- O ffmpeg converte para Opus/OGG mono 16 kHz 32 kbit/s quando o formato não é aceito, o arquivo passa de 24 MB ou o áudio passa de `TRANSCRIBE_SEGMENT_SECONDS` (600 s, em trechos). A documentação não informa limite de duração; os trechos são precaução.
- Anthropic: `MODEL_FAST` com `output_config.effort = "low"` (transcrição fiel, não raciocínio) e saída estruturada (`output_config.format` com JSON Schema) para imagens. `stop_reason = refusal` falha a mídia sem nova tentativa; `max_tokens` conta como erro.
- **Atenção:** a documentação da OpenAI informa que o `gpt-4o-mini-transcribe` **será desligado em 26/02/2027** e recomenda o `gpt-transcribe`. A troca é só de `MODEL_TRANSCRIBE`, mas afeta custo: decidir com a advogada antes de fevereiro de 2027.

### D26 · Fila de mídia no PostgreSQL e falhas
- Mesma técnica da D15: `FOR UPDATE SKIP LOCKED`, uma transação por item. O processador usa `FOR NO KEY UPDATE` porque o `UsageLog`, gravado em outra sessão durante a chamada de IA, referencia a linha da mídia.
- Download: até 6 tentativas (recuo 2 a 32 min). Processamento: até `MEDIA_MAX_ATTEMPTS` (3), recuo 2, 4 min. Esgotadas, `failed` + alerta técnico.
- Arquivo ilegível ou recusa do modelo: falha de imediato. Chave de API ou ffmpeg ausente: o ciclo é suspenso sem gastar tentativa.
- `UsageLog` é gravado em sessão própria: o custo fica registrado mesmo se o processamento falhar.

### D27 · Regra de permissão do Claude Code ancorada na raiz
- A regra `Read(./media/**)` bloqueava `app/services/media/`. A usuária trocou por `Read(/media/**)` e `Read(/data/**)` (relativas à raiz do projeto).

### Referências consultadas (2026-12-01)
- https://developers.openai.com/api/docs/guides/speech-to-text
- https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create
- Documentação da API Anthropic (visão, saída estruturada, `effort`), via guia oficial do SDK Python.

## 2026-12-02 · Etapa 04 (importação de conversas exportadas)

### D28 · HTTP Basic no painel é PROVISÓRIO: a etapa 11 precisa removê-lo
- Decisão da usuária. O login com 2FA só chega na etapa 11. **Não pode ir para produção** (checklist da etapa 13).
- Autenticação numa única dependência (`require_panel_user`), para a troca não mexer nas rotas. `PANEL_USER` e `PANEL_PASSWORD` (mínimo de 16 caracteres); sem isso, 503. Só HTTPS. Comparação em tempo constante. POST exige `Origin` próprio e `X-Requested-With` (CSRF).
- Bloqueio após 5 erros seguidos. IP público conhecido: 15 min, só para ele (IPv6 por /64). IP não determinado (privado, gateway, inválido): espera crescente por usuário, de 2 a 60 s.
- IP real: Caddy com IP fixo (172.30.42.10) e uvicorn com `--forwarded-allow-ips` só para ele (antes era `*`). O Caddy ignora o X-Forwarded-For recebido de fora.
- Limites aceitos: contadores em memória (um processo, zeram ao reiniciar); no modo por usuário, um ataque contínuo ainda pode atrasar a advogada.

### D29 · Só telefone associa sozinho (decisão da usuária)
- O telefone (com ou sem 55 e nono dígito) precisa apontar para um único contato. Nome só sugere. Telefone digitado mostra o contato antes de confirmar.
- Contato sem classificação: a tela oferece cliente, lead ou decidir depois (padrão). A importação nunca muda a classe sozinha.

### D30 · Zip cifrado em blocos e upload em corpo bruto
- Multipart gravaria o zip em claro em `/tmp`. O corpo é cifrado em blocos de 4 MB e o `zipfile` lê por um leitor com `seek`. Nada é extraído pelo nome do zip.

### D31 · Deduplicação um a um, nos dois sentidos
- Direção + horário (±1 min) + texto normalizado; mídia por hash do arquivo ou tipo e ordem. A linha da API fica e só ganha o que falta. Preenche `unavailable` e `failed` sem arquivo.
- Mensagem sem par: `origin = export`, `wamid = export:<HMAC>`. Se a mesma mensagem chegar depois por webhook, a exportada adota o wamid real. O plano previa só `history`; vale também para tempo real, porque o export pode conter mensagens cujo webhook ainda está na fila.
- A exportada que cai perto de uma mensagem apagada, sem outro par, é tratada como a apagada. Preferimos perder uma mensagem a recuperar conteúdo retirado (D16).
- Trava por contato (`pg_advisory_xact_lock`): uma importação grande faz esperar os webhooks que tragam mensagens daquele contato.

### D32 · Formatos aceitos e limites conhecidos
- Android e iOS em português, dia/mês/ano, fuso America/Sao_Paulo. Grupo é recusado. Data inválida recusa o arquivo inteiro.
- Data em mês/dia/ano com valores ambíguos (dia até 12) não é detectável. Linha digitada que imite um cabeçalho do mesmo formato vira mensagem.
- **Pendente:** os marcadores vieram de fontes públicas (abaixo), não da documentação do WhatsApp. Validar com export real de cada celular, usando conversa fictícia.

### Referências consultadas (2026-12-02)
- https://caddyserver.com/docs/caddyfile/directives/reverse_proxy
- https://github.com/Pustur/whatsapp-chat-parser
- https://raw.githubusercontent.com/KnugiHK/WhatsApp-Chat-Exporter/main/Whatsapp_Chat_Exporter/exported_handler.py
- Resumos de busca (páginas não abertas): https://www.threadrecap.com/en/blog/whatsapp-export-timestamp-formats , https://github.com/rwxce/memory-archive/pull/6 , https://github.com/ooshimakenji/whatsapp-organizer , https://github.com/t-leribeiro/palantir/pull/8
- Código do `ProxyHeadersMiddleware` do uvicorn instalado.

## 2026-12-02 · Etapa 05 (classificação de contatos)

### D33 · Classes, limiar e fila de revisão
- `cliente`→`client`, `lead`→`lead`, `pessoal`→`personal`, `fornecedor_ou_outro`→`supplier_other`, `incerto`→`uncertain`. A IA só decide contato `unknown` e só promove `lead`; nunca mexe em decisão da advogada.
- Abaixo de `CLASSIFY_MIN_CONFIDENCE` (0,8), em qualquer classe: "Revisar contatos", nunca exclusão. O mesmo para recusa, falhas esgotadas e conversa sem texto (esta sem chamar a IA).
- Espera 3 mensagens com texto (ou 24 h) e 10 min sem mensagem nova, para não decidir no meio do histórico.
- A chamada ocorre sem trava; se algo mudou no meio, o resultado é descartado.

### D34 · Amostra mínima e mascarada
- Primeiras 10 e últimas 30 mensagens, até 9.000 caracteres, só texto digitado e nome do perfil (D20). CPF, e-mail e telefone mascarados por `mask_text` antes de qualquer corte. A regra do log foi ampliada (CPF com espaços, 9 separado, sem DDD, internacional) e continua uma só.
- Limites: nome e endereço escritos na conversa não são mascarados; um CPF partido em duas mensagens não é reconhecido.

### D35 · Carência de 72 h para pessoal pela IA (decisão da usuária; ajusta D20)
- Motivo: a exclusão é irreversível e a Meta não reenvia o histórico. `PERSONAL_PURGE_GRACE_HOURS`, máximo 72.
- Na carência: cifrado, sem download, transcrição, envio ou busca; mensagens novas descartadas; remoções feitas no WhatsApp continuam valendo. Desfazer leva para revisão.
- Pessoal manual, exclusão e "Apagar agora": sem carência, só após confirmação no servidor (totais conferidos; 409 se a conversa mudou).
- Confirmação extra (digitar EXCLUIR) para quem é ou já foi cliente/lead (`ever_client_or_lead`) ou tem `SAFEGUARDS`.

### D36 · O que sobra depois do expurgo
- Hash do telefone, marcas de bloqueio e `audit_logs` (ação, ID, quem, quando). `contacts.wa_id` passou a ser anulável. A lista mostra só ID e data; para tirar alguém, a advogada digita o telefone, e o contato renasce do zero.
- `downgrade` para 0004 é recusado se houver contato só com hash (perderia o bloqueio).
- O número e o nome do contato citados na conversa de **outro** contato são conteúdo desse outro e não são apagados.

### D37 · Prazo do payload de `raw_events` (decisão da usuária; ajusta D14 e D15)
- `RAW_EVENT_PAYLOAD_RETENTION_HOURS`: padrão 0 (esvazia ao processar), máximo 72. O hash do corpo original fica, e a idempotência não muda. Na **semana de conexão do número**, a NEXA pode subir o valor para inspecionar os primeiros eventos reais e depois voltar a 0.
- Com falha: até o sucesso, com teto de 72 h desde a primeira falha (`first_failed_at` não reinicia). Não tentado: não vence, porque apagar perderia mensagem nunca lida.
- Contato bloqueado: trechos removidos no recebimento e, se o bloqueio veio depois, dos payloads guardados. Lote misto mantém o que é dos outros. Formato não interpretável que cite bloqueado: descartado, com alerta.
- Ajuste ao plano: depois da remoção, o payload só é descartado se o bloqueado ainda for parte da conversa. Telefone citado no texto de outro contato não derruba a mensagem desse outro.

### D38 · Lead → cliente
- Filtro local por expressões decide se vale chamar a IA; só ela promove, com `cliente` ≥ 0,8 ("assinei" pode ser a rescisão). Limite aceito: sinal só em áudio não promove (D20).

### D39 · Travas
- Toda gravação trava o contato e relê o bloqueio. O expurgo espera as gravações em curso e limpa os eventos brutos fora da transação do contato (evita impasse com a fila).
