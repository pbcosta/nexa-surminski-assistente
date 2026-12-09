# Etapa 12 · Segurança, LGPD e testes de ponta a ponta

Faça uma revisão completa antes do uso real:

1. **Checklist de segurança:** segredos só em env; HTTPS; rota de webhook inexistente com `WHATSAPP_CLOUD_ENABLED=false`; zip cifrado no recebimento e apagado após importar; nenhum arquivo em claro em `/tmp`; criptografia em repouso; backups diários do banco criptografados e testados (restauração); dependências sem vulnerabilidades conhecidas (`pip-audit`); portas fechadas exceto 443; usuário não root nos containers.
2. **LGPD** (`docs/lgpd.md`): inventário dos dados tratados (quais campos, onde ficam, por quanto tempo, quais fornecedores recebem: Anthropic, OpenAI, Google; a Meta não recebe nada do sistema, a exportação acontece no celular da advogada); base legal (execução de contrato e exercício regular de direitos); política de retenção; procedimento de exclusão a pedido do titular (apagar cliente e todas as mensagens, mídias, índices, linhas da planilha e a pasta no Drive); registro de incidentes.
3. **Exclusão completa:** implemente e teste o comando `apagar_cliente CLI-XXXX`.
4. **Varredura de PII:** confirme que logs, traces e mensagens de erro não contêm conteúdo nem dados pessoais.
5. **Teste de ponta a ponta** com exports fictícios: 15 conversas (10 clientes/leads, 5 pessoais), metade Android e metade iPhone, com 6 meses de histórico; depois, reexportação das mesmas conversas com 30 dias de mensagens novas. Verifique: pessoais fora do assistente e do Drive; reexportação grava só o novo e não retranscreve áudios; cadastro extraído; CPF inválido sinalizado; planilha gerada sem erros; pastas dos clientes com documentos recebidos e resumo; perguntas com citações corretas; kit gerado.
6. **Relatório de custos:** script que lê `UsageLog` e estima o custo mensal (transcrição + Claude) para a advogada acompanhar, separando o custo da primeira importação de cada cliente (histórico) do custo das reimportações.

> **Expurgo (etapa 05):** toda tabela ligada a contatos ou mensagens precisa de um passo em `PURGE_STEPS` e do nome em `COVERED_TABLES` (`app/services/classification/purge.py`). `apagar_cliente` reaproveita esses passos; a tela de confirmação (`apagar_contato.html`) já o sugere.
