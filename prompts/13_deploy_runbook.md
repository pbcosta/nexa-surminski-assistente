# Etapa 13 · Deploy, app no celular, treinamento e runbook

> **Modo exportação (09/12/2026):** não há conexão do número com a Meta. A sessão de implantação com a advogada passa a ser a instalação do app do painel no celular e o treino da exportação.

1. **Deploy:** script de provisionamento da VPS (Ubuntu LTS): Docker, firewall, Caddy com domínio próprio (ex.: `painel.<dominio-do-escritorio>`), `.env` preenchido pela advogada/NEXA sem passar por chat, e backups agendados.
   - **Bloqueio para produção:** não publicar com HTTP Basic no painel (provisório da etapa 04, D28). Confirme que a etapa 11 removeu o Basic (`app/api/panel_auth.py`) e que `PANEL_USER` e `PANEL_PASSWORD` saíram do `.env`.
   - Confirme que a API enxerga o IP público real do cliente atrás do Caddy (`--forwarded-allow-ips` só com o IP do Caddy, nunca `*`) e que a porta da API não está publicada.
   - Confirme `WHATSAPP_CLOUD_ENABLED=false` e que nenhuma variável `WHATSAPP_*`/`D360_*` está preenchida.
   - O Caddy aceita uploads até `IMPORT_MAX_ZIP_MB` e não grava o corpo em disco.
2. **Implantação com a advogada** (reunião de ~1 h, com conversas fictícias primeiro):
   - login com 2FA no celular e no computador;
   - instalar o app do painel no celular (Android: "Instalar app"/"Adicionar à tela inicial"; iPhone: "Adicionar à Tela de Início");
   - exportar uma conversa fictícia com mídia e enviá-la (Android: compartilhar → "Assistente Surminski"; iPhone: Salvar em Arquivos → Importar conversas);
   - conferir o resultado: contato associado, mensagens novas, áudios transcritos, pasta no Drive;
   - **carga inicial:** combinar a lista de clientes e leads ativos e exportar cada conversa uma vez (pode ser em lotes ao longo da primeira semana). Não exportar conversas pessoais;
   - combinar a rotina: reexportar antes de atender o cliente, ao receber documentos e toda sexta para os casos ativos ("Conversas desatualizadas" no painel ajuda);
   - entregar `docs/guia_exportacao.md` em PDF.
3. **Monitoramento:** alerta (e-mail para a NEXA) se o worker parar, se uma importação falhar duas vezes seguidas, se o Drive desconectar ou se nenhuma conversa for importada em `EXPORT_ALERT_DAYS` (padrão 10). O alerta não traz nome de contato nem conteúdo.
4. **`docs/runbook.md`:** como reiniciar serviços, restaurar backup, reprocessar um contato, reconectar o Google Drive, trocar chaves de API, apagar um cliente, ler o relatório de custos e (se um dia for decidido) religar a API do WhatsApp.
5. **Plano de volta:** como a advogada para de usar o sistema sem perder nada: as conversas continuam no WhatsApp dela; exportar a planilha e as pastas do Drive; pedir a exclusão dos dados no servidor.
