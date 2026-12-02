# Etapa 13 · Deploy, conexão do WhatsApp e runbook

1. **Deploy:** script de provisionamento da VPS (Ubuntu LTS): Docker, firewall, Caddy com domínio próprio (ex.: `painel.<dominio-do-escritorio>`), `.env` preenchido pela advogada/NEXA sem passar por chat, e backups agendados.
   - **Bloqueio para produção:** não publicar com HTTP Basic no painel (provisório da etapa 04, D28). Confirme que a etapa 11 removeu o Basic (`app/api/panel_auth.py`) e que `PANEL_USER` e `PANEL_PASSWORD` saíram do `.env`.
   - Confirme que a API enxerga o IP público real do cliente atrás do Caddy (`--forwarded-allow-ips` só com o IP do Caddy, nunca `*`) e que a porta da API não está publicada.
2. **Conexão da coexistência** (com a advogada, em reunião):
   - pré-checagem: app WhatsApp Business ≥ 2.24.17 no celular; backup das conversas feito; WhatsApp para Windows desconectado (não é suportado; usar o celular ou o WhatsApp Web no navegador);
   - Embedded Signup pelo BSP ou Tech Provider com a opção de **coexistência**; a advogada confirma no app em "Conectar à Plataforma Business" e escolhe **compartilhar conversas**;
   - a sincronização de contatos e histórico precisa ser iniciada **em até 24 h** e só roda uma vez: o sistema deve estar no ar, com o webhook validado, **antes** da conexão;
   - durante a sincronização: celular ligado, com internet e app aberto;
   - depois: religar os aparelhos companheiros suportados.
3. **Monitoramento:** alerta (e-mail para a NEXA) se nenhum webhook chegar em 24 h, se o worker parar ou se houver erro de assinatura. Alerta de inatividade: o app precisa ser aberto no celular pelo menos a cada ~14 dias, senão a Meta desconecta.
4. **`docs/runbook.md`:** como reiniciar serviços, restaurar backup, reconectar o número, trocar chaves de API, apagar um cliente e ler o relatório de custos.
5. **Plano de volta:** como desconectar a coexistência pelo app (Configurações > Conta > Plataforma Business > Desconectar) sem perder o número.
