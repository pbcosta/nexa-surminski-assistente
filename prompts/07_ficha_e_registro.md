# Etapa 07 · Ficha do caso e registro diário de conversas

1. **Registro diário** (`DailyLog`): ao fim de cada ciclo, para cada cliente com mensagens novas no dia, gere com `MODEL_FAST` (ou `MODEL_SMART` se o dia tiver mais de 40 mensagens): resumo do dia (3 a 6 frases), assuntos, quantidade de áudios transcritos, documentos recebidos, pendências identificadas e status sugerido. Atualize o registro do dia se chegarem mais mensagens.
2. **Ficha do caso** (`CaseSheet`), atualizada de forma incremental com `MODEL_SMART` a partir da ficha anterior e dos registros novos:
   - área (Família / Sucessões / Trabalhista / Outra) e categoria (use exatamente as listas da aba `Listas` do template Excel);
   - resumo do caso (até 8 linhas), fatos relevantes com data, valores mencionados, partes envolvidas, documentos recebidos e faltantes;
   - "o que está sendo feito / próxima ação" e status sugerido (lista de status do template).
3. O status sugerido pela IA **não substitui** o status definido pela advogada: guarde-o em campo separado e mostre-o como sugestão no painel.
4. Cada afirmação da ficha guarda a referência às mensagens de origem (lista de message_ids).
5. Prompts em `app/services/llm/prompts/` (`registro_diario.md`, `ficha_caso.md`) com regras: linguagem objetiva, sem juízo de valor sobre as partes, sem conclusões jurídicas, datas no formato DD/MM/AAAA.
6. Use cache de prompt para as instruções fixas e registre o uso em `UsageLog`.
7. Testes com uma conversa fictícia longa (≥ 200 mensagens, com áudios transcritos).

> **Expurgo (etapa 05):** toda tabela ligada a contatos ou mensagens precisa de um passo em `PURGE_STEPS` e do nome em `COVERED_TABLES` (`app/services/classification/purge.py`). Ficha existente entra em `SAFEGUARDS`. Use o filtro `visible_contact()`.
