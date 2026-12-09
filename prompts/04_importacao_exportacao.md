> **Atualização de 09/12/2026:** a importação deixou de ser complemento e passou a ser o **único canal** de entrada. A etapa 05b amplia esta etapa (várias conversas de uma vez, compartilhar do celular, associação lembrada, processamento logo após importar). As menções a `history` e webhooks abaixo valem só se a API for religada.

# Etapa 04 · Importação de conversas exportadas (complemento do histórico)

A sincronização oficial traz 6 meses de texto, mas só traz mídia dos últimos 14 dias. Para os clientes ativos com áudios mais antigos, a advogada exporta a conversa pelo próprio WhatsApp ("Exportar conversa" → "Anexar mídia") **uma única vez**. Esta etapa importa esse arquivo.

1. Upload no painel (rota protegida) de um `.zip` exportado do WhatsApp (Android e iOS).
2. Parser do `_chat.txt` com formatos de data PT-BR do Android e do iOS, mensagens de várias linhas, anexos `<anexado: ...>` / `arquivo anexado` e mensagens de sistema.
3. Associe o arquivo ao contato certo (pelo nome ou pelo telefone; peça confirmação no painel quando houver dúvida).
4. **Deduplicação** com as mensagens já recebidas via `history`: chave aproximada (contato + timestamp ±1 min + texto normalizado). Mantenha a versão com mais informação. A mídia do export preenche as mídias marcadas "não disponível".
5. Grave com origem `export` e envie as mídias para a fila da etapa 03.
6. Apague o `.zip` e os arquivos temporários após a importação.
7. Testes com exports fictícios nos dois formatos.
