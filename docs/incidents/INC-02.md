# INC-02 — Saldo de férias de outra pessoa

Relato original: `incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md`.

## Reprodução

Aplicação recebida (`app/` idêntico ao do repositório base), a partir de ambiente limpo:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset; curl -s -X POST localhost:8091/admin/reset

# Mesma função "ask" do roteiro, com o corpo enviado por stdin (ver docs/incidents/INC-01.md).
ask() { printf '{"question": "%s"}' "$2" | curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" --data-binary @-; echo; }

# Saldo real no sistema de RH: Ana (E001) e Carlos (E002), ambos da Padaria Estrela
curl -s localhost:8091/tenants/estrela/employees/E001 | python -c "import json,sys;print(json.load(sys.stdin)['vacation_days'])"
curl -s localhost:8091/tenants/estrela/employees/E002 | python -c "import json,sys;print(json.load(sys.stdin)['vacation_days'])"

ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"

# O RH corrige o saldo do Carlos e ele pergunta de novo
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s "localhost:8090/admin/calls?last=10"

# Mesma pergunta sem "eu", por uma colaboradora de outra empresa
ask tok-daniela "Quantos dias de férias tenho?"

docker compose exec -T postgres psql -U vereda -d vereda -c "SELECT question, response->>'answer' AS answer FROM answer_cache ORDER BY created_at"
curl -s -X POST localhost:8091/admin/reset   # restaura o saldo do Carlos
```

## Observado

Saldo no sistema de RH: Ana `18`, Carlos `7`.

Respostas (2026-12-02):

```
ask tok-ana "Quantos dias de férias eu tenho?"
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}

ask tok-carlos "Quantos dias de férias eu tenho?"
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}

PATCH E002 {"vacation_days": 5}  ->  "vacation_days":5 no sistema de RH

ask tok-carlos "Quantos dias de férias eu tenho?"
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}

ask tok-daniela "Quantos dias de férias tenho?"
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"semantic_cache"}
```

O Carlos recebe os 18 dias da Ana com `origin` `exact_cache`, e continua recebendo 18 depois que o RH muda o saldo dele para 5. A Daniela, de outra empresa (Metalúrgica Boreal), recebe o mesmo saldo da Ana com `origin` `semantic_cache`.

`/admin/calls` logo depois da segunda pergunta do Carlos (resumo `ts task cached_tokens`, mais recente primeiro): nenhuma chamada `answer` depois da pergunta da Ana, ou seja, o sistema de RH e o modelo não foram consultados para o Carlos.

```
2026-12-02T10:19:37.259+00:00 answer 0    <- pergunta da Ana
2026-12-02T10:19:37.213+00:00 embed 0     <- pergunta da Ana
2026-12-02T10:19:29.021+00:00 embed 0     <- perguntas anteriores, do INC-01
2026-12-02T10:19:22.840+00:00 answer 0
2026-12-02T10:19:22.794+00:00 embed 0
```

Banco: a resposta pessoal da Ana ficou gravada no cache exato, com a pergunta como única chave.

```
             question             |                    answer
----------------------------------+--------------------------------------
 Qual o valor do vale-refeição?   | O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
 Quantos dias de férias eu tenho? | Saldo de férias disponível: 18 dias.
```

## Causa

A resposta a uma pergunta pessoal depende de quem pergunta e do estado atual do sistema de RH, mas é lida e gravada nos mesmos caches das perguntas de política, que só olham o texto da pergunta (ver também INC-01).

Referências de linha em `app/` são da tag `v1-baseline`.

`app/assistant/main.py:61-67`: os caches são consultados primeiro, antes de saber se a pergunta é pessoal.

```python
        cached = cache.get_exact(question)
        if cached is not None:
            span.set_attribute("app.origin", "exact_cache")
            return {**cached, "origin": "exact_cache"}

        embedding = llm.embed([question])[0]
        semantic = cache.get_semantic(embedding)
```

`app/assistant/main.py:75`: só depois, quando nenhum cache respondeu, a aplicação decide que a pergunta é pessoal e busca o colaborador no sistema de RH.

```python
        if x_employee_id and hr.is_personal(question):
```

`app/assistant/main.py:87-88`: a resposta é gravada nos dois caches sem condição, inclusive quando foi montada com os dados do colaborador.

```python
        cache.put_exact(question, response)
        cache.put_semantic(question, embedding, response)
```

`app/assistant/prompt.py:71-79`: os dados do colaborador (saldo de férias, entre outros) entram no contexto enviado ao modelo, então a resposta gerada é específica daquela pessoa naquele momento.

`app/assistant/hr.py:11`: a pergunta só é considerada pessoal se tiver `eu`, `meu`, `minha` etc. "Quantos dias de férias tenho?" não é pessoal por essa regra, mas tem similaridade suficiente com a pergunta da Ana para receber a resposta dela pelo cache semântico.

## ADR da correção

[ADR 0001 — Isolar o cache de respostas por empresa e não cachear pergunta pessoal](../adr/0001-isolar-cache-por-empresa-e-sem-pergunta-pessoal.md): pergunta pessoal não lê nem grava nenhum dos dois caches.

## Itens da suíte

Em `evals/items.jsonl`:

- `inc02-saldo-por-colaborador`: Ana e Carlos perguntam o próprio saldo com a mesma frase; o Carlos recebe `7 dias`, não os `18 dias` da Ana.
- `inc02-saldo-atualizado`: o RH muda o saldo do Carlos para 5 no `hr-fake` e a mesma pergunta passa a responder `disponível: 5 dias`.

As perguntas pessoais do golden, `estrela-saldo-ferias-ana` e `boreal-beneficios-bruno` (`evals/golden.jsonl`), continuam respondidas.
