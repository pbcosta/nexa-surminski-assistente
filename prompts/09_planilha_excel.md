# Etapa 09 · Planilha Excel de clientes e pastas no Google Drive (OAuth)

> **Modo exportação (09/12/2026):** a planilha e as pastas são atualizadas logo depois de cada importação (gancho da etapa 05b) e na varredura periódica. A Parte 3 é nova: organização da pasta de cada cliente.

Use o template `templates/Clientes_Surminski_Advocacia.xlsx` **sem alterar a estrutura**. Abas: Como usar, Painel, Clientes, Registro de conversas, Listas.

## Parte 1 · Acesso ao Google Drive

Decisão técnica (registre em `docs/decisoes.md`): a conta do escritório é um **Gmail comum**. Use **OAuth da própria conta**, com escopo único `https://www.googleapis.com/auth/drive.file`. Não use conta de serviço: ela não tem cota de armazenamento no "Meu Drive" e os uploads falham.

1. `scripts/autorizar_google.py` (autorização única, feita numa chamada com a advogada):
   - lê `GOOGLE_OAUTH_CLIENT_ID` e `GOOGLE_OAUTH_CLIENT_SECRET` do ambiente;
   - abre o fluxo OAuth (`google-auth-oauthlib`, fluxo de app instalado / loopback) pedindo **só** o escopo `drive.file`, com `access_type=offline` e `prompt=consent`, para garantir o refresh token;
   - mostra o `GOOGLE_OAUTH_REFRESH_TOKEN` **uma vez** no terminal, para ser colado direto no `.env` do servidor. Não grava em arquivo nem em log;
   - inclui no topo instruções curtas: o app OAuth precisa estar **publicado ("Em produção")**, porque em modo de teste o token expira em 7 dias.
2. `app/services/drive/client.py`:
   - monta as credenciais a partir das três variáveis `GOOGLE_OAUTH_*` e renova o access token sozinho;
   - funções: `ensure_folder(nome, pai)`, `upload_new(caminho, pasta)`, `update_file(file_id, caminho)` (nova versão do mesmo arquivo, o link não muda), `delete_file(file_id)`;
   - repetição com espera crescente para erros 429 e 5xx;
   - se o Google devolver `invalid_grant` (autorização revogada ou expirada), **pare de tentar**, marque a integração como "desconectada" no painel e envie alerta por e-mail à NEXA. Nunca registre o token no log.
3. Modelo `DriveItem` (chave lógica única, file_id, tipo pasta|arquivo, criado_em) e a migração. Exemplos de chave: `raiz`, `clientes_xlsx`, `pasta_clientes`, `pasta_modelos`, `pasta_backups`, `cliente:CLI-0001`, `cliente:CLI-0001:contrato`.
4. `app/services/drive/estrutura.py`: com `drive.file`, o sistema só enxerga o que ele mesmo criou. Por isso, na primeira execução, ele cria a estrutura e grava os IDs em `DriveItem`:

   ```
   Assistente Surminski/          (nome vindo de GOOGLE_DRIVE_ROOT_NAME)
     Clientes.xlsx
     Clientes/
       CLI-0001 Nome do cliente/
         Contrato/               (kit gerado na etapa 10)
         Documentos recebidos/   (PDFs e fotos de documentos enviados na conversa)
         Resumo e transcrições/  (Resumo do caso.pdf, Transcrições de áudios.pdf)
     Modelos/
     Backups/
   ```

   - É idempotente: se a chave já existe em `DriveItem` e o arquivo ainda existe no Drive, reusa. Se foi apagado pela advogada, recria e avisa no painel.
   - As pastas de cada cliente são criadas sob demanda (veja a Parte 3).
   - **Modelos do kit:** arquivos que a advogada subir à mão em `Modelos/` ficam **invisíveis** para o sistema (escopo `drive.file`). Os modelos `.docx` entram pelo painel (etapa 11, tela de modelos) ou por `scripts/enviar_modelos.py`, que os sobe a partir de `templates/modelos/`. Escreva isso na aba "Como usar" e em `docs/runbook.md`.
   - Nenhuma pasta ou arquivo é compartilhado por link público.

## Parte 2 · Geração da planilha

5. `app/services/excel/export.py`:
   - abra o template com openpyxl, apague as linhas de exemplo (cinza, marcadas "EXEMPLO") e preencha a aba **Clientes** a partir da linha 5, uma linha por `Client`, na ordem exata das 27 colunas do cabeçalho (linha 4);
   - preencha a aba **Registro de conversas** a partir da linha 5 com os `DailyLog` (mais recentes primeiro). A coluna C (Nome) já tem fórmula: preencha só A, B e D a I;
   - mantenha as validações de lista, a formatação condicional e as fórmulas do Painel. Não grave valores calculados no Painel;
   - CPF, CEP e telefone como **texto**; datas como data; honorários como número;
   - na coluna do link da pasta do cliente, use o link da pasta criada em `Clientes/`.
6. Leia a aba `Listas` do template para validar área, categoria e status antes de gravar. Valor fora da lista vira "Outra" e é registrado como aviso.
7. Gere o arquivo localmente e recalcule com LibreOffice headless, para que o Painel abra com valores. Na primeira vez, use `upload_new` e grave o file_id em `DriveItem("clientes_xlsx")`. Nas seguintes, use `update_file` no **mesmo file_id**, para o link da advogada não mudar. Apague o arquivo local depois do envio.
8. Agende para rodar a cada ciclo em que houver mudança, e no máximo a cada 15 min. Se o Drive estiver desconectado, a geração continua local e o envio fica pendente até a reconexão.
9. A planilha é uma **foto do sistema** (fonte da verdade = banco). Edições da advogada são feitas no painel. Escreva isso na aba "Como usar". Fica como evolução futura ler de volta as colunas de cabeçalho dourado.

## Parte 3 · Pasta de cada cliente

10a. `app/services/drive/pastas_cliente.py`, chamado pelo gancho pós-importação e pela varredura, **só para contatos `cliente` ou `lead`** visíveis (`visible_contact()`); pessoal, incerto e bloqueado nunca vão ao Drive:
   - **Criação:** a pasta `CLI-0001 Nome` nasce quando o `Client` é criado. O nome usa o nome conferido; enquanto não houver, usa o nome sugerido e o painel mostra "nome a conferir". Quando o nome conferido mudar, **renomeie** a pasta (mesmo file_id, link não muda). Lead que vira cliente mantém a mesma pasta.
   - **Documentos recebidos:** cada PDF ou imagem de documento recebido na conversa (classificado como documento na etapa 03, não fotos comuns nem figurinhas) é enviado como `AAAA-MM-DD HHhMM tipo.ext`, com o tipo vindo da leitura (ex.: `2026-11-28 14h05 RG.jpg`, `2026-11-30 09h12 comprovante de residência.pdf`). Deduplicação por hash do arquivo em `DriveItem` (chave `cliente:CLI-0001:doc:<sha256>`): reimportar a conversa não duplica arquivos. O envio acontece **antes** de a retenção apagar o arquivo bruto (D21); se o arquivo já foi apagado, não tente de novo.
   - **Resumo e transcrições:** gere com docxtpl + LibreOffice dois PDFs e use `update_file` no mesmo file_id a cada atualização: `Resumo do caso.pdf` (ficha da etapa 07, com "conversa lida até ...") e `Transcrições de áudios.pdf` (data, hora, quem falou e texto de cada áudio, com o aviso "transcrição automática; confira o áudio original"). Se a etapa 07 ainda não existir, gere só as transcrições.
   - **Link no cadastro:** grave o link da pasta no campo "link da pasta" do `Client` e na planilha.
   - **Expurgo:** o passo de expurgo do contato apaga a pasta do cliente no Drive (`delete_file` na pasta e nos itens de `DriveItem` com prefixo `cliente:CLI-XXXX`), depois da mesma confirmação da etapa 05. Pasta com kit gerado já está em `SAFEGUARDS`.
   - **Edição pela advogada:** arquivos que ela subir à mão na pasta ficam invisíveis ao sistema (escopo `drive.file`) e nunca são apagados por ele, exceto se ela confirmar o expurgo do cliente: avise na tela de confirmação que a pasta inteira será apagada e que arquivos dela devem ser movidos antes.

## Testes

10. Com o cliente do Drive **simulado** (nenhuma chamada real ao Google nos testes):
    - gerar a planilha com 0, 1 e 300 clientes; abrir o resultado e conferir cabeçalhos, validações e ausência de erros de fórmula;
    - a primeira execução cria a estrutura; a segunda não duplica pastas nem arquivos;
    - importação de conversa com 2 PDFs e 1 foto de RG fictícios: 3 arquivos em `Documentos recebidos/` com nome por data e tipo; reimportar não duplica;
    - foto comum e figurinha não vão para a pasta; contato pessoal não ganha pasta;
    - nome conferido alterado renomeia a pasta sem mudar o file_id;
    - expurgo do contato apaga a pasta e os `DriveItem` dele;
    - `update_file` mantém o mesmo file_id;
    - `invalid_grant` marca a integração como desconectada, dispara o alerta e não entra em repetição infinita;
    - nenhum log contém token, CPF, e-mail ou telefone.

Critério de aceite: `pytest` e `pre-commit run --all-files` passam; `scripts/autorizar_google.py --help` explica o uso; `docs/decisoes.md` registra a escolha de OAuth com `drive.file`. Termine com o resumo da sessão.

> **Expurgo (etapa 05):** toda tabela ligada a contatos ou mensagens precisa de um passo em `PURGE_STEPS` e do nome em `COVERED_TABLES` (`app/services/classification/purge.py`). O expurgo também tira as linhas da planilha, reenvia a planilha e apaga a pasta do cliente no Drive (Parte 3).
