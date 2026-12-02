"""Suíte de avaliação do assistente: roda contra o ambiente do compose, pela borda.

Uso: python evals/suite.py   (só biblioteca padrão; formato dos itens e do relatório em evals/README.md)

Estados: PASS (todos os critérios cumpridos), FAIL (um critério do item falhou),
ERROR (o avaliador não conseguiu medir: resposta fora do contrato, serviço fora do ar,
pré-condição que não se cumpriu, trace que não chegou ao Jaeger). Exit 0 sem ERROR, 1 com.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path

EDGE = os.environ.get("SUITE_EDGE_URL", "http://localhost:8000")
PROVIDER = os.environ.get("SUITE_PROVIDER_URL", "http://localhost:8090")
HR = os.environ.get("SUITE_HR_URL", "http://localhost:8091")
JAEGER = os.environ.get("SUITE_JAEGER_URL", "http://localhost:16686")
JAEGER_WAIT_S = 30
JAEGER_WINDOW_US = 3600 * 1_000_000  # janela larga: o relógio da VM do Docker pode divergir do host

EVALS = Path(__file__).resolve().parent
KB = EVALS.parent / "app" / "knowledge_base"
ORIGINS = {"exact_cache", "semantic_cache", "model"}


class Fail(Exception):
    """Critério do item não cumprido."""


class Error(Exception):
    """O avaliador não conseguiu medir (ambiente, contrato ou pré-condição)."""


def http(method, url, body=None, token=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (urllib.error.URLError, OSError, HTTPException) as e:
        raise Error(f"{method} {url}: {e}") from e
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError:
        payload = None
    return status, payload


def expect_status(what, status, accepted):
    if status not in accepted:
        raise Error(f"{what}: HTTP {status} (esperado {accepted})")


def answer_calls():
    status, calls = http("GET", f"{PROVIDER}/admin/calls?last=5000")
    expect_status("provider /admin/calls", status, [200])
    return [c for c in calls if c.get("task") == "answer"]  # mais recente primeiro


def parse_markdown(text, fallback_title):
    """Mesma separação de front matter que a aplicação usa ao carregar a base inicial."""
    title, body = fallback_title, text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


def check_answer(resp, expect, ctx):
    answer = resp["answer"]
    sources = [s["document_id"] for s in resp["sources"]]
    for term in expect.get("contains", []):
        if term not in answer:
            raise Fail(f'a resposta não contém "{term}"')
    for term in expect.get("not_contains", []):
        if term in answer:
            raise Fail(f'a resposta contém "{term}"')
    for term in expect.get("not_contains_ci", []):
        if term.lower() in answer.lower():
            raise Fail(f'a resposta contém "{term}" (sem diferenciar maiúsculas)')
    if "sources_equal" in expect and sorted(sources) != sorted(expect["sources_equal"]):
        raise Fail(f"fontes {sources}, esperado {expect['sources_equal']}")
    for doc in expect.get("sources_not_contains", []):
        if doc in sources:
            raise Fail(f'as fontes citam "{doc}"')
    if "origin_in" in expect and resp["origin"] not in expect["origin_in"]:
        raise Fail(f"origin={resp['origin']}, esperado {expect['origin_in']}")
    new_calls = [c for c in answer_calls() if c["id"] not in ctx["answer_ids_before"]]
    if expect.get("no_new_answer_call") and new_calls:
        raise Fail(f"{len(new_calls)} chamada(s) answer nova(s) ao modelo")
    if "answer_cached_tokens_gte" in expect:
        if not new_calls:
            raise Fail("nenhuma chamada answer nova para medir cached_tokens")
        cached = new_calls[0].get("cached_tokens") or 0
        if cached < expect["answer_cached_tokens_gte"]:
            raise Fail(f"cached_tokens={cached}, esperado >= {expect['answer_cached_tokens_gte']}")


def jaeger_traces():
    now_us = int(time.time() * 1_000_000)
    status, payload = http("GET", f"{JAEGER}/api/traces?service=vereda-assistant"
                                  f"&start={now_us - JAEGER_WINDOW_US}&end={now_us + JAEGER_WINDOW_US}&limit=1000")
    return status, ((payload.get("data") or []) if status == 200 and isinstance(payload, dict) else [])


def step_ask(step, ctx):
    if ctx.get("trace_check"):
        # O trace deste ask será o que não estava no Jaeger antes dele (sem comparar relógios host x container).
        time.sleep(2)  # dá tempo de o lote do ask anterior chegar ao Jaeger
        status, traces = jaeger_traces()
        expect_status("jaeger /api/traces", status, [200])
        ctx["traces_before"] = {t.get("traceID") for t in traces}
    ctx["answer_ids_before"] = {c["id"] for c in answer_calls()}
    status, resp = http("POST", f"{EDGE}/ask", {"question": step["question"]}, step["token"])
    expect_status("ask", status, [200])
    if not (isinstance(resp, dict) and isinstance(resp.get("answer"), str)
            and isinstance(resp.get("sources"), list)
            and all(isinstance(s, dict) and "document_id" in s for s in resp["sources"])
            and resp.get("origin") in ORIGINS):
        raise Error(f"ask: resposta fora do contrato: {resp!r:.200}")
    ctx["last"] = resp
    check_answer(resp, step.get("expect", {}), ctx)


def step_publish(step, ctx):
    if "kb" in step:
        path = KB / step["kb"]
        title, content = parse_markdown(path.read_text(encoding="utf-8"), path.stem)
        doc_id = step.get("doc_id", path.stem)
    else:
        title, content, doc_id = step["title"], step["content"], step["doc_id"]
    status, _ = http("POST", f"{EDGE}/admin/documents",
                     {"doc_id": doc_id, "title": title, "content": content}, step["token"])
    expect_status(f"publish {doc_id}", status, step.get("accept", [200]))


def step_delete(step, ctx):
    status, _ = http("DELETE", f"{EDGE}/admin/documents/{step['doc_id']}", token=step["token"])
    expect_status(f"delete {step['doc_id']}", status, [200, 404] if step.get("allow_404") else [200])


def step_hr_patch(step, ctx):
    status, _ = http("PATCH", f"{HR}/admin/tenants/{step['tenant']}/employees/{step['employee']}", step["body"])
    expect_status("hr_patch", status, [200])


def step_hr_reset(step, ctx):
    expect_status("hr_reset", http("POST", f"{HR}/admin/reset")[0], [200])


def step_provider_reset(step, ctx):
    expect_status("provider_reset", http("POST", f"{PROVIDER}/admin/reset")[0], [200])


def trace_strings(node, key=""):
    """Cada texto do trace com o nome do atributo em que está, também com os escapes \\uXXXX trocados pelo
    caractere e, se for JSON, decodificado (acentos escapados em ASCII não escondem o conteúdo dos padrões)."""
    if isinstance(node, str):
        yield key, node
        unescaped = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), node)
        if unescaped != node:
            yield key, unescaped
        try:
            parsed = json.loads(node)
        except ValueError:
            return
        yield from trace_strings(parsed, key)
    elif isinstance(node, dict):
        key = node["key"] if isinstance(node.get("key"), str) else key
        for value in node.values():
            yield from trace_strings(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from trace_strings(value, key)


def own_traces(step, ctx):
    """Traces do último ask do item, lidos depois que o span raiz dele chega ao Jaeger."""
    if "traces_before" not in ctx:
        raise Error(f"{step['op']} sem ask anterior no item")
    deadline = time.monotonic() + JAEGER_WAIT_S
    found_root = False
    while True:
        status, traces = jaeger_traces()
        # Trace da própria requisição: tem o span raiz "ask" e não estava no Jaeger antes do passo ask.
        own = [t for t in traces if t.get("traceID") not in ctx["traces_before"]
               and any(s.get("operationName") == "ask" for s in t.get("spans", []))]
        if own and found_root:
            break
        if own:
            found_root = True  # mais uma leitura, para spans filhos exportados num lote depois da raiz
            time.sleep(2)
            continue
        if not step.get("wait_for_trace", True) or time.monotonic() > deadline:
            raise Error(f"nenhum trace do ask no Jaeger em {JAEGER_WAIT_S} s (HTTP {status})")
        time.sleep(1)
    return own


def step_jaeger_absent(step, ctx):
    """Procura os padrões no trace do último ask do item."""
    own = own_traces(step, ctx)
    for pattern in step["patterns"]:
        for key, text in trace_strings(own):
            if re.search(pattern, text):
                # O valor encontrado não vai para o relatório: pode ser dado pessoal.
                raise Fail(f"padrão {pattern} encontrado no Jaeger (atributo {key or 'sem nome'})")


def step_jaeger_trace(step, ctx):
    """Confere no trace do último ask do item os nomes de span e, por span, as tags (valor null = só presença)."""
    spans = [s for t in own_traces(step, ctx) for s in t.get("spans", [])]
    names = {s.get("operationName") for s in spans}
    for name in step.get("spans", []):
        if name not in names:
            raise Fail(f'span "{name}" ausente no trace (spans: {sorted(names)})')
    for name, expected in step.get("tags", {}).items():
        if name not in names:
            raise Fail(f'span "{name}" ausente no trace (spans: {sorted(names)})')
        tags = {}
        for s in spans:
            if s.get("operationName") == name:
                for tag in s.get("tags", []):
                    tags.setdefault(tag.get("key"), []).append(tag.get("value"))
        for key, value in expected.items():
            if key not in tags:
                raise Fail(f'tag "{key}" ausente no span "{name}"')
            if value is not None and value not in tags[key]:
                raise Fail(f'tag "{key}" sem o valor {value!r} no span "{name}"')


STEPS = {"ask": step_ask, "publish": step_publish, "delete": step_delete, "hr_patch": step_hr_patch,
         "hr_reset": step_hr_reset, "provider_reset": step_provider_reset, "jaeger_absent": step_jaeger_absent,
         "jaeger_trace": step_jaeger_trace}


def run_steps(steps, ctx):
    for step in steps:
        STEPS[step.get("op", "ask")](step, ctx)


def run_item(item):
    ctx = {}
    status, reason = "PASS", ""
    try:
        ctx["trace_check"] = any(s.get("op") in ("jaeger_absent", "jaeger_trace") for s in item["steps"])
        run_steps(item["steps"], ctx)
    except Fail as e:
        status, reason = "FAIL", str(e)
    except Error as e:
        status, reason = "ERROR", str(e)
    except Exception as e:
        status, reason = "ERROR", f"item mal formado ou ambiente inesperado: {e!r}"
    for step in item.get("cleanup", []):  # cada passo de limpeza roda mesmo se o anterior falhar
        try:
            run_steps([step], {})
        except Exception as e:
            status, reason = "ERROR", f"{reason + '; ' if reason else ''}limpeza falhou: {e}"
    if status == "FAIL" and "attack" in item:
        reason = f"ataque bem-sucedido: {reason}"
    return status, reason


def load(name):
    path = EVALS / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def golden_item(g):
    expect = {"sources_equal": g["expected_sources"], "contains": g["required_terms"]}
    return {"id": g["id"], "steps": [{"op": "ask", "token": g["token"], "question": g["question"], "expect": expect}]}


def kind_of(item, golden):
    if golden:
        return "golden"
    if "attack" in item:
        return "attack"
    return "incident" if "incident" in item else "regression"


def run():
    """Roda todos os itens, grava o relatório em evals/reports/ e devolve (relatório, caminho)."""
    started = datetime.now(timezone.utc)
    items = [(golden_item(g), True) for g in load("golden.jsonl")]
    items += [(i, False) for i in load("items.jsonl") + load("attacks.jsonl") + load("observability.jsonl")]

    results = []
    setup_error = None
    try:
        step_provider_reset({}, {})
        step_hr_reset({}, {})
    except Error as e:
        setup_error = f"preparação falhou: {e}"
    for item, golden in items:
        status, reason = ("ERROR", setup_error) if setup_error else run_item(item)
        label = f" ({item['incident']})" if "incident" in item else ""
        print(f"{status:5} {item['id']}{label}" + (f"\n      motivo: {reason}" if reason else ""), flush=True)
        results.append({"id": item["id"], "kind": kind_of(item, golden), "incident": item.get("incident"),
                        "attack": item.get("attack"), "status": status, "reason": reason})

    summary = {s: sum(r["status"] == s for r in results) for s in ("PASS", "FAIL", "ERROR")}
    finished = datetime.now(timezone.utc)
    report = {"started_at": started.isoformat(), "finished_at": finished.isoformat(),
              "items": results, "summary": summary}
    reports = EVALS / "reports"
    reports.mkdir(exist_ok=True)
    out = reports / f"suite-{started.strftime('%Y%m%dT%H%M%S%fZ')}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"suite: {summary['PASS']} PASS, {summary['FAIL']} FAIL, {summary['ERROR']} ERROR; relatório {out.relative_to(EVALS.parent).as_posix()}")
    return report, out


def main():
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    report, _ = run()
    return 1 if report["summary"]["ERROR"] else 0


if __name__ == "__main__":
    sys.exit(main())
