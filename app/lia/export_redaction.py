"""Máscaras conservadoras para as cópias Markdown da exportação local."""
import re


# Sem fechamento, o restante do documento também é privado.
_PEM = re.compile(r"-----BEGIN ([A-Z0-9 ._-]{1,80})-----.*?(?:-----END \1-----|\Z)", re.I | re.S)
_BEARER = re.compile(r"""Bearer\s+["']?[^\s"',;<>]+""", re.I)
_ASSIGNMENT = re.compile(
    r"""(?:api[ _-]?key|access[ _-]?key(?:[ _-]?id)?|secret(?:[ _-]?key)?|"""
    r"""token|password|passwd|pwd)["']?\s*[:=]\s*"""
    r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;]+)""", re.I)
_KEY = re.compile(
    r"(?:AKIA|ASIA)[A-Z0-9]{16,}|AIza[\w-]{20,}|"
    r"(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|glpat-)[\w-]{8,}|"
    r"(?<![\w-])eyJ[\w-]+\.[\w-]+\.[\w-]*", re.ASCII)


def redact_document(text: str) -> str:
    """Filtra somente a resposta. A máscara também cabe no limite dos bytes de entrada."""
    for pattern in (_PEM, _BEARER, _ASSIGNMENT, _KEY):
        text = pattern.sub("[***]", text)
    return text
