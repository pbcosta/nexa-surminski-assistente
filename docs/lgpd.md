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

## A implementar nas próximas etapas
- Lista de exclusão e descarte dos contatos pessoais (etapa 05).
- Retenção configurável e remoção de mídias brutas (`RETENTION_RAW_MEDIA_DAYS`) (etapas 03 e 12).
- Login com 2FA no painel (etapa 11).
