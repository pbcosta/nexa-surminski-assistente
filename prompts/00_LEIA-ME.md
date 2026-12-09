# Prompts operacionais · como usar

1. Crie o repositório, copie `CLAUDE.md` para a raiz e `Clientes_Surminski_Advocacia.xlsx` para `templates/`.
2. Abra o Claude Code na pasta e execute **um prompt por sessão**, na ordem. Cole o conteúdo do arquivo como mensagem.
3. Ao fim de cada etapa, revise o resumo, rode os testes e faça o commit antes de passar à próxima.

> **Revisão de 09/12/2026 (modo exportação):** o escritório não vai contratar a API do WhatsApp. As conversas entram só pelo `.zip` que a advogada exporta. As etapas 01 a 05 já foram feitas e ficam como estão; a etapa 02 fica **desligada** por configuração. O trabalho recomeça pela **05b**, que transforma a importação no canal principal. As etapas 06 a 13 já foram ajustadas para esse modo.

| Ordem | Arquivo | Entrega | Situação |
|---|---|---|---|
| 01 | 01_fundacao.md | Repositório, Docker, banco, configuração, logging sem PII | feita |
| 02 | 02_webhooks_whatsapp.md | Receptor de webhooks da Cloud API + simulador fictício | feita, **desligada** (05b) |
| 03 | 03_midia_transcricao.md | Transcrição de áudio, leitura de PDF e imagem | feita |
| 04 | 04_importacao_exportacao.md | Importação de conversas exportadas (.zip Android e iOS) | feita |
| 05 | 05_classificacao_contatos.md | Cliente / lead / pessoal + lista de exclusão | feita |
| **05b** | **05b_virada_exportacao.md** | **API desligada, importação múltipla, compartilhar do celular (Android: app do painel; iPhone: atalho), reexportação incremental, processamento logo após importar** | **próxima** |
| 06 | 06_cadastro_clientes.md | Extração de nome, CPF, e-mail, endereço com validação e trecho de origem | a fazer |
| 07 | 07_ficha_e_registro.md | Registro diário, ficha do caso, resumo, categoria, status sugerido | a fazer |
| 08 | 08_busca_e_assistente.md | Indexação e assistente de perguntas com citações e cobertura | a fazer |
| 09 | 09_planilha_excel.md | Clientes.xlsx + pastas de cada cliente no Google Drive | a fazer |
| 10 | 10_kit_documentos.md | Kit de documentos a partir do cadastro conferido | a fazer |
| 11 | 11_painel_web.md | Painel privado (usuário e senha da admin, perfil suporte, importação, conferência, perguntas, Ajuda) | a fazer |
| 12 | 12_seguranca_lgpd_testes.md | Revisão de segurança, retenção, testes de ponta a ponta | a fazer |
| 13 | 13_deploy_runbook.md | Deploy na VPS, manual de uso passo a passo, instalação no celular, treinamento, runbook | a fazer |

Dica: se uma etapa ficar grande, peça ao Claude Code um plano primeiro (`/plan`) e aprove antes da implementação.
