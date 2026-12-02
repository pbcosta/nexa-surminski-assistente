# Etapa 11 · Painel web privado

Interface simples, em português, que funcione bem no celular. Use Jinja2 + HTMX.

1. **Acesso:** login com e-mail e senha forte + 2FA (TOTP). Sessão expira em 12 h. Bloqueio após 5 tentativas. Apenas 1 a 2 usuários (advogada e, se ela quiser, NEXA com papel "suporte" sem acesso a conteúdo).
   - **Remova o HTTP Basic provisório da etapa 04** (D28): troque o corpo de `require_panel_user` (`app/api/panel_auth.py`) por login + 2FA, sem mexer nas rotas, e apague `PANEL_USER` e `PANEL_PASSWORD` de `config.py` e do `.env.example`.
2. **Telas:**
   - **Início:** quantidade de dados a conferir, contatos a revisar, alertas (sincronização, falhas), botão "Perguntar".
   - **Perguntar:** campo de pergunta, resposta com citações clicáveis.
   - **Clientes:** lista com filtros por área, status e "a conferir"; ficha do cliente com cadastro (sugestões e trecho de origem, com botões Confirmar/Corrigir/Rejeitar), resumo, linha do tempo, registro diário e documentos recebidos.
   - **Revisar contatos:** cliente / lead / pessoal / excluir.
   - **Planilha:** link do Clientes.xlsx no Drive e data da última atualização.
   - **Importar conversa** (etapa 04).
   - **Configurações:** retenção, lista de exclusão, status da integração WhatsApp (conectado, última mensagem recebida, alerta de inatividade do app).
3. **Avisos fixos:** "Respostas geradas por IA. Confira o trecho original antes de usar em peças."
4. Proteção CSRF, cabeçalhos de segurança, rate limit e trilha de auditoria (quem confirmou ou alterou cada dado e quando).
5. Testes de rota e um teste de ponta a ponta com Playwright no fluxo: webhook fictício → cliente aparece → confirmar CPF → perguntar → gerar kit.
