> **Desligada em 09/12/2026 (etapa 05b).** O escritório não vai contratar a API. O código fica no repositório, inativo com `WHATSAPP_CLOUD_ENABLED=false`. Não execute este prompt de novo.

# Etapa 02 · Receptor de webhooks do WhatsApp (coexistência)

Contexto: o número do escritório continua no app WhatsApp Business no celular da advogada e é conectado à Cloud API em modo **coexistência** (Embedded Signup, por BSP oficial ou Tech Provider). Consulte a documentação atual da Meta ("Onboard WhatsApp Business app users") e registre a URL em `docs/decisoes.md`.

Implemente em `app/api/webhooks.py` e `app/services/whatsapp/`:

1. `GET /webhooks/whatsapp`: verificação (`hub.mode`, `hub.verify_token`, `hub.challenge`).
2. `POST /webhooks/whatsapp`:
   - Valide `X-Hub-Signature-256` com `WHATSAPP_APP_SECRET`. Se for inválida, responda 401.
   - Grave o payload bruto como `RawEvent` (criptografado). Use hash do conteúdo para **idempotência**, porque a Meta reenvia eventos.
   - Responda **200 em menos de 2 s**. Todo o processamento acontece no worker.
3. Normalizador (`services/whatsapp/normalize.py`) que transforma cada campo em `Message`/`Contact`:
   - `messages`: mensagens recebidas do cliente (texto, áudio, imagem, documento, vídeo, localização, contatos, reação). Mensagens editadas e apagadas atualizam o registro existente.
   - `smb_message_echoes`: mensagens que a **advogada enviou pelo app** (origem `app_echo`).
   - `history`: histórico de até 6 meses, entregue em fases e em lotes, com progresso. Grave com origem `history`. Atenção: o histórico **não traz IDs de mídia**; as mídias só chegam por webhooks separados, e apenas as dos últimos 14 dias antes da conexão. Mídias antigas ficam como "não disponível" e serão completadas pela etapa 04.
   - `smb_app_state_sync`: contatos adicionados, editados ou removidos. Atualiza o nome do contato.
   - Grupos não são sincronizados. Ignore com segurança qualquer evento de grupo.
   - O código 2593109 indica que a advogada recusou compartilhar o histórico. Registre um alerta para o painel.
4. Adaptador de provedor (`services/whatsapp/provider.py`): interface única para `meta_direct` e `360dialog`, com o download de mídia e o formato de cabeçalhos de cada um. Os demais provedores ficam como TODO documentado.
5. **Simulador fictício** (`tests/fixtures/webhooks/` + `scripts/simulate_webhook.py`): gera payloads assinados de cada tipo com conversas inventadas de Família, Sucessões e Trabalhista, incluindo áudio, PDF e foto de documento. Use CPF gerado artificialmente e nomes claramente fictícios.
6. Testes: assinatura inválida, duplicidade, cada tipo de campo, edição/remoção e histórico em várias fases.

**Não crie nenhuma rota de envio de mensagens.**
