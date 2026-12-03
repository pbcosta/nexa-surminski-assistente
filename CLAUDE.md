# CLAUDE.md: Prompt mestre · Assistente Surminski (Módulo 1 ampliado)

> Coloque este arquivo na raiz do repositório. O Claude Code o lê no início de toda sessão.
> Os prompts operacionais ficam em `prompts/` e são executados em ordem, um por sessão.

## 1. Contexto do projeto

- **Cliente:** Surminski Santos Sociedade Individual de Advocacia (Dra. Renata Surminski, Canoas/RS). A advogada trabalha sozinha, nas áreas de Família, Sucessões e Trabalhista.
- **Fornecedor:** NEXA Intelligence. A NEXA atua como **operadora** dos dados. O escritório é o **controlador** (LGPD).
- **Problema:** a advogada perde tempo relendo conversas e reouvindo áudios do WhatsApp, cadastrando clientes à mão e montando documentos.
- **Objetivo do Módulo 1 ampliado:**
  1. **Captura automática** das conversas 1:1 do WhatsApp Business do escritório pela integração **oficial** da Meta (Cloud API em modo de **coexistência** com o app WhatsApp Business). Não há exportação manual no dia a dia.
  2. **Processamento:** transcrição de áudios, leitura de PDFs e fotos de documentos, linha do tempo por cliente.
  3. **Assistente de perguntas:** a advogada pergunta, por exemplo, "o que a Paloma disse sobre a renda do pai?", e recebe a resposta **com data e trecho original**.
  4. **Cadastro de clientes:** identificação do cliente e extração de nome, CPF, e-mail, endereço, área, categoria, resumo, próxima ação e status. Tudo isso é gravado no banco e exportado para uma **planilha Excel** no modelo `templates/Clientes_Surminski_Advocacia.xlsx`.
  5. **Kit de documentos:** preenchimento dos modelos da advogada (contrato de honorários, procuração, declarações) com os dados **conferidos** do cadastro.

## 2. Regras inegociáveis

1. **Só a integração oficial.** Use a WhatsApp Cloud API (coexistência) por um BSP ou Tech Provider oficial. É **proibido** usar bibliotecas não oficiais que emulam o WhatsApp Web (Baileys, whatsapp-web.js, Evolution, Z-API, WPPConnect etc.).
2. **Somente leitura no WhatsApp.** O sistema **não envia mensagens** a clientes nesta fase. Nenhum endpoint de envio deve existir.
3. **Sigilo profissional e LGPD:**
   - Desenvolvimento e testes usam **apenas dados fictícios**. Nunca cole dados reais em prompts, testes, logs, issues ou commits.
   - Logs não registram conteúdo de mensagens, CPF, e-mail nem endereço. Registre só IDs e metadados técnicos.
   - Conteúdo e mídias ficam **criptografados em repouso**. Os segredos ficam em variáveis de ambiente e nunca no código.
   - Contatos classificados como **pessoais** (não jurídicos) **não entram no assistente**: não são resumidos, indexados nem cadastrados. A classificação serve só para separar o que vai para o assistente. Esses contatos aparecem numa **lista de contatos pessoais** no painel, que a advogada gerencia: ela pode mantê-los como pessoais, reclassificá-los como cliente ou lead, ou confirmar a exclusão dos dados no sistema. **Nenhum dado é excluído sem confirmação explícita da advogada**, e cada confirmação fica registrada (quem e quando, sem conteúdo). O sistema nunca apaga mensagens no WhatsApp.
   - A retenção de dados é configurável. Arquivos de mídia brutos são apagados depois do processamento, quando a advogada assim definir.
4. **A IA sugere e a advogada confirma.** Todo dado extraído (nome, CPF, e-mail, endereço) nasce com `conferido = false` e guarda o **trecho de origem**. O kit de documentos só usa dados conferidos.
5. **Respostas com fonte.** O assistente de perguntas sempre cita data, hora e trecho literal. Se não encontrar, responde "não encontrei nas conversas" e **não inventa**.
6. **Nada de aconselhamento jurídico automático.** O sistema organiza e encontra informações. Ele não redige peças nem pareceres.
7. **Idioma:** interface, mensagens, comentários de domínio e documentação em **português do Brasil**. Os nomes no código ficam em inglês.

## 3. Arquitetura (padrão; mude só com justificativa registrada em `docs/decisoes.md`)

```
Meta (WhatsApp Cloud API, coexistência)
   │  webhooks: messages, smb_message_echoes, history, smb_app_state_sync
   ▼
[BSP oficial ou app próprio de Tech Provider]
   ▼
api/ (FastAPI) ── valida assinatura ─► grava evento bruto (idempotente) ─► fila
   ▼
worker/ (a cada 15 min e sob demanda)
   ├─ baixa mídia → transcreve áudio (gpt-4o-mini-transcribe) / lê PDF e imagem (Claude)
   ├─ classifica contato (cliente / lead / pessoal)        → Claude Haiku 5.5
   ├─ extrai cadastro + valida CPF                         → Claude Haiku 5.5 + regra local
   ├─ atualiza ficha do caso e registro do dia             → Claude Sonnet 5.5
   ├─ indexa trechos (full-text + embeddings)              → PostgreSQL + pgvector
   └─ regenera Clientes.xlsx e envia ao Google Drive
   ▼
web/ (painel privado: login + 2FA)
   ├─ lista de clientes, conferência de dados, status
   ├─ assistente de perguntas (busca + Claude Sonnet 5.5 com citações)
   └─ botão "Gerar kit de documentos"
```

- **Stack:** Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, PostgreSQL 16 + pgvector, worker com APScheduler (ou RQ + Redis, se precisar), Jinja2 + HTMX no painel, `openpyxl` para Excel, `docxtpl` + LibreOffice headless para o kit em PDF, Docker Compose e Caddy (HTTPS) numa VPS.
- **Modelos de IA:** `claude-haiku-5-5` (classificação e extração), `claude-sonnet-5-5` (resumos e respostas), `gpt-4o-mini-transcribe` (áudio). Todos os nomes de modelo ficam em `config.py`, nunca espalhados pelo código.
- **Contas de terceiros:** todas em nome do escritório (API Anthropic, API OpenAI, BSP, Google Drive). A NEXA nunca pede senhas.

## 4. Estrutura do repositório

```
app/
  api/          # webhooks e rotas do painel
  core/         # config, segurança, criptografia, logging sem PII
  domain/       # modelos: Contact, Client, Message, Media, CaseSheet, DailyLog, Question
  services/     # whatsapp, media, transcription, llm, extraction, search, excel, documents, drive
  worker/       # jobs agendados
  web/          # templates HTMX
templates/      # Clientes_Surminski_Advocacia.xlsx, modelos .docx do kit
tests/
  fixtures/     # webhooks e conversas FICTÍCIAS
docs/           # decisoes.md, runbook.md, lgpd.md
prompts/        # prompts operacionais (este pacote)
```

## 5. Definição de pronto (vale para toda tarefa)

- Testes automatizados passando (`pytest`), com cobertura dos casos felizes e dos casos de erro.
- Nenhum dado real em código, fixtures ou logs. Rode `scripts/check_pii.py` antes de cada commit.
- Migrações Alembic criadas quando o esquema muda.
- `docs/` atualizado quando o comportamento muda.
- Resumo final da sessão com: o que foi feito, o que falta e decisões tomadas.

## 6. Como trabalhar

- Antes de codar, leia o prompt operacional da etapa e confirme o plano em poucas linhas.
- Prefira soluções simples e previsíveis. Use IA só onde ela faz diferença (classificar, extrair, resumir, responder). Regras fixas, como validar CPF e formatar CEP, ficam em código comum.
- Quando a documentação da Meta, do BSP ou de um modelo for necessária, consulte a versão atual em vez de confiar na memória. Registre a URL em `docs/decisoes.md`.
- Em caso de dúvida que afete dados de clientes ou custos, pare e pergunte.
