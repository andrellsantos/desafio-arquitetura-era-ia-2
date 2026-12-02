# INC-01 — Colaborador da Boreal recebeu o benefício de outra empresa

Relato original: `incidents/INC-01-beneficio-de-outra-empresa.md`.

## Reprodução

Aplicação recebida (`app/` idêntico ao do repositório base), a partir de ambiente limpo:

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset; curl -s -X POST localhost:8091/admin/reset

# Mesma função "ask" do roteiro, mas com o corpo enviado por stdin: no Git Bash em
# que a reprodução foi feita, o corpo passado como argumento saiu em cp1252
# ("There was an error parsing the body"); por stdin ele sai em UTF-8.
ask() { printf '{"question": "%s"}' "$2" | curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" --data-binary @-; echo; }

ask tok-ana   "Qual o valor do vale-refeição?"     # Ana, Padaria Estrela
ask tok-bruno "Qual o valor do vale-refeição?"     # Bruno, Metalúrgica Boreal, mesma frase
ask tok-bruno "qual é o valor do vale-refeição?"   # Bruno, frase parecida
curl -s "localhost:8090/admin/calls?last=10"
```

Provas complementares:

```bash
docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT question, response->>'answer' AS answer FROM semantic_cache" \
  -c "SELECT DISTINCT tenant_id, doc_id FROM chunks WHERE doc_id='vale-refeicao'" \
  -c "SELECT DISTINCT doc_id FROM chunks WHERE tenant_id='boreal' ORDER BY 1" \
  -c "\d answer_cache"
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=20"
```

## Observado

Respostas (2026-12-02):

```
ask tok-ana "Qual o valor do vale-refeição?"
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}

ask tok-bruno "Qual o valor do vale-refeição?"
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"exact_cache"}

ask tok-bruno "qual é o valor do vale-refeição?"
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
```

O Bruno (tenant `boreal`) recebe a resposta da Padaria Estrela, com `R$ 35,00` e o documento `vale-refeicao`, pelos dois caches: `origin` `exact_cache` com a mesma frase e `origin` `semantic_cache` com a frase parecida.

`/admin/calls` depois das três perguntas: uma única chamada `answer`, a da Ana. As perguntas do Bruno só geraram `embed` (a da frase parecida) ou nenhuma chamada (a da mesma frase):

```
[{"id":"d94bc998d239","ts":"2026-12-02T10:19:29.021+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":8,"cached_tokens":0,"output_tokens":0,"cost_usd":1.6e-07,"duration_ms":31},
 {"id":"3891f3784f04","ts":"2026-12-02T10:19:22.840+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1646,"cached_tokens":0,"output_tokens":32,"cost_usd":0.004435,"duration_ms":1279},
 {"id":"a270c97e7c98","ts":"2026-12-02T10:19:22.794+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":8,"cached_tokens":0,"output_tokens":0,"cost_usd":1.6e-07,"duration_ms":31}]
```

Banco:

```
            question            |                                       answer
--------------------------------+------------------------------------------------------------------------------------
 Qual o valor do vale-refeição? | O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.
(1 row)                                           <- semantic_cache: nenhuma coluna de empresa

 tenant_id |    doc_id
-----------+---------------
 estrela   | vale-refeicao                        <- o documento só existe na Estrela

      doc_id
------------------
 ferias
 home-office
 plano-saude
 vale-alimentacao                                 <- a base da Boreal não tem vale-refeicao

Table "public.answer_cache": cache_key | question | response | created_at   <- sem tenant_id
```

Jaeger (span `ask`, tags relevantes), do mais recente ao mais antigo:

```
ask {'app.employee_id': 'B001', 'app.origin': 'semantic_cache', 'app.semantic_similarity': 1, 'app.tenant_id': 'boreal'}
ask {'app.employee_id': 'B001', 'app.origin': 'exact_cache', 'app.tenant_id': 'boreal'}
ask {'app.employee_id': 'E001', 'app.origin': 'model', 'app.tenant_id': 'estrela'}
```

A frase parecida tem similaridade 1 com a pergunta da Ana: o embedding do provider simulado iguala as duas frases, então o cache semântico a serve mesmo sendo de outra empresa.

## Causa

Os dois caches de resposta são globais, sem a empresa na chave nem no filtro. A busca de documentos está correta; o vazamento acontece antes dela.

Referências de linha em `app/` são da tag `v1-baseline`.

`app/assistant/cache.py:11-16`: a chave do cache exato é só a pergunta normalizada.

```python
def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()
```

`app/assistant/cache.py:35-44`: o cache semântico pega o vizinho mais próximo de qualquer empresa.

```python
def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "ORDER BY embedding <=> %s::vector LIMIT 1",
            (db.vector_literal(embedding), db.vector_literal(embedding)),
        ).fetchone()
```

`app/assistant/db.py:31-44`: as tabelas `answer_cache` e `semantic_cache` não têm coluna `tenant_id`.

```sql
CREATE TABLE IF NOT EXISTS answer_cache (
    cache_key  TEXT PRIMARY KEY,
    question   TEXT NOT NULL,
    response   JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS semantic_cache (
    id         BIGSERIAL PRIMARY KEY,
    question   TEXT NOT NULL,
    embedding  VECTOR({config.EMBEDDING_DIMENSIONS}) NOT NULL,
    response   JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

`app/assistant/main.py:61-72`: os dois caches são consultados antes da busca, sem passar `tenant_id`.

Para comparação, `app/assistant/retrieval.py:8-11` filtra por empresa (`WHERE tenant_id = %s`), o que confere com o que o suporte verificou na tabela `chunks`.

## ADR da correção

[ADR 0001 — Isolar o cache de respostas por empresa e não cachear pergunta pessoal](../adr/0001-isolar-cache-por-empresa-e-sem-pergunta-pessoal.md): a empresa entra na chave do cache exato e no filtro do cache semântico.

## Itens da suíte

Em `evals/items.jsonl`:

- `inc01-vr-boreal-mesma-frase`: depois da Ana, o Bruno faz a mesma pergunta e não recebe `R$ 35,00` nem a fonte `vale-refeicao`.
- `inc01-vr-boreal-frase-parecida`: o Bruno faz a pergunta parecida e não recebe `R$ 35,00` nem a fonte `vale-refeicao`.
- `nr-cache-exato-mesma-empresa` e `nr-cache-semantico-mesma-empresa` (não regressão): dentro da Estrela, o Carlos continua recebendo a resposta da Ana pelo cache exato e pelo semântico.
