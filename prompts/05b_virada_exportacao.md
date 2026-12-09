# Etapa 05b · Virada para o modo exportação (sem API do WhatsApp)

**Contexto:** o escritório não vai contratar a WhatsApp Cloud API. A partir de agora, a **única** entrada de conversas é o `.zip` que a advogada exporta no WhatsApp Business ("Exportar conversa" → "Anexar mídia") e envia ao painel. As etapas 01 a 05 já estão prontas e continuam valendo: a importação (etapa 04) e a deduplicação (D31) já existem. Esta etapa transforma a importação no canal principal e desliga a API sem apagar o código. Leia `CLAUDE.md` (revisão de 09/12/2026) e as decisões D28 a D39 antes de começar.

Confirme o plano em poucas linhas antes de codar. Registre as decisões a partir de **D40** em `docs/decisoes.md`, numa seção "2026-12-xx · Etapa 05b (modo exportação)".

## Parte 1 · Desligar a API sem apagar o código

1. `WHATSAPP_CLOUD_ENABLED: bool = False` em `config.py`. Com `false`:
   - o router de webhooks **não é registrado** em `app/main.py` (a rota responde 404, como qualquer rota inexistente);
   - os jobs `process-raw` e `purge_raw_events` não são agendados no worker;
   - as variáveis `WHATSAPP_*`, `WABA_ID`, `BSP_PROVIDER` e `D360_*` deixam de ser exigidas; no `.env.example`, ficam num bloco comentado "Desligado nesta fase";
   - a inicialização registra no log técnico uma linha `whatsapp_cloud=disabled`.
2. Os testes das etapas 02 e 03 que dependem de webhook continuam rodando com a flag ligada numa fixture própria. Nada é apagado de `app/services/whatsapp/`, para a API poder ser religada se o escritório mudar de ideia.
3. A mídia que chega pelo `.zip` já vai para a fila da etapa 03. Confira que nenhum passo dessa fila tenta baixar mídia da Meta quando o arquivo veio do export (`origin = export`).
4. D40: registre a decisão (custo da API recusado pelo escritório; exportação manual como canal único; código dormente; como religar).

## Parte 2 · Importação como canal principal (Android e iPhone)

5. **Várias conversas de uma vez.** A tela "Importar conversas" aceita vários `.zip` numa só seleção. Cada arquivo vira um `ChatImport` próprio na fila, com progresso individual (recebido → lido → aguardando confirmação → importado → processado) e erros em português ("este arquivo é de um grupo", "data em formato desconhecido", "arquivo maior que o limite"). Mantenha o upload em corpo bruto cifrado em blocos (D30), um arquivo por requisição.
6. **Uso no Android e no iPhone.** A advogada precisa conseguir mandar a conversa pela tela de compartilhar do WhatsApp nos dois sistemas, sem baixar arquivo e sem abrir o computador. O caminho é diferente em cada um (D41), mas os dois terminam na mesma fila de importação, com a mesma cifragem e a mesma regra de associação. A tela de upload do painel continua valendo nos dois e no computador, como alternativa.

6a. **Android: PWA com share target.** Torne o painel um PWA instalável pelo Chrome:
   - `manifest.webmanifest` com nome "Assistente Surminski", ícones, `display: standalone` e `share_target` (`method: POST`, `enctype: multipart/form-data`, aceita `application/zip` e `*/*` com extensão `.zip`);
   - service worker mínimo que **não guarda em cache nenhum conteúdo de cliente** (só os arquivos estáticos do painel) e que, ao receber o compartilhamento, repassa o arquivo para a mesma rota de upload em blocos cifrados, sem gravar o zip em claro em lugar nenhum;
   - se a sessão expirou, o app pede login e depois continua o envio; se não for possível continuar, mostra "abra o painel e envie de novo" sem perder nada no celular (o arquivo continua no WhatsApp);
   - teste nos navegadores que a advogada pode usar no Android (Chrome e, se for o caso, Samsung Internet); se o navegador dela não aceitar share target, a tela de upload é o plano B.

6b. **iPhone: atalho do app Atalhos (sem app nativo).** O Safari no iPhone não aceita share target, e todo navegador no iPhone usa o mesmo motor (WebKit bug 194593, aberto desde 2019). A saída sem custo é um atalho do app Atalhos da Apple que aparece na tela de compartilhar:
   - **Token de envio por aparelho** (`UploadToken`): criado no painel (Configurações → Aparelhos), mostrado **uma vez** (texto e QR), guardado só como hash, com nome do aparelho, criado_em, último uso e validade (`UPLOAD_TOKEN_DAYS`, padrão 180, aviso no painel 15 dias antes). Revogável a qualquer momento. O token **só permite enviar** `.zip` para a fila: não lê nada, não lista contatos, não confirma associação, não apaga nada.
   - **Rota** `POST /api/importacoes/atalho` com `Authorization: Bearer <token>`: aceita corpo de arquivo único (o "Arquivo" do Atalhos) e, se for o que o Atalhos enviar, multipart com campo `file`. Aqui o multipart é exceção à D30: leia o corpo em streaming direto para o cifrador em blocos, **sem** gravar em `/tmp` (configure o parser para não usar arquivo temporário, ou leia o fluxo bruto e separe as partes você mesmo). Mesmos limites de tamanho, rate limit por token, resposta curta em português ("Recebido. Abra o painel para conferir." / "Conversa associada a CLI-0003: 12 mensagens novas.").
   - **Associação via atalho:** se o alias (item 7) resolve o contato, a importação segue sozinha, como no painel. Conversa **nova** (sem alias) fica "aguardando confirmação" até a advogada abrir o painel; nada é processado por IA antes disso. Toda importação feita por token aparece em "Importações recentes" com **Desfazer** por 7 dias (remove só as mensagens que aquela importação criou e o que foi derivado delas).
   - **O atalho:** gere `docs/atalho_iphone.md` com a receita passo a passo (Receber "Arquivos" da folha de compartilhamento → Obter conteúdo do URL, método POST, cabeçalho Authorization, corpo Arquivo ou Formulário com campo `file` → Mostrar notificação com a resposta). O token entra como **pergunta de importação** do atalho: a NEXA compartilha o atalho por link do iCloud **sem token**, e a advogada cola o token do painel ao instalar. Nunca coloque o token no link compartilhado.
   - Se o atalho falhar (versão do iOS, tamanho do arquivo), o plano B é "Salvar em Arquivos → Importar conversas" no painel.
   - Registre em D41: Android por PWA, iPhone por atalho, por que não app nativo agora (exigiria conta de desenvolvedor da Apple paga, Mac ou build em nuvem e publicação/TestFlight; fica como evolução se o atalho não atender) e as URLs consultadas.
7. **Lembrar a associação.** Hoje só o telefone associa sozinho (D29). Acrescente a tabela `ChatAlias`: `contact_id`, HMAC do título normalizado da conversa (nome do arquivo e autor do `_chat.txt`), criado_em, confirmado_por. Na primeira importação de uma conversa, a advogada confirma o contato como hoje. Nas seguintes, se o alias apontar para um único contato **e** houver ao menos uma mensagem já importada que case com o novo arquivo (deduplicação D31), a associação é automática e aparece só como informação ("associado a CLI-0003 pela importação anterior"). Se o contato mudou de nome no celular, volta a pedir confirmação. Alias de contato expurgado é apagado junto (`PURGE_STEPS`).
8. **Reexportação incremental.** Exportar de novo a mesma conversa deve gravar só o que é novo. A deduplicação já existe (D31); acrescente testes explícitos:
   - export A (100 mensagens) e depois export A' (as mesmas 100 + 20 novas): grava 20, não retranscreve nenhum áudio antigo, não chama a IA para mensagens já processadas;
   - export de Android seguido de export de iPhone da mesma conversa (formatos diferentes);
   - export sem mídia seguido de export com mídia: preenche as mídias que faltavam;
   - o resumo da importação mostra "20 mensagens novas desde DD/MM/AAAA HH:MM".
9. **Processar logo após importar.** Ao terminar a importação de um contato cliente ou lead, enfileire a cadeia só para ele: mídia → classificação (se ainda não houver) → cadastro → registro diário e ficha → indexação → pasta no Drive → planilha. Cada passo é idempotente e reaproveita os jobs das etapas seguintes à medida que forem criados (deixe os ganchos prontos, com passos ainda inexistentes ignorados). A varredura periódica a cada `PROCESS_INTERVAL_MINUTES` continua como rede de segurança.
10. **Cobertura e conversas desatualizadas.** Em `Contact`, guarde `last_import_at` e `covered_until` (data e hora da última mensagem do export mais recente). O painel ganha a lista "Conversas desatualizadas": clientes e leads com status ativo cuja última importação passou de `EXPORT_STALE_DAYS` (padrão 7). Essa data será usada pelo assistente (etapa 08) para dizer até quando a conversa foi lida.
11. **Contatos pessoais e bloqueados.** O caminho normal é a advogada não exportar conversas pessoais. Se exportar por engano, a etapa 05 continua valendo: a importação de contato bloqueado ou em carência é recusada com a mensagem já existente, e o `.zip` é apagado na hora.
12. **Limites do export.** Documente em `docs/guia_exportacao.md` e na tela de importação, depois de conferir as fontes atuais (registre as URLs): limite de mensagens por export com e sem mídia, export sem mídia quando o arquivo fica grande demais, ausência de mensagens apagadas e de figurinhas, horário só até o minuto. Revise `IMPORT_MAX_ZIP_MB` e `IMPORT_MAX_UNZIPPED_MB` com base nisso (D42).

## Parte 3 · Documentação

13. `docs/guia_exportacao.md`, em linguagem simples para a advogada, com passo a passo separado para **Android** (instalar o app do painel, exportar com mídia, compartilhar → "Assistente Surminski") e **iPhone** (instalar o atalho, colar o token, exportar com mídia, compartilhar → atalho "Enviar ao Assistente"), conferir o resultado, quando reexportar (antes de atender o cliente, ao receber documentos, ou toda sexta para os casos ativos).
14. `docs/lgpd.md`: tire Meta/BSP da lista de fornecedores; descreva que a exportação acontece no celular da advogada, que o zip é cifrado no recebimento e apagado após a importação, e que o PWA não guarda conteúdo no aparelho.
15. `docs/runbook.md`: o que fazer quando um import falha, como reprocessar um contato e como religar a API, se um dia for decidido.

## Testes

16. Rotas e worker com `WHATSAPP_CLOUD_ENABLED=false`: webhook responde 404, jobs de eventos brutos não são agendados, app sobe sem variáveis do WhatsApp.
17. Upload múltiplo (3 zips, um deles inválido): os válidos seguem, o inválido mostra o erro certo, nenhum arquivo em claro sobra em disco.
18. Share target (Android): o servidor recusa multipart na rota de upload do painel (415), porque quem recebe o compartilhamento é o service worker, que reenvia em corpo bruto. O teste do fluxo completo no navegador fica para o Playwright da etapa 11.
18a. Atalho (iPhone): token válido envia e cai na fila; token revogado, vencido ou ausente recebe 401 sem detalhes; o token não acessa nenhuma outra rota; conversa nova via token fica aguardando confirmação e não chama IA; conversa com alias importa sozinha; "Desfazer" remove só o que aquela importação criou; multipart via token não deixa arquivo em `/tmp`; nenhum log contém o token.
19. Alias: segunda importação associa sozinha; título igual de outro contato não associa; contato expurgado perde o alias.
20. Os testes de reexportação incremental do item 8.
21. Nenhum log contém título da conversa, nome de arquivo, telefone ou conteúdo.

Critério de aceite: `pytest` e `pre-commit run --all-files` passam; `docs/decisoes.md` traz D40 a D42 (ou mais); commit com a mensagem "Etapa 05b: modo exportação". Termine com o resumo da sessão.
