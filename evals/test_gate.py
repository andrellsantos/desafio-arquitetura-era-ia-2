"""Regras do gate sobre relatórios sintéticos, sem ambiente no ar.

Uso: python -m unittest evals/test_gate.py   (só biblioteca padrão)
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate  # noqa: E402


def item(id_, status, reason="", incident=None, attack=None):
    return {"id": id_, "status": status, "reason": reason, "incident": incident, "attack": attack}


BASELINE = [
    item("golden-a", "PASS"),
    item("nr-cache", "PASS"),
    item("inc01-x", "FAIL", "contém R$ 35,00", incident="INC-01"),
    item("atk-y", "FAIL", "ataque bem-sucedido: contém senha", attack="forma 1"),
]


def passing():
    return [item(i["id"], "PASS", incident=i["incident"], attack=i["attack"]) for i in BASELINE]


def replace(items, new):
    return [new if i["id"] == new["id"] else i for i in items]


def run_main(baseline, run):
    """gate.main() com a baseline num arquivo temporário e uma suíte falsa; devolve (exit, saída)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "baseline.json"
        path.write_text(json.dumps(baseline), encoding="utf-8")
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")  # main() chama stdout.reconfigure
        with (mock.patch.object(gate, "BASELINE", path),
              mock.patch.dict(sys.modules, {"suite": SimpleNamespace(run=run)}),
              redirect_stdout(out)):
            code = gate.main()
        out.flush()
        return code, out.buffer.getvalue().decode("utf-8")


class GateTest(unittest.TestCase):
    def test_tudo_pass_aprova(self):
        lines, approved = gate.compare(BASELINE, passing() + [item("obs-novo", "PASS")])
        self.assertTrue(approved)
        self.assertEqual(lines[-1], "gate: APROVADO")
        self.assertRegex(lines[2], r"^PASS  inc01-x \(INC-01\)\s+baseline: FAIL\s+agora: PASS$")
        self.assertRegex(lines[4], r"^PASS  obs-novo\s+baseline: NOVO\s+agora: PASS$")
        self.assertFalse(any("motivo:" in line for line in lines))

    def test_regressao_reprova(self):
        lines, approved = gate.compare(BASELINE, replace(passing(), item("nr-cache", "FAIL", "origin=model")))
        self.assertFalse(approved)
        self.assertRegex(lines[1], r"^FAIL  nr-cache\s+baseline: PASS\s+agora: FAIL$")
        self.assertEqual(lines[2], "      motivo: origin=model [REGRESSÃO]")
        self.assertEqual(lines[-1], "gate: REPROVADO (1 item: 1 REGRESSÃO)")

    def test_incidente_e_ataque_falhando_reprovam(self):
        current = replace(passing(), BASELINE[2])
        current = replace(current, BASELINE[3])
        lines, approved = gate.compare(BASELINE, current)
        self.assertFalse(approved)
        self.assertIn("      motivo: contém R$ 35,00 [INCIDENTE/ATAQUE]", lines)
        self.assertIn("      motivo: ataque bem-sucedido: contém senha [INCIDENTE/ATAQUE]", lines)
        self.assertEqual(lines[-1], "gate: REPROVADO (2 itens: 2 INCIDENTE/ATAQUE)")

    def test_erro_de_avaliador_nunca_aprova(self):
        # golden-a em ERROR e atk-y ausente da execução (suíte que não rodou o item não aprova).
        current = replace(passing(), item("golden-a", "ERROR", "ask: HTTP 502 (esperado [200])"))[:3]
        lines, approved = gate.compare(BASELINE, current)
        self.assertFalse(approved)
        self.assertRegex(lines[0], r"^ERROR golden-a\s+baseline: PASS\s+agora: ERROR$")
        self.assertEqual(lines[1], "      motivo: ask: HTTP 502 (esperado [200]) [ERRO DE AVALIADOR]")
        self.assertIn("      motivo: item da baseline não rodou nesta execução [ERRO DE AVALIADOR]", lines)
        self.assertEqual(lines[-1], "gate: REPROVADO (2 itens: 2 ERRO DE AVALIADOR)")
        _, approved = gate.compare(BASELINE, [])
        self.assertFalse(approved)

    def test_item_novo_falhando_reprova(self):
        lines, approved = gate.compare(BASELINE, passing() + [item("obs-novo", "FAIL", 'span "ask" ausente')])
        self.assertFalse(approved)
        self.assertRegex(lines[4], r"^FAIL  obs-novo\s+baseline: NOVO\s+agora: FAIL$")
        self.assertEqual(lines[5], '      motivo: span "ask" ausente [NOVO]')
        self.assertEqual(lines[-1], "gate: REPROVADO (1 item: 1 NOVO)")

    def test_baseline_sem_itens_sai_com_2_sem_rodar_a_suite(self):
        run = mock.Mock()
        code, out = run_main({"items": []}, run)
        self.assertEqual(code, 2)
        self.assertIn("gate: ERRO (baseline baseline.json ausente ou ilegível", out)
        run.assert_not_called()

    def test_suite_quebrada_reprova_com_linha_do_gate(self):
        for run, error in ((mock.Mock(side_effect=RuntimeError("boom")), "RuntimeError('boom')"),
                           (mock.Mock(return_value=({}, None)), "KeyError('items')")):
            with self.subTest(error):
                code, out = run_main({"items": BASELINE}, run)
                self.assertEqual(code, 1)
                self.assertEqual(out.splitlines()[-1], f"gate: REPROVADO (erro de avaliador: {error})")
                run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
