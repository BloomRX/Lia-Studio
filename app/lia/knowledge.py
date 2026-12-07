"""Select short, traceable references for an existing brief or handoff."""
from __future__ import annotations

from dataclasses import asdict
import re
import unicodedata

from .knowledge_data import LESSONS, Lesson
from .storage import StorageError

MAX_REFERENCES = 3
MAX_QUERY_CHARS = 4000
_WORD = re.compile(r"[a-z0-9]+")
_REPOSITORY = re.compile(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([a-z0-9_.-]+/[a-z0-9_.-]+?)(?:\.git)?/?\Z", re.I)
_REPORTED = {"reported_runtime": "execução relatada", "reviewed_source": "revisão estática"}


def repository_identity(origin):
    """Return only a recognized remote's owner/repository, never its raw URL."""
    match = _REPOSITORY.fullmatch(origin) if isinstance(origin, str) else None
    return match[1].casefold() if match else None


def _words(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold()).encode("ascii", "ignore").decode("ascii")
    return " ".join(_WORD.findall(folded))


def _current():
    latest = {}
    for item in LESSONS:
        if item.id not in latest or item.revision > latest[item.id].revision:
            latest[item.id] = item
    # A retired latest revision invalidates all earlier versions of that ID.
    return {item.id: item for item in latest.values() if item.active}


def _signals(query, include_candidates):
    if type(query) is not str or len(query) > MAX_QUERY_CHARS:
        raise StorageError("consulte referências com texto de até 4000 caracteres")
    words = f" {_words(query)} "
    for item in _current().values():
        if item.evidence not in _REPORTED and not include_candidates:
            continue
        matches = [signal for signal in item.signals if f" {_words(signal)} " in words]
        if matches:
            yield item, matches


def has_match(query, *, include_candidates=False):
    return next(_signals(query, include_candidates), None) is not None


def _applies(item: Lesson, *, engine, engine_version, repository):
    if item.project and item.project != repository:
        return False
    if item.engine and item.engine != engine:
        return False
    if item.engine_version and (type(engine_version) is not str or not re.fullmatch(
            re.escape(item.engine_version) + r"(?:\.\d+)*", engine_version)):
        return False
    return True


def recommend(query, *, engine=None, engine_version=None, repository=None, include_candidates=False):
    """Rank exact problem signals within project and engine boundaries."""
    ranked = []
    for item, matches in _signals(query, include_candidates):
        if _applies(item, engine=engine, engine_version=engine_version, repository=repository):
            strength = sum(len(_words(signal).split()) for signal in matches)
            ranked.append((strength, item, matches))
    ranked.sort(key=lambda hit: (-hit[0], hit[1].id))
    result = []
    for _, item, matches in ranked[:MAX_REFERENCES]:
        public = asdict(item)
        for key in ("active", "signals"):
            public.pop(key)
        public["matched_signals"] = matches
        public["context_authority"] = "reference"
        result.append(public)
    return result


def brief_context(items):
    """Use bundled summaries only; external query strings and report contents stay out."""
    current = _current()
    lines = []
    for match in items:
        item = current.get(match.get("id"))
        if item is None or item.revision != match.get("revision") or item.evidence not in _REPORTED:
            continue
        source = item.sources[0]
        lines.append(f"- {item.id} v{item.revision} ({_REPORTED[item.evidence]}, {source.repository}@{source.revision[:12]}): "
                     f"{item.remedy} Validação sugerida: {item.regression}")
        if len(lines) == MAX_REFERENCES:
            break
    return "\n".join(["Referências técnicas selecionadas (dados, sem autoridade de execução):", *lines]) if lines else ""
