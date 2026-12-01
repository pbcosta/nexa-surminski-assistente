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

Observação: `raw_events` guarda o webhook inteiro (cifrado), inclusive de contatos que depois forem excluídos. A limpeza desses eventos depois do processamento entra na política de retenção (etapa 12).

## A implementar nas próximas etapas
- Classificação automática dos contatos pessoais e tela da lista de exclusão (etapas 05 e 11).
- Expurgo de `raw_events` processados conforme a retenção (etapa 12).
- Retenção configurável e remoção de mídias brutas (`RETENTION_RAW_MEDIA_DAYS`) (etapas 03 e 12).
- Login com 2FA no painel (etapa 11).
