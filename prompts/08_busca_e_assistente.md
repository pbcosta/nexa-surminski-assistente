# Etapa 08 · Busca e assistente de perguntas

Pergunta típica: "Entre na conversa com a Paloma e encontre o que ela disse sobre a renda do pai."

1. **Indexação** (logo após cada importação, pelo gancho da etapa 05b, e na varredura periódica; só blocos novos ou alterados): divida cada conversa em blocos (mensagens consecutivas do mesmo dia, ~400 tokens, com sobreposição). Guarde full-text em português (`tsvector`, dicionário `portuguese`, `unaccent`) e embeddings em pgvector (escolha o provedor de embeddings e registre em `docs/decisoes.md`). Mantenha o vínculo de cada bloco com message_ids, data e hora.
2. **Resolução do cliente:** identifique na pergunta o nome ou apelido do cliente (busca aproximada sobre nome, nome do perfil e apelidos). Se houver mais de um candidato, devolva a lista para a advogada escolher.
3. **Busca híbrida** restrita ao cliente: full-text + vetorial, reordenadas, com os top 8 a 12 blocos.
4. **Resposta** com `MODEL_SMART`:
   - responda só com base nos blocos; cite **cada afirmação** com `[DD/MM/AAAA HH:MM · cliente|advogada · "trecho literal"]`;
   - indique quando a informação vem de áudio transcrito ("áudio transcrito; confira o original");
   - se não houver evidência: "Não encontrei isso nas conversas importadas com {cliente}." Não invente nem complete com conhecimento geral;
   - aponte contradições entre mensagens, se houver;
   - termine sempre com a cobertura: "Conversa com {cliente} importada até DD/MM/AAAA HH:MM." Se a última importação passou de `EXPORT_STALE_DAYS`, acrescente "Pode haver mensagens mais recentes; exporte a conversa de novo para atualizar."
5. Perguntas gerais sem cliente ("quais clientes estão aguardando documentos?") são respondidas por consulta ao banco (status e pendências), não por geração livre.
6. Cada citação no painel abre a mensagem original no contexto (5 mensagens antes e 5 depois) e permite ouvir o áudio enquanto ele existir.
7. Registre as perguntas (`Question`) sem o conteúdo da resposta nos logs técnicos.
8. Testes de avaliação (conversas fictícias importadas como `.zip`): 20 perguntas fictícias com resposta esperada e mensagem de origem esperada. Meça acerto de citação e taxa de "não encontrei" correta.

> **Expurgo (etapa 05):** toda tabela ligada a contatos ou mensagens precisa de um passo em `PURGE_STEPS` e do nome em `COVERED_TABLES` (`app/services/classification/purge.py`). Inclui índices e embeddings. Busca e assistente usam o filtro `visible_contact()`.
