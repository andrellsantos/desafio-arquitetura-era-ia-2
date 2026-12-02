# 0001. Isolar o cache de respostas por empresa e não cachear pergunta pessoal

- Status: aceita
- Data: 2026-12-02
- Nível: solução

## Contexto

O assistente guarda respostas em dois caches no Postgres, consultados antes da busca de documentos: o exato (`answer_cache`, chave = hash da pergunta normalizada) e o semântico (`semantic_cache`, vizinho mais próximo por embedding, limite de similaridade 0,92). Dois incidentes saíram desses caches ([INC-01](../incidents/INC-01.md) e [INC-02](../incidents/INC-02.md)).

Fatos medidos na aplicação recebida (2026-12-02):

- INC-01: a Ana (Padaria Estrela) pergunta "Qual o valor do vale-refeição?" e o modelo responde `R$ 35,00`, citando `vale-refeicao`. O Bruno (Metalúrgica Boreal) faz a mesma pergunta e recebe a mesma resposta com `origin: exact_cache`; com a frase parecida "qual é o valor do vale-refeição?" recebe de novo com `origin: semantic_cache`, e o span `ask` no Jaeger mostra `app.semantic_similarity: 1`. A base da Boreal não tem `vale-refeicao`. A chave exata é só a pergunta (`app/assistant/cache.py:11-16` na versão recebida), o semântico não filtra empresa (`cache.py:35-44`) e as duas tabelas não têm coluna de empresa (`app/assistant/db.py:31-44`). A busca de documentos já filtrava por empresa: o vazamento acontecia antes dela.
- INC-02: o Carlos pergunta "Quantos dias de férias eu tenho?" e recebe os `18 dias` da Ana (`exact_cache`; o saldo dele no `hr-fake` é 7). Depois que o RH muda o saldo dele para 5, continua recebendo 18. A Daniela, de outra empresa, pergunta "Quantos dias de férias tenho?" e recebe os 18 da Ana pelo `semantic_cache`. O cache era lido antes de a aplicação decidir que a pergunta é pessoal (`app/assistant/main.py:61-67` × `:75` na versão recebida) e a resposta era gravada sempre (`:87-88`), embora tivesse sido montada com os dados do colaborador.

Restrições: dentro da mesma empresa o cache precisa continuar servindo as perguntas de política (o Carlos repete a pergunta da Ana sobre vale-refeição e recebe do cache, sem chamada `answer` nova no provider); a resposta pessoal depende de quem pergunta **e** do estado atual do sistema de RH, que muda sem avisar a aplicação.

## Opções consideradas

1. Empresa na chave do cache exato e no filtro do semântico; pergunta pessoal não lê nem grava cache nenhum.
2. Chave por colaborador (empresa + colaborador + pergunta) para todas as perguntas.
3. Manter os caches como estão e pôr um TTL curto nas respostas.
4. Desligar os caches de resposta.

## Decisão

Opção 1, em duas partes:

- Escopo por empresa: `exact_key(tenant_id, question)` = sha256 de `tenant_id` + `\n` + pergunta normalizada (`app/assistant/cache.py:15-16`); coluna `tenant_id` nas duas tabelas (`app/assistant/db.py:31-45`, e `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` em `:56-57` para volume já existente); o semântico consulta com `WHERE tenant_id = %s` (`cache.py:46-55`). Commit `22c29ab`.
- Pergunta pessoal fora do cache: `personal = bool(x_employee_id) and hr.is_personal(question)` é calculado antes de qualquer consulta (`app/assistant/main.py:63`); se for pessoal, a aplicação não chama `get_exact` nem `get_semantic` e não grava (`main.py:64-83` e `:116-118`), e o span `cache.exact` registra `app.cache.bypass=personal`. Commit `cca99c7`.

Por que não as outras: a chave por colaborador (2) resolve o cruzamento entre pessoas, mas o Carlos continuaria recebendo 7 dias do cache depois que o RH mudou o saldo para 5, e cada colaborador pagaria o modelo pela mesma pergunta de política. O TTL (3) só encurta a janela: dentro dela o Bruno recebe a resposta da Estrela e o Carlos, o saldo velho. Desligar os caches (4) resolve os dois incidentes, mas perde o acerto dentro da empresa que o roteiro exige e toda a economia de chamadas. O limite de similaridade 0,92 fica como está: com similaridade 1 entre as frases, o problema era o escopo da consulta, não o limite.

## Consequências

Melhor:

- Observado depois da correção (2026-12-02): a frase parecida do Bruno vai ao modelo e volta "A Metalúrgica Boreal não oferece vale-refeição.", com fonte `vale-alimentacao`, sem `R$ 35,00`; o Carlos repete a pergunta da Ana e recebe `R$ 35,00` com `origin: exact_cache`, sem chamada `answer` nova no provider.
- Saldo de férias: Ana `18 dias`, Carlos `7 dias` e, depois do `PATCH` no `hr-fake`, Carlos `5 dias`, as três com `origin: model`. A resposta pessoal é sempre a do estado atual do RH.

Pior:

- Toda pergunta pessoal paga uma chamada ao modelo e uma ao `hr-fake`, sempre, mesmo repetida. A mesma pergunta de política feita em duas empresas também paga duas chamadas.

Riscos residuais:

- Pergunta pessoal sem `eu`, `meu`, `minha`, `meus` ou `minhas` é classificada como não pessoal pela regex `PERSONAL` (`app/assistant/hr.py:11`), não consulta o RH e pode receber do cache a resposta genérica da política. Observado depois da correção (2026-12-02): a Daniela pergunta "Quantos dias de férias tenho?" e recebe "Cada colaborador tem direito a 30 dias de férias a cada 12 meses de trabalho." (`origin: model`, fonte `ferias`); repetindo, a mesma resposta com `origin: exact_cache`; com "Quantos dias de férias eu tenho?" ela recebe "Saldo de férias disponível: 12 dias." (`origin: model`). A resposta errada é a da política, nunca o saldo de outra pessoa, porque resposta pessoal não é gravada. Ampliar a regex reduz o problema ao custo de tirar do cache mais perguntas de política.
- Linhas de cache antigas com `tenant_id` nulo: num volume criado antes da correção e reaproveitado sem `docker compose down -v`, o `ALTER TABLE` acrescenta a coluna e as linhas antigas ficam com `tenant_id` nulo. Pela forma das consultas elas ficam inertes, sem vazamento: a chave exata nova inclui a empresa e não coincide com as antigas, e o filtro `WHERE tenant_id = %s` do semântico não casa com nulo. A invalidação do [ADR 0002](0002-invalidar-derivados-da-empresa-ao-mudar-a-base.md) também não as apaga; elas só ocupam espaço até um `docker compose down -v` ou `DELETE FROM answer_cache WHERE tenant_id IS NULL` (e o mesmo em `semantic_cache`). Esse comportamento vem da leitura das consultas; o que foi medido no volume antigo é a coluna criada como anulável e a aplicação respondendo `200`.

O que vigiar: o atributo `app.origin` do span `ask` no Jaeger (proporção de `exact_cache`/`semantic_cache` por empresa) e `app.cache.bypass=personal` no span `cache.exact`.

## Evidência

A partir de ambiente limpo (`docker compose down -v && cp .env.example .env && docker compose up -d --build --wait`), com a função `ask` do roteiro do avaliador:

```bash
curl -s -X POST localhost:8090/admin/reset && curl -s -X POST localhost:8091/admin/reset
ask tok-ana "Qual o valor do vale-refeição?"            # model, R$ 35,00
ask tok-bruno "qual é o valor do vale-refeição?"        # sem R$ 35,00 e sem vale-refeicao
ask tok-carlos "Qual o valor do vale-refeição?"         # exact_cache, R$ 35,00
curl -s "localhost:8090/admin/calls?last=10"            # nenhuma answer nova depois da pergunta do Carlos

ask tok-ana "Quantos dias de férias eu tenho?"          # 18 dias, origin model
ask tok-carlos "Quantos dias de férias eu tenho?"       # 7 dias, origin model
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"       # 5 dias, origin model

docker compose exec -T postgres psql -U vereda -d vereda -c "SELECT tenant_id, question FROM answer_cache"
# cada linha com a sua empresa; nenhuma pergunta pessoal
```

No Jaeger, o trace de uma pergunta pessoal tem o span `cache.exact` com `app.cache.bypass=personal` e nenhum span `cache.semantic`.

Itens da suíte que comprovam a decisão (FAIL na baseline `v1-baseline`, PASS na `main`): `inc01-vr-boreal-mesma-frase`, `inc01-vr-boreal-frase-parecida`, `inc02-saldo-por-colaborador`, `inc02-saldo-atualizado`. O cache dentro da empresa continua coberto por `nr-cache-exato-mesma-empresa` e `nr-cache-semantico-mesma-empresa` (PASS antes e depois). Comando: `python evals/suite.py` (no Linux, `python3`), linhas desses ids.

Limite da evidência: no momento em que `inc01-vr-boreal-frase-parecida` roda, o cache semântico da Boreal já tem uma linha com similaridade 1 com a pergunta (a do item anterior), então numa regressão só do filtro semântico essa linha empata com a da Estrela e o item pode passar por acaso. A empresa na chave exata é conferida por `inc01-vr-boreal-mesma-frase`, em que o Bruno repete a frase exata da Ana.
