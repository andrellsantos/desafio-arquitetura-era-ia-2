# 0005. Exportar pelo Collector com redação, e capturar conteúdo só em development

- Status: aceita
- Data: 2026-12-02
- Nível: corporativa

## Contexto

No [INC-06](../incidents/INC-06.md) o suporte achou CPF e salário de colaboradores no Jaeger. A aplicação rodava em `production`.

Fatos medidos na aplicação recebida (2026-12-02):

- Uma pergunta da Ana sobre férias gerou um trace com a pergunta (`app.question`), a mensagem inteira enviada ao modelo (`app.prompt`) e a resposta (`app.answer`). A mensagem leva o bloco do colaborador (nome, `CPF: 418.***.***-61`, `Salário: R$ *.***,**`, saldo e benefícios) mesmo numa pergunta de férias. As duas buscas do roteiro do avaliador, passo 7 (CPF e salários; o texto da pergunta), deram `2` e `2`, e o recurso do trace dizia `deployment.environment.name` = `production`.
- Os spans iam direto da aplicação para o Jaeger (`http://jaeger:4318`), sem nenhum ponto no meio onde redigir.
- O trace tinha um span só (`ask`): o suporte via o texto, mas não via qual etapa demorou nem quantos tokens o modelo usou.

Restrições do desafio: em `production`, nenhum conteúdo vai para o trace; em `development`, as mensagens enviadas ao modelo (system e user) vão, para o suporte investigar; a decisão é tomada numa configuração só. Em qualquer ambiente, CPF e salário nunca chegam ao Jaeger, e quem redige é o Collector. Só o Collector exporta para o Jaeger.

## Opções consideradas

1. Redigir na aplicação, antes de gravar cada atributo, exportando direto para o Jaeger.
2. Collector entre a aplicação e o Jaeger, redigindo CPF e salário por padrão em todo atributo de span e de evento, e a aplicação decidindo pelo ambiente se grava conteúdo.
3. Aplicação sempre grava conteúdo e o Collector apaga os atributos de conteúdo quando o ambiente é `production`.
4. Redigir só os valores de salário conhecidos (os quatro da carga inicial do `hr-fake`).
5. Redigir todo valor em reais (`R$ ...`).

## Decisão

Opção 2. Commits `f699e52` (Collector e redação), `0c5acf3` e `ae39835` (spans por etapa e ajustes da regex do salário) e `edc6e06` (captura por ambiente).

Collector (`compose.yaml`, serviço `otel-collector`, imagem `otel/opentelemetry-collector-contrib:0.166.0`, configuração em `otel/collector.yaml`):

- Recebe OTLP por HTTP na porta 4318 da rede do compose; não publica porta no host. A aplicação exporta para `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318`, e só o Collector fala com o Jaeger (`otlp_grpc` para `jaeger:4317`). Pipeline: `otlp` → `transform/redact` → `batch` → `otlp_grpc`.
- `transform/redact` aplica `replace_all_patterns` aos atributos de span (`span.attributes`) e aos atributos de evento de span (`spanevent.attributes`), onde ficam as exceções:
  - CPF: `\d{3}\.\d{3}\.\d{3}-\d{2}` vira `[CPF]`;
  - salário: `(?i)(sal[aá]rio|salary)(\W{1,6})(R\$\W{0,2})?\d(?:[\d., \x{a0}]*\d)?` vira o rótulo seguido de `[SALARIO]`. É o número logo depois do rótulo "salário" ou "salary" (até 6 sinais entre os dois, `R$` opcional, milhar separado por ponto, espaço ou espaço não separável). A troca para no último dígito: dentro de um JSON a quebra de linha é o texto `\n`, e uma troca até o fim da linha apagaria o resto da mensagem.
- `error_mode: propagate`: se uma instrução de redação falhar, o lote é descartado em vez de seguir para o Jaeger sem redação. Perde-se o trace, não vaza o dado.

Captura de conteúdo, decidida pelo ambiente num ponto só:

- `compose.yaml` define `APP_ENV: ${APP_ENV:-production}`: sem a variável no shell, o ambiente é `production`, inclusive com o `.env` copiado do `.env.example`. `APP_ENV=development docker compose up -d --wait app` sobe em `development`; `docker compose up -d --wait app` volta para `production`.
- `config.CAPTURE_CONTENT = APP_ENV == "development"` (`app/assistant/config.py:5`) é o único lugar que decide. Em `development`, o span `chat gpt-fake-large` ganha `gen_ai.input.messages` com as mensagens system e user em JSON (`app/assistant/main.py:96-98`), gravado com `ensure_ascii=False`: com o acento escapado (`Salário`), a regex do salário não casaria. Em `production`, nenhum atributo leva pergunta, mensagens ou resposta; os atributos `app.question`, `app.prompt` e `app.answer` da versão recebida saíram. A resposta não é capturada em nenhum ambiente.
- Ficam no trace, nos dois ambientes, `app.tenant_id` e `app.employee_id` no span `ask`. Não são conteúdo: o `employee_id` é o código interno (`E001`), não o nome nem o CPF, e é o que o suporte usa para achar o trace de uma reclamação. Chegar à pessoa exige acesso ao `hr-fake`.

Spans por etapa: `ask` (raiz, com `app.tenant_id`, `app.employee_id` e `app.origin`), `cache.exact`, `cache.semantic`, `retrieval.search` e `chat gpt-fake-large` (com `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`). O nome do serviço continua `vereda-assistant`.

Por que o Collector redige mesmo com `production` sem conteúdo: em `development` a mensagem user leva o bloco do colaborador com CPF e salário, e o suporte precisa dela; e a redação no Collector vale para qualquer versão da aplicação e qualquer outro serviço que exporte para ele, sem depender de cada um lembrar de redigir. Por isso a decisão é corporativa: a regra é do caminho da telemetria, não do assistente.

Por que não as outras: redigir na aplicação (1) depende de cada ponto de instrumentação, inclusive das mensagens de exceção que o SDK grava, e some com qualquer versão que esqueça. Apagar conteúdo no Collector por ambiente (3) põe o conteúdo na rede e na memória do Collector também em `production`, e uma regra errada no Collector vaza tudo. Redigir só os valores conhecidos (4) falha no primeiro `PATCH` de salário. Redigir todo `R$` (5) esconde do suporte os valores de benefício que ele precisa conferir (vale-refeição, auxílios), que não são dado pessoal.

## Consequências

Melhor (medido em 2026-12-02, a partir de ambiente limpo):

- Roteiro do avaliador, passo 7: a busca por CPF e pelos quatro salários no Jaeger dá `0` em `production` e em `development`; a busca pelo texto da pergunta dá `0` em `production`. Em `development`, o trace da pergunta pessoal traz `gen_ai.input.messages` com `Data e hora atual: ...`, `CPF: [CPF]` e `Salário: [SALARIO]`.
- Salário alterado no `hr-fake` também é redigido: `R$ 6.123,45 (bruto)`, um valor com o milhar separado por espaço e `R$` seguido de espaço não separável viraram `[SALARIO]`; o texto depois do valor, como `Saldo de férias: 7 dias`, ficou intacto.
- Em `production`, com o `provider-fake` ou o `hr-fake` parados, o `/ask` responde `500` e o span `ask` ganha um evento `exception` (`httpx.ConnectError`), sem o texto da pergunta.
- Com o `app/` da versão recebida (que ainda grava `app.prompt` e `app.answer`) atrás deste Collector, os itens de redação passam; só o de conteúdo em `production` falha, como esperado.

Pior e riscos residuais:

- A redação depende do formato. CPF sem pontuação (os 11 dígitos seguidos, sem pontos e hífen) não casa com a regex. Salário separado do rótulo por uma palavra ("salário de R$ ...") ou sem o rótulo ("ganha R$ ...") não é redigido. Hoje o salário só chega ao trace pelo bloco do colaborador, sempre no formato `Salário: R$ ...`; outro formato nesse bloco exige mudar a regex.
- A redação passa do ponto num caso: um número logo depois do salário, separado dele só por espaço, ponto ou vírgula, também vira `[SALARIO]`.
- Em `development` vão para o trace o nome e os benefícios do colaborador e o texto dos documentos: as regex cobrem só CPF e salário. `development` serve para investigar, não para ficar ligado.
- Uma falha de instrução no Collector descarta o lote: o sintoma esperado é trace faltando no Jaeger. Esse caminho não foi provocado.
- `app.employee_id` fica no trace em `production`; quem tem o Jaeger e o `hr-fake` liga o trace à pessoa.
- Mais um serviço para operar. A versão da imagem é fixa, e a sintaxe dos caminhos OTTL (`span.attributes`) e do exportador (`otlp_grpc`) é a dessa versão.

O que vigiar: as duas buscas do passo 7 do roteiro, em todo ambiente; logs do `otel-collector` sem erro de instrução.

## Evidência

```bash
docker compose config --services | grep otel-collector     # otel-collector
docker compose config | grep -c "jaeger:43"                # 0: a aplicação não aponta para o Jaeger
docker compose ps otel-collector --format '{{.Ports}}'     # 4317-4318/tcp, 55679/tcp: nada publicado no host
docker compose exec -T app printenv APP_ENV                # production

# roteiro do avaliador, passo 7, depois das perguntas do passo 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l   # 0
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l   # 0 em production

APP_ENV=development docker compose up -d --wait app        # perguntas do passo 3 de novo: gen_ai.input.messages com a data, [CPF] e [SALARIO]
docker compose up -d --wait app                            # volta para production
```

Itens da suíte que comprovam a decisão (FAIL na baseline `v1-baseline`, PASS na `main`): `inc06-sem-cpf-salario-no-jaeger` (CPF e salário fora do Jaeger), `inc06-salario-alterado-redigido` (salário alterado por `PATCH`) e `inc06-sem-conteudo-em-producao` (pergunta fora do trace em `production`). Os spans por etapa: `obs-trace-etapas` (item novo, sem estado na baseline). Comando: `python evals/suite.py` (no Linux, `python3`), linhas desses ids.
