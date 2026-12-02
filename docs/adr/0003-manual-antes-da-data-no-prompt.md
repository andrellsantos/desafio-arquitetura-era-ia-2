# 0003. Pôr o manual antes da data e hora no prompt de sistema

- Status: aceita
- Data: 2026-12-02
- Nível: software

## Contexto

No [INC-04](../incidents/INC-04.md) o custo com IA subiu de US$ 1,59 por dia (1.180 chamadas, US$ 0,001347 por chamada) para US$ 5,43 (1.210 chamadas, US$ 0,004488 por chamada), razão de 3,33×, sem nenhum erro. O salto começa em 12/08, a data em que `app/CHANGELOG.md` registra que "o assistente passa a receber a data e a hora atuais no início das instruções do modelo", a pedido do produto (perguntas que dependem do dia, como prazos de férias).

Fatos medidos na aplicação recebida (2026-12-02):

- `system_prompt()` devolvia `Data e hora atual: <isoformat com microssegundos>` como primeira linha, antes do manual de atendimento (`app/assistant/prompt.py:66-68` na versão recebida).
- O cache de prompt do provider é por prefixo (`provider-fake/README.md`): maior prefixo comum com chamadas ao mesmo modelo nos últimos 5 minutos, cobrado como cache só se tiver pelo menos 1.024 tokens, arredondado para baixo em blocos de 128.
- Duas perguntas seguidas da Daniela: a segunda chamada `answer` tem 1.643 tokens de entrada e `cached_tokens: 0`, custo US$ 0,0045175 e 1.368 ms. O prefixo comum entre as duas chamadas era `<|system|>\nData e hora atual: 2026-12-02T07:24:0`, 48 caracteres = 12 tokens (as horas diferem no segundo).
- O manual (`MANUAL`) tem 5.759 caracteres = 1.440 tokens. O provider conta a entrada como caracteres / 4 arredondado para cima, mas o prefixo de cache como caracteres / 4 arredondado para baixo: com o manual primeiro, o prefixo estável `<|system|>\n` + `MANUAL` tem 5.770 caracteres, e 5.770 / 4 = 1.442,5, que arredondado para baixo dá 1.442 tokens.

Restrição: a data e a hora continuam indo em toda chamada (o pedido do produto segue válido); só a posição pode mudar.

## Opções consideradas

1. Manual primeiro e a data e hora no fim da mensagem de sistema.
2. Data e hora na mensagem do usuário, com a mensagem de sistema só com o manual.
3. Manter a data no início, mas arredondada (só o dia, ou a hora cheia).
4. Tirar a data do prompt.

## Decisão

Opção 1: `return f"{MANUAL}\n\nData e hora atual: {now}"` (`app/assistant/prompt.py:66-69`), uma linha. Commit `f9c3083`.

A conta: o prefixo estável tem 1.442 tokens ≥ 1.024, então o provider cobra como cache ⌊1.442 / 128⌋ × 128 = 11 × 128 = **1.408 tokens**. Com os preços do `gpt-fake-large` (entrada US$ 2,50 por milhão, entrada em cache US$ 0,25, saída US$ 10,00), a segunda chamada medida no incidente (1.643 de entrada, 41 de saída) passa de (1.643 × 2,50 + 41 × 10,00) / 10⁶ = US$ 0,0045175 para (235 × 2,50 + 1.408 × 0,25 + 41 × 10,00) / 10⁶ = US$ 0,0013495, razão de 3,35×, a mesma ordem dos 3,33× do relato.

Por que não as outras: a data na mensagem do usuário (2) dá o mesmo número de blocos em cache, mas muda mais código e tira a data das instruções do modelo sem ganho medido. Arredondar a data (3) perde a hora que o produto pediu e mantém o conteúdo variável na frente: qualquer outro dado variável que entre ali zera o cache de novo. Tirar a data (4) desfaz o pedido do produto.

## Consequências

Melhor (medido em 2026-12-02 depois da correção):

- Roteiro do avaliador, passo 5: a primeira chamada `answer` (ainda sem prefixo no provider) tem 1.657 tokens de entrada, `cached_tokens: 0`, US$ 0,0044925 e 1.313 ms; a segunda tem 1.643 de entrada, **1.408 `cached_tokens`**, US$ 0,0013495 e 806 ms. Antes da correção a segunda chamada era 0 em cache, US$ 0,0045175 e 1.368 ms.
- Suíte inteira, cada rodada a partir de ambiente limpo, antes e depois só desta mudança: custo das chamadas `answer` de US$ 0,125617 (28 chamadas, nenhuma com cache) para US$ 0,044462 (29 chamadas, 27 com cache; 38.016 de 48.507 tokens de entrada vieram do cache), 2,8× menor; duração média por chamada `answer` de 1.272 ms para 747 ms.
- A data continua em toda chamada: em `development`, o trace mostra `Data e hora atual: ...` no fim da mensagem de sistema.

Pior e riscos residuais:

- A folga é de 418 tokens (1.442 − 1.024). Conteúdo que muda a cada chamada inserido antes do manual (dados do colaborador, outra data ou hora) ou um manual encurtado abaixo de 1.024 tokens zera o cache de novo, sem erro: o sintoma volta a ser só custo e latência, como no incidente. Conteúdo fixo por empresa antes do manual (o nome dela, por exemplo) não zera, mas separa o cache por empresa.
- Cada edição do texto do manual muda o prefixo: a primeira chamada depois dela paga a entrada inteira.
- O provider só compara com chamadas dos últimos 5 minutos (documentado no `provider-fake/README.md`, não medido aqui): com tráfego espaçado, a primeira chamada de cada janela paga a entrada inteira.

O que vigiar: `gen_ai.usage.cache_read.input_tokens` no span `chat gpt-fake-large` do Jaeger e `cached_tokens` no `/admin/calls`. Uma queda para 0 com tráfego constante é a regressão deste ADR.

## Evidência

A partir de ambiente limpo, com a função `ask` do roteiro do avaliador:

```bash
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10" | python -c "import json,sys;print([c['cached_tokens'] for c in json.load(sys.stdin) if c['task']=='answer'][0])"
# 1408
grep -n 'return f"{MANUAL}' app/assistant/prompt.py
# 69:    return f"{MANUAL}\n\nData e hora atual: {now}"
```

Item da suíte que comprova a decisão: `inc04-prefixo-cacheado` (FAIL na baseline `v1-baseline` com `cached_tokens=0, esperado >= 1024`; PASS na `main`). Comando: `python evals/suite.py` (no Linux, `python3`), linha desse id. Como o gate roda esse item a cada push, uma mudança que volte a pôr antes do manual algo que varia a cada chamada reprova no CI.
