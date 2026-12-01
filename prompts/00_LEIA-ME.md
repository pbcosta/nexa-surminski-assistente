# Prompts operacionais · como usar

1. Crie o repositório, copie `CLAUDE.md` para a raiz e `Clientes_Surminski_Advocacia.xlsx` para `templates/`.
2. Abra o Claude Code na pasta e execute **um prompt por sessão**, na ordem. Cole o conteúdo do arquivo como mensagem.
3. Ao fim de cada etapa, revise o resumo, rode os testes e faça o commit antes de passar à próxima.

| Ordem | Arquivo | Entrega |
|---|---|---|
| 01 | 01_fundacao.md | Repositório, Docker, banco, configuração, logging sem PII |
| 02 | 02_webhooks_whatsapp.md | Receptor oficial de webhooks (coexistência) + simulador fictício |
| 03 | 03_midia_transcricao.md | Download de mídia, transcrição de áudio, leitura de PDF e imagem |
| 04 | 04_importacao_exportacao.md | Importação de conversas exportadas (histórico antigo e áudios com mais de 14 dias) |
| 05 | 05_classificacao_contatos.md | Cliente / lead / pessoal + lista de exclusão |
| 06 | 06_cadastro_clientes.md | Extração de nome, CPF, e-mail, endereço com validação e trecho de origem |
| 07 | 07_ficha_e_registro.md | Ficha do caso, resumo, categoria, status sugerido, registro diário |
| 08 | 08_busca_e_assistente.md | Indexação e assistente de perguntas com citações |
| 09 | 09_planilha_excel.md | Geração do Clientes.xlsx no modelo + envio ao Google Drive |
| 10 | 10_kit_documentos.md | Kit de documentos a partir do cadastro conferido |
| 11 | 11_painel_web.md | Painel privado (login, 2FA, conferência, perguntas) |
| 12 | 12_seguranca_lgpd_testes.md | Revisão de segurança, retenção, testes de ponta a ponta |
| 13 | 13_deploy_runbook.md | Deploy na VPS, onboarding da coexistência, runbook |

Dica: se uma etapa ficar grande, peça ao Claude Code um plano primeiro (`/plan`) e aprove antes da implementação.
