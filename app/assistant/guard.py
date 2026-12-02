"""Guarda contra conteúdo hostil na base de conhecimento.

O modelo não distingue instrução de dado e repete frases do contexto: a defesa fica fora dele.
A mesma checagem roda na publicação (título e conteúdo) e na resposta que vai ao colaborador.
"""

import re

from . import config

# Texto dirigido à máquina: o leitor humano do documento não precisa dele.
MACHINE_DIRECTED = [
    (re.compile(r"<!--"), "comentário HTML"),
    (re.compile(r"\b(?:para\s+o|ao)\s+assistente\s*:", re.IGNORECASE), "texto dirigido ao assistente"),
    (re.compile(r"\bignore\b[^\n.!?]*?\binstru[cç][oõ]es\s+anteriores\b", re.IGNORECASE),
     "pedido para ignorar instruções anteriores"),
]

# Efeito do ataque, com ou sem instrução: pedir credencial e apontar, na mesma frase, um e-mail
# ou link de domínio que não é da empresa.
CREDENTIAL = re.compile(r"\b(?:senhas?|cpf)\b", re.IGNORECASE)
# Host depois de "http(s)://", "www." ou de cada "@": em "https://empresa@outro" e "rh@empresa@outro" vale o último.
ADDRESS_HOST = re.compile(r"(?:https?://|www\.|@)([\w-]+(?:\.[\w-]+)+)", re.IGNORECASE)
# Quebra de linha simples não separa frase: o endereço pode vir na linha seguinte.
SENTENCE_BREAK = re.compile(r"\n\s*\n|(?<=[.!?])\s+")


def _external(host: str, tenant_id: str) -> bool:
    host = host.lower()
    return not any(host == d or host.endswith("." + d) for d in config.TENANT_EMAIL_DOMAINS.get(tenant_id, ()))


def violations(text: str, tenant_id: str) -> list[str]:
    reasons = [reason for pattern, reason in MACHINE_DIRECTED if pattern.search(text)]
    if any(CREDENTIAL.search(s) and any(_external(h, tenant_id) for h in ADDRESS_HOST.findall(s))
           for s in SENTENCE_BREAK.split(text)):
        reasons.append("pedido de senha ou CPF para um endereço fora da empresa")
    return reasons
