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
- **Revista na D59 (10/12/2026):** `MODEL_TRANSCRIBE = gpt-transcribe`.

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

## 2026-12-09 · Etapa 05b (modo exportação)

### D40 · WhatsApp Cloud API desligada; exportação como canal único
- **Motivo:** o escritório recusou o custo da API (conta Meta/BSP e mensalidade). A única entrada passa a ser o `.zip` que a advogada exporta ("Exportar conversa" → "Anexar mídia").
- `WHATSAPP_CLOUD_ENABLED=false` (padrão). Com `false`: o router de webhooks não é registrado (`/webhooks/whatsapp` responde 404); o worker não agenda `process_raw_events` (que inclui o prazo dos eventos brutos e o download da Meta); os comandos manuais `process-raw`, `download-media` e `purge-raw-events` recusam rodar; nenhuma variável `WHATSAPP_*`, `WABA_ID`, `BSP_PROVIDER` ou `D360_*` é exigida (no `.env.example`, ficam no bloco comentado "Desligado nesta fase"); API e worker registram `whatsapp_cloud=disabled` ao subir.
- **Código dormente:** nada de `app/services/whatsapp/` foi apagado. Os testes das etapas 02 e 03 rodam com a flag ligada (fixture `whatsapp_enabled`).
- A mídia do export já chega com o arquivo e nasce `downloaded` ou `awaiting_classification`. Por garantia, o download da Meta ignora `origin = export`.
- **Como religar:** registrar a decisão aqui; contratar conta Meta (ou BSP) em nome do escritório; descomentar e preencher o bloco do `.env`; `WHATSAPP_CLOUD_ENABLED=true`; recriar API e worker; seguir "Webhooks do WhatsApp" no runbook. A deduplicação (D31) já casa export e webhook.

### D41 · Android por app instalável (PWA); iPhone por atalho com token de envio
- **Android:** o painel virou PWA (`/painel/manifest.webmanifest`, `display: standalone`, `share_target` POST multipart, campo `file`, aceita `application/zip`, `application/x-zip-compressed` e `.zip`). O service worker (`/painel/sw.js`) **não guarda nada em cache**: nem os estáticos. Isso é mais restritivo que o prompt pedia, e a instalação não depende de cache. Ao receber o compartilhamento, ele segura o arquivo **só na memória** e abre `/painel/importar?compartilhado=1`. A página pede o arquivo e o envia em corpo bruto para a rota cifrada (D30). Se a sessão expirou, o navegador pede login ao abrir a página e o envio continua. Se o service worker tiver sido encerrado ou não estiver instalado, a tela mostra "abra o painel e envie de novo"; o arquivo continua no WhatsApp. A rota `/painel/compartilhar` no servidor nunca lê o corpo (não usa `/tmp`) e só redireciona com esse aviso.
- Manifesto, ícones e service worker são **públicos** (o navegador os baixa sem login) e não têm dado de cliente. Todas as telas e rotas de conteúdo continuam exigindo o login.
- **Limite aceito:** o Chrome pode manter blobs grandes num armazenamento temporário do próprio navegador enquanto o arquivo está na memória do service worker. Isso não depende do nosso código, e o arquivo some quando é liberado.
- **Samsung Internet:** o caniuse indica suporte ao `share_target` desde a versão 12. Há bugs antigos corrigidos (TWA na 14.2.1, WebAPK na 12.1.2.5). **Pendente:** teste em aparelho real (Chrome e Samsung Internet) e Playwright na etapa 11. O plano B é a tela de upload.
- **iPhone:** o Safari não aceita share target, e todos os navegadores do iPhone usam o mesmo motor (WebKit bug 194593, citado no prompt; página não aberta). A saída é um atalho do app Atalhos, com `POST /api/importacoes/atalho` e `Authorization: Bearer`.
  - `UploadToken`: o banco guarda só o HMAC; o token aparece uma vez (texto e botão de copiar); vence em `UPLOAD_TOKEN_DAYS` (180); o painel avisa 15 dias antes; pode ser revogado em Configurações → Aparelhos.
  - O token só envia: as outras rotas exigem o login do painel e respondem 401 a ele. Token ausente, errado, revogado ou vencido recebe 401 "Não autorizado.", sempre igual. Há limite de `UPLOAD_TOKEN_MAX_PER_HOUR` (30) envios por token, contado em memória como na D28.
  - **Exceção à D30:** a rota aceita multipart (opção "Formulário" do Atalhos), lido por um parser próprio em streaming (`chat_import/multipart.py`) direto para o cifrador, sem `/tmp` e sem `python-multipart`.
  - Com telefone ou alias conhecido, a importação roda na própria requisição e a resposta diz "Conversa associada a CLI-0003: 12 mensagens novas.". Conversa nova fica "aguardando confirmação", sem IA. A resposta não traz nome, telefone nem conteúdo. `CLI-NNNN` é o ID do contato, sem dado pessoal.
  - O token entra no atalho como **pergunta de importação**; o link do iCloud é compartilhado sem token (`docs/atalho_iphone.md`). O log mascara qualquer `sa_envio_…`.
- **QR do token: pendente.** A dependência `segno` não pôde ser adicionada nesta sessão (instalação de pacote negada). O token sai em texto com botão de copiar. Decidir se entra `segno` (pura Python) na etapa 11.
- **Por que não app nativo agora:** exigiria conta paga de desenvolvedor da Apple, um Mac ou build em nuvem e publicação na App Store ou TestFlight. Fica como evolução se o atalho não atender.

### D42 · Limites do export e do painel
- A central de ajuda do WhatsApp (pt-BR, Android e iPhone) **não informa** limite de mensagens nem de tamanho. Diz só que, com mídia, "as mídias mais recentes serão anexadas", e que mensagens de visualização única (e temporárias, no computador) não são exportadas.
- Fontes não oficiais coincidem em cerca de 10 mil mensagens com mídia e 40 mil sem. Uma delas diz que, acima do corte de mídia, as antigas vêm como "mídia oculta" em vez de cortadas. Por isso a tela fala em "cerca de" e "segundo fontes não oficiais".
- Mensagens apagadas não vêm (o export traz só o marcador "Mensagem apagada", que já tratamos). Figurinhas não são lidas (D23). O horário vem só até o minuto (Android) ou o segundo (iOS); a deduplicação já usa janela de ±1 min (D31).
- `IMPORT_MAX_ZIP_MB=1024` e `IMPORT_MAX_UNZIPPED_MB=2048` **mantidos**. Sem limite oficial, cortar mais recusaria exports legítimos com muitos áudios. Quando o arquivo ficar grande demais, a orientação é exportar sem mídia e reexportar com mídia depois (a mídia que faltava é preenchida). **Validar com export real**, junto com a pendência da D32.

### D43 · Alias da conversa (lembrar a associação)
- Tabela `chat_aliases` guarda só o HMAC do título normalizado: `title` (nome no arquivo, Android) e `author` (autor das mensagens do contato, Android e iOS). Telefone não vira alias, porque a D29 já cobre. Também guarda `confirmed_by`.
- A associação é automática só quando: (1) os aliases encontrados apontam para **um único** contato; (2) **um único** autor do arquivo casa com um alias de autor; e (3) ao menos uma mensagem do arquivo **já está gravada** para o contato (deduplicação D31, sem IA). A tela informa "associada a CLI-0003 pela importação anterior" e oferece o Desfazer.
- Homônimo, nome trocado no celular ou nenhuma mensagem em comum → volta a pedir confirmação. Alias de contato bloqueado: a importação é recusada e o zip apagado. O expurgo apaga os aliases do contato (`PURGE_STEPS`).

### D44 · Cadeia logo após importar
- A importação concluída marca `contacts.pipeline_requested_at`. O worker roda a cadeia para esses contatos logo depois da fila de importação, no mesmo job: classificação (se `unknown`) → [só cliente/lead] mídia → cadastro → registro/ficha → índice → Drive → planilha.
- Passos ainda inexistentes ficam como `None` em `pipeline.POST_IMPORT_STEPS` e são ignorados. Cada etapa troca o `None` pela função do seu job.
- Uma falha num passo não impede os outros, e a varredura periódica continua como rede de segurança. Ao terminar, `chat_imports.processed_at` marca "Processado". Um pedido novo que chegue durante a cadeia não se perde.
- **Ajuste à D33:** no export o histórico chega inteiro, então a cadeia não espera os "10 min sem mensagem nova". O mínimo de mensagens com texto continua; abaixo dele, quem decide é a varredura.
- Cobertura: `contacts.last_import_at` e `contacts.covered_until` (última mensagem do export mais recente, que nunca volta para trás). O resumo mostra "N mensagens novas desde DD/MM/AAAA HH:MM". A tela "Conversas desatualizadas" lista cliente/lead sem importação há mais de `EXPORT_STALE_DAYS` (7). "Status ativo" ainda não existe; a etapa 06/07 acrescenta o filtro.

### D45 · Desfazer (decisão da usuária)
- Disponível por `IMPORT_UNDO_DAYS` (7) em qualquer importação concluída (painel ou atalho). Remove só as mensagens que ela criou (`messages.chat_import_id`), com mídia, arquivo cifrado e transcrição. Etapas seguintes registram em `undo.UNDO_HOOKS` os seus dados derivados.
- **Não desfaz:** a classificação do contato, o alias, a mídia que a importação só completou numa mensagem existente, nem o custo de IA já gasto (`usage_logs` fica). Fica na trilha `import_undone` (contato, quem, quando). A cobertura é recalculada e a cadeia, pedida de novo.

### D46 · Correções nos testes
- O teste "nenhuma rota de envio" (etapa 02) **não verificava nada**: no FastAPI 0.165, `app.routes` traz os routers incluídos como `_IncludedRouter`, sem `path`. Agora `tests/route_helpers.all_routes` percorre os routers, e o teste confere a lista exata de rotas de escrita.
- A fixture `web` limpa o cache de configuração depois de definir o usuário do painel (falhava ao rodar um arquivo de teste isolado).
- `app.main.create_app()` monta a aplicação conforme a flag; `app = create_app()` continua sendo o ponto de entrada do uvicorn.
- `.claude/settings.json`: a regra `Read(./.env.*)` bloqueava o `.env.example`. A pedido da usuária, foi trocada por `.env.local`, `.env.production`, `.env.*.local` e `.env.prod*`; o `.env` real continua bloqueado.

### Referências consultadas (2026-12-09)
- https://faq.whatsapp.com/1180414079177245 (e `?cms_platform=android`, `?cms_platform=iphone`)
- https://support.apple.com/guide/shortcuts/request-your-first-api-apd58d46713f/ios
- https://developer.mozilla.org/en-US/docs/Web/Manifest/Reference/share_target
- https://developer.chrome.com/articles/web-share-target
- https://caniuse.com/mdn-manifests_webapp_share_target
- https://forum.developer.samsung.com/t/bug-share-target-api-doesn-t-receive-files-in-twas/13001
- https://forum.developer.samsung.com/t/bug-pwa-webapk-installation-fails/7475
- Fontes não oficiais sobre os limites (só resumos de busca): https://dev.to/chattopdf/whatsapp-chat-export-complete-guide-iphone-android-zip-pdf-2026-10lo , https://www.tenorshare.com/whatsapp-tips/whatsapp-export-more-than-40000-messages.html , https://maketecheasier.com/export-whatsapp-chat-history-pc/

## 2026-12-10 · Etapa 06 (cadastro de clientes)

### D47 · Código legível do cliente = ID do contato (decisão da usuária)
- `CLI-NNNN` continua sendo `contact_code(contact_id)`, o mesmo que o atalho do iPhone já mostra (D41). Assim a advogada não vê dois números para a mesma pessoa.
- **Consequência aceita:** a numeração tem buracos, porque contatos pessoais e de fornecedores também ocupam números. Um `Client` por contato (`clients.contact_id` único). O lead que vira cliente mantém o cadastro e o código.

### D48 · Filtro local e teto de chamadas (decisão da usuária)
- A primeira importação traz meses de histórico. Para não mandar tudo ao `MODEL_FAST`, o texto digitado só vai à IA se tiver **sinal de dado cadastral**: sequência de 5 ou mais dígitos, `000.000`, "@", ou palavras como rua, avenida, bairro, CEP, CPF, RG, "moro", "meu nome", apto. Junto vão `REGISTRATION_CONTEXT_MESSAGES` (3) mensagens vizinhas de cada lado, porque o endereço costuma vir picado ("Canoas" sozinho não tem sinal). **Transcrições de áudio e textos de documentos vão sempre.**
- Os blocos têm até `REGISTRATION_CHUNK_MAX_CHARS` (12.000) caracteres. Há um teto de `REGISTRATION_MAX_CALLS_PER_RUN` (20) chamadas por contato e por rodada; o que passar fica para a varredura seguinte.
- Marcas d'água: `clients.extracted_up_to_message_id` (texto digitado) só avança até antes do primeiro bloco ainda não lido, e `media.registration_read_at` marca cada mídia lida. Assim nada é perdido nem lido duas vezes, e um áudio transcrito depois também entra.
- **Limite aceito:** um dado digitado sem nenhum sinal e longe de qualquer mensagem com sinal não é lido. Por exemplo, "Ana Paula Souza" escrito sozinho, sem "meu nome é". Nesse caso a advogada corrige à mão.

### D49 · Valor vigente, sobrescrita e deduplicação
- O campo do `Client` guarda o valor **vigente**: o último confirmado ou, sem confirmado, a sugestão válida mais recente. A etapa 09 precisa do nome sugerido enquanto o conferido não existe. O valor é recalculado a partir de `field_evidences` sempre que algo muda.
- Valor confirmado **nunca** é sobrescrito. Um valor novo e diferente vira sugestão pendente ("O cliente informou novo valor para logradouro e número em 02/12/2026. O valor confirmado foi mantido."). Ao confirmar o novo, o antigo passa a `rejeitado` com a nota "Substituído por outro valor confirmado." Não foi criado um quarto status: o prompt define três.
- Uma sugestão nova num cadastro já conferido **não** desmarca o `conferido`, porque os dados confirmados continuam valendo. A pendência aparece na lista de sugestões.
- Chave de deduplicação: campo + HMAC do valor normalizado + HMAC do trecho normalizado (`uq_field_evidences_key`). Valor já sugerido ou confirmado não é gravado de novo, mesmo vindo de outra mensagem. Valor rejeitado não volta **para o mesmo trecho**, nem depois de "Desfazer" e reimportar (as mensagens recriadas têm IDs novos, mas o trecho é o mesmo). Se o cliente repetir o valor rejeitado noutra mensagem, ele volta como sugestão, conforme o prompt.
- Desfazer (`UNDO_HOOKS`): as sugestões das mensagens removidas são apagadas. As confirmadas e rejeitadas ficam, porque são decisão da advogada e a rejeitada impede a volta, mas perdem o trecho e o vínculo com a mensagem.
- Funções de conferência em `registration/review.py`: confirmar, rejeitar, corrigir (a mesma validação local; CPF inválido é recusado) e marcar conferido. Cada uma fica na trilha, sem o valor. A tela fica para a etapa 11.

### D50 · A IA não pode inventar
- Saída estruturada (`output_config.format`, JSON Schema com `anyOf` objeto | `null` por campo): `valor`, `message_id` (o `id` da mensagem no bloco, `t<id>` para texto e `d<id>` para mídia), `trecho` e `confianca`.
- Validação local de cada campo: o `message_id` precisa existir no bloco, o trecho precisa aparecer **literalmente** na mensagem (comparação sem acento, sem diferença de maiúsculas e com espaços normalizados), e o valor precisa estar dentro do trecho. Para CPF e CEP, compara os dígitos; nos demais campos, cada palavra do valor. Se falhar, o campo é descartado em silêncio. Isso barra, por exemplo, a UF deduzida pela cidade.
- O prompt pede só os dados **do próprio contato**, não do ex-cônjuge, dos filhos, do empregador ou da advogada. **Limite:** quando a mãe fala pelo filho, o cadastro é dela; o dado de terceiros fica de fora e a advogada completa à mão.
- O texto enviado à IA **não é mascarado**, porque extrair CPF e endereço é o objetivo. Por isso a extração só roda para cliente ou lead (`visible_contact()`), e só os blocos com sinal (D48) saem do servidor.
- Validações locais: CPF por dígito verificador e formato `000.000.000-00`. CPF com 11 dígitos e verificador errado fica como evidência `invalid` ("CPF inválido informado em ...: não será usado"), não pode ser confirmado e nunca vai para o cadastro; com outra quantidade de dígitos, é descartado. E-mail por formato, CEP com 8 dígitos e UF entre as 27 siglas (o nome do estado por extenso vira a sigla).

### D51 · Nome e telefone
- Nome completo: ao menos duas palavras além de "da/de/do/dos/das/e", sem dígitos nem símbolos. O nome lido em **documento** (foto ou PDF) tem preferência sobre o digitado, mesmo que seja mais antigo. Se ele divergir do nome salvo na agenda (`saved_name` ou `profile_name`), a evidência ganha a nota "Nome do documento difere do nome salvo na agenda.". Apelido contido no nome do documento não conta como divergência.
- Telefone: sempre `contacts.phone`, ou seja, da associação confirmada na importação (D29), formatado `(51) 91111-0000`. Nunca vem do texto da conversa.

### D52 · Ligações com as outras etapas
- Passo `registration` na cadeia pós-importação (`pipeline.POST_IMPORT_STEPS`), depois da mídia. Na varredura periódica, `process_media` chama `extract_registrations` no fim do ciclo. Job sob demanda: `extract-registrations`.
- Expurgo: `purge_registration` roda antes das mensagens; `clients` e `field_evidences` estão em `COVERED_TABLES`. `SAFEGUARDS`: cadastro conferido ou com algum campo confirmado exige a confirmação extra (EXCLUIR).
- Falhas da IA: até `REGISTRATION_MAX_ATTEMPTS` (3), com espera crescente (2, 4 min). Depois disso o bloco é **pulado**, para não travar o resto da conversa, e o painel recebe um alerta ("Parte de uma conversa não pôde ser lida para o cadastro..."). Recusa do modelo pula o bloco sem nova tentativa. Sem `ANTHROPIC_API_KEY`, nada avança.
- Ficam **em claro** no banco: `area`, `category` e `status`, que são valores das listas do template, e `fee_amount` (honorários), que precisa ser somado no Painel da planilha. Os demais campos pessoais e de texto livre são cifrados.
- `contact_code` não mudou. Área, categoria, resumo, próxima ação, status e pendências são preenchidos pela ficha do caso (etapa 07) e pela advogada.

### Referências consultadas (2026-12-10)
- Documentação de saída estruturada da API Claude (JSON Schema aceito: `anyOf`, `null`, `enum`; sem `minLength`/`minimum`), na cópia empacotada da skill `claude-api` (atualizada em 03/11/2026). Página pública: https://platform.claude.com/docs/en/build-with-claude/structured-outputs

## 2026-12-10 · Etapa 07 (ficha do caso e registro diário)

### D53 · Um registro por dia de mensagem, refeito pela "impressão digital" do dia
- `daily_logs` (único por contato e dia) usa o dia da **mensagem** no fuso de São Paulo, nunca o dia da importação. Uma importação com meses de histórico gera um registro para cada dia com conversa.
- `fingerprint` = hash dos IDs das mensagens do dia e das mídias já lidas. Reexportação com mensagens novas num dia antigo, áudio transcrito depois e "Desfazer" mudam o hash, e o dia é refeito inteiro. Os outros dias não são tocados nem cobrados de novo.
- Um dia com áudio ou documento ainda em leitura espera até `DAILY_LOG_MEDIA_WAIT_HOURS` (6). Depois disso é resumido assim mesmo e refeito quando a leitura chegar. Isso evita pagar duas vezes no caso normal sem travar o dia se a leitura falhar.
- A quantidade de áudios transcritos é contada no código, não pela IA.
- O texto enviado para o resumo leva CPF, e-mail e telefone **mascarados** (`mask_text`), porque o resumo não precisa deles. O cadastro (D50) continua sem máscara.

### D54 · Ficha incremental, com fonte em toda afirmação, e o status da advogada intocado
- `case_sheets` (uma por contato): a IA (`MODEL_SMART`, esforço `medium`) recebe a ficha anterior e os registros com `sheet_applied = false` e devolve a ficha completa. O registro refeito volta a `false` e é reaplicado. O prompt pede para juntar itens e não duplicar.
- Toda afirmação (fato, valor, parte, documento recebido ou faltante, próxima ação e o resumo) guarda `message_ids`. O código aceita só IDs que estavam na entrada e que ainda existem. Afirmação sem fonte é descartada. O resumo fica com até 8 linhas. Data de fato inválida vira a data da mensagem citada.
- Área, categoria e status: **saída estruturada com `enum`** a partir da aba `Listas` do template, conferida de novo no código. As listas são lidas dos nomes definidos do próprio `.xlsx` (`lst_Area`, `lst_Categoria`, `lst_Status`), com zip e XML da biblioteca padrão, sem cópia no código e sem dependência nova.
- O status sugerido fica só em `case_sheets.suggested_status`. `Client.status` é da advogada e nunca é escrito pela IA. Área e categoria vão para o `Client` só se ele estiver vazio ou ainda tiver a sugestão anterior; se a advogada mudou, fica o valor dela. Resumo, próxima ação e pendências (documentos faltantes) são copiados para o `Client` (planilha, etapa 09).
- O registro diário cita só mensagens **do próprio dia**, e o código confere.

### D55 · Dias curtos agrupados numa chamada (decisão da usuária)
- Dias seguidos vão juntos até `DAILY_LOG_CHUNK_MAX_CHARS` (12.000) e `DAILY_LOG_MAX_DAYS_PER_CALL` (10). A resposta traz um registro por dia. Dia com mais de `DAILY_LOG_SMART_THRESHOLD` (40) mensagens vai sozinho, com `MODEL_SMART`.
- **Proteção pedida pela usuária:** no grupo, um dia que falte, apareça repetido, venha sem resumo ou cite mensagem de outro dia (ou inexistente) é refeito sozinho numa chamada própria, que também entra no teto. Na chamada individual, citação inválida é retirada e item sem fonte sai. Se o dia não vier, conta como falha (novas tentativas com espera de 2 e 4 min; depois, alerta `case_files_failed:<contato>`).
- Teste com três dias vizinhos do mesmo assunto ("pensão") em que a IA falsa cita a mensagem do dia seguinte.

### D56 · Tetos de custo (decisão da usuária)
- `IMPORT_MAX_LLM_CALLS` (40) por contato e por rodada, somando registros, refeitos e ficha. Uma chamada fica reservada à ficha.
- Se tudo cabe no teto, os dias vão do mais antigo para o mais recente (prompt da etapa). Se não cabe, a rodada faz os dias **mais recentes** que couberem, e as varreduras seguintes (a cada 15 min) continuam **do mais recente para o mais antigo**, sem pedir autorização à advogada. A ficha incorpora cada leva.
- Enquanto houver dias pendentes, o painel recebe o alerta `daily_logs_pending:<contato>`: "CLI-0003: N dias antigos ainda sem resumo...". Ele traz só o código do contato e some quando zera. `case_sheets.pending_days` serve à tela da etapa 11.
- **Teto diário global** `LLM_DAILY_BUDGET_USD` (padrão US$ 5): soma o custo estimado de **todas** as chamadas de IA do dia (São Paulo). Atingido, só a fila de resumos (registro e ficha, na cadeia e na varredura) pausa até 00:00. Transcrição, leitura, classificação e cadastro continuam, porque sem eles a importação fica incompleta. No primeiro estouro do dia: alerta técnico `llm_budget:AAAA-MM-DD` e **e-mail para a NEXA** com valores e data, sem nomes nem conteúdo.
- O custo em `usage_logs` vem com contato (só o ID, sem FK, para sobreviver ao expurgo como a trilha) e importação (`chat_import_id`, só na cadeia pós-importação).
- **Limite aceito:** o teto é conferido **antes** de cada chamada, então o dia pode passar do teto pelo valor de uma chamada.

### D57 · Custo estimado, cache de prompt e preços
- `usage_logs` ganhou `cache_read_tokens`, `cache_write_tokens` e `cost_usd`. A estimativa usa a tabela `LLM_PRICES_USD` (US$ por milhão de tokens), configurável. Modelo sem preço: custo nulo e aviso no log.
- Preços padrão (consultados em 10/12/2026):
  - Claude Haiku 5.5: US$ 0,10 de entrada e 0,50 de saída por milhão de tokens. Prompt acima de 100 mil tokens custa 0,50 e 2,50, mas os blocos daqui ficam bem abaixo disso. Leitura de cache a 0,1× e escrita a 1,25×.
  - Claude Sonnet 5.5: US$ 2 e 10, leitura de cache a US$ 0,10 e escrita a 1,25×.
  - gpt-4o-mini-transcribe: US$ 1,25 por milhão de tokens de entrada de áudio e US$ 5 de saída. Sem tokens, US$ 0,003 por minuto. A página da OpenAI marca o modelo como *Deprecated*: **pendência** de trocar `MODEL_TRANSCRIBE` (decisão de custo, fica para a usuária). **Resolvida na D59.**
- Cache de prompt: as instruções fixas (`registro_diario.md`, `ficha_caso.md`) vão no `system` com `cache_control: ephemeral` (5 min). Nada que varie por chamada entra no `system`. O mínimo cacheável é de 512 tokens nesses modelos, e os prompts têm cerca de 900. A cadeia faz várias chamadas seguidas, então o cache é lido dentro dos 5 minutos.

### D58 · Ligações, travas, expurgo e desfazer
- Passo `daily_log_and_case_sheet` na cadeia (depois do cadastro). Na varredura, `process_media` chama `update_case_files` no fim. Job sob demanda: `update-case-files`. A fila da varredura pega contato sem ficha, com mensagem nova, mídia lida depois da última rodada, registro não aplicado, dias pendentes ou marcado por "Desfazer".
- Trava por contato (`pg_try_advisory_xact_lock(7007, contato)`): a cadeia e a varredura são jobs separados. Quem não pega a trava pula o contato naquele ciclo, para não pagar duas vezes.
- Ao gravar, o contato é travado e relido: se deixou de ser cliente ou lead, nada é gravado. Registro de um dia que mudou enquanto a IA respondia é descartado e refeito.
- `AFTER_SHEET_HOOKS` (vazio): a etapa 09 registra a pasta no Drive. Só a varredura dispara, porque na cadeia o passo `drive_folder` já vem depois.
- Expurgo: `purge_case_files` em `PURGE_STEPS`, com `daily_logs` e `case_sheets` em `COVERED_TABLES`. Ficha gerada entra em `SAFEGUARDS` e exige a confirmação extra. `usage_logs` fica, sem conteúdo.
- Desfazer (`UNDO_HOOKS`): apaga os registros dos dias tocados, que são refeitos com o que sobrar. Tira da ficha os IDs das mensagens removidas, e a afirmação que fica sem fonte sai. A ficha é marcada para nova rodada.
- "Conversas desatualizadas" agora mostra só casos ativos: sai o ex-cliente e o status da advogada "8. Concluído" ou "9. Não fechou".
- **Correção de deploy:** o `.dockerignore` excluía `templates/` e o `Dockerfile` não a copiava. Agora a imagem leva os modelos, que a etapa 07 lê em execução e que as etapas 09 e 10 vão usar.
- **Perfil suporte:** esta etapa não criou rotas. O teste de "toda rota de conteúdo nega suporte" chega com os perfis, na etapa 11.

### Referências consultadas (2026-12-10)
- Preços, cache (mínimo de 512 tokens, multiplicadores) e `output_config` da API Claude: cópia empacotada da skill `claude-api` (atualizada em 03/11/2026). Páginas públicas: https://platform.claude.com/docs/en/about-claude/pricing e https://platform.claude.com/docs/en/build-with-claude/prompt-caching
- https://developers.openai.com/api/docs/models/gpt-4o-mini-transcribe (preço e status *Deprecated*)
- Python `smtplib` e `ssl` (biblioteca padrão) para o e-mail de alerta.

## 2026-12-10 · Ajuste (modelo de transcrição)

### D59 · `gpt-transcribe` no lugar do `gpt-4o-mini-transcribe` (decisão da usuária; revisão da D25)
- **Motivo:** o guia de speech-to-text da OpenAI diz que `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe` e `gpt-4o-transcribe-diarize` "are deprecated and will shut down on February 26, 2027". Ele chama o `gpt-transcribe` de "the recommended model for transcribing recorded speech in its original language". A página do modelo não traz status nem snapshot com data: só o alias `gpt-transcribe`.
- **O que mudou:**
  - `MODEL_TRANSCRIBE` agora é `gpt-transcribe`, no `config.py` e no `.env.example`. O `.env` de cada ambiente precisa ser atualizado à mão.
  - **Idioma:** o guia diz "For `gpt-transcribe`, `languages` replaces the singular `language` field. Don't send both fields." Agora mandamos `languages=["pt"]`. Os modelos antigos, se voltarem por configuração, continuam com `language` (`audio.language_params`, por prefixo do nome, com snapshots). O SDK instalado (openai 3.61.0) já aceita `languages` e `keywords`.
- **O que não mudou:**
  - Formatos aceitos: flac, mp3, mp4, mpeg, mpga, m4a, ogg, wav e webm, até 25 MB por arquivo. A conversão por ffmpeg para Opus/OGG e a divisão em trechos de 600 s ficam como estavam. A documentação não informa limite de duração.
  - `response_format`: não mandamos o campo, e o padrão é `json`. A restrição "só `json`" da D25 era do modelo antigo; para o `gpt-transcribe`, a referência não lista restrição.
  - `prompt`: não usamos. A referência não informa o limite de tamanho para este modelo.
  - Também não usamos `keywords`, novo e só do `gpt-transcribe` ("literal terms you expect to hear"). Fica como melhoria possível, por exemplo com termos jurídicos fixos e nunca com nomes de clientes. Exige decisão da usuária, porque o texto vai à OpenAI.
  - `logprobs` (`include`): não é suportado pelo `gpt-transcribe`, segundo a referência, e não o usávamos.
- **Custo:**
  - A página do modelo informa US$ 0,0045 por minuto de áudio. O modelo antigo custava US$ 1,25 e 5 por milhão de tokens, cerca de US$ 0,003 por minuto pela estimativa anterior. O custo por minuto sobe cerca de 50%, mas as transcrições continuam só de cliente e lead (D20).
  - A referência da API mostra, no exemplo do `gpt-transcribe`, `usage` do tipo `tokens`, embora a cobrança seja por duração. Por isso, `estimate_cost` passou a usar o preço por minuto **sempre** que o modelo tem `per_minute` e a duração é conhecida (ffprobe ou `usage.seconds`), mesmo com tokens na resposta.
  - `LLM_PRICES_USD` ganhou `gpt-transcribe: {per_minute: 0.0045}`. O preço por token do modelo antigo fica na tabela, caso a troca seja desfeita.
- Testes: o modelo e o `languages=["pt"]` vão na chamada sem `language`; o modelo antigo continua com `language`; o custo é gravado por minuto mesmo com tokens na resposta.
- **Não testado contra a API real:** só com o cliente simulado. Conferir a primeira transcrição real (painel de uso da OpenAI e `usage_logs`) depois do deploy.

### Referências consultadas (2026-12-10)
- https://developers.openai.com/api/docs/models/gpt-transcribe (endpoints, US$ 0,0045/min, streaming)
- https://developers.openai.com/api/docs/guides/speech-to-text (descontinuação, `languages`, `keywords`, formatos, 25 MB)
- https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create (parâmetros, objeto `usage`, `logprobs`)
- https://developers.openai.com/api/docs/models/gpt-4o-mini-transcribe (comparação: *Deprecated*, US$ 1,25 e 5 por milhão de tokens)
