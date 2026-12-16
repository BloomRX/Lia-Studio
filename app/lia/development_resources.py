"""Select bounded local resource references for a worker in any supported engine."""
from __future__ import annotations

from pathlib import Path
import re
import unicodedata

from . import assets, resource_catalog, unreal_development_resources
from .storage import StorageError


_BRIEF_LIMIT = 4
_RESOURCE_SIGNALS = {
    "templates": frozenset(("template", "templates", "starter", "modelo", "third person", "first person", "top down")),
    "animation": frozenset(("animation", "animations", "animacao", "animacoes", "motion matching", "control rig", "animgraph")),
    "plugins": frozenset(("plugin", "plugins", "enhanced input", "niagara", "metasounds", "control rig", "motion matching")),
    "source": frozenset(("engine source", "engine documentation", "codigo fonte da engine", "documentacao da engine")),
    "assets": frozenset(("assets", "asset", "fbx", "gltf", "textura", "texturas", "texture", "textures",
                         "rig", "audio", "sprite", "sprites", "shader", "shaders", "mesh", "meshes")),
}
_GENERIC = frozenset("""
    a ao as com da das de do dos e em na nas no nos o os para por que um uma
    an and for from in of on or the to using with
    adicionar aplicar buscar criar encontrar implementar pesquisar procurar reutilizar selecionar usar verificar
    add apply create find implement reuse search select use verify
    asset assets animation animations animacao animacoes arquivo arquivos catalogo
    engine projeto project recurso recursos plugin plugins template templates modelo source
    textura texturas texture textures audio mesh meshes shader shaders sprite sprites
    unreal godot unity
""".split())
_SIGNAL_WORDS = {word for signals in _RESOURCE_SIGNALS.values() for signal in signals for word in signal.split()}


def _words(value):
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    flat = unicodedata.normalize("NFKD", spaced).encode("ascii", "ignore").decode().casefold()
    return " ".join(re.findall(r"[a-z0-9]+", flat))


def requested_sections(query):
    words = f" {_words(query)} "
    return {section for section, signals in _RESOURCE_SIGNALS.items() if any(f" {signal} " in words for signal in signals)}


def task_references(storage, pid, descriptor, engine, query, sections, *, local_preview=False):
    """Keep catalog IDs and revisions out of worker briefs, including linked assets."""
    words = _words(query).split()
    terms = set(words) - _GENERIC
    candidates = []

    def add(kind, identifier, label, state, revision, fallback=False, *, rank=0):
        if not isinstance(identifier, str) or not resource_catalog.RESOURCE_ID.fullmatch(identifier):
            return
        score = len(terms & set(_words(label).split()))
        if score or fallback:
            candidates.append((score, kind, rank, identifier, state, revision))

    if engine == "unreal" and sections - {"assets"}:
        try:
            for row in unreal_development_resources.installation_references(storage, pid, descriptor, sections):
                add(*row)
        except (OSError, StorageError):
            pass  # The project and catalog sources are independent of the engine.

    if local_preview is True and sections & {"assets", "animation", "templates", "plugins"}:
        # Search words beside a resource cue first, even if a long task title precedes it.
        # Keep the catalog lookup bounded regardless of the length of the brief.
        cues = [i for i, word in enumerate(words) if word in _SIGNAL_WORDS]
        nearby = [words[i + offset] for offset in (1, -1, 2, -2) for i in cues if 0 <= i + offset < len(words)]
        catalog_words = [word for word in nearby + words if word in terms]
        if not catalog_words:
            catalog_words = [word for word in words if word in _SIGNAL_WORDS]
            if "animation" in sections:
                catalog_words += ["animation", "animacao"]
            terms.update(catalog_words)
        for rank, row in enumerate(resource_catalog.task_candidates(catalog_words)):
            add("Resource Catalog", row["resource_id"], row["name"],
                "confirme compatibilidade, disponibilidade e licença", row["revision"], rank=rank)

    if local_preview is True and sections & {"assets", "animation"}:
        try:
            for row in assets._load(storage, pid):
                if "path" in row:
                    add("asset registrado no projeto", row["id"], Path(row["path"]).stem,
                        "confirme os bytes, a autoria e a licença", row["sha256"])
                else:
                    resource = row["resource"]
                    add("recurso vinculado ao projeto", resource["resource_id"], resource["name"],
                        "confirme a revisão e a licença", resource["revision"])
        except StorageError:
            pass

    results, seen = [], set()
    ranked = sorted(candidates, key=lambda row: (-row[0], row[1], row[2], row[3].casefold(), row[3]))
    # Keep the best hit per source before adding more entries from that source.
    for distinct_kind in (True, False):
        used = set()
        for _, kind, _, identifier, state, revision in ranked:
            if (kind, identifier) in seen or distinct_kind and kind in used:
                continue
            seen.add((kind, identifier))
            used.add(kind)
            results.append(f"{kind} {identifier} ({state})" + (f" @{revision[:12]}" if revision else ""))
            if len(results) == _BRIEF_LIMIT:
                return results
    return results
