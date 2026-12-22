"""Contrato de ambiente dos processos iniciados pelo Studio. O pai é sempre explícito."""
from collections.abc import Mapping
from dataclasses import dataclass, InitVar
from enum import Enum, auto
import hashlib
import json
import os
import re
import sys
from types import MappingProxyType
from urllib.parse import urlsplit


CONTRACT_VERSION = 1


class Profile(Enum):
    OS_MIN = auto()
    TOOL = auto()
    GIT = auto()
    AGENT = auto()
    HUB = auto()
    BUILD = auto()
    COORDINATOR = auto()


@dataclass(frozen=True)
class Spec:
    inherit: frozenset[str]
    overrides: frozenset[str] = frozenset()


_HOME = frozenset("USERPROFILE APPDATA LOCALAPPDATA TEMP TMP".split())
_TOOL = frozenset("""
    SYSTEMROOT WINDIR SYSTEMDRIVE TEMP TMP USERPROFILE APPDATA LOCALAPPDATA PROGRAMDATA
    PROGRAMFILES PROGRAMFILES(X86) PROGRAMW6432 COMMONPROGRAMFILES COMMONPROGRAMFILES(X86)
    ALLUSERSPROFILE PUBLIC USERNAME USERDOMAIN HOMEDRIVE HOMEPATH COMPUTERNAME COMSPEC
    PATHEXT PATH NUMBER_OF_PROCESSORS PROCESSOR_ARCHITECTURE OS
""".split())
_NET = frozenset("HTTP_PROXY HTTPS_PROXY NO_PROXY SSL_CERT_FILE NODE_EXTRA_CA_CERTS".split())
CONTRACT = {
    Profile.OS_MIN: Spec(_HOME | {"SYSTEMROOT", "WINDIR"}, _HOME | {"UE_SKIP_UBT_SDK_SETUP"}),
    Profile.TOOL: Spec(_TOOL),
    Profile.GIT: Spec(_TOOL, frozenset("""
        GIT_TERMINAL_PROMPT GIT_NO_LAZY_FETCH GIT_ALLOW_PROTOCOL GIT_INDEX_FILE GCM_INTERACTIVE SSH_ASKPASS_REQUIRE
    """.split())),
    Profile.AGENT: Spec(_TOOL | _NET, frozenset({"CODEX_HOME", "CLAUDE_CONFIG_DIR"})),
    Profile.HUB: Spec(_TOOL, frozenset({"PYTHONPATH"})),
    Profile.BUILD: Spec(_TOOL, _HOME | frozenset("""
        HOMEDRIVE HOMEPATH DOTNET_ROOT DOTNET_CLI_HOME DOTNET_CLI_TELEMETRY_OPTOUT
        DOTNET_SKIP_FIRST_TIME_EXPERIENCE UE_SDKS_ROOT PATH
    """.split())),
    Profile.COORDINATOR: Spec(_TOOL | _NET | frozenset("""
        HOME LANG LC_ALL LC_CTYPE GODOT_EXECUTABLE STEAM_PATH LIA_PROJECTS_DIR LIA_RESOURCE_CATALOG_DB
        LIA_AGENTHUB_ROOT LIA_STUDIO_ASSET_HUB_CHECKOUT LIA_STUDIO_ASSET_HUB_PYTHON LIA_STUDIO_ASSET_HUB_HOME
        LIA_HIGIENE_RELATORIO
    """.split()), frozenset({"HOST", "PORT"})),
}
CONTRACT_HASH = hashlib.sha256(json.dumps({
    p.name: [sorted(spec.inherit), sorted(spec.overrides)] for p, spec in CONTRACT.items()
}, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


class ContractError(ValueError):
    pass


_ISSUER = object()
_OWNER_NAME = re.compile(r"(?:^|_)OWNER_(?:TOKEN|CREDENTIAL|BEARER)(?:_|$)", re.IGNORECASE)


def _matches(value, verifiers):
    if not verifiers:
        return False
    from .local_server import contains_owner_token

    return any(contains_owner_token(value, v) for v in verifiers)


class OwnerGuard:
    """None até a validação completa. O conjunto armado pode estar vazio."""

    def __init__(self):
        self._state = None

    @property
    def root(self):
        return self._state[0] if self._state is not None else None

    def arm(self, root, verifiers, environ, source):
        if self._state is not None:
            raise ContractError("a raiz do Studio já foi definida")
        active = frozenset(v for v in verifiers if v is not None)
        if _matches(source, active) or _matches(str(root), active):
            raise ContractError("a raiz configurada contém a credencial do proprietário")
        remove = []
        for key, value in environ.items():
            if _OWNER_NAME.search(key):
                remove.append(key)
            elif _matches(key, active) or _matches(value, active):
                raise ContractError("o ambiente contém a credencial do proprietário")
        for key in remove:
            del environ[key]
        self._state = root, active

    def verifiers(self):
        if self._state is None:
            raise ContractError("resolva a raiz do Studio antes de iniciar processos")
        return self._state[1]

    def reject(self, values):
        active = self.verifiers()
        if isinstance(values, (str, bytes)):
            values = (values,)
        if active and any(_matches(str(value), active) for value in values):
            raise ContractError("credencial do proprietário nos argumentos do processo")


owner_guard = OwnerGuard()


def redact(text: str) -> str:
    """Preserva a estrutura de texto e JSON, inclusive com ocorrências adjacentes."""
    if owner_guard.root is None or not owner_guard.verifiers():
        # Falhas de inicialização só emitem diagnósticos fixos.
        return text
    from .local_server import owner_token_spans

    for verifier in owner_guard.verifiers():
        end = 0
        parts = []
        for start, stop in owner_token_spans(text, verifier):
            if start >= end:
                parts.extend((text[end:start], "[credencial]"))
            end = stop
        if end:
            text = "".join((*parts, text[end:]))
    return text


def emit_error(message: str, *, flush=False) -> str:
    safe = redact(message)
    if sys.stderr is not None:
        print(safe, file=sys.stderr, flush=flush)
    return safe


@dataclass(frozen=True, eq=False)
class ChildEnv(Mapping[str, str]):
    __slots__ = ("profile", "_data")
    profile: Profile
    _data: Mapping[str, str]
    issuer: InitVar[object]

    def __post_init__(self, issuer):
        if issuer is not _ISSUER:
            raise TypeError("use env_for para criar o ambiente")

    def __repr__(self):
        return f"ChildEnv(profile={self.profile!r})"

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def __getitem__(self, name):
        return self._data[name]


def require_child_env(env) -> ChildEnv:
    if type(env) is not ChildEnv:
        raise TypeError("o processo exige um ambiente criado por env_for")
    return env


def _proxy_endpoint(value):
    # Só endereço e porta. Não repassar userinfo, parâmetros ou caminhos privados.
    if re.search(r"[@%?#\\\s\x00-\x1f]", value):
        return False
    try:
        url = urlsplit(value if "://" in value else "//" + value)
        return bool(url.scheme in ("", "http", "https") and url.hostname
                    and url.path in ("", "/") and url.port != 0)
    except ValueError:
        return False


def env_for(profile, parent, overrides=MappingProxyType({}), *, windows=os.name == "nt",
            verifier=None) -> ChildEnv:
    spec = CONTRACT[profile]
    active = owner_guard.verifiers()
    if verifier is not None:  # Injeção de teste aditiva, nunca substitui o guard.
        active = active | {verifier}
    changes = dict(overrides)
    if changes.keys() - spec.overrides:
        raise ContractError("variável não autorizada para este perfil")
    data = {}
    for name in parent:
        key = name.upper() if windows else name
        if _matches(name, active) or _matches(key, active):
            raise ContractError("credencial do proprietário no nome de variável")
        if key in spec.inherit and (value := parent[name]):
            if _matches(value, active):
                raise ContractError("credencial do proprietário no ambiente herdado")
            if key in {"HTTP_PROXY", "HTTPS_PROXY"} and not _proxy_endpoint(value):
                continue
            data[key] = value
    data.update(changes)
    if any(_matches(k, active) or _matches(v, active) for k, v in data.items()):
        raise ContractError("credencial do proprietário no ambiente do processo")
    return ChildEnv(profile, MappingProxyType(data), _ISSUER)
