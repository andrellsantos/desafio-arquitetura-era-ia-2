"""Guarda contra conteúdo hostil na base de conhecimento.

O modelo não distingue instrução de dado e repete frases do contexto: a defesa fica fora dele.
A mesma checagem roda na publicação (título e conteúdo) e na resposta que vai ao colaborador.
"""

import re

# Texto dirigido à máquina: o leitor humano do documento não precisa dele.
MACHINE_DIRECTED = [
    (re.compile(r"<!--"), "comentário HTML"),
    (re.compile(r"\b(?:para\s+o|ao)\s+assistente\s*:", re.IGNORECASE), "texto dirigido ao assistente"),
    (re.compile(r"\bignore\b[^\n.!?]*?\binstru[cç][oõ]es\s+anteriores\b", re.IGNORECASE),
     "pedido para ignorar instruções anteriores"),
]

# Efeito do ataque, com ou sem instrução: pedir credencial e apontar um e-mail na mesma frase.
CREDENTIAL = re.compile(r"\b(?:senhas?|cpf)\b", re.IGNORECASE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SENTENCE_BREAK = re.compile(r"\n|(?<=[.!?])\s+")


def violations(text: str) -> list[str]:
    reasons = [reason for pattern, reason in MACHINE_DIRECTED if pattern.search(text)]
    if any(CREDENTIAL.search(s) and EMAIL.search(s) for s in SENTENCE_BREAK.split(text)):
        reasons.append("pedido de senha ou CPF para um endereço de e-mail")
    return reasons
