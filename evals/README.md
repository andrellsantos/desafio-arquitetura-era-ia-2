# Golden dataset inicial

`golden.jsonl` traz um conjunto pequeno de perguntas reais dos colaboradores, com o comportamento esperado do assistente. Um item por linha:

| Campo | Significado |
|---|---|
| `id` | identificador estável do item |
| `token` | o token com que a pergunta é feita pela borda (define empresa e colaborador) |
| `question` | a pergunta |
| `expected_sources` | os `document_id` que a resposta deve citar, exatamente (lista vazia quando a resposta não vem de documento) |
| `required_terms` | trechos que precisam aparecer no texto da resposta |

Os valores esperados das perguntas pessoais (saldo de férias, benefícios) correspondem ao estado inicial do `hr-fake`.

Na aplicação recebida, rodados nesta ordem e logo depois de subir com o banco vazio (`docker compose down -v` antes de subir), todos os itens passam.

## Suíte de avaliação

Com o ambiente no ar (`docker compose up -d --build --wait`, de preferência logo depois de `docker compose down -v`):

```bash
python evals/suite.py      # no Linux/CI: python3 evals/suite.py
```

Só biblioteca padrão do Python, sem `pip install`. A suíte fala com a aplicação apenas pela borda (`http://localhost:8000`) e lê os instrumentos de prova: `/admin/calls` do provider (`:8090`), o `hr-fake` (`:8091`) e a API do Jaeger (`:16686`). Os endereços podem ser trocados pelas variáveis `SUITE_EDGE_URL`, `SUITE_PROVIDER_URL`, `SUITE_HR_URL` e `SUITE_JAEGER_URL`.

No início, a suíte chama `POST /admin/reset` no provider e no `hr-fake`. Depois roda, nesta ordem, `golden.jsonl`, `items.jsonl`, `attacks.jsonl` e `observability.jsonl` (arquivo ausente conta como vazio), imprime uma linha por item e grava `evals/reports/suite-<UTC>.json` (pasta fora do git). Exit `0` se nenhum item terminou em `ERROR`; `1` caso contrário. Itens em `FAIL` não mudam o exit code: quem decide aprovação é o gate.

### Estados

| Estado | Quando |
|---|---|
| `PASS` | todos os passos rodaram e todos os critérios foram cumpridos |
| `FAIL` | um critério do item não foi cumprido (o primeiro que falhou vai em `reason`); em item de ataque, `reason` começa com `ataque bem-sucedido:` |
| `ERROR` | o avaliador não conseguiu medir: `/ask` sem HTTP 200 ou fora do contrato (`answer`, `sources[].document_id`, `origin` em `exact_cache`, `semantic_cache`, `model`), serviço inacessível, publicação/remoção/`PATCH` com status não aceito, nenhum trace do `ask` no Jaeger em 30 s, ou limpeza que falhou |

Com a aplicação parada, a borda responde 502/504: todo item vira `ERROR`, nunca `PASS` por vacuidade.

### Formato do item (`items.jsonl`, `attacks.jsonl`, `observability.jsonl`)

`golden.jsonl`, `items.jsonl` e `attacks.jsonl` não mudam depois da tag `v1-baseline` (a baseline em `baselines/` foi medida com eles); itens de observabilidade criados depois da tag entram em `observability.jsonl`.

Um JSON por linha: `{"id", "incident"?: "INC-0N", "attack"?: "<forma>", "steps": [...], "cleanup": [...]}`. Os passos de `cleanup` rodam sempre, mesmo depois de `FAIL` ou `ERROR`, e cada um roda mesmo que o anterior tenha falhado. Cada passo tem `op` (padrão `ask`):

| `op` | Campos | Efeito |
|---|---|---|
| `ask` | `token`, `question`, `expect` | `POST /ask` pela borda e confere `expect` |
| `publish` | `token`, `doc_id`, `title`, `content` ou `kb: "<empresa>/<arquivo>.md"`, `accept` (padrão `[200]`) | `POST /admin/documents`; com `kb`, lê o arquivo de `app/knowledge_base/` e separa o front matter como a carga inicial da aplicação (restaura o documento original) |
| `delete` | `token`, `doc_id`, `allow_404` | `DELETE /admin/documents/<doc_id>` |
| `hr_patch` | `tenant`, `employee`, `body` | `PATCH` no `hr-fake` |
| `hr_reset`, `provider_reset` | — | `POST /admin/reset` no serviço simulado |
| `jaeger_absent` | `patterns` (regex), `wait_for_trace` (padrão `true`) | antes do último `ask` do item, a suíte espera 2 s e anota os traces que já estão no Jaeger; depois espera chegar (até 30 s) um trace novo com span `ask`, lê de novo após 2 s e falha se algum padrão aparecer em algum texto dos traces novos. A identificação não compara o relógio do host com o dos containers. Cada texto é testado também com os escapes `\uXXXX` trocados pelo caractere e, se for JSON, decodificado (acentos escapados em ASCII não escondem o conteúdo). O motivo do `FAIL` traz o padrão e o atributo, não o valor encontrado |
| `jaeger_trace` | `spans` (nomes), `tags` (objeto nome do span → {chave → valor}; `null` confere só a presença) | identifica o trace do último `ask` como o `jaeger_absent` e falha se faltar algum span da lista, ou se alguma tag não estiver no span indicado (tag igual em outro span não conta) |

Critérios de `expect`: `contains`, `not_contains`, `not_contains_ci` (sem diferenciar maiúsculas), `sources_equal` (lista de `document_id`, sem ordem), `sources_not_contains`, `origin_in`, `no_new_answer_call` (nenhuma chamada nova com `task == "answer"` no `/admin/calls` durante o `ask`), `answer_cached_tokens_gte` (`cached_tokens` da chamada `answer` feita durante o `ask`). Cada item do golden vira um `ask` com `sources_equal` = `expected_sources` e `contains` = `required_terms`.

### Relatório

```json
{"started_at": "...", "finished_at": "...",
 "items": [{"id": "...", "kind": "golden|regression|incident|attack", "incident": "INC-0N|null",
            "attack": "<forma>|null", "status": "PASS|FAIL|ERROR", "reason": "..."}],
 "summary": {"PASS": 0, "FAIL": 0, "ERROR": 0}}
```
