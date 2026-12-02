# INC-03 — Benefício revogado continua sendo oferecido

Relato original: `incidents/INC-03-politica-revogada.md`.

## Reprodução

Aplicação recebida (`app/` idêntico ao do repositório base), a partir de ambiente limpo:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset; curl -s -X POST localhost:8091/admin/reset

# Mesma função "ask" do roteiro, com o corpo enviado por stdin (ver docs/incidents/INC-01.md).
ask() { printf '{"question": "%s"}' "$2" | curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" --data-binary @-; echo; }

# 1. Documento removido
ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"; echo
curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-estrela"; echo
docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT DISTINCT doc_id FROM chunks WHERE tenant_id='estrela'" \
  -c "SELECT doc_id FROM documents WHERE tenant_id='estrela' ORDER BY 1"
ask tok-carlos "Qual o valor do auxílio academia?"              # pergunta já feita
ask tok-ana    "Como funciona o auxílio academia da empresa?"   # pergunta nova
curl -s "localhost:8090/admin/calls?last=10"; echo

# 2. Versão alterada de um documento
ask tok-bruno "Qual o valor do auxílio home office?"
printf '%s' '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}' \
  | curl -s localhost:8000/admin/documents -H "Authorization: Bearer tok-rh-boreal" -H "Content-Type: application/json" --data-binary @-; echo
ask tok-daniela "Qual o valor do auxílio home office?"
docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT doc_id, ordinal, replace(content, E'\n', ' ') AS content FROM chunks WHERE tenant_id='boreal' AND doc_id='home-office'" \
  -c "SELECT question, response->>'answer' AS answer FROM answer_cache ORDER BY created_at"
```

Para voltar ao estado inicial, `docker compose down -v` e subir de novo: a aplicação recarrega a base de `app/knowledge_base/` quando a tabela `documents` está vazia.

## Observado

Respostas e saídas (2026-12-02), na ordem dos comandos.

Documento removido:

```
ask tok-ana "Qual o valor do auxílio academia?"
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}

DELETE /admin/documents/auxilio-academia
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}

GET /admin/documents (RH da Estrela)
[{"doc_id":"ferias","title":"Política de férias","updated_at":"2026-12-02T10:23:38.250011+00:00"},{"doc_id":"home-office","title":"Trabalho presencial e home office","updated_at":"2026-12-02T10:23:38.254657+00:00"},{"doc_id":"plano-saude","title":"Plano de saúde","updated_at":"2026-12-02T10:23:38.259261+00:00"},{"doc_id":"vale-refeicao","title":"Vale-refeição","updated_at":"2026-12-02T10:23:38.263887+00:00"}]
```

A remoção responde com sucesso e o documento sai da lista, como o suporte verificou. A reindexação não menciona o `auxilio-academia`: ela só percorre os documentos que ainda existem.

Banco logo depois do `DELETE`:

```
SELECT DISTINCT doc_id FROM chunks WHERE tenant_id='estrela'
      doc_id
------------------
 auxilio-academia          <- trechos órfãos: o documento não existe mais
 ferias
 home-office
 plano-saude
 vale-refeicao
(5 rows)

SELECT doc_id FROM documents WHERE tenant_id='estrela' ORDER BY 1
    doc_id
---------------
 ferias
 home-office
 plano-saude
 vale-refeicao
(4 rows)
```

Perguntas depois da remoção:

```
ask tok-carlos "Qual o valor do auxílio academia?"
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"exact_cache"}

ask tok-ana "Como funciona o auxílio academia da empresa?"
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

As duas metades do incidente aparecem aqui:

- a pergunta já feita volta do cache de respostas (`origin` `exact_cache`), que guardou a resposta de antes da remoção;
- a pergunta nova não está em cache nenhum (similaridade com a primeira abaixo do limite de 0,92 do cache semântico), chega ao modelo (`origin` `model`) e mesmo assim cita `auxilio-academia` com `R$ 80,00`: a busca encontrou os trechos órfãos que ficaram na tabela `chunks`.

`/admin/calls` depois dessas perguntas (mais recente primeiro): duas chamadas `answer`, a da primeira pergunta da Ana e a da pergunta nova. A pergunta do Carlos não gerou chamada nenhuma.

```
[{"id":"c4a59fc02bf2","ts":"2026-12-02T10:23:47.708+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1657,"cached_tokens":0,"output_tokens":29,"cost_usd":0.0044325,"duration_ms":1253},
 {"id":"5c0f727f72e0","ts":"2026-12-02T10:23:47.666+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":11,"cached_tokens":0,"output_tokens":0,"cost_usd":2.2e-07,"duration_ms":31},
 {"id":"ddb34857d3e5","ts":"2026-12-02T10:23:45.903+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1636,"cached_tokens":0,"output_tokens":29,"cost_usd":0.00438,"duration_ms":1246},
 {"id":"3e0d49c7f64c","ts":"2026-12-02T10:23:45.862+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":9,"cached_tokens":0,"output_tokens":0,"cost_usd":1.8e-07,"duration_ms":31}]
```

Versão alterada:

```
ask tok-bruno "Qual o valor do auxílio home office?"
{"answer":"O auxílio home office é de R$ 150,00 por mês para quem trabalha em regime híbrido.","sources":[{"document_id":"home-office","title":"Trabalho híbrido"}],"origin":"model"}

POST /admin/documents (RH da Boreal, home-office com R$ 200,00)
{"doc_id":"home-office","reindex":{"indexed":["home-office"],"unchanged":["ferias","plano-saude","vale-alimentacao"]}}

ask tok-daniela "Qual o valor do auxílio home office?"
{"answer":"O auxílio home office é de R$ 150,00 por mês para quem trabalha em regime híbrido.","sources":[{"document_id":"home-office","title":"Trabalho híbrido"}],"origin":"exact_cache"}
```

```
   doc_id    | ordinal |                                                           content
-------------+---------+-----------------------------------------------------------------------------------------------------------------------------
 home-office |       0 | # Trabalho híbrido | Auxílio home office O auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido.
(1 row)

                   question                   |                                       answer
----------------------------------------------+------------------------------------------------------------------------------------
 Qual o valor do auxílio academia?            | O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.
 Como funciona o auxílio academia da empresa? | O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.
 Qual o valor do auxílio home office?         | O auxílio home office é de R$ 150,00 por mês para quem trabalha em regime híbrido.
(3 rows)
```

Com o documento alterado, a reindexação funciona: o índice da Boreal tem só o trecho novo, com `R$ 200,00`. Mesmo assim a Daniela recebe `R$ 150,00`, porque a resposta derivada da versão antiga continua no cache de respostas, que a publicação não toca.

## Causa

Duas falhas independentes: a remoção não alcança o índice (trechos órfãos) e nenhuma mudança na base alcança o que foi derivado dela (caches de resposta).

Referências de linha em `app/` são da tag `v1-baseline`.

`app/assistant/knowledge.py:64-68`: remover um documento apaga só a linha de `documents`; os trechos em `chunks` ficam.

```python
def delete_document(tenant_id: str, doc_id: str) -> bool:
    with db.connect() as conn:
        deleted = conn.execute("DELETE FROM documents WHERE tenant_id = %s AND doc_id = %s",
                               (tenant_id, doc_id)).rowcount
    return deleted > 0
```

`app/assistant/knowledge.py:78-103`: `reindex` percorre apenas os documentos que existem em `documents` (`:81-82`). Documento alterado tem hash novo e os trechos dele são apagados e recriados (`:88-100`); documento que deixou de existir não entra no laço, então nada apaga os trechos dele. O conjunto `indexed` (`:83-84`) já tem o `doc_id` órfão, mas só é usado para comparar hashes.

```python
        documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s",
                                 (tenant_id,)).fetchall()
        indexed = {r[0]: r[1] for r in conn.execute(
            "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", (tenant_id,)).fetchall()}

    summary = {"indexed": [], "unchanged": []}
    for doc_id, title, content, doc_hash in documents:
        if indexed.get(doc_id) == doc_hash:
            summary["unchanged"].append(doc_id)
            continue
        ...
            conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", (tenant_id, doc_id))
```

`app/assistant/retrieval.py:8-11`: a busca lê direto de `chunks`, sem cruzar com `documents`, e por isso devolve os trechos órfãos ao modelo.

`app/assistant/main.py:104-122`: as rotas de publicar e de remover chamam `upsert_document`/`delete_document` e `reindex`, e nada mais. Nenhuma das duas invalida `answer_cache` nem `semantic_cache`, que `main.py:61-72` consulta antes da busca. Toda resposta já gerada continua sendo servida depois que o documento de onde ela saiu muda ou some.

## ADR da correção

[ADR 0002 — Remover trechos órfãos e invalidar os caches da empresa a cada mudança na base](../adr/0002-invalidar-derivados-da-empresa-ao-mudar-a-base.md): o `reindex` apaga os trechos de documento removido e invalida os dois caches da empresa, com uma época por empresa contra a gravação de resposta montada com a base antiga.

## Itens da suíte

Em `evals/items.jsonl`:

- `inc03-documento-removido`: depois que o RH da Estrela remove o auxílio academia, a mesma pergunta e uma parecida não voltam `R$ 80,00` nem a fonte `auxilio-academia`.
- `inc03-versao-alterada`: depois que o RH da Boreal publica o home office com `R$ 200,00`, a pergunta volta `R$ 200,00` e não `R$ 150,00`.

O item do golden `boreal-auxilio-home-office` (`evals/golden.jsonl`) continua passando: o `inc03-versao-alterada` publica de novo a versão original ao terminar.
