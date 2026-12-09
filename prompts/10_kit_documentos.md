# Etapa 10 · Kit de documentos a partir do cadastro

1. Converta os modelos da advogada (.docx) em templates `docxtpl` dentro de `templates/kits/{familia|sucessoes|trabalhista}/`. **Não altere o texto jurídico**: só troque os campos por variáveis (`{{ nome_completo }}`, `{{ cpf }}`, `{{ endereco_completo }}`, `{{ valor_honorarios_extenso }}`, `{{ data_extenso }}` etc.). Liste os campos de cada modelo em `templates/kits/campos.md` para a advogada aprovar.
2. Botão "Gerar kit" no painel, habilitado só quando `conferido = true` e status `4. Contrato fechado`. Se faltar algum campo, mostre a lista de pendências em vez de gerar.
3. Para a geração (a pasta do cliente já existe pela etapa 09, Parte 3), use docxtpl, depois converta para PDF (LibreOffice headless) e salve na pasta do cliente no Google Drive (`Clientes/{CLI-0001} {Nome}/Contrato/`). Grave o link no cadastro e marque `kit_gerado = true`.
4. Helpers: valor por extenso em PT-BR, data por extenso, endereço completo formatado e qualificação civil (quando houver estado civil e profissão).
5. Um formulário de complemento (link com token de uso único e validade de 7 dias) permite que o próprio cliente preencha o que faltar, como estado civil, profissão e RG. Os dados entram como `sugerido` até a advogada conferir.
6. Testes com cadastro fictício para cada área: conferir que o texto do modelo não mudou (diff de parágrafos sem as variáveis).

> **Expurgo (etapa 05):** toda tabela ligada a contatos ou mensagens precisa de um passo em `PURGE_STEPS` e do nome em `COVERED_TABLES` (`app/services/classification/purge.py`). Kit gerado entra em `SAFEGUARDS`.
