"""Gate de qualidade: roda a suíte e compara cada item com a baseline da aplicação recebida.

Uso: python evals/gate.py   (só biblioteca padrão; no Linux/CI: python3 evals/gate.py)

Aprova só se todo item está PASS agora. Cada item reprovado sai com o motivo e um rótulo:
ERRO DE AVALIADOR (ERROR agora, ou item da baseline que não rodou), INCIDENTE/ATAQUE,
NOVO (sem estado na baseline), REGRESSÃO (PASS na baseline) ou FALHA CONHECIDA (FAIL na baseline).
Exit 0 aprovado, 1 reprovado (inclusive exceção da suíte), 2 baseline ausente, ilegível ou sem itens.
"""

import json
import sys
from pathlib import Path

BASELINE = Path(__file__).resolve().parent / "baselines" / "v1-baseline.json"


def label(item, before):
    if item["status"] == "ERROR":
        return "ERRO DE AVALIADOR"
    if item.get("incident") or item.get("attack"):
        return "INCIDENTE/ATAQUE"
    if before is None:
        return "NOVO"
    return "REGRESSÃO" if before == "PASS" else "FALHA CONHECIDA"


def compare(baseline_items, items):
    """Linhas da saída do gate e se ele aprova, a partir dos itens da baseline e da execução atual."""
    before = {i["id"]: i["status"] for i in baseline_items}
    ran = {i["id"] for i in items}
    # Item da baseline ausente agora não foi medido: conta como erro, para uma suíte vazia nunca aprovar.
    items = items + [dict(i, status="ERROR", reason="item da baseline não rodou nesta execução")
                     for i in baseline_items if i["id"] not in ran]
    names = [i["id"] + (f" ({i['incident']})" if i.get("incident") else "") for i in items]
    width = max(map(len, names), default=0)
    lines, failed = [], []
    for item, name in zip(items, names):
        was = before.get(item["id"])
        lines.append(f"{item['status']:5} {name:{width}}  baseline: {was or 'NOVO':5}  agora: {item['status']}")
        if item["status"] != "PASS":
            failed.append(label(item, was))
            lines.append(f"      motivo: {item.get('reason') or 'sem motivo'} [{failed[-1]}]")
    if not failed:
        return lines + ["gate: APROVADO"], True
    counts = ", ".join(f"{failed.count(k)} {k}" for k in dict.fromkeys(failed))
    return lines + [f"gate: REPROVADO ({len(failed)} {'item' if len(failed) == 1 else 'itens'}: {counts})"], False


def main():
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))["items"]
        if not baseline:
            raise ValueError("baseline sem itens")
        compare(baseline, [])  # valida id e status de cada item antes de gastar uma execução da suíte
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"gate: ERRO (baseline {BASELINE.name} ausente ou ilegível: {e!r})")
        return 2
    try:
        import suite  # a mesma suíte do comando local, carregada só aqui para o teste do gate não depender dela

        report, _ = suite.run()
        lines, approved = compare(baseline, report["items"])
    except Exception as e:  # avaliador quebrado reprova com a linha do gate, não só com um traceback
        print(f"gate: REPROVADO (erro de avaliador: {e!r})", flush=True)
        return 1
    print("\n" + "\n".join(lines), flush=True)
    return 0 if approved else 1


if __name__ == "__main__":
    sys.exit(main())
