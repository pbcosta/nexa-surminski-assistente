# LGPD e sigilo profissional

Papéis: o **escritório Surminski Santos** é o controlador e a **NEXA Intelligence** é a operadora.

> **Modo exportação (09/12/2026, D40):** não há integração com a Meta nem com BSP. As conversas entram só pelo `.zip` que a advogada exporta **no próprio celular** e envia ao painel. A seção da etapa 02 descreve um código que está desligado (`WHATSAPP_CLOUD_ENABLED=false`) e não recebe dados.

## Fornecedores que recebem dados (suboperadores, contas em nome do escritório)
| Fornecedor | O que recebe | Quando |
|---|---|---|
| **Anthropic** | amostra mascarada de texto (classificação), imagens e PDFs escaneados; trechos **sem máscara** da conversa e textos lidos de áudios e documentos, para o cadastro (etapa 06); conversa do dia com CPF, e-mail e telefone **mascarados**, para o registro diário e a ficha do caso (etapa 07) | só para cliente ou lead, exceto a amostra de classificação de contato ainda não classificado (etapa 05) |
| **OpenAI** | áudios | só de cliente ou lead |
| **Provedor de e-mail (SMTP)** da NEXA | alerta de teto diário de gasto: só data e valores, sem nomes nem conteúdo | quando o teto é atingido (etapa 07) |
| **Google Drive** (conta do escritório) | pastas dos clientes, planilha | etapa 09 em diante |
| VPS (hospedagem) | banco e arquivos, sempre cifrados | sempre |

Meta e BSP (360dialog ou outro) **não** estão nesta lista: a API do WhatsApp não foi contratada.

## Medidas técnicas já implementadas (etapa 01)

| Medida | Onde |
|---|---|
| Conteúdo de mensagens, transcrições, payload bruto, wa_id, telefone e nome do perfil cifrados em repouso (Fernet) | `app/core/crypto.py`, `EncryptedText` em `app/domain/models.py` |
| Busca por contato sem guardar o telefone em claro (HMAC) | `Contact.wa_id_hash` |
| Logs sem conteúdo, CPF, e-mail, telefone ou tokens | `app/core/logging.py` (`PIIMaskingFilter`) |
| Segredos só em variáveis de ambiente (`SecretStr`) | `app/core/config.py`, `.env` fora do git |
| Verificação de dados reais antes de cada commit | `scripts/check_pii.py` + pre-commit |
| Nenhum endpoint de envio de mensagens | teste `test_nao_ha_rota_de_envio_nem_docs_publicas` |

## Etapa 02 (webhooks do WhatsApp): DESLIGADA desde a etapa 05b

| Medida | Onde |
|---|---|
| Captura só pela integração oficial (Cloud API, coexistência). Sem bibliotecas não oficiais | `app/services/whatsapp/` |
| Webhook autenticado conforme o provedor (assinatura da Meta ou segredo em tempo constante). Recusa tudo se faltar segredo | `provider.py` |
| Corpo bruto do webhook cifrado em `raw_events.payload`. A idempotência usa HMAC, nunca hash puro | `ingest.store_raw_event` |
| Nome salvo na agenda, legenda e nome de arquivo de mídias cifrados | `Contact.saved_name`, `Media.caption`, `Media.filename` |
| Mensagem apagada pelo cliente ou pela advogada: o conteúdo é removido e o registro fica só com a data | `ingest._apply_revoke` |
| Contato excluído ou pessoal: mensagens novas descartadas, sem gravar conteúdo | `ingest._blocked` |
| Grupos nunca são gravados | `normalize._is_group` |
| Logs da API e do worker só com IDs e contagens. A query string (`?token=`) é cortada do log de acesso | `app/core/logging.py` |
| Simulador e fixtures só com dados inventados (CPF gerado, telefones de exemplo) | `scripts/simulate_webhook.py`, `tests/fixtures/webhooks/` |

Observação: desde a etapa 05, o payload de `raw_events` é apagado ao processar (ver abaixo).

## Etapa 03 (mídia, transcrição e leitura de documentos)

| Medida | Onde |
|---|---|
| Mídia baixada assim que chega e gravada **cifrada** (Fernet), com permissão 0600. O caminho do arquivo não tem nome nem telefone e também fica cifrado no banco | `app/services/media/storage.py` |
| Transcrição, texto lido e tipo de documento cifrados em repouso | `Media.extracted_text`, `Media.doc_description` |
| Conteúdo só vai para terceiros (OpenAI para áudio, Anthropic para PDF escaneado e imagens) quando o contato é **cliente ou lead**. Contato não classificado fica com a mídia cifrada, aguardando | `app/services/media/policy.py`, `processor.py` |
| Contato pessoal ou na lista de exclusão: arquivo cifrado, transcrição, texto lido, legenda e nome do arquivo são apagados | `app/services/media/gating.py` |
| Retenção do arquivo bruto conta a partir do fim do processamento (`RETENTION_RAW_MEDIA_DAYS`; 0 = logo após processar). Mídia aguardando classificação nunca é apagada pela retenção | `app/services/media/retention.py` |
| Áudio em claro só existe num diretório temporário durante a transcrição e é apagado em seguida | `app/services/transcription/audio.py` |
| Imagens recodificadas em JPEG antes do envio, sem metadados EXIF (ex.: localização da foto) | `app/services/media/images.py` |
| Uso das APIs (`usage_logs`) registra só modelo, tokens, segundos de áudio e tipo de erro. Nunca conteúdo | `app/services/llm/usage.py` |
| Prompts de visão tratam o documento como dado, nunca como instrução (proteção contra injeção de comandos em documentos enviados por terceiros) | `app/services/llm/prompts/` |

Terceiros que recebem conteúdo (suboperadores, contas em nome do escritório): **OpenAI** (áudio, modelo `MODEL_TRANSCRIBE`) e **Anthropic** (imagens e PDFs escaneados, modelo `MODEL_FAST`). Confirmar com a advogada as configurações de retenção de dados de cada conta.

## Etapa 04 (importação de conversas exportadas)

| Medida | Onde |
|---|---|
| Zip cifrado bloco a bloco durante o upload e lido sem gravar nada em claro no disco | `app/services/chat_import/staging.py` |
| Zip apagado ao concluir, recusar, cancelar, falhar de vez ou expirar (`IMPORT_CONFIRM_HOURS`). Título, autores e telefone da importação são limpos junto | `service.finish`, `service.cleanup` |
| Só o telefone associa sozinho. Nome, mesmo idêntico e único, exige confirmação (homônimos) | `contacts.py`, `service._build` |
| Contato pessoal ou excluído: importação recusada, conferida de novo na execução | `service.py` |
| Nada é enviado à IA sem contato cliente/lead. A importação não muda a classe sozinha | `importer.py`, `service.confirm` |
| Conteúdo apagado no WhatsApp não volta por um export antigo | `pairing.py` |
| Painel provisório: HTTPS, tempo constante, bloqueio por tentativas, CSRF, sem cache | `app/api/panel_auth.py` |

## Etapa 05 (classificação, carência e exclusão)

| Medida | Onde |
|---|---|
| Amostra enviada à IA limitada, só texto, com CPF, e-mail e telefone mascarados | `classification/sample.py` |
| Motivo da classificação sem dado pessoal e cifrado | `classifier.safe_reason` |
| Pessoal: bloqueio imediato e nenhum processamento | `media/policy.py`, `ingest.py` |
| Nenhuma exclusão sem tela de confirmação; confirmação extra para cliente de verdade | `classification/decisions.py` |
| Auditoria sem conteúdo | `audit_logs` |

### Inventário: prazos
| Dado | Prazo |
|---|---|
| Conteúdo de contato **pessoal** (pela IA) | **cifrado por até 72 h** após a classificação, sem uso, e então apagado (o ciclo do worker acrescenta até ~1 min; se o worker estiver parado, apaga ao voltar) |
| Pessoal manual e lista de exclusão | apagado em seguida à confirmação (~1 min; aguarda uma transcrição em curso) |
| Antes da classificação | cifrado, até a IA ou a advogada decidir |
| Payload de `raw_events` | 0 h por padrão após processar; teto de 72 h, inclusive com falha. Ainda não tentado: até ser processado |
| Payload de contato bloqueado | não é guardado; em lotes mistos, só os trechos dos outros contatos ficam até processar. Remoção de mensagem (sem conteúdo) passa pela fila na carência |
| Depois da exclusão | hash do telefone, marcas de bloqueio e auditoria (ID, data, quem) |

**Anthropic** passa a receber a amostra de contatos **ainda não classificados**, que pode ser de conversa pessoal. Nomes e endereços escritos na conversa não são mascarados. **Confirmar com a advogada** antes do uso real.

Limites: backups do banco guardam o conteúdo até expirarem (etapa 12); menções ao contato na conversa de outro contato permanecem.

## Etapa 05b (modo exportação)

| Medida | Onde |
|---|---|
| A exportação acontece no celular da advogada, por ação dela ("Exportar conversa"). O sistema não acessa o WhatsApp | `docs/guia_exportacao.md` |
| O `.zip` é cifrado em blocos já no recebimento (painel, app do Android e atalho do iPhone) e apagado depois da importação. Multipart do atalho lido em streaming, sem `/tmp`; multipart no painel recusado (415) | `staging.py`, `chat_import/multipart.py`, `api/imports.py` |
| O app instalável (PWA) **não guarda conteúdo no aparelho**: o service worker não usa cache nem armazenamento; o arquivo compartilhado fica só na memória até ser enviado | `app/web/static/sw.js` |
| Token do atalho do iPhone: só envia `.zip`; o banco guarda só o HMAC; vence em 180 dias; revogável; limite de envios; 401 sem detalhes; mascarado nos logs | `services/upload_tokens.py`, `api/shortcut.py` |
| Conversa nova enviada pelo atalho não vai à IA antes da confirmação da advogada | `service._build`, `pipeline.py` |
| Alias da conversa guarda só o HMAC do nome; é apagado no expurgo do contato | `chat_aliases`, `purge._purge_aliases` |
| "Desfazer" remove as mensagens da importação e o que foi derivado delas, com registro na trilha (sem conteúdo) | `chat_import/undo.py` |
| Logs sem título da conversa, nome do arquivo, telefone, conteúdo ou token | testes `test_reexport`, `test_shortcut` |
| Contato pessoal ou excluído exportado por engano: importação recusada e zip apagado na hora | `service._build` |

## Etapa 06 (cadastro de clientes)

| Medida | Onde |
|---|---|
| Extração só para cliente ou lead fora da lista de exclusão (`visible_contact()`); contato pessoal, excluído ou ainda sem classe não tem cadastro | `registration/service.py` |
| Minimização: só os blocos com sinal de dado cadastral (e vizinhas) saem do servidor; transcrições e documentos vão inteiros; teto de chamadas por rodada (D48) | `service.plan`, `REGISTRATION_*` |
| A IA não inventa: trecho literal conferido na mensagem e valor dentro do trecho; o resto é descartado (D50) | `registration/extractor.parse` |
| Tudo nasce `sugerido` e o cadastro com `conferido = false`; valor confirmado nunca é sobrescrito; cada decisão vai para a trilha, sem o valor | `records.py`, `review.py` |
| Nome, CPF, e-mail, telefone, endereço, resumo, próxima ação, pendências, nº do processo, observações, valores sugeridos e trechos **cifrados**. Em claro: área, categoria, status e honorários (D52) | `Client`, `FieldEvidence` |
| CPF inválido guardado só como aviso, nunca usado | `validation.cpf_status` |
| Expurgo apaga cadastro e evidências; cadastro conferido ou com campo confirmado exige confirmação extra | `PURGE_STEPS`, `SAFEGUARDS` |
| "Desfazer" apaga as sugestões da importação; confirmadas e rejeitadas ficam sem o trecho | `UNDO_HOOKS` |
| Logs só com IDs e contagens | teste `test_dados_cifrados_e_logs_sem_dado_pessoal` |

## Etapa 07 (ficha do caso e registro diário)

| Medida | Onde |
|---|---|
| Só cliente ou lead fora da lista de exclusão (`visible_contact()`); contato que deixa de ser visível no meio da rodada não grava nada | `case_files/service.py` |
| Minimização: CPF, e-mail e telefone mascarados antes de sair do servidor | `days.load_texts` (`mask_text`) |
| A IA não inventa fonte: toda afirmação cita mensagens conferidas no código (do próprio dia no registro; conhecidas e existentes na ficha) | `daily_log.validate`, `case_sheet.validate` |
| Sem conclusão jurídica nem juízo de valor (regras dos prompts); status sugerido separado do status da advogada | `prompts/registro_diario.md`, `prompts/ficha_caso.md`, D54 |
| Resumos, fatos, pendências, documentos e ficha **cifrados**; em claro só dia, contagens, status/área/categoria das listas do template e IDs | `DailyLog`, `CaseSheet` |
| Expurgo apaga registros e ficha; ficha gerada exige confirmação extra | `PURGE_STEPS`, `SAFEGUARDS` |
| "Desfazer" apaga os registros dos dias afetados e tira da ficha as mensagens removidas | `UNDO_HOOKS` |
| Teto de chamadas por rodada e teto diário de gasto; e-mail de alerta à NEXA só com valores e data | D56, `budget.py`, `core/mailer.py` |
| Avisos do painel só com o código `CLI-NNNN` | `records.set_pending_alert` |
| Logs só com IDs e contagens | teste `test_dados_cifrados_e_logs_sem_conteudo` |

## A implementar nas próximas etapas
- Mídia e textos de fornecedor/outro e de contatos a revisar ainda não têm prazo (etapa 12).
- Backups: prazo e exclusão (etapa 12).
- Revisão geral da retenção (mídias, `raw_events`, `usage_logs`) e tela de configuração (etapa 12).
- Login com usuário e senha, perfis admin e suporte (etapa 11).
- QR code do token de envio (D41, pendente de dependência).
