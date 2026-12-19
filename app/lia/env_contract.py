"""Contrato de ambiente dos processos iniciados pelo Studio. O pai é sempre explícito."""
from collections.abc import Mapping
from dataclasses import dataclass, field, InitVar
from enum import Enum, auto
import hashlib
import json
import os
import re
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
_MISSING_VERIFIER = object()


@dataclass(frozen=True, slots=True, eq=False)
class ChildEnv(Mapping[str, str]):
    profile: Profile
    _data: Mapping[str, str] = field(repr=False)
    issuer: InitVar[object]

    def __post_init__(self, issuer):
        if issuer is not _ISSUER:
            raise TypeError("use env_for para criar o ambiente")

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
            verifier=_MISSING_VERIFIER) -> ChildEnv:
    spec = CONTRACT[profile]
    if profile is Profile.COORDINATOR and verifier is _MISSING_VERIFIER:
        raise ContractError("informe o verificador da raiz do coordenador ou None se indisponível")
    changes = dict(overrides)
    if changes.keys() - spec.overrides:
        raise ContractError("variável não autorizada para este perfil")
    data = {}
    for name in parent:
        key = name.upper() if windows else name
        if key in spec.inherit and (value := parent[name]):
            if key in {"HTTP_PROXY", "HTTPS_PROXY"} and not _proxy_endpoint(value):
                continue
            data[key] = value
    data.update(changes)
    if profile is Profile.COORDINATOR:
        # Conferir também os valores definidos pelo processo, antes de emitir o ChildEnv.
        data = scrub_owner(data, verifier)
    return ChildEnv(profile, MappingProxyType(data), _ISSUER)


_OWNER_NAME = re.compile(r"(?:^|_)OWNER_(?:TOKEN|CREDENTIAL|BEARER)(?:_|$)", re.IGNORECASE)


def scrub_owner(parent, verifier):
    from .local_server import contains_owner_token

    return {key: value for key, value in parent.items()
            if not (_OWNER_NAME.search(key) or contains_owner_token(key, verifier)
                    or contains_owner_token(value, verifier))}
