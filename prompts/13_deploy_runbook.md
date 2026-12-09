# Etapa 13 · Deploy, app no celular, treinamento e runbook

> **Modo exportação (09/12/2026):** não há conexão do número com a Meta. A sessão de implantação com a advogada passa a ser a instalação do app do painel no celular e o treino da exportação.

1. **Deploy:** script de provisionamento da VPS (Ubuntu LTS): Docker, firewall, Caddy com domínio próprio (ex.: `painel.<dominio-do-escritorio>`), `.env` preenchido pela advogada/NEXA sem passar por chat, e backups agendados.
   - **Bloqueio para produção:** não publicar com HTTP Basic no painel (provisório da etapa 04, D28). Confirme que a etapa 11 removeu o Basic (`app/api/panel_auth.py`) e que `PANEL_USER` e `PANEL_PASSWORD` saíram do `.env`.
   - Confirme que a API enxerga o IP público real do cliente atrás do Caddy (`--forwarded-allow-ips` só com o IP do Caddy, nunca `*`) e que a porta da API não está publicada.
   - Confirme `WHATSAPP_CLOUD_ENABLED=false` e que nenhuma variável `WHATSAPP_*`/`D360_*` está preenchida.
   - O Caddy aceita uploads até `IMPORT_MAX_ZIP_MB` e não grava o corpo em disco.
2. **Implantação com a advogada** (reunião de ~1 h, com conversas fictícias primeiro):
   - **fase de testes:** a NEXA pode criar a conta admin com o usuário definitivo da advogada e senha provisória (`scripts/criar_usuario.py --papel admin --usuario <definitivo> --provisoria`) e usá-la só com conversas fictícias; a conta `suporte` é criada à parte;
   - **na implantação, antes de qualquer conversa real:** a advogada entra e define a própria senha em Configurações → "Definir minha senha" (a NEXA digita a senha provisória e ela digita a nova, sem a NEXA ver); depois, "sair de todos os aparelhos" e conferir que a faixa de senha provisória sumiu; a partir daí a NEXA usa só a conta `suporte`; testar login da admin no celular e no computador;
   - **Android:** instalar o app do painel pelo Chrome ("Instalar app"), exportar uma conversa fictícia com mídia e compartilhar → "Assistente Surminski";
   - **iPhone:** adicionar o painel à Tela de Início pelo Safari; criar o token em Configurações → Aparelhos; instalar o atalho "Enviar ao Assistente" pelo link do iCloud e colar o token; exportar uma conversa fictícia com mídia e compartilhar → atalho;
   - nos dois: testar também o plano B (Salvar em Arquivos/Downloads → Importar conversas);
   - conferir o resultado: contato associado, mensagens novas, áudios transcritos, pasta no Drive;
   - **carga inicial:** combinar a lista de clientes e leads ativos e exportar cada conversa uma vez (pode ser em lotes ao longo da primeira semana). Não exportar conversas pessoais;
   - combinar a rotina: reexportar antes de atender o cliente, ao receber documentos e toda sexta para os casos ativos ("Conversas desatualizadas" no painel ajuda);
   - entregar o **manual de uso** em PDF e mostrar a tela "Ajuda" do painel.
3. **Manual de uso passo a passo** (`docs/manual_usuario.md` + PDF gerado dele), escrito para a advogada, sem termos técnicos, com capturas de tela feitas pelo Playwright **só com dados fictícios** (celular Android, iPhone e computador). Inclui o conteúdo de `docs/guia_exportacao.md`. Capítulos:
   1. Entrar no painel (usuário e senha), trocar a senha, sair, o que fazer se esquecer a senha ou se o acesso for bloqueado;
   2. Instalar o painel no celular: Android (Chrome → Instalar app) e iPhone (Safari → Adicionar à Tela de Início);
   3. iPhone: criar a chave de envio, instalar o atalho "Enviar ao Assistente", revogar a chave se perder o celular;
   4. Exportar uma conversa do WhatsApp Business com mídia, no Android e no iPhone, e enviar (compartilhar ou tela "Importar conversas");
   5. Primeira importação de um cliente: confirmar o contato; reimportações: o que aparece e como desfazer;
   6. Revisar contatos: cliente, lead, pessoal; lista de contatos pessoais e exclusão com confirmação;
   7. Conferir o cadastro (confirmar, corrigir, rejeitar sugestões e ver o trecho de origem);
   8. Ficha do caso, registro diário e "conversa lida até";
   9. Perguntar ao assistente: como perguntar, como ler as citações, ouvir o áudio, quando a resposta diz "não encontrei";
   10. Planilha de clientes e pastas no Google Drive (o que fica em cada subpasta; edite no painel, não na planilha);
   11. Gerar o kit de documentos e o que fazer quando faltam dados;
   12. Rotina recomendada (antes de atender, ao receber documentos, toda sexta) e "Conversas desatualizadas";
   13. Perguntas frequentes e resolução de problemas (arquivo grande, grupo recusado, contato errado, Drive desconectado, atalho falhando);
   14. Privacidade: o que o sistema guarda, por quanto tempo, quem tem acesso (admin e suporte sem conteúdo).
   Cada capítulo em passos numerados, uma ação por passo, com a captura correspondente. O manual é revisado a cada mudança de tela (item da definição de pronto) e versionado com a data na capa.

4. **Monitoramento:** alerta (e-mail para a NEXA) se o worker parar, se uma importação falhar duas vezes seguidas, se o Drive desconectar ou se nenhuma conversa for importada em `EXPORT_ALERT_DAYS` (padrão 10). O alerta não traz nome de contato nem conteúdo.
5. **`docs/runbook.md`:** como criar ou redefinir a senha da admin e do suporte (`scripts/criar_usuario.py`, `scripts/redefinir_senha.py`), como reiniciar serviços, restaurar backup, reprocessar um contato, reconectar o Google Drive, revogar e recriar o token do atalho do iPhone (troca de aparelho ou perda do celular), trocar chaves de API, apagar um cliente, ler o relatório de custos e (se um dia for decidido) religar a API do WhatsApp.
6. **Plano de volta:** como a advogada para de usar o sistema sem perder nada: as conversas continuam no WhatsApp dela; exportar a planilha e as pastas do Drive; pedir a exclusão dos dados no servidor.
