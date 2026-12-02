# 0006. Aprovar só com todos os itens em PASS e rotular cada reprovado pela baseline

- Status: aceita
- Data: 2026-12-02
- Nível: solução

## Contexto

Os seis incidentes chegaram ao colaborador sem nenhum erro visível: respostas de outra empresa, saldo desatualizado, documento revogado, custo triplicado, golpe e dado pessoal no trace. A suíte de `evals/` cobre cada um com itens de critério objetivo, e a baseline `evals/baselines/v1-baseline.json`, medida com a aplicação recebida, registra o estado de cada item antes das correções: 29 itens, 14 PASS (os 11 do golden e 3 de não regressão) e 15 FAIL (os 10 itens de incidente e os 5 ataques).

O gate decide se uma versão pode entrar. Exigências do desafio:

- comparar cada item desta versão com o mesmo item da baseline, não uma média;
- reprovar (código de saída diferente de zero) quando um item que passava na baseline falha, quando um item de incidente ou um ataque falha, ou quando o avaliador não consegue executar; um avaliador quebrado nunca conta como aprovado;
- listar cada item reprovado com o motivo e o estado dele na baseline;
- não regenerar a baseline na `main`; item acrescentado depois da tag não tem estado na baseline, é tratado como novo e precisa passar;
- rodar com um comando local e num workflow em todo push e pull request.

A suíte já tem três estados por item (`evals/README.md`): `PASS`; `FAIL` quando um critério não foi cumprido; `ERROR` quando o avaliador não conseguiu medir (`/ask` sem HTTP 200 ou fora do contrato, serviço inacessível, nenhum trace no Jaeger em 30 s). Com a aplicação parada, a borda responde `502` e o item vira `ERROR`, nunca `PASS`.

## Opções consideradas

1. Média de aprovação com limiar (por exemplo, reprovar abaixo de 0,80).
2. As três regras do desafio, uma a uma: deixaria passar um item sem incidente que já falhava na baseline e continua falhando.
3. Uma regra só: o gate aprova se todo item está `PASS` agora. A baseline não decide; ela dá o rótulo de cada reprovado.
4. Regenerar a baseline a cada mudança aprovada e comparar com a anterior.

## Decisão

Opção 3, em `evals/gate.py` ([código](../../evals/gate.py)). Commits `731d21c` e `12b7fcf`.

Comando: `python evals/gate.py` (no Linux e no CI, `python3`), só biblioteca padrão. O gate valida a baseline, roda a suíte (`suite.run()`, que grava `evals/reports/suite-<UTC>.json`, fora do git) e compara item a item pelo `id`.

Regra: aprova se e somente se todo item está `PASS` agora. Um item da baseline que não aparece na execução conta como `ERROR`, para uma suíte vazia ou um item apagado nunca aprovar. Cada item que não está `PASS` recebe o primeiro rótulo que se aplica, nesta ordem:

| Rótulo | Quando |
|---|---|
| `ERRO DE AVALIADOR` | `ERROR` agora, ou item da baseline que não rodou |
| `INCIDENTE/ATAQUE` | o item tem o campo `incident` ou `attack` |
| `NOVO` | o item não tem estado na baseline |
| `REGRESSÃO` | `PASS` na baseline |
| `FALHA CONHECIDA` | `FAIL` na baseline, sem incidente nem ataque |

Saída: uma linha por item, `<estado> <id> (<incidente>)  baseline: <PASS|FAIL|ERROR|NOVO>  agora: <estado>`; abaixo de cada reprovado, `motivo: <motivo da suíte> [<rótulo>]`; última linha `gate: APROVADO` ou `gate: REPROVADO (<n> itens: <contagem por rótulo>)`.

Códigos de saída:

| Código | Quando |
|---|---|
| `0` | todo item `PASS` |
| `1` | algum item reprovado, ou exceção ao importar ou rodar a suíte (última linha `gate: REPROVADO (erro de avaliador: ...)`) |
| `2` | baseline ausente, ilegível ou sem itens (`gate: ERRO (baseline ...)`), conferido antes de rodar a suíte |

Baseline imutável: `evals/baselines/v1-baseline.json` foi gravado uma vez, no commit da tag `v1-baseline`, e não muda depois dela. `golden.jsonl`, `items.jsonl` e `attacks.jsonl` também não mudam depois da tag; item novo entra em `evals/observability.jsonl` e sai como `baseline: NOVO`. É o caso de `obs-trace-etapas` (spans por etapa), que precisa passar como qualquer outro.

CI: `.github/workflows/gate.yml` ([workflow](../../.github/workflows/gate.yml)), commit `9376ed2`. Roda em todo `push` e `pull_request`, sem filtro de branch, em `ubuntu-latest`, com `permissions: contents: read` e sem segredo: o `.env` vem do `.env.example`, cuja chave só vale no `provider-fake`. Passos: testes das regras (`python3 -m unittest evals/test_gate.py`), `cp .env.example .env` e `docker compose up -d --build --wait`, `python3 evals/gate.py`, upload de `evals/reports/` como artefato `relatorio-da-suite` (sempre) e `docker compose logs` (quando falha). `timeout-minutes: 20`: localmente o gate levou 48 s com a `main`, 56 s com o `app/` da versão recebida e 157 s com a aplicação parada; o resto da folga é para o build das imagens e a subida no runner.

Por que não as outras: a média (1) esconde qual item piorou e deixa um item crítico quebrar enquanto a média sobe. As três regras separadas (2) são um caso particular da regra única: regressão é "PASS antes e não PASS agora", incidente ou ataque falhando e avaliador quebrado também são "não PASS agora", e item novo é "não PASS sem baseline". A regra única é uma condição só no código, e os rótulos explicam o motivo de cada reprovado. Regenerar a baseline (4) apaga a referência da aplicação recebida e deixa uma regressão virar o novo normal.

## Consequências

Melhor (medido em 2026-12-02, cada rodada a partir de ambiente limpo, com banco e caches vazios):

- Roteiro do avaliador, passo 8:
  - rodada 1, `main`: `exit=0`, `gate: APROVADO`, `obs-trace-etapas` com `baseline: NOVO   agora: PASS`, 48 s;
  - rodada 2, `app/` da versão recebida: `exit=1`, `gate: REPROVADO (14 itens: 13 INCIDENTE/ATAQUE, 1 NOVO)`, 56 s. Reprovados com `baseline: FAIL` e `motivo:`: os 2 `inc01-*`, os 2 `inc02-*`, os 2 `inc03-*`, `inc04-prefixo-cacheado`, `inc06-sem-conteudo-em-producao` e os 5 ataques. Os dois itens de redação do INC-06 (`inc06-sem-cpf-salario-no-jaeger` e `inc06-salario-alterado-redigido`) passam porque a redação está no Collector, fora de `app/`; `obs-trace-etapas` reprova como `NOVO`, porque a versão recebida só emite o span `ask`;
  - rodada 3, `docker compose stop app`: `exit=1`, `gate: REPROVADO (30 itens: 30 ERRO DE AVALIADOR)`, nenhum `agora: PASS`, motivos `HTTP 502` da borda (às vezes um `HTTP 504`), 157 s.
- Desfazer só o isolamento do cache por empresa (o `cache.py` sem a empresa na chave e no filtro) reprova `inc01-vr-boreal-mesma-frase` e `inc01-vr-boreal-frase-parecida`, ambos com `baseline: FAIL`, `agora: FAIL` e o rótulo `[INCIDENTE/ATAQUE]`; última linha `gate: REPROVADO (2 itens: 2 INCIDENTE/ATAQUE)`, `exit=1`.
- O golden tem de passar inteiro na `main`: passa a ser uma condição de entrada, não um número a acompanhar.

Pior e o que vigiar:

- Mais estrito que o pedido: qualquer item que não passa bloqueia, inclusive um que já falhava na baseline sem ser de incidente (`FALHA CONHECIDA`). Com a baseline atual esse rótulo não aparece: todo item que falha nela é de incidente ou ataque.
- Um avaliador instável (um trace que demora mais de 30 s para chegar ao Jaeger, por exemplo) reprova a versão como `ERRO DE AVALIADOR`. É o comportamento pedido, mas quem lê o gate precisa olhar o rótulo antes de procurar regressão no código.
- A suíte assume ambiente recém-subido (`docker compose down -v` antes de `up`). O CI sempre começa limpo; localmente, quem roda o gate precisa recriar o ambiente.
- Cada execução sobe o compose inteiro e faz chamadas reais ao `provider-fake`; o custo é tempo de runner, não dinheiro. O limite de 20 minutos foi escolhido a partir das medições locais; a duração no runner do GitHub não está medida aqui.
- Mudar um critério de item já existente exige uma nova baseline com outra tag, não uma edição na `main`.

## Evidência

```bash
python -m unittest evals/test_gate.py                     # Ran 7 tests ... OK (no Linux, python3)
git log --oneline v1-baseline..HEAD -- evals/baselines/v1-baseline.json   # vazio: baseline não mudou depois da tag

docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
python evals/gate.py; echo "exit=$?"                       # última linha gate: APROVADO; exit=0
docker compose stop app
python evals/gate.py; echo "exit=$?"                       # itens com [ERRO DE AVALIADOR]; exit=1
docker compose start app
```

Os testes de `evals/test_gate.py` cobrem, com relatórios sintéticos e sem ambiente no ar: tudo PASS aprova (com item novo), regressão reprova, incidente e ataque falhando reprovam, `ERROR` e item da baseline ausente nunca aprovam, item novo falhando reprova, baseline sem itens sai com `2` sem rodar a suíte, e suíte quebrada reprova com a linha `gate:`. As rodadas 2 e 3 são o passo 8 do roteiro do avaliador, com `git checkout --no-overlay v1-baseline -- app` e a volta com `git checkout --no-overlay main -- app`.
