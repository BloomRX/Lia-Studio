"""Gramática das operações locais de Git usadas pelas fixtures."""
import hashlib
import os
from pathlib import Path
import re

from .bench import HISTORY, REPO, inside

_HASH = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_BRANCH = re.compile(r"lia/agent/[a-zA-Z0-9_-]+\Z")
_CONFIG = {
    "core.fsmonitor=false", f"core.hooksPath={os.devnull}", "submodule.recurse=false",
    "protocol.allow=never", "commit.gpgSign=false", "user.name=Fixture", "user.name=Lia Fixture",
    "user.name=Lia Studio", "user.name=t", "user.email=fixture@example.invalid",
    "user.email=t@t", "user.email=studio@lia.local",
}
_FLAGS = {
    "diff": {"--cached", "--no-renames", "--no-ext-diff", "--no-textconv", "--name-only",
             "-z", "--stat", "--binary", "--quiet"},
    "status": {"--porcelain", "--porcelain=v1", "--porcelain=v2", "--branch", "-z",
               "--no-renames", "--untracked-files=no", "--untracked-files=normal", "--untracked-files=all",
               "--ignore-submodules=none", "--ignore-submodules=dirty", "--ignored=matching"},
}
_FIXED = {
    ("init", "-q"), ("init", "-qb", "fixture"), ("init", "-q", "-b", "worker"),
    ("init", "-q", "-b", "fixture"), ("init", "-q", "-b", "fixture-pie"),
    ("config", "--null", "--name-only", "--get-regexp", r"^filter\."),
    ("config", "--local", "--get", "remote.origin.url"),
    ("config", "filter.fixture.process", "nonexistent-fixture-filter"),
    ("config", "filter.fixture.process"), ("config", "filter.fixture.required", "true"),
    ("config", "core.autocrlf", "false"), ("checkout", "--quiet", "HEAD"),
    ("checkout", "-q", "fixture"), ("show", ":Module.cpp"), ("write-tree",),
    ("rev-parse", "HEAD"), ("rev-parse", "HEAD^{tree}"), ("rev-parse", "--short", "HEAD"),
    ("rev-parse", "--show-toplevel"), ("rev-parse", "--abbrev-ref", "HEAD"),
    ("rev-parse", "--path-format=absolute", "--git-common-dir"), ("symbolic-ref", "--short", "HEAD"),
    ("branch", "--show-current"), ("branch", "--list", "lia/agent/*"),
    ("ls-files",), ("ls-files", "-v", "--stage", "-z"),
    ("worktree", "list", "--porcelain"), ("add", "-A"), ("add", "--all"),
    ("add", "."), ("add", "a.txt"), ("add", "Asset.uasset"),
    ("add", "-A", "--", ".", ":(exclude,top,literal).lia-engine-requests.json"),
}


def _local(path, root):
    return (Path(path).is_absolute() and ".." not in Path(path).parts and Path(path) != root
            and inside(path, root))


def _local_repository(target, root):
    # Um worktree pode ter .git como arquivo, com o destino e o diretório
    # comum fora da árvore. Git faz essa descoberta sem passar pelo audit.
    for directory in (target, *target.parents):
        if directory == root:
            break
        marker = directory / ".git"
        if not marker.exists():
            continue
        if not inside(marker, root):
            return False
        if marker.is_file():
            with marker.open(encoding="utf-8") as stream:
                text = stream.read(4096).strip()
            if not text.startswith("gitdir: "):
                return False
            marker = directory / text[8:]
            if not inside(marker, root):
                return False
        common = marker / "commondir"
        if common.is_file():
            with common.open(encoding="utf-8") as stream:
                if not inside(marker / stream.read(4096).strip(), root):
                    return False
        break
    return True


def _allowed(args, target, root, *, literal=False):
    if not args:
        return False
    if tuple(args) in _FIXED:
        return True
    cmd, *tail = args
    sha = _HASH.fullmatch

    def files(names):
        return bool(names) and all(n and not n.startswith(("-", ":", "/", "\\"))
                                   and ":" not in n and ".." not in Path(n).parts
                                   and inside(target / n, root) for n in names)

    if cmd == "worktree":
        if tail[:2] == ["remove", "--force"]:
            return len(tail) == 3 and _local(tail[2], root)
        return (len(tail) in (4, 5) and (tail[:-2] in (["add", "--detach"], ["add", "-q", "--detach"])
                or (tail[:2] == ["add", "-b"] and len(tail) == 5 and _BRANCH.fullmatch(tail[2])))
                and _local(tail[-2], root) and (tail[-1] == "HEAD" or sha(tail[-1])))
    if cmd == "branch":
        return len(tail) == 2 and tail[0] in ("-D", "--list") and _BRANCH.fullmatch(tail[1])
    if cmd == "update-ref":
        return (len(tail) == 3 and tail[0].startswith("refs/heads/")
                and _BRANCH.fullmatch(tail[0][11:]) and all(map(sha, tail[1:])))
    if cmd == "commit":
        return tail[:-1] in (["-qm"], ["-q", "-m"]) and not tail[-1].startswith("-")
    if cmd == "commit-tree":
        return (len(tail) in (5, 7) and sha(tail[0]) and tail[1] == "-p" and sha(tail[2])
                and all(tail[i] == "-m" and not tail[i + 1].startswith("-") for i in range(3, len(tail), 2)))
    if cmd == "add":
        return tail[:1] == ["--"] and files(tail[1:])
    if cmd == "diff":
        return bool(tail) and all(a in _FLAGS[cmd] or sha(a) for a in tail)
    if cmd == "status":
        split = tail.index("--") if "--" in tail else len(tail)
        return (all(a in _FLAGS[cmd] for a in tail[:split])
                and (split == len(tail) or files(tail[split + 1:])))
    if cmd == "ls-tree" and tail[:2] == ["-z", "--full-tree"]:
        # O worker também verifica o descritor antes do primeiro commit da fixture.
        descriptor = (literal and len(tail) == 5 and tail[2] == "HEAD"
                      and Path(tail[4]).name == tail[4] and Path(tail[4]).suffix.lower() == ".uproject")
        return (len(tail) >= 5 and (descriptor or sha(tail[2])) and tail[3] == "--"
                and files(tail[4:]))
    if cmd == "grep":
        version = "version https://git-lfs.github.com/spec/v1"
        return (tail == ["--cached", "--no-textconv", "--no-recurse-submodules", "-l", "-z",
                         "-F", "-e", version, "--"] or
                (tail[:-2] == ["--no-color", "--no-column", "--no-textconv", "--no-recurse-submodules",
                               "-a", "-h", "-n", "-A2", "-F", "-e", version]
                 and sha(tail[-2]) and tail[-1] == "--"))
    if cmd == "remote":
        # A fixture só grava uma origem declarativa. Nenhum transporte é permitido.
        return (len(tail) == 3 and tail[:2] == ["add", "origin"] and
                re.fullmatch(r"https://github\.com/BloomRX/[\w-]+\.git", tail[2]))
    if cmd == "merge-base":
        return len(tail) == 3 and tail[0] == "--is-ancestor" and all(map(sha, tail[1:]))
    return (args[:-1] in (["read-tree"], ["checkout", "-q", "--detach"], ["ls-tree", "-r", "-l", "-z"],
                          ["cherry-pick", "--no-commit"], ["show", "-s", "--format=%s"],
                          ["rev-list", "--parents", "-1"]) and sha(args[-1]))


def _chat_fixture(suite, target, root):
    return (suite == "test_conversation_flow" and target == root / "Atlas"
            or suite == "test_conversation_tasks" and target.parent.parent == root / "tmp"
            and re.fullmatch("lia-chat-[0-9a-f]{32}", target.parent.name) and target.name == "repo")


def _delivery(args, suite):
    """Somente repositórios descartáveis do Chat. Não ampliar a gramática dos outros testes."""
    if _new_project(args) or tuple(args) in {
            ("symbolic-ref", "HEAD"), ("rev-parse", "--absolute-git-dir"), ("update-index", "--refresh")}:
        return True
    if suite == "test_conversation_tasks" and tuple(args) in {
            ("restore", "--staged", "rascunho"), ("branch", "outra"), ("rev-parse", "refs/heads/main"),
            ("symbolic-ref", "HEAD", "refs/heads/outra"), ("symbolic-ref", "HEAD", "refs/heads/main")}:
        return True
    if len(args) < 3 or not all(_HASH.fullmatch(v) for v in args[-2:]):
        return False
    return (args[:-2] in (["read-tree", "-m", "-u"], ["read-tree", "-n", "-m", "-u"],
                         ["update-ref", "--no-deref", "refs/heads/main"],
                         ["diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--numstat"])
            or suite == "test_conversation_tasks" and args[:-2] == ["update-ref", "refs/heads/main"])


def _coord_patch(policy, args, target):
    # Única aplicação local do diff fixado. Nenhuma opção, repositório,
    # destino redirecionado ou arquivo do Hub fora do TEMP da fixture.
    patch = REPO / "docs/propostas/higiene-leases.patch"
    if (policy.suite != "test_coord_copy" or args != ["apply", str(patch)]
            or target.parent != policy.root / "tmp" or target.resolve() != target
            or not (policy.root / "alethe/higiene.py").is_file()
            or any((p / ".git").exists() for p in (target, target.parent, policy.root))):
        return False
    folder = target / "src/lia_agenthub/adapters"
    original, added = folder / "higiene.py", folder / "fila_higiene.py"
    return (original.resolve() == original and original.is_file() and original.stat().st_nlink == 1
            and not os.path.lexists(added) and patch.resolve() == patch
            and hashlib.sha256(patch.read_bytes()).hexdigest()
            == "06a5e099c7105c8af84e5a78cbd920f554452b892c7456fc691db660c6e33685")


def prepare(policy, args, cwd, env):
    root = policy.root
    if cwd == REPO and args == ["ls-files", "-z"]:
        args = ["-C", str(REPO), *args]
    target = cwd
    rest = args[:]
    seen_c = False
    literal = False
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        if option == "-C" and rest and not seen_c:
            target = Path(rest.pop(0))
            seen_c = True
        elif option == "-c" and rest:
            value = rest.pop(0)
            if value not in _CONFIG and not re.fullmatch(
                    r"filter\.[\w.-]{1,80}\.(?:(?:clean|smudge|process)=|required=false)", value):
                policy.deny("git -c")
        elif option == "--literal-pathspecs":
            literal = True
        elif option == "--no-replace-objects" and seen_c and _chat_fixture(policy.suite, target, root):
            continue
        elif option != "--no-optional-locks":
            policy.deny("git opção global")
    if target == REPO:
        prefix = ["--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(REPO)]
        archive = (policy.suite == "--history" and any(
            args == ["-C", str(REPO), "archive", "--format=zip", sha, "app"]
            for sha in HISTORY.values()))
        if not archive and args not in (["-C", str(REPO), "ls-files", "-z"], [*prefix, "rev-parse", "HEAD"],
                        [*prefix, "status", "--porcelain", "--untracked-files=no"]):
            policy.deny("git checkout")
    elif (not _local(target, root) or not (_allowed(rest, target, root, literal=literal)
          or _coord_patch(policy, args, target)
          or _chat_fixture(policy.suite, target, root) and _delivery(rest, policy.suite))
          or not _local_repository(target, root)):
        policy.deny("git argumentos")

    safe = dict(GIT_CONFIG_GLOBAL=str(root / "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                GIT_CEILING_DIRECTORIES=str(root), GIT_ALLOW_PROTOCOL="",
                GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    if not inside(safe["GIT_CONFIG_GLOBAL"], root):
        policy.deny("git configuração")
    for key, value in env.items():
        if key == "GIT_INDEX_FILE" and target != REPO and _local(value, root):
            continue
        if key.upper().startswith("GIT_") and safe.get(key) != value:
            policy.deny("git ambiente")
    env.update(safe)
    return [policy.git, *args], root if cwd == REPO else cwd, env


def _new_project(args):
    """Somente o histórico vazio da pasta nova usada na prova de integração."""
    return (args == ["init", "--template=", "--initial-branch=main"]
            or len(args) == 4 and _HASH.fullmatch(args[1]) and args[0] == "commit-tree"
            and args[2:] == ["-m", "Projeto criado pelo Lia Studio"]
            or len(args) == 4 and args[:2] == ["update-ref", "refs/heads/main"]
            and _HASH.fullmatch(args[2]) and args[3] == "0" * len(args[2]))
