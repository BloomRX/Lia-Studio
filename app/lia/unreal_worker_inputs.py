"""Provision the proven Win64 Unreal toolchain inside the Studio project store."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from . import godot, local_server, unreal_adapter, unreal_plugins
from .env_contract import redact
from .storage import FieldError, StorageError, _root_key, _validate_root
from .unreal_build_plan import _BuildPlanScope

_MSVC_PACKAGE = "14.44.35207"
_COMPILER_VERSION = "14.44.35228"
_SDK_VERSION = "10.0.22621.0"
_MSVC_DEST = Path("HostWin64/Win64/VS2022") / _MSVC_PACKAGE
_SDK_DEST = Path("HostWin64/Win64/Windows Kits/10")
_MSVC_BIN = Path("bin/Hostx64/x64")
_SDK_BIN = Path("bin") / _SDK_VERSION / "x64"
_DOTNET = Path("Engine/Binaries/ThirdParty/DotNet/10.0/win-x64")
_UBT = unreal_adapter.UBT_REL.with_suffix(".dll")
_RESOURCE = Path("Engine/Build/Windows/Resources/Default.rc2")
_PLUGIN_ROOT = Path("Engine/Plugins")
_PYTHON_WIN64 = Path("Engine/Binaries/ThirdParty/Python3/Win64")
_PYTHON_CORE = ("python311.dll", "python3.dll", "vcruntime140.dll", "vcruntime140_1.dll",
                "LICENSE.txt", "Lib/os.py", "Lib/encodings/__init__.py")
_PYTHON_LIB_EXCLUDED = {"__pycache__", "ensurepip", "idlelib", "site-packages", "test", "tkinter", "turtledemo", "venv"}
_PYTHON_DLL_EXCLUDED = {"_ctypes_test.pyd", "_tkinter.pyd", "tcl86t.dll", "tk86t.dll"}
_MANIFEST = "inputs.json"
_RECIPE_VERSION = 5
# Win64 Subversion adds about 18 MiB to the 11.15 GiB Relatos baseline.
_MAX_BYTES = 12 * 1024**3
WORKER_DISK_RESERVE_BYTES = 10 * 1024**3
_MAX_ENTRIES = 200_000
# The same inventory needs about 35 MiB of file signatures, paths and hashes.
_MAX_MANIFEST = 48 * 1024**2
_DLL_NAME = re.compile(r"[A-Za-z0-9_.-]+\.dll", re.IGNORECASE)
_BUILD_RULE_SUFFIX = ".build.cs"
_RULE_TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?\*/|\$?@?"(?:""|\\.|[^"\\])*"|'
    r"'(?:\\.|[^'\\])*'|(?m:^[ \t]*\#[^\n]*)|\w+|&&|\|\||==|!=|"
    r"\+\+|--|[+\-&|^]=|[^\s]"
)
_MODULE_LISTS = {
    "PublicDependencyModuleNames", "PrivateDependencyModuleNames", "DynamicallyLoadedModuleNames",
    "PublicIncludePathModuleNames", "PrivateIncludePathModuleNames",
}
_EDITOR_MODULE_TYPES = {
    "runtime", "runtimenocommandlet", "runtimeandprogram", "uncookedonly",
    "developer", "developertool", "editor", "editornocommandlet", "editorandprogram",
    "serveronly", "clientonly", "clientonlynocommandlet",
}
_EDITOR_FLAGS = {
    "bBuildEditor": True, "bCompileAgainstEditor": True, "bCompileAgainstEngine": True,
    "bBuildDeveloperTools": True, "bBuildWithEditorOnlyData": True, "bCompilePython": True,
    "bBuildRequiresCookedData": False, "bBuildShipping": False, "bBuildTest": False,
}

# Selected inputs exercised by the Win64 UBT and PIE containment probes.
_ENGINE_INPUTS = (
    _UBT.parent, _DOTNET / "host", _DOTNET / "shared/Microsoft.NETCore.App",
    _DOTNET / "dotnet.exe", _DOTNET / "LICENSE.txt", _DOTNET / "ThirdPartyNotices.txt",
    unreal_adapter.VERSION_REL, Path("Engine/Build/InstalledBuild.txt"),
    unreal_adapter.EDITOR_REL, unreal_adapter.CMD_REL, unreal_adapter.EDITOR_MODULES_REL,
    *map(Path, (
        "Engine/Binaries/Win64/UnrealEditor.target", "Engine/Binaries/Win64/UnrealEditor.version",
        "Engine/Binaries/Win64/UnrealEditor.uclasses", "Engine/Binaries/Win64/libfbxsdk.dll",
        "Engine/Binaries/Win64/tbbmalloc.dll", "Engine/Binaries/Win64/tbb12.dll", "Engine/Binaries/Win64/embree4.dll",
        "Engine/Binaries/Win64/astcenc_thunk_win64_5.0.1.dll", "Engine/Binaries/Win64/oo2tex_win64_2.9.16.dll",
        "Engine/Binaries/Win64/metalirconverter.dll", "Engine/Binaries/Win64/UnrealBuildAccelerator/x64/UbaHost.toml",
        "Engine/Binaries/DotNET/AgentInterface.dll", "Engine/Binaries/ThirdParty/libsndfile/Win64",
        "Engine/Binaries/ThirdParty/Ogg/Win64/VS2015", "Engine/Binaries/ThirdParty/Vorbis/Win64/VS2015",
        "Engine/Binaries/ThirdParty/ShaderConductor/Win64", "Engine/Binaries/ThirdParty/DbgHelp/dbghelp.dll",
        # SubversionSourceControl.Build.cs enumerates this tree recursively when UBT loads its rules.
        "Engine/Binaries/ThirdParty/svn/Win64",
        "Engine/Binaries/ThirdParty/Windows/WinPixEventRuntime/x64/WinPixEventRuntime.dll",
        "Engine/Build/Windows", "Engine/Config", "Engine/Intermediate/Build/BuildRules",
        "Engine/Intermediate/Build/Win64/UnrealEditor", "Engine/Intermediate/Build/Win64/x64/UnrealEditor/Development",
        "Engine/Platforms/Windows", "Engine/Programs/UnrealHeaderTool/Config", "Engine/Shaders",
        "Engine/Source/UnrealEditor.Target.cs", "Engine/Source/UnrealGame.Target.cs",
        "Engine/Source/Programs/UnrealLightmass/Public", "Engine/Source/Developer", "Engine/Source/Editor",
        "Engine/Source/Runtime", "Engine/Source/ThirdParty", "Engine/Content/Internationalization/icudt78l",
        "Engine/Content/Maps/Entry.umap", "Engine/Content/Maps/Entry_BuiltData.uasset", "Engine/Content/Slate",
        "Engine/Content/EngineFonts", "Engine/Content/EngineMaterials", "Engine/Content/EngineMeshes",
        "Engine/Content/EngineResources", "Engine/Content/Editor", "Engine/Content/EditorMaterials",
        "Engine/Content/EditorMeshes", "Engine/Content/EditorResources", "Engine/Content/EngineDamageTypes",
        "Engine/Content/EngineDebugMaterials", "Engine/Content/EditorLandscapeResources", "Engine/Content/VREditor",
        "Engine/Content/Animation", "Engine/Content/Functions", "Engine/Content/BasicShapes",
        "Engine/Content/BufferVisualization", "Engine/Content/ArtTools", "Engine/Content/MapTemplates",
    )),
)


def _check_cancelled(is_cancelled):
    if is_cancelled():
        raise StorageError("a preparação local da Unreal foi cancelada")


def _entry(path):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
            or stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
        raise StorageError("os insumos Unreal devem ser arquivos locais sem redirecionamentos ou hardlinks")
    return info


def prepared_project(descriptor: Path) -> dict:
    """Validate the project layout allowed by the contained recipe."""
    _entry(descriptor)
    project, _ = unreal_plugins._read_descriptor(descriptor, ".uproject")
    for name in ("Plugins", "Mods"):
        if os.path.lexists(descriptor.parent / name):
            raise StorageError(f"a receita Unreal contida não permite {name} na pasta do projeto")
    for name in ("AdditionalPluginDirectories", "AdditionalRootDirectories"):
        if project.get(name, []) != []:
            raise StorageError(f"a receita Unreal contida não permite {name} no projeto")
    _plugin_references(project, descriptor.name)
    return project


def _plugin_references(descriptor, label):
    issues = []
    references = unreal_plugins._references(descriptor, issues)
    if issues:
        raise StorageError(f"referências a plugins inválidas em {label}. {issues[0]['message']}")
    return references


def _plugin_descriptors(root, is_cancelled, *, skip_marketplace=False):
    if not os.path.lexists(root):
        return
    root = godot._local_path(root)
    pending = [root]
    count = 0
    while pending:
        _check_cancelled(is_cancelled)
        directory = pending.pop()
        if not stat.S_ISDIR(_entry(directory).st_mode):
            raise StorageError("diretório de plugins da Unreal inválido")
        children, descriptors = [], []
        for path in directory.iterdir():
            _check_cancelled(is_cancelled)
            count += 1
            if count > _MAX_ENTRIES:
                raise StorageError("inventário de plugins Unreal acima do limite de preparação local")
            if skip_marketplace and directory == root and path.name.casefold() == "marketplace":
                continue
            info = _entry(path)
            if stat.S_ISDIR(info.st_mode):
                if path.name.casefold() != "content":
                    children.append(path)
            elif path.suffix.casefold() == ".uplugin":
                descriptors.append(path)
        # Unreal stops looking for descriptors below a plugin directory.
        if descriptors:
            if directory == root and skip_marketplace:
                raise StorageError("um plugin da engine precisa de um diretório próprio em Engine/Plugins")
            if len(descriptors) != 1:
                raise StorageError(f"mais de um descritor de plugin Unreal em {directory.name}")
            yield descriptors[0]
        else:
            pending.extend(children)


def _matches_editor(record, *, module=False):
    for field, legacy, value in (("Platform", "Platforms", "win64"),
                                 ("Target", "Targets", "editor"),
                                 ("TargetConfiguration", "TargetConfigurations", "development")):
        allowed = record.get(field + "AllowList", record.get("Whitelist" + legacy))
        denied = record.get(field + "DenyList", record.get("Blacklist" + legacy, []))
        if (allowed or (field == "Platform" and
                        (record.get("HasExplicitPlatforms") or module and allowed is not None))):
            if value not in {name.casefold() for name in (allowed or [])}:
                return False
        if value in {name.casefold() for name in denied}:
            return False
    supported = record.get("SupportedTargetPlatforms", [])
    return (module or not (supported or record.get("HasExplicitPlatforms"))
            or "win64" in {name.casefold() for name in supported})


def _editor_module_names(spec):
    for module in spec.get("Modules", []):
        if module["Type"].casefold() not in _EDITOR_MODULE_TYPES or not _matches_editor(module, module=True):
            continue
        allowed = module.get("PlatformArchitectureAllowList", [])
        denied = module.get("PlatformArchitectureDenyList", [])
        if (any(item.casefold().startswith("win64:") for item in allowed)
                and "win64:x64" not in {item.casefold() for item in allowed}
                or "win64:x64" in {item.casefold() for item in denied}):
            continue
        yield module["Name"].casefold()


def _module_rules(root, is_cancelled):
    """Find rules by the filename UBT uses, including modules absent from Modules."""
    rules = {}
    pending = [root] if os.path.lexists(root) else []
    count = 0
    while pending:
        _check_cancelled(is_cancelled)
        directory = pending.pop()
        if not stat.S_ISDIR(_entry(directory).st_mode):
            raise StorageError("diretório de módulos da Unreal inválido")
        children = []
        search_children = True
        for path in directory.iterdir():
            _check_cancelled(is_cancelled)
            count += 1
            if count > _MAX_ENTRIES:
                raise StorageError("inventário de módulos Unreal acima do limite de preparação local")
            if stat.S_ISDIR(_entry(path).st_mode):
                children.append(path)
            elif path.name.casefold().endswith(_BUILD_RULE_SUFFIX):
                search_children = False
                name = path.name[:-len(_BUILD_RULE_SUFFIX)].casefold()
                if name in rules:
                    raise StorageError(f"definição de módulo Unreal ambígua em {path.name}")
                rules[name] = path
            elif (path.name == ".ubtignore" or
                  path.name.casefold().endswith((".uplugin", ".automation.csproj", ".ubtplugin.csproj"))):
                search_children = False
        if search_children:
            pending.extend(children)
    return rules


def _condition(tokens, values):
    """Evaluate simple C# boolean expressions with unknown values preserved."""
    if not tokens or any(token in {"?", ":", "=", "|", "&", "^"} for token in tokens):
        return None
    depth = 0
    enclosed = True
    splits = {}
    for index, token in enumerate(tokens):
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0 and token in ("||", "&&", "==", "!="):
            splits[token] = index
        if depth == 0 and index < len(tokens) - 1:
            enclosed = False
    for operator in ("||", "&&", "==", "!="):
        if operator not in splits:
            continue
        index = splits[operator]
        left, right = _condition(tokens[:index], values), _condition(tokens[index + 1:], values)
        if operator == "||":
            return True if True in (left, right) else False if left is right is False else None
        if operator == "&&":
            return False if False in (left, right) else True if left is right is True else None
        if left is None or right is None:
            return None
        return (left == right) == (operator == "==")
    if len(tokens) >= 2 and tokens[0] == "(" and tokens[-1] == ")" and enclosed:
        return _condition(tokens[1:-1], values)
    if tokens[0] == "!":
        result = _condition(tokens[1:], values)
        return None if result is None else not result
    key = "".join(tokens)
    for prefix in ("UnrealTargetPlatform.", "UnrealArch.", "UnrealTargetConfiguration.", "TargetType."):
        if key.startswith(prefix) and re.fullmatch(r"\w+", key[len(prefix):]):
            return key[len(prefix):]
    return values.get(key)


def _rule_references(path, *, include_unknown=False):
    """Read literal module additions on statically reachable constructor paths."""
    with path.open("rb") as stream:
        raw = stream.read(1024**2 + 1)
    if len(raw) > 1024**2:
        raise StorageError(f"arquivo de regras Unreal acima do limite em {path.name}")
    tokens = [token for token in _RULE_TOKEN.findall(raw.decode("utf-8-sig", errors="replace"))
              if not token.startswith(("//", "/*"))]
    if any(token.lstrip().startswith("#") for token in tokens):
        # Conditional compilation needs the defines from the rules assembly.
        if not include_unknown:
            return set()
        tokens = [token for token in tokens if not token.lstrip().startswith("#")]
    pairs, opened = {}, []
    for index, token in enumerate(tokens):
        if token in ("(", "{", "["):
            opened.append(index)
        elif token in (")", "}", "]"):
            if not opened or tokens[opened[-1]] != {")": "(", "}": "{", "]": "["}[token]:
                return set()
            pairs[opened.pop()] = index
    if opened:
        return set()

    def statement_end(start, end):
        while start < end:
            if tokens[start] == ";":
                return start + 1
            start = pairs.get(start, start) + 1
        return end

    references = set()

    def visit(start, end, values):
        while start < end:
            token = tokens[start]
            if token in ("if", "for", "foreach", "while", "switch", "using", "lock") and tokens[start + 1] == "(":
                after = pairs[start + 1] + 1
                truth = _condition(tokens[start + 2:after - 1], values) if token == "if" else None
                start, continues = branch(after, end, values, truth is True or include_unknown and truth is None)
                if not continues:
                    return False
                if token == "if" and start < end and tokens[start] == "else":
                    start, continues = branch(start + 1, end, values,
                                              truth is False or include_unknown and truth is None)
                    if not continues:
                        return False
                if truth is None and not include_unknown and {"return", "throw"}.intersection(tokens[after:start]):
                    return False
                continue
            if token == "{":
                start, continues = branch(start, end, values, True)
                if not continues:
                    return False
                continue
            if token in ("return", "throw") and not include_unknown:
                return False
            stop = statement_end(start, end)
            statement = tokens[start:stop]
            if token in ("bool", "var") and statement[2:3] == ["="] and statement[1] in aliases:
                truth = _condition(statement[3:-1], values)
                if type(truth) is bool:
                    values[statement[1]] = truth
            if statement[:2] == ["this", "."]:
                statement = statement[2:]
            if (len(statement) >= 7 and statement[0] in _MODULE_LISTS
                    and statement[1] == "." and statement[3] == "(" and statement[-2:] == [")", ";"]):
                method, arguments = statement[2], statement[4:-2]
                if method == "Add" and len(arguments) == 1:
                    literals = arguments
                elif method == "AddRange" and arguments[:1] == ["["] and arguments[-1:] == ["]"]:
                    literals = arguments[1:-1]
                elif method == "AddRange" and arguments[:1] == ["new"] and arguments[-1:] == ["}"] and "{" in arguments:
                    literals = arguments[arguments.index("{") + 1:-1]
                else:
                    literals = []
                if all(token == "," if index % 2 else re.fullmatch(r'"\w+"', token)
                       for index, token in enumerate(literals)):
                    references.update(token[1:-1].casefold() for token in literals[::2])
            start = stop
        return True

    def branch(start, end, values, take):
        if tokens[start] == "{":
            stop = pairs[start]
            return stop + 1, not take or visit(start + 1, stop, values.copy())
        if tokens[start] == "if" and tokens[start + 1] == "(":
            # Include a complete nested if/else when handling an unbraced branch.
            body = pairs[start + 1] + 1
            stop, _ = branch(body, end, values, False)
            if stop < end and tokens[stop] == "else":
                stop, _ = branch(stop + 1, end, values, False)
        else:
            stop = statement_end(start, end)
        return stop, not take or visit(start, stop, values.copy())

    module = path.name[:-len(_BUILD_RULE_SUFFIX)].casefold()
    for index, token in enumerate(tokens):
        if token.casefold() != module or tokens[index + 1:index + 3] != ["(", "ReadOnlyTargetRules"]:
            continue
        body = pairs[index + 1] + 1
        if tokens[body:body + 3] == [":", "base", "("]:
            body = pairs[body + 2] + 1
        elif tokens[body:body + 1] == [":"]:
            continue
        if tokens[body:body + 1] == ["{"]:
            target = tokens[index + 3]
            code = tokens[body + 1:pairs[body]]
            assignments = {}
            for previous, operator in zip(code, code[1:]):
                if operator in ("=", "+=", "-=", "&=", "|=", "^=", "++", "--"):
                    assignments[previous] = assignments.get(previous, 0) + 1
            for operator, following in zip(code, code[1:]):
                if operator in ("++", "--", "ref", "out"):
                    assignments[following] = assignments.get(following, 0) + 1
            aliases = {name for name, count in assignments.items() if count == 1}
            values = {"true": True, "false": False, f"{target}.Platform": "Win64",
                      f"{target}.Type": "Editor", f"{target}.Architecture": "X64",
                      f"{target}.Configuration": "Development"}
            values.update({f"{target}.{key}": value for key, value in _EDITOR_FLAGS.items()})
            visit(body + 1, pairs[body], values)
    return references


def resolve_plugins(engine: Path, project: dict, is_cancelled) -> dict[Path, str]:
    """Return the relative plugin descriptors and digests for the Win64 snapshot."""
    _check_cancelled(is_cancelled)
    references = _plugin_references(project, ".uproject")
    pending_plugins = {key: (ref["Name"], _matches_editor(ref))
                       for key, ref in references.items() if ref["Enabled"]}
    defaults = project.get("DisableEnginePluginsByDefault") is not True
    if not defaults and not pending_plugins:
        return {}

    root = engine / _PLUGIN_ROOT
    catalog = {}
    selected = {}
    active = set()
    visited = set()
    pending_modules = set()
    dependencies = {}
    rule_catalog = {}

    def rules_for(key):
        if key not in rule_catalog:
            rule_catalog[key] = _module_rules(catalog[key][0].parent / "Source", is_cancelled)
        return rule_catalog[key]

    def queue_plugin(key, name, activate):
        previous = pending_plugins.get(key)
        pending_plugins[key] = name, activate or bool(previous and previous[1])

    try:
        for path in _plugin_descriptors(root, is_cancelled, skip_marketplace=True):
            spec, digest = unreal_plugins._read_descriptor(path, ".uplugin")
            key = path.stem.casefold()
            if key in catalog:
                raise StorageError(f"o nome de plugin Unreal {path.stem} é ambíguo em Engine/Plugins")
            catalog[key] = (path, spec, digest)
            if defaults and spec.get("EnabledByDefault") is True and key not in references:
                queue_plugin(key, path.stem, _matches_editor(spec))

        while pending_plugins or pending_modules:
            _check_cancelled(is_cancelled)
            if pending_plugins:
                key, (name, activate) = pending_plugins.popitem()
                if key not in catalog:
                    marketplace = _plugin_descriptors(root / "Marketplace", is_cancelled)
                    if any(path.stem.casefold() == key for path in marketplace):
                        raise StorageError(f"a receita Unreal contida não permite o plugin Marketplace {name}")
                    raise StorageError(f"plugin Unreal {name} não encontrado em Engine/Plugins")
                path, spec, digest = catalog[key]
                activate = activate and _matches_editor(spec)
                first = key not in dependencies
                if activate and key not in active:
                    active.add(key)
                    pending_modules.update((key, module) for module in _editor_module_names(spec))
                elif not first:
                    continue
                selected[path.relative_to(engine)] = digest
                if first:
                    dependencies[key] = _plugin_references(spec, path.name)
                for dep, ref in dependencies[key].items():
                    if ref["Enabled"] and not ref.get("Optional") and _matches_editor(ref):
                        queue_plugin(dep, ref["Name"], activate)
                continue

            key, module = pending_modules.pop()
            visit = key, module, key in active
            if visit in visited or module not in rules_for(key):
                continue
            visited.add(visit)
            referenced = _rule_references(rules_for(key)[module])
            pending_modules.update((key, name) for name in referenced & rules_for(key).keys()
                                   if (key, name, key in active) not in visited)
            # A rules-only provider does not seed its other descriptor modules.
            # Follow only the reached modules, plus required plugin descriptors.
            for dep, ref in dependencies[key].items():
                if dep not in catalog or not referenced:
                    continue
                needed = referenced & rules_for(dep).keys()
                if needed:
                    queue_plugin(dep, ref["Name"], key in active and ref["Enabled"] and _matches_editor(ref))
                    pending_modules.update((dep, name) for name in needed)
    except OSError as exc:
        raise StorageError("não foi possível inspecionar os plugins locais da Unreal") from exc
    return selected


def _stream(path, expected, is_cancelled, output=None):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        if unreal_adapter._binary_identity(os.fstat(source.fileno())) != expected:
            raise StorageError("um insumo Unreal mudou durante a abertura")
        for block in iter(lambda: source.read(1024**2), b""):
            _check_cancelled(is_cancelled)
            size += len(block)
            if size > expected[3]:
                raise StorageError("um insumo Unreal mudou durante a leitura")
            digest.update(block)
            if output is not None:
                output.write(block)
    if size != expected[3] or unreal_adapter._binary_identity(_entry(path)) != expected:
        raise StorageError("um insumo Unreal mudou durante a leitura")
    return digest.hexdigest()


def _file_hash(path, is_cancelled):
    path = godot._local_path(path)
    info = _entry(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
        raise StorageError("insumo de identidade da Unreal inválido")
    return _stream(path, unreal_adapter._binary_identity(info), is_cancelled)


@contextmanager
def _file_results(files, visit, progress, stage):
    # Keep only a small batch of independent streams in flight. Join every writer
    # before publishing a manifest, discarding a failed copy or releasing the lock.
    streams = min(4, os.cpu_count() or 1)
    items = iter(files.items())
    total = sum(signature[3] for _, signature in files.values())
    with ThreadPoolExecutor(max_workers=streams) as pool:
        def results():
            count = copied = 0
            last_sample = monotonic()
            if progress:
                progress(stage, 0, len(files), 0, total)
            while batch := tuple(islice(items, streams * 4)):
                yield from pool.map(visit, batch)
                count += len(batch)
                copied += sum(signature[3] for _, (_, signature) in batch)
                if progress and (count == len(files) or monotonic() - last_sample >= 1):
                    progress(stage, count, len(files), copied, total)
                    last_sample = monotonic()
        yield results()


def _editor_files(engine):
    modules, _ = unreal_adapter._editor_metadata(engine / unreal_adapter.EDITOR_MODULES_REL)
    entries = modules.get("Modules")
    if not isinstance(entries, dict) or not 1 <= len(entries) <= 1024:
        raise StorageError("mapa de módulos da Unreal fora do perfil de preparação")
    if any(type(name) is not str or not _DLL_NAME.fullmatch(name) for name in entries.values()):
        raise StorageError("nome de módulo Unreal inválido")
    files = {unreal_adapter.EDITOR_REL.parent / name for name in entries.values()}
    localization = godot._local_path(engine / "Engine/Content/Localization")
    for category in localization.iterdir():
        if not stat.S_ISDIR(_entry(category).st_mode):
            continue
        files.update(path.relative_to(engine) for path in category.glob("*.locmeta"))
        english = category / "en"
        if os.path.lexists(english) and stat.S_ISDIR(_entry(english).st_mode):
            files.update(path.relative_to(engine) for path in english.glob("*.locres"))
    return files


def _inventory(plan, is_cancelled):
    files, directories = {}, set()
    total = 0
    pending = [(godot._local_path(source), relative) for source, relative in plan]
    while pending:
        _check_cancelled(is_cancelled)
        source, relative = pending.pop()
        info = _entry(source)
        if stat.S_ISDIR(info.st_mode):
            if relative not in directories:
                directories.add(relative)
                pending.extend((child, relative / child.name) for child in source.iterdir())
        elif relative not in files:
            files[relative] = source, unreal_adapter._binary_identity(info)
            total += info.st_size
        if total > _MAX_BYTES or len(files) + len(directories) + len(pending) > _MAX_ENTRIES:
            raise StorageError("insumos Unreal acima do limite de preparação local")
    directories.update(parent for path in tuple(directories) + tuple(files) for parent in path.parents)
    return files, directories, total


@contextmanager
def _publish_lock(parent, is_cancelled, progress=None):
    path = parent / ".inputs-lock"
    if os.path.lexists(path):
        godot._local_path(path)
        if not stat.S_ISREG(_entry(path).st_mode):
            raise StorageError("arquivo de preparação Unreal inválido")
    with path.open("a+b", buffering=0) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or os.fstat(stream.fileno()).st_nlink != 1:
            raise StorageError("arquivo de preparação Unreal inválido")
        waiting = False
        while True:
            _check_cancelled(is_cancelled)
            if local_server._acquire(stream):
                break
            if not waiting and progress:
                progress("waiting_for_input_lock", None, None, None, None)
                waiting = True
            sleep(.15)
        try:
            yield stream
        finally:
            local_server._release(stream)


def _creation_time_ns(info):
    if os.name == "nt" and not hasattr(info, "st_birthtime_ns"):
        # Before Python 3.12, Windows reports the creation time as st_ctime_ns.
        return info.st_ctime_ns
    return getattr(info, "st_birthtime_ns", None)


def _record_staging(lease, stage=None):
    lease.seek(0)
    lease.truncate()
    if stage is not None:
        info = _entry(stage)
        receipt = {"stage": stage.name, "device": info.st_dev, "inode": info.st_ino,
                   "created": _creation_time_ns(info)}
        lease.write(redact(json.dumps(receipt)).encode("ascii"))
    os.fsync(lease.fileno())


def _recover_staging(parent, lease):
    """The OS released the previous writer's lease. Only reap its recorded directory."""
    lease.seek(0)
    raw = lease.read(1025)
    if not raw:
        return
    abandoned = None
    try:
        receipt = json.loads(raw) if len(raw) <= 1024 else None
        if isinstance(receipt, dict) and re.fullmatch(r"\.unreal-[a-z0-9_]{8}", receipt.get("stage", "")):
            stage = godot._local_path(parent / receipt["stage"])
            info = _entry(stage)
            created = _creation_time_ns(info)
            recorded_identity = receipt.get("device"), receipt.get("inode"), receipt.get("created")
            if (stage.parent == parent and stat.S_ISDIR(info.st_mode) and info.st_ino and created is not None
                    and (info.st_dev, info.st_ino, created) == recorded_identity):
                abandoned = stage
    except (OSError, TypeError, ValueError, StorageError):
        pass
    if abandoned is not None:
        shutil.rmtree(abandoned)
    # Once the path or identity changes, give up the old claim permanently.
    _record_staging(lease)


def _cache_matches(root, identity, files, directories, is_cancelled, progress):
    try:
        root = godot._local_path(root)
        if not godot._local_path(root / "work").is_dir():
            return False
        manifest = godot._local_path(root / _MANIFEST)
        if not stat.S_ISREG(_entry(manifest).st_mode):
            return False
        with manifest.open("rb") as source:
            raw = source.read(_MAX_MANIFEST + 1)
        data = json.loads(raw) if len(raw) <= _MAX_MANIFEST else None
        if not isinstance(data, dict) or data.get("identity") != identity:
            return False
        recorded = data.get("files")
        if not isinstance(recorded, dict) or len(recorded) != len(files):
            return False
        cached, folders, _ = _inventory(((root / name, Path(name)) for name in ("ue", "sdk")), is_cancelled)
        if files.keys() != cached.keys() or directories != folders:
            return False
        known_digests = _required_engine_digests(identity)

        def matches(item):
            relative, (_, signature) = item
            _check_cancelled(is_cancelled)
            entry = recorded.get(relative.as_posix())
            if not isinstance(entry, list) or len(entry) != 2 or entry[0] != list(signature):
                return False
            path, current = cached[relative]
            return (entry[1] == known_digests.get(relative, entry[1]) and signature[3] == current[3]
                    and entry[1] == _stream(path, current, is_cancelled))

        with _file_results(files, matches, progress, "verifying_copy") as checked:
            return all(checked)
    except (OSError, ValueError, StorageError, RecursionError):
        _check_cancelled(is_cancelled)
        return False


def _reusable_cache(parent, key, identity, files, directories, is_cancelled, progress):
    waiting = False
    while True:
        _check_cancelled(is_cancelled)
        busy = unverified = False
        for candidate in sorted(parent.glob(key + "-*")):
            try:
                cached = godot._local_path(candidate)
            except StorageError:
                continue
            state = unreal_adapter._prepared_operation_state(cached)
            if state == "ready" and _cache_matches(cached, identity, files, directories, is_cancelled, progress):
                state = unreal_adapter._prepared_operation_state(cached)
                if state == "ready":
                    return cached
            busy |= state == "active"
            unverified |= state == "unverified"
        if not busy:
            if unverified:
                raise StorageError("a área Unreal tem um registro antigo ou inválido de atividade; confirme a origem antes de reutilizar")
            return None
        if not waiting and progress:
            progress("waiting_for_engine", None, None, None, None)
            waiting = True
        sleep(.15)


def _generation_key(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]


def _required_engine_digests(identity):
    return {Path("ue") / name: digest for category in ("plugins", "python_runtime")
            for name, digest in identity.get(category, {}).items()}


def _python_runtime(engine, plugins, is_cancelled):
    """Win64 embedded CPython used by PythonScriptPlugin and its startup scripts."""
    if not any(path.stem.casefold() == "pythonscriptplugin" for path in plugins):
        return {}
    root = engine / _PYTHON_WIN64
    files = {_PYTHON_WIN64 / name for name in _PYTHON_CORE}
    for path in godot._local_path(root / "DLLs").iterdir():
        if (path.suffix.casefold() in {".dll", ".pyd"} and not path.name.casefold().startswith("_test")
                and path.name.casefold() not in _PYTHON_DLL_EXCLUDED):
            files.add(path.relative_to(engine))
    pending = [godot._local_path(root / "Lib")]
    while pending:
        _check_cancelled(is_cancelled)
        for path in pending.pop().iterdir():
            if path.name.casefold() in _PYTHON_LIB_EXCLUDED:
                continue
            if stat.S_ISDIR(_entry(path).st_mode):
                pending.append(path)
            elif path.suffix.casefold() == ".py":
                files.add(path.relative_to(engine))
    return {path: _file_hash(engine / path, is_cancelled) for path in sorted(files)}


@dataclass(frozen=True)
class WorkerInputs:
    engine: Path
    msvc: Path
    kits: Path
    label: str
    version: str
    changelist: int

    def _identity(self, is_cancelled, plugins):
        seeds = (self.engine / unreal_adapter.VERSION_REL, self.engine / unreal_adapter.EDITOR_MODULES_REL,
                 self.engine / _UBT, self.engine / unreal_adapter.CMD_REL,
                 self.msvc / _MSVC_BIN / "cl.exe", self.msvc / _MSVC_BIN / "link.exe",
                 self.kits / _SDK_BIN / "rc.exe")
        identity = {"recipe": _RECIPE_VERSION, "version": self.version, "changelist": self.changelist,
                    "msvc": _COMPILER_VERSION, "sdk": _SDK_VERSION,
                    "seeds": {str(path): _file_hash(path, is_cancelled) for path in seeds}}
        if plugins:
            identity["plugins"] = {path.as_posix(): digest for path, digest in plugins.items()}
        python = _python_runtime(self.engine, plugins, is_cancelled)
        if python:
            identity["python_runtime"] = {path.as_posix(): digest for path, digest in python.items()}
        return identity

    def _plan(self, plugins, identity):
        engine_paths = {*_ENGINE_INPUTS, *_editor_files(self.engine), *(path.parent for path in plugins),
                        *map(Path, identity.get("python_runtime", {}))}
        msvc_paths = (_MSVC_BIN, Path("include"), Path("lib/x64"))
        sdk_paths = (_SDK_BIN, Path("Include") / _SDK_VERSION,
                     *(Path("Lib") / _SDK_VERSION / path for path in ("um/x64", "ucrt/x64")))
        return ([(self.engine / path, Path("ue") / path) for path in sorted(engine_paths)]
                + [(self.msvc / path, Path("sdk") / _MSVC_DEST / path) for path in msvc_paths]
                + [(self.kits / path, Path("sdk") / _SDK_DEST / path) for path in sdk_paths])

    def prepare(self, project_dir: Path, is_cancelled, *, plugins=None, progress=None, confirm_ready=None,
                snapshot_bytes=0) -> Path:
        """Publish a ready tree atomically. Never reuse partial or damaged inputs."""
        plugins = dict(plugins or {})
        for path in plugins:
            if (not path.parent.is_relative_to(_PLUGIN_ROOT) or path.parent == _PLUGIN_ROOT
                    or ".." in path.parts or path.parts[len(_PLUGIN_ROOT.parts)].casefold() == "marketplace"
                    or path.suffix.casefold() != ".uplugin"):
                raise StorageError("descritor de plugin fora do recorte permitido de Engine/Plugins")
        plugin_files = {Path("ue") / path for path in plugins}
        try:
            project_dir = godot._local_path(project_dir)
            project_key = _root_key(project_dir)
            if any(project_dir.is_relative_to(source) or source.is_relative_to(project_dir)
                   for source in (self.engine, self.msvc, self.kits)):
                raise StorageError("o armazenamento precisa estar separado das instalações Unreal e SDK")
            _check_cancelled(is_cancelled)
            _validate_root(project_dir, project_key)
            parent = project_dir / "unreal_worker"
            if not os.path.lexists(parent):
                parent.mkdir(exist_ok=True)
            parent = godot._local_path(parent)
            with _publish_lock(parent, is_cancelled, progress) as lease:
                _validate_root(project_dir, project_key)
                _recover_staging(parent, lease)
                if progress:
                    progress("inspecting_installation", None, None, None, None)
                identity = self._identity(is_cancelled, plugins)
                key = _generation_key(identity)
                required_digests = _required_engine_digests(identity)
                files, directories, size = _inventory(self._plan(plugins, identity), is_cancelled)
                if not plugin_files <= files.keys():
                    raise StorageError("um descritor de plugin Unreal desapareceu durante a preparação")
                cached = _reusable_cache(parent, key, identity, files, directories, is_cancelled, progress)
                if cached is not None:
                    if confirm_ready:
                        confirm_ready()
                    return cached
                required = size + snapshot_bytes + WORKER_DISK_RESERVE_BYTES
                free = shutil.disk_usage(parent).free
                if free < required:
                    raise StorageError(
                        f"espaço local insuficiente para preparar a Unreal em {parent}. "
                        f"Disponível {free} bytes, mínimo {required} bytes com a reserva para "
                        "o Windows, build e Automation. Libere espaço nesse volume e tente novamente."
                    )
                destination = parent / (key + "-" + uuid4().hex[:8])
                _validate_root(project_dir, project_key)
                with TemporaryDirectory(prefix=".unreal-", dir=parent) as temporary:
                    staging = godot._local_path(Path(temporary))
                    _record_staging(lease, staging)
                    (staging / "work").mkdir()
                    for folder in sorted(directories):
                        (staging / folder).mkdir(exist_ok=True)
                    def copy(item):
                        relative, (source, signature) = item
                        _check_cancelled(is_cancelled)
                        with (staging / relative).open("xb") as output:
                            digest = _stream(source, signature, is_cancelled, output)
                        if relative in required_digests and digest != required_digests[relative]:
                            if relative in plugin_files:
                                raise StorageError("um descritor de plugin Unreal mudou durante a preparação")
                            raise StorageError("um arquivo do runtime Python mudou durante a preparação")
                        return relative.as_posix(), (signature, digest)

                    with _file_results(files, copy, progress, "copying_inputs") as copied:
                        entries = dict(copied)
                    if self._identity(is_cancelled, plugins) != identity:
                        raise StorageError("a instalação Unreal ou o compilador mudou durante a preparação")
                    manifest = redact(json.dumps({"identity": identity, "files": entries})).encode("utf-8")
                    if len(manifest) > _MAX_MANIFEST:
                        raise StorageError("manifesto dos insumos Unreal acima do limite de preparação local")
                    _validate_root(project_dir, project_key)
                    (staging / _MANIFEST).write_bytes(manifest)
                    _check_cancelled(is_cancelled)
                    if confirm_ready:
                        confirm_ready()
                    _validate_root(project_dir, project_key)
                    staging.rename(destination)
                _record_staging(lease)
                return godot._local_path(destination)
        except OSError as exc:
            raise StorageError("não foi possível preparar os insumos da Unreal no armazenamento local") from exc

    def verified_existing_installation(self, project_dir, root, is_cancelled, *, plugins=None):
        """Verify the exact generation that produced a retained build without creating a replacement."""
        root = godot._local_path(root)
        parent = godot._local_path(project_dir / "unreal_worker")
        plugins = plugins or {}
        identity = self._identity(is_cancelled, plugins)
        if root.parent != parent or not re.fullmatch(_generation_key(identity) + r"-[0-9a-f]{8}", root.name):
            raise StorageError("a geração do build preservado diverge do toolchain instalado")
        state = unreal_adapter._prepared_operation_state(root)
        if state != "ready":
            action = ("aguarde o término da operação nesta cópia" if state == "active" else
                      "retome a edição preservada e compile em uma nova cópia preparada antes de solicitar a Automation")
            raise FieldError("build_run_id", f"a área do build preservado está em estado {state}",
                             "um build íntegro em uma área pronta do mesmo worker", action, status=409)
        files, directories, _ = _inventory(self._plan(plugins, identity), is_cancelled)
        if (not _cache_matches(root, identity, files, directories, is_cancelled, None)
                or unreal_adapter._prepared_operation_state(root) != "ready"):
            raise StorageError("a cópia usada pelo build preservado está indisponível ou mudou")
        return self.installation(root)

    def installation(self, root: Path) -> dict:
        engine = godot._local_path(godot._local_path(root) / "ue")
        staged = unreal_adapter.read_install(engine, self.label)
        origin = unreal_adapter._editor_engine_evidence(self.engine)
        evidence = unreal_adapter._editor_engine_evidence(engine)
        if (not staged.get("verified") or (staged["version"], staged["changelist"]) != (self.version, self.changelist)
                or origin is None or evidence is None or {**origin, "root": str(engine)} != evidence):
            raise StorageError("a cópia da engine não corresponde à instalação Unreal descoberta")
        return staged

    def build(self, root: Path, work: Path, project: Path) -> unreal_adapter._PreparedBuildInputs:
        root, work, project = map(godot._local_path, (root, work, project))
        if not work.is_relative_to(root / "work") or project.parent != work:
            raise StorageError("o snapshot precisa de uma pasta de trabalho separada dentro da área Unreal")
        engine = godot._local_path(root / "ue")
        sdk = godot._local_path(root / "sdk")
        msvc_bin = sdk / _MSVC_DEST / _MSVC_BIN
        scope = _BuildPlanScope(engine, work, project, sdk, msvc_bin / "cl.exe", msvc_bin / "link.exe",
                                sdk / _SDK_DEST / _SDK_BIN / "rc.exe", engine / _DOTNET / "dotnet.exe",
                                engine / _UBT, engine / _RESOURCE)
        return unreal_adapter._PreparedBuildInputs(scope, _COMPILER_VERSION, _SDK_VERSION)


def _registry_paths(key, value):
    import winreg

    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as entry:
                path, kind = winreg.QueryValueEx(entry, value)
        except OSError:
            continue
        if kind == winreg.REG_SZ and isinstance(path, str):
            yield Path(path)


def _product_version(path):
    import ctypes as ct
    from ctypes import wintypes as wt

    api = ct.WinDLL("version.dll", winmode=0x800)
    size_info = api.GetFileVersionInfoSizeW
    size_info.argtypes = (wt.LPCWSTR, ct.POINTER(wt.DWORD))
    size_info.restype = wt.DWORD
    read_info = api.GetFileVersionInfoW
    read_info.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID)
    read_info.restype = wt.BOOL
    query = api.VerQueryValueW
    query.argtypes = (wt.LPCVOID, wt.LPCWSTR, ct.POINTER(wt.LPVOID), ct.POINTER(wt.UINT))
    query.restype = wt.BOOL
    size = size_info(str(path), ct.byref(wt.DWORD()))
    if not 0 < size <= 1024**2:
        return None
    buffer = ct.create_string_buffer(size)
    address, length = wt.LPVOID(), wt.UINT()
    if not read_info(str(path), 0, size, buffer) or not query(buffer, "\\", ct.byref(address), ct.byref(length)):
        return None
    fixed_info_size = ct.sizeof(wt.DWORD) * 13
    if length.value < fixed_info_size or not address.value:
        return None
    info = (wt.DWORD * 13).from_address(address.value)
    if info[0] != 0xFEEF04BD:
        return None
    return f"{info[4] >> 16}.{info[4] & 0xffff}.{info[5] >> 16}"


def _find_root(candidates, required, version):
    for path in candidates:
        try:
            path = godot._local_path(path)
            if all(_product_version(godot._local_path(path / name)) == version for name in required):
                return path
        except (OSError, StorageError):
            continue
    return None


def discover(install: dict) -> WorkerInputs | None:
    """Find the locally installed toolchain supported by the contained UE 5.9 recipe."""
    if os.name != "nt" or not isinstance(install, dict) or not install.get("verified"):
        return None
    try:
        engine = godot._local_path(Path(install["root"]))
        evidence = unreal_adapter._editor_engine_evidence(engine)
        if not evidence or not evidence["version"].startswith("5.9."):
            return None
        if (evidence["version"], evidence["changelist"]) != (install.get("version"), install.get("changelist")):
            return None
        if not all(godot._local_path(engine / name).is_file() for name in (_UBT, _RESOURCE, _DOTNET / "dotnet.exe")):
            return None
        program_files = Path(os.environ.get("ProgramFiles(x86)", ""))
        vs_roots = list(_registry_paths(r"SOFTWARE\Microsoft\VisualStudio\SxS\VS7", "17.0"))
        vs_roots.extend((program_files / "Microsoft Visual Studio/2022").glob("*") if program_files.is_absolute() else ())
        msvc = _find_root((root / "VC/Tools/MSVC" / _MSVC_PACKAGE for root in vs_roots),
                          (_MSVC_BIN / "cl.exe", _MSVC_BIN / "link.exe"), _COMPILER_VERSION)
        kits_roots = list(_registry_paths(r"SOFTWARE\Microsoft\Windows Kits\Installed Roots", "KitsRoot10"))
        kits_roots.append(program_files / "Windows Kits/10")
        kits = _find_root(kits_roots, (_SDK_BIN / "rc.exe",), _SDK_VERSION.rsplit(".", 1)[0])
        if msvc is not None and kits is not None:
            return WorkerInputs(engine, msvc, kits, str(install.get("label", "")), evidence["version"], evidence["changelist"])
    except (OSError, StorageError, KeyError, TypeError):
        return None
    return None
