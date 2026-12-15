"""Biblioteca global: Skills materializadas pelo Hub e Skills locais do Dev.

Skills são instruções reutilizáveis, não runtimes; salvar não executa Agent nem
altera projeto. A biblioteca do Dev fica separada de cada pasta de projeto.
"""
from __future__ import annotations

import hashlib
import re
import stat
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from .storage import Storage, StorageError
from . import hub_skills

SKILLS_DIR = hub_skills.SKILLS_DIR  # compatibilidade para inspeção; verificação em hub_skills
SKILL_ID = re.compile(r"^lia-[a-z0-9-]+$")
USER_ID = re.compile(r"^lia-user-[0-9a-f]{12}$")
MAX_CONTENT_BYTES = 64 * 1024


def _revision(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _description(text: str) -> str:
    """Resumo de frontmatter para escolha da Skill; nunca interpreta YAML/execução."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return ""
    for index, line in enumerate(lines[1:], 1):
        if line == "---":
            break
        if not line.startswith("description:"):
            continue
        value = line.partition(":")[2].strip()
        if value in (">", "|-", "|", ">-"):
            fragments = []
            for child in lines[index + 1:]:
                if not child.startswith((" ", "\t")):
                    break
                fragments.append(child.strip())
            value = " ".join(fragments)
        return " ".join(value.strip('"\' ').split())[:240]
    return ""


def _user_bytes(path: Path, *, metadata=False) -> bytes:
    try:
        info = hub_skills.local_stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise StorageError("Skill indisponível; revise os arquivos")
        if info.st_size > MAX_CONTENT_BYTES:
            raise StorageError("Skill excede 64 KB; revise o arquivo")
        with path.open("rb") as stream:
            return stream.read(8192 if metadata else MAX_CONTENT_BYTES + 1)
    except OSError as exc:
        raise StorageError("Skill ilegível; revise o arquivo") from exc


def _summary(skill_id: str, text: str, origin: str) -> Dict[str, str]:
    title = next((line[2:].strip() for line in text.splitlines()
                  if line.startswith("# ") and line[2:].strip()), skill_id)
    return {"id": skill_id, "title": title, "description": _description(text), "origin": origin}


def _entry(skill_id: str, data: bytes, origin: str) -> Dict[str, str]:
    if len(data) > MAX_CONTENT_BYTES:
        raise StorageError("Skill excede 64 KB; revise o arquivo")
    try:
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeError as exc:
        raise StorageError("Skill ilegível; revise o arquivo") from exc
    if origin == "user":
        _validate_content(text)
    return {**_summary(skill_id, text, origin), "content": text, "revision": _revision(text)}


def _metadata(skill_id: str, data: bytes, origin: str) -> Dict[str, str]:
    if len(data) > MAX_CONTENT_BYTES:
        raise StorageError("Skill excede 64 KB; revise o arquivo")
    return _summary(skill_id, data[:8192].decode("utf-8", errors="ignore"), origin)


def _directory(path: Path) -> Path:
    try:
        if not stat.S_ISDIR(hub_skills.local_stat(path).st_mode):
            raise StorageError("pasta de Skills inválida; revise os arquivos")
    except FileNotFoundError:
        pass  # A criação explícita ainda pode abrir esta pasta.
    except OSError as exc:
        raise StorageError("pasta de Skills inválida; revise os arquivos") from exc
    return path


def _user_root(storage: Storage) -> Path:
    return _directory(storage.projects_dir / "_skills")


def _user_path(storage: Storage, skill_id: str) -> Path:
    if not USER_ID.fullmatch(skill_id):
        raise StorageError("ID de Skill do usuário inválido")
    return _directory(_user_root(storage) / skill_id) / "SKILL.md"


def list_skills(storage: Optional[Storage] = None) -> List[Dict[str, str]]:
    items = [_metadata(skill_id, data, "hub") for skill_id, data in hub_skills.verified_catalog()]
    if storage is not None:
        root = _user_root(storage)
        if root.is_dir():
            for folder in sorted(root.iterdir()):
                if not USER_ID.fullmatch(folder.name):
                    continue
                data = _user_bytes(_user_path(storage, folder.name), metadata=True)
                items.append(_metadata(folder.name, data, "user"))
    return sorted(items, key=lambda item: (item["title"].casefold(), item["id"]))


def get_skill(skill_id: str, storage: Optional[Storage] = None) -> Dict[str, str]:
    if not isinstance(skill_id, str) or not SKILL_ID.fullmatch(skill_id):
        raise StorageError("skill inválida")
    if USER_ID.fullmatch(skill_id):
        if storage is None:
            raise StorageError("Skill do usuário não encontrada")
        return _entry(skill_id, _user_bytes(_user_path(storage, skill_id)), "user")
    data = hub_skills.verified_markdown(skill_id)
    if data is None:
        raise StorageError("Skill do Hub indisponível: revisão não fixada, instalação ausente ou conteúdo divergente")
    return _entry(skill_id, data, "hub")


def _validate_content(content: str) -> str:
    if not isinstance(content, str) or not content.strip():
        raise StorageError("conteúdo da Skill é obrigatório")
    try:
        # As duas gravações usam newline="" para preservar este tamanho no Windows.
        size = len(content.encode("utf-8"))
    except UnicodeError as exc:
        raise StorageError("texto da Skill contém Unicode inválido") from exc
    if size > MAX_CONTENT_BYTES:
        raise StorageError("Skill excede 64 KB")
    # Skills distribuídas usam frontmatter antes do título: duplicá-las deve
    # preservar o Markdown original, sem reordenar metadados/documentação.
    title = next((line[2:].strip() for line in content.splitlines()
                  if line.startswith("# ") and line[2:].strip()), "")
    if not title or len(title) > 120:
        raise StorageError("inclua um título de até 120 caracteres: # Nome da Skill")
    return content


def create_skill(storage: Storage, content: str) -> Dict[str, str]:
    _validate_content(content)
    with storage.stage_lock:
        root = _user_root(storage)
        try:
            root.mkdir(exist_ok=True)
        except OSError as exc:
            raise StorageError("não foi possível abrir a biblioteca de Skills") from exc
        skill_id = "lia-user-" + uuid.uuid4().hex[:12]
        while (root / skill_id).exists() or (root / skill_id).is_symlink():
            skill_id = "lia-user-" + uuid.uuid4().hex[:12]
        path = _user_path(storage, skill_id)
        try:
            path.parent.mkdir()  # não sobrescrever nem importar Skills distribuídas
            storage._atomic_write(path, content, newline="")
        except (OSError, UnicodeError) as exc:
            try:
                path.parent.rmdir()  # só remove pasta recém-criada e vazia
            except OSError:
                pass  # estado incerto ou com conteúdo: preservar para revisão
            raise StorageError("não foi possível criar a Skill; revise a pasta local") from exc
        return _entry(skill_id, _user_bytes(path), "user")


def save_skill(storage: Storage, skill_id: str, content: str, revision: str) -> Dict[str, str]:
    _validate_content(content)
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise StorageError("revisão inválida; reabra a Skill antes de editar")
    with storage.stage_lock:
        path = _user_path(storage, skill_id)  # materialização do Hub nunca é editável
        current = _entry(skill_id, _user_bytes(path), "user")
        if current["revision"] != revision:
            raise StorageError("Skill alterada desde a leitura; copie seu texto e recarregue antes de salvar")
        try:
            storage._atomic_write(path, content, newline="")
        except (OSError, UnicodeError) as exc:
            raise StorageError("não foi possível salvar a Skill; dados anteriores preservados") from exc
        return _entry(skill_id, _user_bytes(path), "user")
