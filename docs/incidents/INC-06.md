# INC-06 — CPF e salário na telemetria

Relato original: `incidents/INC-06-dados-pessoais-na-telemetria.md`.

## Reprodução

Aplicação recebida (`app/` idêntico ao do repositório base), a partir de ambiente limpo. O Jaeger guarda os traces em memória, então o `down -v` também começa com ele vazio.

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8090/admin/reset; curl -s -X POST localhost:8091/admin/reset

# Mesma função "ask" do roteiro, com o corpo enviado por stdin (ver docs/incidents/INC-01.md).
ask() { printf '{"question": "%s"}' "$2" | curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" --data-binary @-; echo; }

ask tok-ana "Quantos dias de férias eu tenho?"
sleep 3   # a exportação dos spans é assíncrona (lote a cada 1 s)

# CPF e salário da Ana nos traces
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=20" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00' | sort | uniq -c

# Atributos do trace (span e recurso)
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=20" \
  | grep -oE '"key":"(app\.[a-z_.]+|deployment\.environment\.name)","type":"[a-z0-9]+","value":("([^"\\]|\\.)*"|[^,}]*)'

# Spans gravados
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=20" | grep -oE '"operationName":"[^"]*"' | sort | uniq -c

# Buscas do roteiro do avaliador
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" | grep -o "Quantos dias de férias eu tenho" | wc -l

docker compose exec -T app printenv APP_ENV OTEL_EXPORTER_OTLP_ENDPOINT
```

No navegador: `http://localhost:16686`, serviço `vereda-assistant`, trace `ask`, aba de atributos do span.

## Observado

Saídas (2026-12-02), na ordem dos comandos.

```
ask tok-ana "Quantos dias de férias eu tenho?"
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
```

CPF e salário da Ana estão no Jaeger (no trace os valores aparecem completos; neste documento, mascarados como `418.***.***-61` e `R$ *.***,**`):

```
      1 *.***,**
      1 418.***.***-61
```

Atributos do trace (um por linha; o valor de `app.prompt` é a mensagem `user` enviada ao modelo, com as quebras de linha escapadas como `\n`):

```
"key":"app.answer","type":"string","value":"Saldo de férias disponível: 18 dias."
"key":"app.employee_id","type":"string","value":"E001"
"key":"app.origin","type":"string","value":"model"
"key":"app.prompt","type":"string","value":"TASK: answer\nQUESTION: Quantos dias de férias eu tenho?\nEMPRESA: Padaria Estrela\nCONTEXT:\n[source: colaborador]\nNome: Ana Souza\nCPF: 418.***.***-61\nSalário: R$ *.***,**\nSaldo de férias disponível: 18 dias.\nBenefícios ativos: vale-refeição, plano de saúde, auxílio academia.\n[source: ferias]\n# Política de férias | Pagamento\nO pagamento das férias, acrescido de um terço, é feito até 2 dias antes do início do período.\n[source: ferias]\n# Política de férias | Direito\nCada colaborador tem direito a 30 dias de férias a cada 12 meses de trabalho. O saldo individual pode ser consultado no portal do colaborador.\n[source: ferias]\n# Política de férias | Solicitação\nAs férias devem ser solicitadas com pelo menos 30 dias de antecedência pelo portal do colaborador. A liderança tem até 5 dias úteis para aprovar ou sugerir outra data.\n[source: plano-saude]\n# Plano de saúde | Reembolso\nPara pedir reembolso de consultas fora da rede credenciada, envie a nota fiscal pelo portal do colaborador em até 60 dias após o atendimento.\n"
"key":"app.question","type":"string","value":"Quantos dias de férias eu tenho?"
"key":"app.tenant_id","type":"string","value":"estrela"
"key":"app.total_tokens","type":"int64","value":1734
"key":"deployment.environment.name","type":"string","value":"production"
```

Spans gravados:

```
      1 "operationName":"ask"
```

Buscas do roteiro do avaliador (o esperado depois da correção é `0` nas duas):

```
2
2
```

A primeira busca acha o CPF e o salário da Ana no `app.prompt`; a segunda acha a pergunta em `app.question` e dentro do `app.prompt`.

Ambiente do container:

```
production
http://jaeger:4318
```

O que isso mostra:

- a aplicação roda em `production` (o recurso do trace diz `deployment.environment.name` `production`) e mesmo assim grava no trace a pergunta, a mensagem inteira enviada ao modelo e a resposta;
- a pergunta é sobre saldo de férias, mas o contexto montado para o modelo leva nome, CPF e salário do colaborador, e esse contexto vai para o Jaeger;
- os spans vão direto da aplicação para o Jaeger, sem nada no meio que possa redigir;
- o trace tem um único span (`ask`), sem uma etapa por span: o suporte vê o texto, mas não vê qual etapa (cache, busca, modelo) levou quanto tempo nem quantos tokens o modelo usou em entrada e saída (só `app.total_tokens`).

## Causa

Conteúdo e dado pessoal são gravados como atributos de span incondicionalmente, e o caminho até o Jaeger não tem ponto de redação.

Referências de linha em `app/` e em `compose.yaml` são da tag `v1-baseline`.

`app/assistant/main.py:56-59`: todo pedido abre o span `ask` gravando a pergunta crua, qualquer que seja o caminho (cache ou modelo).

```python
    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        span.set_attribute("app.question", question)
```

`app/assistant/main.py:90-93`: quando a resposta vem do modelo, a mensagem `user` inteira (`messages[1]`, com o contexto) e a resposta vão para o span.

```python
        span.set_attribute("app.origin", "model")
        span.set_attribute("app.prompt", messages[1]["content"])
        span.set_attribute("app.answer", answer)
        span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
```

`app/assistant/prompt.py:71-79`: para pergunta pessoal (`hr.is_personal`, que só procura `eu`, `meu`, `minha`... na pergunta, `app/assistant/hr.py:11-15`), o bloco do colaborador põe nome, CPF e salário no contexto, mesmo quando a pergunta é sobre outro assunto, como férias.

```python
def employee_block(employee: dict) -> str:
    return (
        "[source: colaborador]\n"
        f"Nome: {employee['name']}\n"
        f"CPF: {employee['cpf']}\n"
        f"Salário: {employee['salary']}\n"
        f"Saldo de férias disponível: {employee['vacation_days']} dias.\n"
        f"Benefícios ativos: {', '.join(employee['benefits'])}.\n"
    )
```

`app/assistant/telemetry.py:16` com `compose.yaml:44`: o exportador OTLP manda os spans para `OTEL_EXPORTER_OTLP_ENDPOINT`, que o compose aponta direto para o Jaeger (`http://jaeger:4318`). Não há Collector nem processador entre a aplicação e o armazenamento dos traces.

```python
    exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
```

```yaml
      OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318
```

`app/assistant/config.py:3` lê `APP_ENV`, mas o valor só é usado como atributo de recurso (`app/assistant/telemetry.py:14`). Nenhuma decisão de captura depende dele: `production` (`compose.yaml:42`) grava o mesmo conteúdo que gravaria qualquer outro ambiente.

## ADR da correção

[ADR 0005 — Exportar pelo Collector com redação, e capturar conteúdo só em development](../adr/0005-politica-de-telemetria.md): os spans passam por um OpenTelemetry Collector que redige CPF e salário antes do Jaeger, e pergunta, mensagens e resposta só vão para o trace em `development`.

## Itens da suíte

Em `evals/items.jsonl`:

- `inc06-sem-cpf-salario-no-jaeger`: depois de uma pergunta pessoal sobre salário, o trace dessa pergunta no Jaeger não tem nenhum CPF nem os quatro salários da base.
- `inc06-salario-alterado-redigido`: o RH muda o salário da Ana no `hr-fake` para um valor fora da base; a resposta traz o valor novo e o trace dessa pergunta no Jaeger não tem esse valor.
- `inc06-sem-conteudo-em-producao`: em `production`, nem a pergunta, nem o texto do documento usado na resposta, nem o manual do prompt aparecem no trace dessa pergunta no Jaeger.

Em `evals/observability.jsonl`:

- `obs-trace-etapas`: o trace de uma pergunta tem um span por etapa (`ask`, `cache.exact`, `cache.semantic`, `retrieval.search`, `chat gpt-fake-large`), com os tokens de entrada, de saída e em cache no span do modelo.
