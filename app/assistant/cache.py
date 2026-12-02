"""Cache de respostas por empresa: exato (chave pela empresa e pela pergunta) e semântico (pgvector)."""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


def exact_key(tenant_id: str, question: str) -> str:
    return hashlib.sha256(f"{tenant_id}\n{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s",
                           (exact_key(tenant_id, question),)).fetchone()
    return row[0] if row else None


def current_epoch(tenant_id: str) -> int:
    """Lida antes do retrieval e devolvida aos put_*: se a base da empresa mudar no meio, nada é gravado."""
    with db.connect() as conn:
        conn.execute("INSERT INTO cache_epoch (tenant_id) VALUES (%s) ON CONFLICT DO NOTHING", (tenant_id,))
        return conn.execute("SELECT epoch FROM cache_epoch WHERE tenant_id = %s", (tenant_id,)).fetchone()[0]


# FOR SHARE espera uma invalidação em curso terminar e então compara com a época nova.
SAME_EPOCH = "WHERE (SELECT epoch FROM cache_epoch WHERE tenant_id = %s FOR SHARE) = %s"


def put_exact(tenant_id: str, question: str, response: dict, epoch: int) -> None:
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO answer_cache (cache_key, tenant_id, question, response) SELECT %s, %s, %s, %s "
            f"{SAME_EPOCH} ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = NOW()",
            (exact_key(tenant_id, question), tenant_id, question, Jsonb(response), tenant_id, epoch),
        )


def get_semantic(tenant_id: str, embedding: list[float]) -> tuple[dict, float] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE tenant_id = %s ORDER BY embedding <=> %s::vector LIMIT 1",
            (db.vector_literal(embedding), tenant_id, db.vector_literal(embedding)),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, question: str, embedding: list[float], response: dict, epoch: int) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO semantic_cache (tenant_id, question, embedding, response) "
                     f"SELECT %s, %s, %s::vector, %s {SAME_EPOCH}",
                     (tenant_id, question, db.vector_literal(embedding), Jsonb(response), tenant_id, epoch))


def invalidate_tenant(tenant_id: str) -> None:
    """Apaga as respostas guardadas da empresa (exato e semântico); as de outras empresas ficam.
    Sobe a época na mesma transação, para que um /ask já em andamento não grave resposta velha depois."""
    with db.connect() as conn, conn.transaction():
        conn.execute("INSERT INTO cache_epoch (tenant_id, epoch) VALUES (%s, 1) "
                     "ON CONFLICT (tenant_id) DO UPDATE SET epoch = cache_epoch.epoch + 1", (tenant_id,))
        conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s", (tenant_id,))
        conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s", (tenant_id,))
