# 0002. Remover trechos órfãos e invalidar os caches da empresa a cada mudança na base

- Status: aceita
- Data: 2026-12-02
- Nível: solução

## Contexto

A base de cada empresa gera derivados: os trechos indexados (`chunks`, lidos pela busca) e as respostas guardadas nos dois caches (`answer_cache` e `semantic_cache`, ver [ADR 0001](0001-isolar-cache-por-empresa-e-sem-pergunta-pessoal.md)). No [INC-03](../incidents/INC-03.md) nenhum dos dois acompanhava a base.

Fatos medidos na aplicação recebida (2026-12-02):

- Documento removido: depois do `DELETE` do `auxilio-academia` pelo RH da Estrela, a lista de documentos não o mostra mais, mas `SELECT DISTINCT doc_id FROM chunks WHERE tenant_id='estrela'` ainda devolve `auxilio-academia`. A remoção apagava só a linha de `documents` (`app/assistant/knowledge.py:64-68`) e o `reindex` só percorria os documentos que existem (`knowledge.py:78-103` na versão recebida), então nada apagava esses trechos.
- A pergunta já feita ("Qual o valor do auxílio academia?", pelo Carlos) volta `R$ 80,00` com `origin: exact_cache`. A pergunta nova ("Como funciona o auxílio academia da empresa?", similaridade 0,816 com a primeira, abaixo do limite de 0,92) vai ao modelo e mesmo assim responde `R$ 80,00` citando `auxilio-academia`: a busca encontrou os trechos órfãos.
- Versão alterada: o RH da Boreal publica o `home-office` com `R$ 200,00`; o índice passa a ter só o trecho novo, mas a Daniela recebe `R$ 150,00` com `origin: exact_cache`. As rotas de publicar e remover (`app/assistant/main.py:104-122` na versão recebida) não tocavam nos caches.

Restrições: o RH publica e remove pela API, sem passo manual depois; resposta derivada de um documento revogado ou alterado não pode voltar a ser servida, nem pela pergunta repetida nem pela nova.

## Opções consideradas

1. O `reindex` apaga os trechos de documento que não existe mais e, se algo foi indexado ou removido, invalida os dois caches da empresa, com uma época por empresa para que um `/ask` já em andamento não regrave resposta velha.
2. Invalidar só as respostas guardadas cujas `sources` citam o documento alterado ou removido.
3. TTL nas respostas guardadas.
4. Opção 1 sem a época: só apagar os caches da empresa.
5. Apagar os trechos dentro de `delete_document`, sem mexer no `reindex`.

## Decisão

Opção 1. Commits `98e8f73` e `f398bec`.

- Órfãos: o `reindex` calcula `removed` = documentos com trechos em `chunks` e sem linha em `documents`, apaga esses trechos e devolve `removed` no resumo (`app/assistant/knowledge.py:78-115`). Ficar no `reindex`, e não no `delete_document` (opção 5), cobre qualquer caminho que deixe órfão, inclusive os de um volume antigo, e é o mesmo ponto que já trata documento alterado.
- Derivados: no `finally` do `reindex`, se `indexed` ou `removed` não estiver vazio, `cache.invalidate_tenant(tenant_id)` (`knowledge.py:108-112`). No `finally`, a invalidação acontece mesmo que o embedding de um documento falhe no meio, e a exceção original não é mascarada. Publicar de novo um documento sem mudança (mesmo hash) devolve `"indexed": []` e não invalida nada.
- Época por empresa: a tabela `cache_epoch` (`app/assistant/db.py:49-52`) guarda um número por empresa. `invalidate_tenant` sobe a época e apaga as linhas da empresa nos dois caches numa única transação (`app/assistant/cache.py:65-72`). O `/ask` lê a época antes da busca (`main.py:89`, `cache.current_epoch`) e a passa aos `put_*`, que só gravam se a época ainda for a mesma, conferida com `SELECT ... FOR SHARE` dentro do próprio `INSERT ... SELECT` (`cache.py:33-43` e `:58-62`).

Por que não as outras: invalidar por fonte (2) falha para respostas "Não encontrei essa informação..." (guardadas com `sources: []`) que passam a ter resposta quando um documento é publicado, e para respostas em que o modelo usou o trecho sem citá-lo. O TTL (3) deixa `R$ 80,00` e `R$ 150,00` no ar até expirar. Sem a época (4), medido antes de ela existir: com o `DELETE` disparado durante a chamada ao modelo da Ana (1,521 s), a resposta dela, montada com o documento antigo, foi gravada depois da invalidação (`answer_cache` e `semantic_cache` com 1 linha da Estrela cada) e o Carlos recebeu essa resposta com `origin: exact_cache`, citando `auxilio-academia`.

## Consequências

Melhor (observado em 2026-12-02 depois da correção):

- Depois do `DELETE` do `auxilio-academia`, o resumo traz `"removed": ["auxilio-academia"]`, a consulta de órfãos dá `0` e as duas perguntas (repetida e nova) vão ao modelo e voltam "Não encontrei essa informação nos documentos da sua empresa.", sem `R$ 80,00` e sem fontes.
- Depois da publicação do `home-office` com `R$ 200,00`, a Daniela recebe `R$ 200,00` com `origin: model`.
- A outra empresa não é afetada: depois do `DELETE` na Estrela, a pergunta de vale-alimentação do Bruno continua vindo de `exact_cache`; depois da publicação na Boreal, a de vale-refeição do Carlos também.
- Repetindo o teste que mostrou a falha sem época (o `DELETE` disparado durante a chamada ao modelo da Ana): a resposta da Ana, em voo, ainda cita o documento, mas os caches ficam vazios, a época da Estrela vai de 1 para 2 e o Carlos recebe "Não encontrei..." com `origin: model`.
- Com um documento da Boreal ainda por indexar (inserido direto no banco para o teste) e o `provider-fake` parado, a remoção do `vale-alimentacao` responde `500` quando o `reindex` tenta gerar o embedding do outro documento; mesmo assim os caches da Boreal são apagados, a época sobe de 1 para 2 e os trechos do `vale-alimentacao` somem.

Pior e riscos residuais:

- A invalidação apaga os caches da empresa inteira a cada mudança de documento, não só as respostas ligadas ao documento. Depois de cada publicação ou remoção que muda algo, cada pergunta daquela empresa paga uma chamada ao modelo de novo, uma vez. Com o prefixo do prompt em cache ([ADR 0003](0003-manual-antes-da-data-no-prompt.md)) essa chamada custou US$ 0,0013495 na medição. Se o RH publicar com muita frequência, a taxa de acerto do cache cai; o sinal é a proporção de `app.origin` = `model` no Jaeger e de chamadas `answer` no `/admin/calls`.
- Resposta em voo: um `/ask` que já passou pelos caches e pela busca antes da remoção ainda entrega a quem perguntou a resposta montada com o documento antigo. A janela é a duração da chamada ao modelo, perto de 1 s nas medições (média de 747 ms por chamada `answer` na suíte; 1,521 s na chamada da Ana no teste da remoção em voo). Essa resposta não vai para o cache, porque a época mudou.
- Se o embedding falhar no meio do `reindex`, o RH recebe `500`, mas a remoção já feita continua valendo. O efeito no documento que falhou depende de ele ser novo ou alterado, porque o embedding é gerado antes de apagar os trechos antigos (`app/assistant/knowledge.py:97-100`):
  - documento **novo**: fica sem trechos e não é respondido;
  - documento **alterado**: os trechos da versão anterior ficam no índice e continuam sendo usados pela busca; as respostas guardadas também ficam, porque a época só sobe se algo foi indexado ou removido. Medido: o Bruno pergunta o valor do auxílio home office (`R$ 150,00`); com o `provider-fake` parado, a publicação do `home-office` com `R$ 200,00` responde `500`, o índice continua com os trechos da versão de `R$ 150,00`, a época da Boreal continua 1 e, com o provider de volta, o Bruno recebe `R$ 150,00` com `origin: exact_cache`. A lista de documentos (`documents`) já mostra a versão nova;
  - nos dois casos, a versão publicada só passa a valer no próximo `reindex` da empresa, que acontece na próxima publicação ou remoção: o RH precisa publicar de novo. Não há nova tentativa automática.
- Linhas de cache antigas com `tenant_id` nulo não são apagadas pela invalidação (o `DELETE` filtra por empresa); elas também não são lidas, ver [ADR 0001](0001-isolar-cache-por-empresa-e-sem-pergunta-pessoal.md).

O que passa a existir para operar: a tabela `cache_epoch`, com uma linha por empresa criada na carga inicial da base (a carga indexa os documentos e invalida, então a época de cada empresa começa em 1) ou no primeiro `/ask` de uma empresa sem documentos; o campo `removed` na resposta de publicar e remover documento.

## Evidência

A partir de ambiente limpo, com a função `ask` do roteiro do avaliador:

```bash
ask tok-ana "Qual o valor do auxílio academia?"              # R$ 80,00
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
# {"doc_id":"auxilio-academia","reindex":{..., "removed":["auxilio-academia"]}}
ask tok-carlos "Qual o valor do auxílio academia?"           # sem R$ 80,00 e sem o documento
ask tok-ana "Como funciona o auxílio academia da empresa?"   # idem
ask tok-bruno "Qual o valor do auxílio home office?"         # R$ 150,00
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'
ask tok-daniela "Qual o valor do auxílio home office?"       # R$ 200,00, sem R$ 150,00

docker compose exec -T postgres psql -U vereda -d vereda -tAc \
  "SELECT count(*) FROM chunks c WHERE NOT EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id=c.tenant_id AND d.doc_id=c.doc_id)"
# 0
docker compose exec -T postgres psql -U vereda -d vereda -c "SELECT tenant_id, epoch FROM cache_epoch"
# a época de cada empresa sobe a cada publicação ou remoção que muda algo
```

Publicar duas vezes seguidas o mesmo documento: a segunda resposta traz `"indexed": []` e `"removed": []`.

Itens da suíte que comprovam a decisão (FAIL na baseline `v1-baseline`, PASS na `main`): `inc03-documento-removido` (pergunta repetida e pergunta nova depois da remoção) e `inc03-versao-alterada`. O golden `boreal-auxilio-home-office` continua PASS. Comando: `python evals/suite.py` (no Linux, `python3`), linhas desses ids.
