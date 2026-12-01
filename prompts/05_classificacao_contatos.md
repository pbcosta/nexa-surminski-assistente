# Etapa 05 · Classificação de contatos (cliente, lead ou pessoal)

O número do escritório pode ter conversas pessoais. Elas **não podem** ser resumidas nem cadastradas.

1. Para cada contato novo, ou com pouco contexto, rode a classificação com `MODEL_FAST` usando as primeiras e as últimas mensagens (no máximo ~3 mil tokens):
   - categorias: `cliente`, `lead` (pediu orientação ou orçamento, sem contrato), `pessoal`, `fornecedor_ou_outro`, `incerto`;
   - saída em JSON estrito: `{"classe": "...", "confianca": 0-1, "motivo_curto": "..."}`. O motivo não pode conter dados pessoais.
2. Regras:
   - `pessoal` com confiança ≥ 0,8: o contato é marcado e o conteúdo das mensagens dele é **apagado** do banco (fica só o registro de que é pessoal). Daí em diante, as mensagens desse contato são descartadas na entrada.
   - `incerto` ou confiança baixa: o contato vai para a fila "Revisar contatos" no painel, sem processamento até a advogada decidir.
   - A **lista de exclusão** manual (painel) sempre prevalece.
3. Reclassifique um lead como cliente quando surgirem sinais de contrato fechado (por exemplo: "assinei", "fiz o pix dos honorários") ou quando a advogada mudar o status.
4. Prompt do classificador em `app/services/llm/prompts/classificar_contato.md`, com 6 exemplos fictícios (2 clientes, 2 leads, 2 pessoais).
5. Testes com conversas fictícias de cada classe.
