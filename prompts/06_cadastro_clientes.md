# Etapa 06 · Cadastro de clientes (identificação e dados pessoais)

Para contatos `cliente` ou `lead`, extraia e mantenha o cadastro. A extração roda logo depois de cada importação (gancho da etapa 05b) e na varredura periódica.

1. Modelo `Client`: id legível (`CLI-0001`), contact_id, tipo (Lead/Cliente/Ex-cliente), nome completo, CPF, e-mail, telefone, logradouro e número, complemento, bairro, cidade, UF, CEP, área, categoria, resumo, próxima ação, status, pendências, datas do primeiro contato e da última conversa, `conferido` (bool), kit_gerado (bool), honorários, nº do processo, link da pasta, origem, observações. Os campos pessoais ficam criptografados.
2. Tabela `FieldEvidence`: para cada campo extraído, guarde o valor sugerido, o message_id de origem, o trecho literal (curto), a confiança e o status (`sugerido | confirmado | rejeitado`).
3. Extração incremental com `MODEL_FAST`: rode só sobre as mensagens novas, incluindo transcrições e textos de documentos (RG/CNH/comprovante de residência). Saída em JSON estrito por campo, com `valor`, `message_id` e `trecho`. Instrução central: **"extraia apenas o que está escrito; se não houver, retorne null; nunca deduza"**.
4. Validações locais (sem IA):
   - CPF: dígitos verificadores; formato `000.000.000-00`; se for inválido, marque e não use.
   - E-mail: formato. CEP: 8 dígitos; UF: sigla válida.
   - Nome: no export, o nome que aparece é o salvo na agenda do celular da advogada (pode ser apelido). Quando divergir do nome do documento, prefira o do documento e registre a divergência.
   - Telefone: vem da associação confirmada na importação (D29), não do texto da conversa.
5. Regra de sobrescrita: um valor `confirmado` pela advogada **nunca** é sobrescrito automaticamente. Valor novo diferente vira uma sugestão pendente ("o cliente informou novo endereço em 02/12"). Reimportar uma conversa não pode recriar sugestões já rejeitadas para o mesmo trecho.
6. Todo cliente novo nasce com `conferido = false`.
7. Testes (com `.zip` fictícios): CPF válido e inválido, endereço espalhado em várias mensagens, dados vindos de foto de RG fictício, conflito com valor confirmado, reexportação da mesma conversa sem duplicar sugestões.

> **Expurgo (etapa 05):** toda tabela ligada a contatos ou mensagens precisa de um passo em `PURGE_STEPS` e do nome em `COVERED_TABLES` (`app/services/classification/purge.py`). Cadastro conferido entra em `SAFEGUARDS`. A extração usa o filtro `visible_contact()`.
