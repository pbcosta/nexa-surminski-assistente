# Etapa 03 · Mídia, transcrição de áudio e leitura de documentos

Implemente em `app/services/media/`, `app/services/transcription/` e no worker:

1. Download de mídia pelo adaptador de provedor. A URL de mídia da Meta expira, então baixe assim que o evento for processado. Grave o arquivo criptografado em disco e registre o hash.
2. Áudio (ogg/opus e outros): converta com ffmpeg se precisar e transcreva com `MODEL_TRANSCRIBE` (`gpt-4o-mini-transcribe`), idioma `pt`. Guarde a transcrição criptografada e a duração. Em caso de falha, faça até 3 tentativas com backoff e depois marque `erro`.
3. PDF: extraia o texto (pypdf/pdfplumber). Se o PDF for escaneado ou tiver pouco texto, envie as páginas como imagem ao `MODEL_FAST` com o pedido "transcreva fielmente o texto do documento; não interprete".
4. Imagens (RG, CNH, comprovantes, prints): use o `MODEL_FAST` com visão para (a) descrever o tipo de documento e (b) transcrever o texto visível. Guarde as duas coisas separadamente.
5. Cada resultado vira texto pesquisável, ligado à mensagem de origem com data e hora.
6. Política de retenção: um job diário apaga os arquivos brutos depois de `RETENTION_RAW_MEDIA_DAYS`, mantendo transcrição e extração.
7. Registre a duração e os tokens usados por chamada numa tabela `UsageLog` (sem conteúdo), para o relatório mensal de custos.
8. Testes com áudio e PDF **fictícios**. Grave um áudio sintético com TTS ou use um arquivo de domínio público. Use mocks para as APIs nos testes unitários.
