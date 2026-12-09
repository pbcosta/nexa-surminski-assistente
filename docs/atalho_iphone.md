# Atalho do iPhone: "Enviar ao Assistente"

Receita para a NEXA montar o atalho no app **Atalhos** (Apple) e compartilhá-lo com a advogada. O atalho recebe o `.zip` da tela de compartilhar do WhatsApp e envia para `POST https://<DOMAIN>/api/importacoes/atalho` com um token de envio (D41).

> **Nunca** coloque um token real no atalho compartilhado. O token entra como **pergunta de importação**: quem instala cola o próprio token, gerado no painel (Aparelhos).

## Montar o atalho (uma vez, num iPhone da NEXA)

1. Abra **Atalhos** → **+** → dê o nome **Enviar ao Assistente** e escolha um ícone.
2. Toque no ícone de informações (ⓘ) do atalho e ligue **Mostrar na Folha de Compartilhamento**. Em **Tipos da Folha de Compartilhamento**, deixe só **Arquivos**.
3. A primeira ação aparece como "Receber **Arquivos** da **Folha de Compartilhamento**". Em "Se não houver entrada", escolha **Parar e responder** com o texto "Use pelo WhatsApp: Exportar conversa → Enviar ao Assistente.".
4. Adicione a ação **Texto** e escreva `COLE_O_TOKEN_AQUI` (marcador). Renomeie a variável dessa ação para **Token**.
5. Adicione a ação **Obter Conteúdo do URL**:
   - URL: `https://<DOMAIN>/api/importacoes/atalho`
   - Método: **POST**
   - Cabeçalhos: `Authorization` = `Bearer ` seguido da variável **Token** (com espaço depois de "Bearer")
   - Corpo da Requisição: **Arquivo**, com a variável **Entrada do Atalho**.
     - Se o iOS da advogada não oferecer "Arquivo", use **Formulário**, com um campo do tipo arquivo chamado exatamente `file` e valor **Entrada do Atalho**. A API aceita os dois formatos.
6. Adicione **Mostrar Notificação** com o **Conteúdo do URL** como texto. A API responde com uma frase curta, por exemplo "Conversa associada a CLI-0003: 12 mensagens novas." ou "Recebido. Abra o painel para conferir.".
7. Em ⓘ → **Configurar** → **Perguntas de Importação**, adicione uma pergunta para o texto do passo 4: "Cole o token de envio criado no painel (Aparelhos).". Assim o marcador é trocado pelo token de quem instalar.
8. Teste com um token de **teste** e uma conversa **fictícia**. Depois troque o token de volta pelo marcador `COLE_O_TOKEN_AQUI`.
9. Compartilhe: ⓘ → **Compartilhar** → **Copiar Link do iCloud**. Envie o link à advogada. O link leva o marcador, nunca um token.

## Respostas da API

| Situação | Código | Texto |
|---|---|---|
| Contato reconhecido (telefone ou importação anterior) | 201 | `Conversa associada a CLI-0003: 12 mensagens novas desde 05/12/2026 14:30.` |
| Conversa nova (falta confirmar no painel) | 201 | `Recebido. Abra o painel para conferir.` |
| Token ausente, errado, revogado ou vencido | 401 | `Não autorizado.` |
| Arquivo inválido, grupo, data desconhecida, contato pessoal ou excluído | 422 | mensagem em português |
| Arquivo acima do limite | 413 | `Arquivo maior que o limite de 1024 MB.` |
| Muitos envios em pouco tempo (30 por hora por token) | 429 | `Muitos envios em pouco tempo. Tente de novo mais tarde.` |

## Se não funcionar
- **Versão do iOS** sem a opção usada no passo 5: troque "Arquivo" por "Formulário" (campo `file`).
- **Arquivo grande demais** ou rede lenta: na tela de compartilhar, use **Salvar em Arquivos** e envie pelo painel → **Importar conversas**. Depois apague a cópia salva.
- **401:** o token venceu ou foi revogado. Crie outro no painel e edite o atalho (Atalhos → toque e segure → Editar).
- **iPhone perdido:** revogue o aparelho no painel. O token deixa de valer na hora.

## Testar pelo terminal (só com dados fictícios)
Use um `.zip` fictício, por exemplo o de `tests/export_helpers.android_zip()` gravado em `ficticio.zip`.
```bash
curl -sS -X POST "https://<DOMAIN>/api/importacoes/atalho" \
  -H "Authorization: Bearer <token de teste>" \
  -H "Content-Type: application/zip" \
  --data-binary @ficticio.zip
```
