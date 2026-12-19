"""Materialize a single indexed asset for private review, without importing it."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
import zipfile
import zlib

from .env_contract import Profile, env_for
from . import engine_process, godot
from .resource_catalog import ArchiveMember
from .storage import StorageError

MAX_BYTES = 50 * 1024 * 1024
_MAX_DIRECTORY = 16 * 1024 * 1024
_EXTRACT_MEMORY = 512 * 1024 * 1024
_MEDIA_SUFFIXES = frozenset("""
    .png .jpg .jpeg .tga .tif .tiff .exr .hdr .bmp .webp .gif .dds .svg .ase .aseprite
    .wav .ogg .mp3 .flac .opus .mp4 .webm .ttf .otf
    .glb .gltf .obj .mtl .fbx .dae .abc .blend .usd .usda .usdc .stl
    .uasset .umap .uexp .ubulk .uptnl .vroid .vrm
""".split())
_ARCHIVE_SIGNATURES = {"rar": (b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00"), "7z": (b"7z\xbc\xaf'\x1c",)}


def member_name(value: str) -> PurePosixPath:
    """Reject escaping paths, control characters and Windows special paths."""
    if (not 1 <= len(value) <= 1024 or any(ch in '\\:<>"|?*' or ord(ch) < 32 or ord(ch) == 127 for ch in value)
            or any(part in ("", ".", "..") or part.rstrip(" .") != part or godot._WINDOWS_ALIAS.match(part)
                   for part in value.split("/"))):
        raise StorageError("caminho do membro de arquivo compactado inválido")
    member = PurePosixPath(value)
    if member.suffix.casefold() not in _MEDIA_SUFFIXES or len(member.name) > 240:
        raise StorageError("a extração seletiva aceita apenas arquivos de mídia e assets reconhecidos")
    return member


def _archive_signature(source: ArchiveMember):
    try:
        path = godot._local_path(source.archive)
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or path.suffix.casefold() != "." + source.archive_format
                or (info.st_size, info.st_mtime_ns) != (source.archive_bytes, source.archive_mtime_ns)):
            raise StorageError("o pacote mudou desde o índice; atualize o catálogo antes da extração")
        return godot._signature(info)
    except (OSError, ValueError) as exc:
        raise StorageError("não foi possível abrir o pacote catalogado") from exc


def _zip_copy(source, member, signature, write):
    with source.archive.open("rb") as stream:
        if godot._signature(os.fstat(stream.fileno())) != signature:
            raise StorageError("o pacote ZIP mudou antes da leitura")
        # Resource Catalog uses the same preflight before stdlib loads the ZIP directory.
        directory = zipfile._EndRecData(stream)
        if not directory or directory[5] > _MAX_DIRECTORY or directory[4] > _MAX_DIRECTORY // 128:
            raise StorageError("índice ZIP inválido ou acima do limite de leitura")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            entries = [entry for entry in archive.infolist()
                       if entry.filename.replace("\\", "/").casefold() == str(member).casefold()]
            if len(entries) != 1 or entries[0].filename.replace("\\", "/") != str(member):
                raise StorageError("o membro ZIP está ausente ou tem nomes ambíguos")
            entry = entries[0]
            if (entry.is_dir() or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                    or entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise StorageError("o membro ZIP não é um arquivo regular com compressão suportada")
            if not 0 < entry.file_size <= MAX_BYTES or source.size is not None and source.size != entry.file_size:
                raise StorageError("tamanho do membro ZIP divergente do catálogo ou acima do limite")
            if source.crc32 is not None and int(source.crc32, 16) != entry.CRC:
                raise StorageError("CRC do membro ZIP diverge do catálogo")
            with archive.open(entry) as data:
                while block := data.read(64 * 1024):
                    write(block)
        if godot._signature(os.fstat(stream.fileno())) != signature:
            raise StorageError("o pacote ZIP mudou durante a leitura")


def _system_tar() -> Path:
    if os.name != "nt":
        raise StorageError("backend de RAR e 7Z disponível no Windows com tar.exe do sistema")
    import ctypes

    system_dir = ctypes.create_unicode_buffer(1024)
    length = ctypes.WinDLL("kernel32", winmode=0x800).GetSystemDirectoryW(system_dir, len(system_dir))
    if not 0 < length < len(system_dir):
        raise StorageError("diretório do leitor de arquivos compactados indisponível")
    try:
        return godot._executable(str(Path(system_dir.value) / "tar.exe"))
    except StorageError as exc:
        raise StorageError("tar.exe do sistema indisponível para ler RAR e 7Z") from exc


def _run_tar(executable, mode, source, member, cwd, *, write=None):
    argv = [str(executable), mode, "--no-recursion", "-f", str(source.archive), "--", str(member)]
    try:
        process = engine_process.start(argv, cwd, env_for(Profile.OS_MIN, os.environ),
                                       memory_limit_bytes=_EXTRACT_MEMORY)
        result = process.wait(timeout=45, on_stdout=write)
    except (OSError, TimeoutError) as exc:
        raise StorageError("leitura do pacote RAR ou 7Z falhou ou excedeu o prazo") from exc
    if result["exit_code"] != 0 or write is None and result["truncated"]:
        raise StorageError("leitor RAR ou 7Z recusou o pacote ou o membro selecionado")
    return result["stdout"]


def _system_copy(source, member, signature, cwd, write):
    # bsdtar interprets patterns. Only literal members with a single regular match are accepted.
    if "[" in str(member) or "]" in str(member):
        raise StorageError("o leitor RAR ou 7Z exige membro literal sem colchetes")
    with source.archive.open("rb") as stream:
        if godot._signature(os.fstat(stream.fileno())) != signature:
            raise StorageError("o pacote mudou antes da leitura")
        if not stream.read(8).startswith(_ARCHIVE_SIGNATURES[source.archive_format]):
            raise StorageError("formato do pacote diverge do catálogo")
    executable = _system_tar()
    if _run_tar(executable, "-t", source, member, cwd).splitlines() != [str(member)]:
        raise StorageError("o membro RAR ou 7Z está ausente ou tem nomes ambíguos")
    detailed = _run_tar(executable, "-tv", source, member, cwd).splitlines()
    if len(detailed) != 1 or not detailed[0].startswith("-") or not detailed[0].endswith(" " + str(member)):
        raise StorageError("o membro RAR ou 7Z não é um arquivo regular")
    if _archive_signature(source) != signature:
        raise StorageError("o pacote mudou durante a listagem")
    _run_tar(executable, "-xO", source, member, cwd, write=write)


def copy_member(source: ArchiveMember, destination: Path) -> dict:
    """Write only into a fresh service-owned directory. The caller publishes after success."""
    member = member_name(source.member)
    signature = _archive_signature(source)
    if source.size is not None and (type(source.size) is not int or not 0 < source.size <= MAX_BYTES):
        raise StorageError("tamanho informado para o membro fora do limite de extração")
    digest = hashlib.sha256()
    size = crc = 0
    limit = source.size if source.size is not None else MAX_BYTES
    try:
        with destination.open("xb") as stream:
            def write(block):
                nonlocal size, crc
                size += len(block)
                if size > limit:
                    raise StorageError("membro compactado excede o tamanho permitido")
                stream.write(block)
                digest.update(block)
                crc = zlib.crc32(block, crc)

            if source.archive_format == "zip":
                _zip_copy(source, member, signature, write)
            else:
                _system_copy(source, member, signature, destination.parent, write)
    except (OSError, RuntimeError, zipfile.BadZipFile, ValueError, zlib.error) as exc:
        raise StorageError("não foi possível copiar o membro do pacote") from exc
    if _archive_signature(source) != signature:
        raise StorageError("o pacote mudou durante a leitura")
    if not size or source.size is not None and size != source.size:
        raise StorageError("tamanho extraído diverge do catálogo ou o membro está vazio")
    if source.crc32 is not None and crc != int(source.crc32, 16):
        raise StorageError("CRC extraído diverge do catálogo")
    return {"bytes": size, "sha256": digest.hexdigest()}
