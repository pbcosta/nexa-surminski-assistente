# Etapa 11 · Painel web privado

Interface simples, em português, que funcione bem no celular e possa ser instalada como app (PWA da etapa 05b). Use Jinja2 + HTMX.

1. **Acesso:** login com e-mail e senha forte + 2FA (TOTP). Sessão expira em 12 h. Bloqueio após 5 tentativas. Apenas 1 a 2 usuários (advogada e, se ela quiser, NEXA com papel "suporte" sem acesso a conteúdo).
   - **Remova o HTTP Basic provisório da etapa 04** (D28): troque o corpo de `require_panel_user` (`app/api/panel_auth.py`) por login + 2FA, sem mexer nas rotas, e apague `PANEL_USER` e `PANEL_PASSWORD` de `config.py` e do `.env.example`.
2. **Telas:**
   - **Início:** botão grande "Importar conversas", quantidade de dados a conferir, contatos a revisar, conversas desatualizadas (etapa 05b), alertas (falhas de importação, Drive desconectado), botão "Perguntar".
   - **Perguntar:** campo de pergunta, resposta com citações clicáveis.
   - **Clientes:** lista com filtros por área, status e "a conferir"; ficha do cliente com cadastro (sugestões e trecho de origem, com botões Confirmar/Corrigir/Rejeitar), resumo, linha do tempo, registro diário e documentos recebidos.
   - **Revisar contatos:** cliente / lead / pessoal / excluir.
   - **Planilha:** link do Clientes.xlsx no Drive e data da última atualização.
   - **Importar conversas** (etapas 04 e 05b): várias de uma vez, progresso por arquivo, histórico das importações (data, contato, mensagens novas), guia rápido de exportação para Android e iPhone.
   - **Conversas desatualizadas:** clientes e leads ativos sem importação há mais de `EXPORT_STALE_DAYS`, com o atalho "como exportar".
   - **Configurações:** retenção, lista de exclusão, contatos pessoais, prazo de "conversa desatualizada", status do Google Drive (conectado ou não).
   - Na ficha do cliente: link da pasta no Drive e "conversa lida até DD/MM/AAAA HH:MM".
3. **Avisos fixos:** "Respostas geradas por IA. Confira o trecho original antes de usar em peças."
4. Proteção CSRF, cabeçalhos de segurança, rate limit e trilha de auditoria (quem confirmou ou alterou cada dado e quando).
5. Testes de rota e um teste de ponta a ponta com Playwright no fluxo: importar `.zip` fictício → confirmar contato → cliente aparece → confirmar CPF → perguntar (resposta com cobertura) → gerar kit. Inclua o compartilhamento pelo PWA (share target emulado) e uma reimportação que só traz mensagens novas.
6. O service worker não guarda em cache páginas nem respostas com dados de clientes; ao sair (logout), limpe caches e dados do site.
