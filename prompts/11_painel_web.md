# Etapa 11 · Painel web privado

Interface simples, em português, que funcione bem no celular e possa ser instalada como app (PWA da etapa 05b; no iPhone, "Adicionar à Tela de Início" pelo Safari). Use Jinja2 + HTMX.

1. **Acesso restrito: usuário e senha, sem 2FA** (decisão do escritório em 09/12/2026; registre em `docs/decisoes.md` com as compensações abaixo).
   - **Tela de login** própria (usuário e senha), em português, que funcione no app instalado do Android e do iPhone. Não existe cadastro aberto, "criar conta" nem login social.
   - **Dois papéis e só duas contas:** `admin` (Dra. Renata: tudo) e `suporte` (NEXA: só Início técnico com fila, falhas, status do Drive, versão e relatório de custos; **nunca** conversas, clientes, cadastro, perguntas, planilha, pastas, kit nem tokens de envio). Cada rota declara o papel exigido; rota sem declaração é recusada. Teste **todas** as rotas de conteúdo com a conta `suporte` (403).
   - **Criação das contas** por `scripts/criar_usuario.py --papel admin|suporte --usuario <nome>`, rodado no servidor: a senha é digitada no terminal (sem eco), nunca vai para `.env`, log ou histórico. Não pode existir mais de um `admin`. A opção `--provisoria` marca a senha como provisória (usada pela NEXA na fase de testes, só com dados fictícios): enquanto ela valer, o painel mostra a faixa "Senha provisória: a titular precisa definir a própria senha antes de importar conversas reais" e a tela de Configurações oferece "Definir minha senha". A troca registra na auditoria quem e quando, e apaga as outras sessões abertas.
   - **Senha:** mínimo de 12 caracteres, recusar senhas comuns (lista local) e iguais ao usuário; hash com Argon2id. A admin troca a própria senha no painel (pede a senha atual). Sem recuperação por e-mail: se ela esquecer, a NEXA roda `scripts/redefinir_senha.py` no servidor, com a admin presente, e a nova senha é escolhida por ela; a ação fica na auditoria.
   - **Compensações pela falta de 2FA:** bloqueio após 5 erros (mantenha a lógica da D28: 15 min por IP público, espera crescente por usuário), mensagem de erro genérica ("usuário ou senha incorretos"), sessão de 12 h com expiração por 2 h de inatividade, cookie `Secure`, `HttpOnly`, `SameSite=Strict`, novo ID de sessão a cada login, "sair de todos os aparelhos" nas configurações, lista de acessos recentes (data, aparelho, IP aproximado) na tela da admin e alerta por e-mail à NEXA em caso de bloqueio repetido (sem usuário nem IP completo no e-mail).
   - **Remova o HTTP Basic provisório da etapa 04** (D28): troque o corpo de `require_panel_user` (`app/api/panel_auth.py`) pela sessão com papel, sem mexer nas rotas, e apague `PANEL_USER` e `PANEL_PASSWORD` de `config.py` e do `.env.example`.
   - Os tokens de envio do atalho do iPhone (etapa 05b) são criados e revogados só pela `admin` e não abrem sessão no painel.
2. **Telas:**
   - **Início:** botão grande "Importar conversas", quantidade de dados a conferir, contatos a revisar, conversas desatualizadas (etapa 05b), alertas (falhas de importação, Drive desconectado), botão "Perguntar".
   - **Perguntar:** campo de pergunta, resposta com citações clicáveis.
   - **Clientes:** lista com filtros por área, status e "a conferir"; ficha do cliente com cadastro (sugestões e trecho de origem, com botões Confirmar/Corrigir/Rejeitar), resumo, linha do tempo, registro diário e documentos recebidos.
   - **Revisar contatos:** cliente / lead / pessoal / excluir.
   - **Planilha:** link do Clientes.xlsx no Drive e data da última atualização.
   - **Importar conversas** (etapas 04 e 05b): várias de uma vez, progresso por arquivo, histórico das importações (data, contato, mensagens novas), guia rápido de exportação para Android e iPhone.
   - **Conversas desatualizadas:** clientes e leads ativos sem importação há mais de `EXPORT_STALE_DAYS`, com o atalho "como exportar".
   - **Ajuda:** o manual de uso (`docs/manual_usuario.md`, etapa 13) renderizado no painel, com índice, busca simples e links "como fazer isto" nas telas de importação, conferência e kit. Disponível para os dois papéis (o suporte vê o mesmo manual, sem dados).
   - **Configurações → Aparelhos:** criar, ver e revogar tokens de envio do atalho do iPhone (etapa 05b), com nome do aparelho, último uso e validade; link do guia do atalho.
   - **Configurações:** retenção, lista de exclusão, contatos pessoais, prazo de "conversa desatualizada", status do Google Drive (conectado ou não).
   - Na ficha do cliente: link da pasta no Drive e "conversa lida até DD/MM/AAAA HH:MM".
3. **Avisos fixos:** "Respostas geradas por IA. Confira o trecho original antes de usar em peças."
4. Proteção CSRF, cabeçalhos de segurança, rate limit e trilha de auditoria (quem confirmou ou alterou cada dado e quando).
5. Testes de login: senha errada, bloqueio após 5 erros, sessão vencida, logout, troca de senha, `suporte` recebendo 403 em todas as rotas de conteúdo, segundo `admin` recusado pelo script. Testes de rota e um teste de ponta a ponta com Playwright no fluxo: login da admin → importar `.zip` fictício → confirmar contato → cliente aparece → confirmar CPF → perguntar (resposta com cobertura) → gerar kit. Inclua o compartilhamento pelo PWA (share target emulado, Android), um envio pela rota do atalho com token (iPhone) e uma reimportação que só traz mensagens novas. Teste o layout em viewport de Android e de iPhone, inclusive no modo instalado (tela cheia).
6. O service worker não guarda em cache páginas nem respostas com dados de clientes; ao sair (logout), limpe caches e dados do site.
