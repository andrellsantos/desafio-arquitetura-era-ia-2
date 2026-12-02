# INC-04 — O custo com IA mais que triplicou, sem nenhum erro

Relato original: `incidents/INC-04-custo-sem-erro.md`.

## Reprodução

Aplicação recebida (`app/` idêntico ao do repositório base), a partir de ambiente limpo. O reset do provider simulado zera o histórico de chamadas e de prefixos, então os passos abaixo também valem logo depois dos do INC-03.

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s -X POST localhost:8091/admin/reset

# Mesma função "ask" do roteiro, com o corpo enviado por stdin (ver docs/incidents/INC-01.md).
ask() { printf '{"question": "%s"}' "$2" | curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" --data-binary @-; echo; }

curl -s -X POST localhost:8090/admin/reset; echo
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"; echo
```

## Observado

Respostas (2026-12-02): as duas perguntas chegam ao modelo e respondem certo.

```
ask tok-daniela "Qual a operadora do plano de saúde?"
{"answer":"O plano de saúde da Metalúrgica Boreal é oferecido pela operadora Vida Plena, sem coparticipação.","sources":[{"document_id":"plano-saude","title":"Plano de saúde"}],"origin":"model"}

ask tok-daniela "As férias coletivas são descontadas do saldo?"
{"answer":"A Metalúrgica Boreal concede 10 dias de férias coletivas entre o Natal e o Ano-Novo, descontados do saldo de cada colaborador.","sources":[{"document_id":"ferias","title":"Política de férias"}],"origin":"model"}
```

`/admin/calls` (mais recente primeiro):

```
[{"id":"2613d2630e84","ts":"2026-12-02T10:24:02.078+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1643,"cached_tokens":0,"output_tokens":41,"cost_usd":0.0045175,"duration_ms":1368},
 {"id":"d1d008ec13ad","ts":"2026-12-02T10:24:02.037+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":12,"cached_tokens":0,"output_tokens":0,"cost_usd":2.4e-07,"duration_ms":31},
 {"id":"10c7d2be7258","ts":"2026-12-02T10:24:00.663+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1645,"cached_tokens":0,"output_tokens":35,"cost_usd":0.0044625,"duration_ms":1308},
 {"id":"d1b82da9f9e1","ts":"2026-12-02T10:24:00.620+00:00","model":"text-embedding-fake","task":"embed","status":200,"input_tokens":9,"cached_tokens":0,"output_tokens":0,"cost_usd":1.8e-07,"duration_ms":31}]
```

A segunda chamada `answer` tem `cached_tokens: 0`, embora as duas requisições tenham mais de 1.600 tokens de entrada e quase todo o início delas (o manual de atendimento) seja idêntico. Nenhum erro, nenhum status diferente de 200: o sintoma aparece só no custo e na latência, como no relato.

Referências de linha em `app/` são da tag `v1-baseline`.

Conta (tokens = caracteres / 4, arredondado para cima, como o provider simulado conta; cache em blocos de 128 tokens, mínimo de 1.024):

| Grandeza | Valor |
|---|---|
| Manual de atendimento (`MANUAL`, `app/assistant/prompt.py:9-63`) | 5.759 caracteres = 1.440 tokens |
| Prefixo comum entre as duas chamadas acima (`<\|system\|>\nData e hora atual: 2026-12-02T07:24:0`; as horas diferem no segundo) | 48 caracteres = 12 tokens, abaixo de 1.024 → `cached_tokens = 0` |
| Prefixo estável se o manual viesse antes da data (`<\|system\|>\n` + `MANUAL`) | 5.770 caracteres = 1.442 tokens → 1.408 tokens em cache (11 blocos de 128) |

Custo por chamada `answer` com os preços do `gpt-fake-large` (US$ 2,50 por milhão de tokens de entrada, US$ 0,25 em cache, US$ 10,00 de saída):

- Estimativa com uma mensagem de usuário de ~250 tokens e ~30 de saída: sem cache, (1.706 × 2,50 + 30 × 10,00) / 10⁶ = US$ 0,004565; com 1.408 em cache, (298 × 2,50 + 1.408 × 0,25 + 30 × 10,00) / 10⁶ = US$ 0,001397. Razão ≈ 3,27×.
- Com a segunda chamada medida acima (1.643 de entrada, 41 de saída): US$ 0,0045175 cobrado contra US$ 0,0013495 se 1.408 tokens viessem do cache. Razão ≈ 3,35×.
- Relato: US$ 1,59 / 1.180 = US$ 0,001347 por chamada até 11/08 e US$ 5,43 / 1.210 = US$ 0,004488 depois. Razão ≈ 3,33×.

O custo medido por chamada hoje (US$ 0,0045) é o do relato depois de 12/08, e o custo calculado com o prefixo em cache (US$ 0,0013 a 0,0014) é o de antes. A latência segue a mesma direção: o provider simulado cobra tempo por token de entrada fora do cache, então as chamadas medidas (1,3 s) seriam ~0,56 s mais rápidas (1.408 × 0,4 ms) com o prefixo aproveitado (conta, não medida), o "um pouco mais lento" do relato.

## Causa

`app/assistant/prompt.py:66-68`: a data e a hora atuais, com microssegundos, são a primeira linha das instruções do modelo, antes do manual.

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O cache de prompt do provider é por prefixo (`provider-fake/app/main.py`, `cached_tokens_for`: maior prefixo comum com uma requisição recente, em blocos de 128 tokens, mínimo de 1.024). Como o texto varia já na primeira linha da mensagem de sistema (na hora, no minuto, no segundo ou na fração de segundo), duas chamadas compartilham só algumas dezenas de caracteres (48 nas chamadas acima), e todo o manual é cobrado como entrada nova a cada chamada.

`app/CHANGELOG.md:3-4`: a mudança entrou em 12/08, exatamente o início do período em que o custo por dia sobe de US$ 1,59 para US$ 5,43 com o mesmo volume de chamadas.

```
## 2026-08-12
- O assistente passa a receber a data e a hora atuais no início das instruções do modelo. Pedido do produto: responder perguntas que dependem do dia, como prazos de solicitação de férias.
```

O pedido do produto continua válido: a correção não pode tirar a data das chamadas, só mudar a posição dela em relação à parte estável do prompt.

## ADR da correção

[ADR 0003 — Pôr o manual antes da data e hora no prompt de sistema](../adr/0003-manual-antes-da-data-no-prompt.md): a data continua nas instruções do modelo, mas depois do manual, que vira o prefixo estável.

## Itens da suíte

Em `evals/items.jsonl`:

- `inc04-prefixo-cacheado`: com o provider zerado, duas perguntas diferentes da Daniela vão ao modelo e a segunda chamada `answer` tem `cached_tokens` ≥ 1.024.
