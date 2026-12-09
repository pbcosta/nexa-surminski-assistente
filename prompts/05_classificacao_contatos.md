# Etapa 05 · Classificação de contatos (cliente, lead ou pessoal)

> **Modo exportação (09/12/2026):** a advogada normalmente não exporta conversas pessoais; a classificação vira rede de segurança para exports feitos por engano. "Mensagens novas descartadas na entrada" passa a significar: importação de contato bloqueado ou em carência é recusada e o `.zip` é apagado.

O número do escritório pode ter conversas pessoais. Elas **não podem** ser resumidas nem cadastradas.

1. Para cada contato novo, ou com pouco contexto, rode a classificação com `MODEL_FAST` usando uma amostra limitada das primeiras e das últimas mensagens (no máximo ~3 mil tokens), só texto, com **CPF, e-mail e telefone mascarados** pela mesma regra do filtro de logs:
   - categorias: `cliente`, `lead` (pediu orientação ou orçamento, sem contrato), `pessoal`, `fornecedor_ou_outro`, `incerto`;
   - saída em JSON estrito: `{"classe": "...", "confianca": 0-1, "motivo_curto": "..."}`. O motivo não pode conter dados pessoais.
2. Regras:
   - `pessoal` com confiança ≥ 0,8: o contato é bloqueado na hora e entra em **carência de 72 h** (configurável até 72). O conteúdo fica cifrado e fora de qualquer processamento (sem busca, resumo, transcrição, envio a terceiros ou assistente), e as mensagens novas são descartadas na entrada. Vencido o prazo, tudo é **apagado**; ficam só o hash do telefone e a auditoria sem conteúdo.
   - O painel destaca o contato com a data da exclusão, **Desfazer** e **Apagar agora**. Ao desfazer, avisa que as mensagens da carência não foram gravadas e que a lacuna se preenche importando a conversa (etapa 04).
   - Pessoal **manual**: sem carência, mas só depois da tela de confirmação (nome, total de mensagens, período, "não tem volta"). Nenhuma exclusão com um clique.
   - `incerto` ou confiança < 0,8, em **qualquer** classe: o contato vai para a fila "Revisar contatos" no painel, sem processamento até a advogada decidir.
   - A **lista de exclusão** manual (painel) sempre prevalece e apaga tudo do contato, sem carência, após a mesma confirmação. Cliente ou lead (atual ou antigo), cadastro conferido, ficha ou kit exigem confirmação extra e a sugestão do fluxo `apagar_cliente`.
   - Payload de `raw_events`: `RAW_EVENT_PAYLOAD_RETENTION_HOURS` (padrão 0, máximo 72); de contato bloqueado, nunca é guardado.
3. Reclassifique um lead como cliente quando surgirem sinais de contrato fechado (por exemplo: "assinei", "fiz o pix dos honorários") ou quando a advogada mudar o status.
4. Prompt do classificador em `app/services/llm/prompts/classificar_contato.md`, com 6 exemplos fictícios (2 clientes, 2 leads, 2 pessoais).
5. Testes com conversas fictícias de cada classe.
