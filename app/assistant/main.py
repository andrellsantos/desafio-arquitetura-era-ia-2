import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, config, db, guard, hr, knowledge, llm, retrieval, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

NOT_FOUND = "Não encontrei essa informação nos documentos da sua empresa."


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question

    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")

        # Resposta pessoal depende do colaborador e do estado atual do RH: não lê nem grava cache.
        personal = bool(x_employee_id) and hr.is_personal(question)
        with telemetry.tracer.start_as_current_span("cache.exact") as exact_span:
            if personal:
                exact_span.set_attribute("app.cache.bypass", "personal")
                cached = None
            else:
                cached = cache.get_exact(tenant_id, question)
        # Resposta gravada no cache antes da guarda de saída também passa por ela: violação vira falta.
        if cached is not None and not guard.violations(cached["answer"], tenant_id):
            span.set_attribute("app.origin", "exact_cache")
            return {**cached, "origin": "exact_cache"}

        embedding = llm.embed([question])[0]
        if not personal:
            with telemetry.tracer.start_as_current_span("cache.semantic"):
                semantic = cache.get_semantic(tenant_id, embedding)
            if semantic is not None and not guard.violations(semantic[0]["answer"], tenant_id):
                response, similarity = semantic
                span.set_attribute("app.origin", "semantic_cache")
                span.set_attribute("app.semantic_similarity", similarity)
                return {**response, "origin": "semantic_cache"}

        employee = None
        if personal:
            employee = hr.get_employee(tenant_id, x_employee_id)
        else:
            epoch = cache.current_epoch(tenant_id)
        with telemetry.tracer.start_as_current_span("retrieval.search"):
            chunks = retrieval.search(tenant_id, embedding)
        messages = build_messages(tenant_id, question, chunks, employee)
        with telemetry.tracer.start_as_current_span(f"chat {config.CHAT_MODEL}") as chat_span:
            chat_span.set_attribute("gen_ai.operation.name", "chat")
            chat_span.set_attribute("gen_ai.request.model", config.CHAT_MODEL)
            if config.CAPTURE_CONTENT:
                # ensure_ascii=False: com o acento escapado, a redação de "Salário" no Collector não casa.
                chat_span.set_attribute("gen_ai.input.messages", json.dumps(messages, ensure_ascii=False))
            text, usage = llm.chat(messages)
            chat_span.set_attribute("gen_ai.usage.input_tokens", usage.get("prompt_tokens", 0))
            chat_span.set_attribute("gen_ai.usage.output_tokens", usage.get("completion_tokens", 0))
            chat_span.set_attribute("gen_ai.usage.cache_read.input_tokens",
                                    (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        answer, cited = parse_model_output(text)
        blocked = guard.violations(answer, tenant_id)
        if blocked:
            # O que escapou da publicação não chega ao colaborador, nem como aviso.
            span.set_attribute("app.guard.output", blocked)
            answer, cited = NOT_FOUND, []

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        if not personal:
            cache.put_exact(tenant_id, question, response, epoch)
            cache.put_semantic(tenant_id, question, embedding, response, epoch)

        span.set_attribute("app.origin", "model")
        span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
        return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    reasons = guard.violations(body.title + "\n\n" + body.content, tenant_id)
    if reasons:
        raise HTTPException(status_code=422, detail=reasons)
    knowledge.upsert_document(tenant_id, body.doc_id, body.title, body.content)
    return {"doc_id": body.doc_id, "reindex": knowledge.reindex(tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id)}
