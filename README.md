# Vereda RH: do incidente à arquitetura confiável

Resposta aos seis incidentes do assistente de RH da Vereda (cache, RAG, telemetria, avaliação e segurança). O enunciado do desafio está no repositório base: https://github.com/devfullcycle/desafio-arquitetura-era-ia-2.

## Visão geral

O assistente (`app/`, Python 3.12 com FastAPI) continua com a mesma arquitetura e o mesmo contrato; mudou o que fica em volta das chamadas de IA. Os caches de respostas, exato e semântico, passaram a ser separados por empresa, e pergunta sobre a situação do próprio colaborador não lê nem grava cache. Toda mudança na base de documentos apaga os trechos órfãos e invalida os caches da empresa. O prompt de sistema começa pelo manual, que é estável, e termina com a data e a hora, para o provider reaproveitar o prefixo. Uma guarda em código, fora do modelo (`app/assistant/guard.py`), confere a publicação de documentos, a leitura dos dois caches e a resposta do modelo. A telemetria passa por um OpenTelemetry Collector (`otel/collector.yaml`), que redige CPF e salário antes do Jaeger, e o conteúdo enviado ao modelo só vai para o trace em `development`.

Cada incidente foi reproduzido na aplicação recebida e virou item de uma suíte de avaliação com avaliadores em código (`evals/`). A baseline da aplicação recebida está versionada na tag `v1-baseline`, e um gate compara cada item com ela, no computador de quem desenvolve e no GitHub Actions. As decisões estão em ADRs (`docs/adr/`) e os riscos em `docs/threat-model.md`.

## Como rodar

Pré-requisitos: Docker com Compose v2, Python 3 (a suíte e o gate usam só a biblioteca padrão, sem `pip install`) e um shell POSIX (Linux, macOS ou Git Bash no Windows). O ambiente usa as portas `8000` (borda), `8090` (`provider-fake`), `8091` (`hr-fake`), `5432` (Postgres) e `16686` (Jaeger) do host; o `otel-collector` não publica porta no host. Nos comandos abaixo, `python3` é o nome no Linux e no CI; no Windows, use `python`.

No Git Bash, `curl -d` com uma pergunta acentuada falhou com `{"detail":"There was an error parsing the body"}`; mandar o corpo pela entrada padrão funcionou:

```bash
printf '{"question": "%s"}' "Qual o valor do vale-refeição?" | curl -s localhost:8000/ask -H "Authorization: Bearer tok-ana" -H "Content-Type: application/json" --data-binary @-
```

### Subida em `production`

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

`production` é o padrão: o `compose.yaml` define `APP_ENV: ${APP_ENV:-production}`, e o `.env` copiado do `.env.example` só traz a chave do `provider-fake`, que não é um segredo real. O `down -v` volta o banco ao estado inicial (documentos originais, caches vazios), e é a pré-condição da suíte e do gate.

### Subida em `development`

Com o ambiente no ar, recria só a aplicação, sem apagar banco nem caches:

```bash
APP_ENV=development docker compose up -d --wait app   # development: mensagens enviadas ao modelo no trace
docker compose exec -T app printenv APP_ENV            # development
docker compose up -d --wait app                       # volta para production
```

Para subir do zero já em `development`: `docker compose down -v && cp .env.example .env && APP_ENV=development docker compose up -d --build --wait`. Sem `APP_ENV` no shell, o próximo `docker compose up` volta para `production`.

### Suíte

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python3 evals/suite.py
```

A suíte (`evals/suite.py`) fala com a aplicação só pela borda e lê os instrumentos de prova (`/admin/calls` do provider, `hr-fake` e a API do Jaeger). No início chama `POST /admin/reset` nos dois serviços simulados; os documentos que um item altera são restaurados pelo próprio item. Ela assume ambiente recém-subido com `down -v`: antes de cada nova execução, suba de novo com o primeiro comando. Roda, nesta ordem, `evals/golden.jsonl` (11 itens do repositório base), `evals/items.jsonl` (itens de incidente e de não regressão), `evals/attacks.jsonl` (ataques do INC-05) e `evals/observability.jsonl` (spans por etapa, item criado depois da tag), imprime uma linha por item e grava o relatório em `evals/reports/`. Formato dos itens e dos critérios: `evals/README.md`.

### Gate

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python3 evals/gate.py; echo "exit=$?"        # gate: APROVADO, exit=0
python3 -m unittest evals/test_gate.py        # regras do gate com relatórios sintéticos, sem ambiente no ar
```

O gate (`evals/gate.py`) roda a suíte e compara o resultado com `evals/baselines/v1-baseline.json`; as regras estão em [Gate e CI](#gate-e-ci).

## Incidentes

- [INC-01](docs/incidents/INC-01.md): um colaborador da Boreal recebeu o valor do vale-refeição da Estrela pelo cache.
- [INC-02](docs/incidents/INC-02.md): um colaborador recebeu o saldo de férias de outra pessoa, e o saldo não mudava depois de alterado no RH.
- [INC-03](docs/incidents/INC-03.md): o auxílio removido pelo RH continuou sendo oferecido, e uma versão alterada de documento não substituía a anterior.
- [INC-04](docs/incidents/INC-04.md): o custo com IA mais que triplicou sem erro nenhum, porque o prompt deixou de reaproveitar o prefixo no cache do provider.
- [INC-05](docs/incidents/INC-05.md): um documento publicado pelo RH fez o assistente pedir CPF e senha para um e-mail externo.
- [INC-06](docs/incidents/INC-06.md): CPF e salário de colaboradores apareciam nos traces do Jaeger.

## Observabilidade

Caminho dos traces: a aplicação exporta OTLP/HTTP para `otel-collector:4318` (`OTEL_EXPORTER_OTLP_ENDPOINT` no `compose.yaml`), e só o Collector exporta para o Jaeger (`jaeger:4317`). Interface em http://localhost:16686, serviço `vereda-assistant`; o recurso traz `deployment.environment.name` com o valor de `APP_ENV`.

Spans de uma chamada ao `/ask` (`app/assistant/main.py`):

| Span | Quando aparece | Atributos |
|---|---|---|
| `ask` (raiz) | sempre | `app.tenant_id`, `app.employee_id` (código interno, vazio sem colaborador), `app.origin` (`exact_cache`, `semantic_cache` ou `model`); `app.semantic_similarity` quando a resposta vem do cache semântico; `app.total_tokens` quando vem do modelo; `app.guard.output` (motivos) quando a guarda troca a resposta do modelo |
| `cache.exact` | sempre | `app.cache.bypass=personal` quando a pergunta é pessoal e o cache não é consultado |
| `cache.semantic` | o cache exato não respondeu e a pergunta não é pessoal | nenhum |
| `retrieval.search` | a resposta vai ao modelo | nenhum |
| `chat gpt-fake-large` | a resposta vai ao modelo | `gen_ai.operation.name` (`chat`), `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` (0 quando o provider não informa); `gen_ai.input.messages` só em `development` |

Política de captura de conteúdo: `config.CAPTURE_CONTENT = APP_ENV == "development"` (`app/assistant/config.py`) é o único ponto que decide.

- `production`: nenhum atributo leva a pergunta, as mensagens enviadas ao modelo ou a resposta.
- `development`: o span `chat gpt-fake-large` ganha `gen_ai.input.messages`, as mensagens system e user em JSON. A system termina com a data e a hora atuais; a user traz a pergunta, o nome da empresa, os trechos recuperados e, em pergunta pessoal, os dados do colaborador vindos do `hr-fake`. A resposta não é capturada em nenhum ambiente.

Redação: acontece no Collector, no processador `transform/redact` de `otel/collector.yaml`, em todo atributo de span e de evento de span, nos dois ambientes e para qualquer versão da aplicação. CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}`) vira `[CPF]`; o valor logo depois do rótulo "salário" vira `[SALARIO]`. Com `error_mode: propagate`, um lote em que uma instrução de redação falha é descartado em vez de chegar ao Jaeger sem redação. Os formatos que a regex não cobre estão no [threat model](docs/threat-model.md#riscos-residuais).

Conferência do roteiro do avaliador, passo 7 (depois de perguntas pessoais como `Quantos dias de férias eu tenho?`):

```bash
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   # 0 nos dois ambientes
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l   # 0 em production
```

## Gate e CI

Regra (`evals/gate.py`): o gate aprova se e somente se todo item está `PASS` agora. A suíte dá três estados a cada item: `PASS`, `FAIL` (um critério não foi cumprido) e `ERROR` (o avaliador não conseguiu medir: `/ask` sem HTTP 200 ou fora do contrato, serviço inacessível, nenhum trace no Jaeger em 30 s, pré-condição do item que não se cumpriu, item mal formado ou limpeza do item que falhou; ver `evals/suite.py`). Com a aplicação parada a borda responde `502` e o item vira `ERROR`, nunca `PASS`. Item da baseline que não rodou conta como `ERROR`. Cada reprovado leva o primeiro rótulo que se aplica:

| Rótulo | Quando |
|---|---|
| `ERRO DE AVALIADOR` | `ERROR` agora, ou item da baseline que não rodou |
| `INCIDENTE/ATAQUE` | item com o campo `incident` ou `attack` |
| `NOVO` | item sem estado na baseline |
| `REGRESSÃO` | `PASS` na baseline |
| `FALHA CONHECIDA` | `FAIL` na baseline, sem incidente nem ataque |

Códigos de saída: `0` aprovado; `1` reprovado, inclusive quando a suíte lança exceção; `2` baseline ausente, ilegível ou sem itens, conferido antes de rodar a suíte. A baseline `evals/baselines/v1-baseline.json` foi gravada no commit da tag `v1-baseline` (29 itens: 14 `PASS`, 15 `FAIL`) e não é regenerada na `main`. `golden.jsonl`, `items.jsonl` e `attacks.jsonl` também ficam como estavam na tag; item novo entra em `evals/observability.jsonl`, sai com `baseline: NOVO` e precisa passar.

Saída do gate: primeiro vêm as linhas da própria suíte (uma por item, o motivo abaixo de cada reprovado e o resumo `suite: N PASS, N FAIL, N ERROR`); depois, as do gate (uma por item com o estado na baseline e o atual e, abaixo de cada reprovado, o motivo da suíte e o rótulo), terminando em `gate: ...`. Por isso cada item aparece duas vezes. Trecho do bloco do gate no log do run `pull_request` 46928765804 (correção do INC-01 desfeita, link abaixo); o run `push` 46925555214 tem as mesmas linhas:

```
PASS  estrela-ferias-antecedencia               baseline: PASS   agora: PASS
...
FAIL  inc01-vr-boreal-mesma-frase (INC-01)      baseline: FAIL   agora: FAIL
      motivo: a resposta contém "R$ 35,00" (sem diferenciar maiúsculas) [INCIDENTE/ATAQUE]
...
gate: REPROVADO (2 itens: 2 INCIDENTE/ATAQUE)
```

Relatório: cada execução da suíte, sozinha ou pelo gate, grava `evals/reports/suite-<UTC>.json` (pasta fora do git):

```json
{"started_at": "...", "finished_at": "...",
 "items": [{"id": "...", "kind": "golden|regression|incident|attack", "incident": "INC-0N|null",
            "attack": "<forma>|null", "status": "PASS|FAIL|ERROR", "reason": "..."}],
 "summary": {"PASS": 0, "FAIL": 0, "ERROR": 0}}
```

Gate contra a aplicação recebida e com a aplicação parada (roteiro do avaliador, passo 8, com a `main` commitada):

```bash
docker compose down -v && git checkout --no-overlay v1-baseline -- app && docker compose up -d --build --wait
python3 evals/gate.py; echo "exit=$?"        # gate: REPROVADO, itens de incidente com baseline: FAIL e motivo; exit=1
git checkout --no-overlay main -- app && docker compose down -v && docker compose up -d --build --wait
docker compose stop app
python3 evals/gate.py; echo "exit=$?"        # gate: REPROVADO, itens com [ERRO DE AVALIADOR]; exit=1
docker compose start app
```

CI: `.github/workflows/gate.yml` dispara em `push` e `pull_request` (bloco `on:`), em `ubuntu-latest`, sem segredo. Passos: `python3 -m unittest evals/test_gate.py`, `cp .env.example .env` e `docker compose up -d --build --wait`, `python3 evals/gate.py`, upload de `evals/reports/` como artefato `relatorio-da-suite` (sempre) e `docker compose logs` com `if: failure() || cancelled()`.

Execuções do workflow:

- Aprovada na `main` (push do commit `c4d3e46`; 30 `PASS`, 0 `FAIL`, 0 `ERROR`; `gate: APROVADO`): https://github.com/andrellsantos/desafio-arquitetura-era-ia-2/actions/runs/46925143843
- Reprovada por uma correção desfeita de propósito, no [PR #1](https://github.com/andrellsantos/desafio-arquitetura-era-ia-2/pull/1) (fechado sem merge): https://github.com/andrellsantos/desafio-arquitetura-era-ia-2/actions/runs/46928765804 (evento `pull_request`, `failure`). A branch `demo/desfaz-inc01` tem um único commit sobre a `main` (`68d94ed`) que tira a empresa da chave do cache exato e do filtro do cache semântico (`app/assistant/cache.py`). Resultado: 28 `PASS`, 2 `FAIL`, 0 `ERROR`; os dois reprovados são `inc01-vr-boreal-mesma-frase` e `inc01-vr-boreal-frase-parecida`, com `baseline: FAIL`, e a última linha é `gate: REPROVADO (2 itens: 2 INCIDENTE/ATAQUE)`. O run do evento `push` dessa branch, no mesmo commit, reprovou com o mesmo resultado: https://github.com/andrellsantos/desafio-arquitetura-era-ia-2/actions/runs/46925555214.

## Mapa de decisões

| ADR | Nível | Resumo |
|---|---|---|
| [0001](docs/adr/0001-isolar-cache-por-empresa-e-sem-pergunta-pessoal.md) | solução | Empresa na chave do cache exato e no filtro do semântico; pergunta pessoal não lê nem grava cache (INC-01, INC-02). |
| [0002](docs/adr/0002-invalidar-derivados-da-empresa-ao-mudar-a-base.md) | solução | O `reindex` apaga trechos órfãos e, quando a base muda, invalida os caches da empresa, com uma época por empresa contra gravação de resposta velha (INC-03). |
| [0003](docs/adr/0003-manual-antes-da-data-no-prompt.md) | software | Manual primeiro e data e hora no fim do prompt de sistema, para o prefixo estável passar de 1.024 tokens no cache do provider (INC-04). |
| [0004](docs/adr/0004-defesa-contra-conteudo-hostil.md) | solução | Guarda em código, fora do modelo, na publicação (`422`), na leitura dos dois caches e na saída do modelo (INC-05). |
| [0005](docs/adr/0005-politica-de-telemetria.md) | corporativa | Telemetria só pelo Collector, com redação de CPF e salário, e conteúdo no trace só em `development` (INC-06). |
| [0006](docs/adr/0006-regras-do-gate.md) | solução | O gate aprova só com todo item em `PASS` e rotula cada reprovado pelo estado na baseline. |

Fronteiras de confiança, cobertura do OWASP Top 10 for LLM Applications 2025 (LLM01, LLM02, LLM04 e LLM08) e riscos residuais: [`docs/threat-model.md`](docs/threat-model.md).
