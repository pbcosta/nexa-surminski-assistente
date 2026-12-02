# LGPD e sigilo profissional

Papéis: o **escritório Surminski Santos** é o controlador e a **NEXA Intelligence** é a operadora.

## Medidas técnicas já implementadas (etapa 01)

| Medida | Onde |
|---|---|
| Conteúdo de mensagens, transcrições, payload bruto, wa_id, telefone e nome do perfil cifrados em repouso (Fernet) | `app/core/crypto.py`, `EncryptedText` em `app/domain/models.py` |
| Busca por contato sem guardar o telefone em claro (HMAC) | `Contact.wa_id_hash` |
| Logs sem conteúdo, CPF, e-mail, telefone ou tokens | `app/core/logging.py` (`PIIMaskingFilter`) |
| Segredos só em variáveis de ambiente (`SecretStr`) | `app/core/config.py`, `.env` fora do git |
| Verificação de dados reais antes de cada commit | `scripts/check_pii.py` + pre-commit |
| Nenhum endpoint de envio de mensagens | teste `test_nao_ha_rota_de_envio_nem_docs_publicas` |

## Etapa 02 (webhooks do WhatsApp)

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

## A implementar nas próximas etapas
- Mídia e textos de fornecedor/outro e de contatos a revisar ainda não têm prazo (etapa 12).
- Backups: prazo e exclusão (etapa 12).
- Revisão geral da retenção (mídias, `raw_events`, `usage_logs`) e tela de configuração (etapa 12).
- Login com 2FA no painel (etapa 11).
