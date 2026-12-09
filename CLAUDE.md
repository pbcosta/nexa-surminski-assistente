# CLAUDE.md: Prompt mestre · Assistente Surminski (Módulo 1 ampliado, modo exportação)

> Coloque este arquivo na raiz do repositório. O Claude Code o lê no início de toda sessão.
> Os prompts operacionais ficam em `prompts/` e são executados em ordem, um por sessão.
> **Revisão de 09/12/2026:** o escritório não vai contratar a API do WhatsApp. A entrada das conversas passa a ser **somente a exportação feita pela advogada** ("Exportar conversa"), enviada ao painel da NEXA. O código de webhooks (etapa 02) fica **desligado** por configuração. Detalhes em `prompts/05b_virada_exportacao.md` e em `docs/decisoes.md` (D40 em diante).

## 1. Contexto do projeto

- **Cliente:** Surminski Santos Sociedade Individual de Advocacia (Dra. Renata Surminski, Canoas/RS). A advogada trabalha sozinha, nas áreas de Família, Sucessões e Trabalhista.
- **Fornecedor:** NEXA Intelligence. A NEXA atua como **operadora** dos dados. O escritório é o **controlador** (LGPD).
- **Problema:** a advogada perde tempo relendo conversas e reouvindo áudios do WhatsApp, cadastrando clientes à mão, organizando documentos e montando o kit de contratação.
- **Objetivo do Módulo 1 ampliado:**
  1. **Entrada por exportação:** a advogada exporta a conversa no WhatsApp Business do celular ("Exportar conversa" → "Anexar mídia") e envia o `.zip` ao painel da NEXA pela tela de compartilhar do celular: no Android, pelo app do painel instalado (PWA); no iPhone, por um atalho do app Atalhos. A tela de upload do painel fica como alternativa nos dois e no computador. Reexportar a mesma conversa traz **só as mensagens novas**. Não há custo de API do WhatsApp.
  2. **Transcrição e leitura:** transcrição de áudios, leitura de PDFs e fotos de documentos, linha do tempo por cliente.
  3. **Classificação:** cada conversa é classificada como cliente, lead, pessoal, fornecedor/outro ou incerta. Só cliente e lead entram no assistente.
  4. **Resumo:** registro diário das conversas e ficha do caso (resumo, fatos com data, documentos recebidos e faltantes, próxima ação, status sugerido).
  5. **Assistente de perguntas:** a advogada pergunta, por exemplo, "o que a Paloma disse sobre a renda do pai?", e recebe a resposta **com data e trecho original**, e com a data até onde a conversa foi importada.
  6. **Cadastro de clientes:** nome, CPF, e-mail, endereço, área, categoria, resumo, próxima ação e status, gravados no banco e exportados para a **planilha Excel** no modelo `templates/Clientes_Surminski_Advocacia.xlsx`.
  7. **Pastas no Google Drive:** uma pasta por cliente, com contrato e procuração, documentos recebidos na conversa e resumo/transcrições, atualizada a cada importação.
  8. **Kit de documentos:** preenchimento dos modelos da advogada (contrato de honorários, procuração, declarações) com os dados **conferidos** do cadastro.
  9. **Acesso restrito:** o painel só abre com **usuário e senha**. A única conta com acesso a conteúdo é a da **admin** (Dra. Renata). A NEXA tem uma conta **suporte** que vê apenas o estado técnico (fila, falhas, Drive, custos), nunca conversas nem dados de clientes. Não existe cadastro aberto.
  10. **Manual de uso:** manual passo a passo para a advogada (Android, iPhone e computador), em PDF e na tela "Ajuda" do painel.

## 2. Regras inegociáveis

1. **Sem integração automática com o WhatsApp nesta fase.** A única entrada é o `.zip` exportado pela própria advogada. A WhatsApp Cloud API (etapa 02) fica desligada (`WHATSAPP_CLOUD_ENABLED=false`) e só pode ser religada por decisão registrada em `docs/decisoes.md`. Continua **proibido** usar bibliotecas não oficiais que emulam o WhatsApp Web ou automatizam o app (Baileys, whatsapp-web.js, Evolution, Z-API, WPPConnect, robôs de tela etc.).
2. **Somente leitura.** O sistema **não envia mensagens** a clientes nem mexe no WhatsApp da advogada. Nenhum endpoint de envio deve existir.
3. **Sigilo profissional e LGPD:**
   - Desenvolvimento e testes usam **apenas dados fictícios**, inclusive os `.zip` de exemplo. Nunca cole dados reais em prompts, testes, logs, issues ou commits.
   - Tokens de envio do atalho do iPhone só permitem enviar arquivos, ficam só como hash, vencem e podem ser revogados no painel.
   - Logs não registram conteúdo de mensagens, nome do arquivo exportado (ele contém o nome do contato), CPF, e-mail nem endereço. Registre só IDs e metadados técnicos.
   - Conteúdo e mídias ficam **criptografados em repouso**; o `.zip` é cifrado já no recebimento e apagado depois da importação. Os segredos ficam em variáveis de ambiente e nunca no código.
   - Contatos classificados como **pessoais** (não jurídicos) **não entram no assistente**: não são resumidos, indexados, cadastrados nem enviados ao Drive. Eles aparecem numa **lista de contatos pessoais** no painel, que a advogada gerencia: manter como pessoal, reclassificar como cliente ou lead, ou confirmar a exclusão dos dados no sistema. **Nenhum dado é excluído sem confirmação explícita da advogada**, salvo a carência automática já definida na etapa 05 (D35), e cada exclusão fica registrada (quem e quando, sem conteúdo). O sistema nunca apaga nada no WhatsApp.
   - A retenção de dados é configurável. Arquivos de mídia brutos são apagados depois do processamento, quando a advogada assim definir. As cópias de documentos no Drive do escritório seguem o expurgo do cliente.
4. **Acesso só com usuário e senha, por perfil.** Papéis `admin` (tudo) e `suporte` (só estado técnico, sem conteúdo, sem dados pessoais, sem token de envio). Toda rota de conteúdo exige `admin` e é testada contra `suporte`. Sem 2FA nesta fase (decisão do escritório); por isso a senha é forte, o bloqueio por tentativas é obrigatório e a sessão expira.
5. **A IA sugere e a advogada confirma.** Todo dado extraído (nome, CPF, e-mail, endereço) nasce com `conferido = false` e guarda o **trecho de origem**. O kit de documentos só usa dados conferidos.
6. **Respostas com fonte e com cobertura.** O assistente sempre cita data, hora e trecho literal, e informa até quando a conversa foi importada. Se não encontrar, responde "não encontrei nas conversas importadas" e **não inventa**.
7. **Nada de aconselhamento jurídico automático.** O sistema organiza e encontra informações. Ele não redige peças nem pareceres.
8. **Idioma:** interface, mensagens, comentários de domínio e documentação em **português do Brasil**. Os nomes no código ficam em inglês.

## 3. Arquitetura (padrão; mude só com justificativa registrada em `docs/decisoes.md`)

```
Celular da advogada (WhatsApp Business)
   │  "Exportar conversa" → "Anexar mídia" → .zip
   │  Android: compartilhar → app "Assistente Surminski" (PWA, share target)
   │  iPhone: compartilhar → atalho "Enviar ao Assistente" (app Atalhos, token só de envio)
   │  Plano B nos dois e no computador: tela "Importar conversas"
   ▼
api/ (FastAPI, login usuário + senha) ── recebe .zip em blocos cifrados ─► fila de importação
   ▼
worker/ (logo após cada importação; varredura de segurança a cada 15 min)
   ├─ lê _chat.txt (Android/iOS), associa ao contato, deduplica (reexportação = só o novo)
   ├─ mídia → transcreve áudio (gpt-4o-mini-transcribe) / lê PDF e imagem (Claude)
   ├─ classifica contato (cliente / lead / pessoal / ...) → Claude Haiku 5.5
   ├─ extrai cadastro + valida CPF                        → Claude Haiku 5.5 + regra local
   ├─ atualiza registro diário e ficha do caso            → Claude Haiku/Sonnet 5.5
   ├─ indexa trechos (full-text + embeddings)             → PostgreSQL + pgvector
   ├─ organiza a pasta do cliente no Google Drive (documentos, resumo, transcrições)
   └─ regenera Clientes.xlsx e envia ao Google Drive
   ▼
web/ (painel privado: usuário + senha, instalável no celular)
   ├─ importar conversas (várias de uma vez) e "conversas desatualizadas"
   ├─ lista de clientes, conferência de dados, status, contatos pessoais
   ├─ assistente de perguntas (busca + Claude Sonnet 5.5 com citações)
   ├─ botão "Gerar kit de documentos"
   └─ Ajuda: manual de uso passo a passo

[desligado] webhooks da WhatsApp Cloud API (etapa 02), só com WHATSAPP_CLOUD_ENABLED=true
```

- **Stack:** Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, PostgreSQL 16 + pgvector, worker com APScheduler e fila no próprio PostgreSQL (D15), Jinja2 + HTMX no painel, `openpyxl` para Excel, `docxtpl` + LibreOffice headless para o kit em PDF, Docker Compose e Caddy (HTTPS) numa VPS.
- **Modelos de IA:** `claude-haiku-5-5` (classificação, extração e registro diário), `claude-sonnet-5-5` (ficha do caso e respostas), `gpt-4o-mini-transcribe` (áudio). Todos os nomes de modelo ficam em `config.py`, nunca espalhados pelo código.
- **Contas de terceiros:** todas em nome do escritório (API Anthropic, API OpenAI, Google Drive). Não há conta de Meta/BSP nesta fase. A NEXA nunca pede senhas.

## 4. Estrutura do repositório

```
app/
  api/          # rotas do painel, importação, webhooks (desligados)
  core/         # config, segurança, criptografia, logging sem PII
  domain/       # modelos: Contact, ChatImport, Client, Message, Media, CaseSheet, DailyLog, Question
  services/     # chat_import, media, transcription, llm, classification, extraction,
                # search, excel, documents, drive, whatsapp (dormente)
  worker/       # jobs da fila e varreduras
  web/          # templates HTMX, manifest e service worker do PWA
templates/      # Clientes_Surminski_Advocacia.xlsx, modelos .docx do kit
tests/
  fixtures/     # exports .zip e conversas FICTÍCIAS (Android e iOS)
docs/           # decisoes.md, runbook.md, lgpd.md, guia_exportacao.md, manual_usuario.md
prompts/        # prompts operacionais (este pacote)
```

## 5. Definição de pronto (vale para toda tarefa)

- Testes automatizados passando (`pytest`), com cobertura dos casos felizes e dos casos de erro.
- Nenhum dado real em código, fixtures ou logs. Rode `scripts/check_pii.py` antes de cada commit.
- Migrações Alembic criadas quando o esquema muda.
- `docs/` atualizado quando o comportamento muda, incluindo o manual de uso (`docs/manual_usuario.md`) quando uma tela ou um passo da advogada muda.
- Toda tabela ou arquivo ligado a contatos ou mensagens tem passo de expurgo (`PURGE_STEPS` e `COVERED_TABLES` em `app/services/classification/purge.py`), incluindo arquivos no Drive.
- Resumo final da sessão com: o que foi feito, o que falta e decisões tomadas.

## 6. Como trabalhar

- Antes de codar, leia o prompt operacional da etapa e confirme o plano em poucas linhas.
- Prefira soluções simples e previsíveis. Use IA só onde ela faz diferença (classificar, extrair, resumir, responder). Regras fixas, como validar CPF e formatar CEP, ficam em código comum.
- A exportação é feita pela advogada, então cada passo a mais custa tempo dela: menos toques, nenhuma confirmação repetida para a mesma conversa.
- Quando a documentação do WhatsApp, do Google ou de um modelo for necessária, consulte a versão atual em vez de confiar na memória. Registre a URL em `docs/decisoes.md`.
- Em caso de dúvida que afete dados de clientes ou custos, pare e pergunte.
