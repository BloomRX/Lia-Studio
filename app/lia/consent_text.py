"""Texto nativo. Só o Studio define perguntas, rótulos e quebras de linha."""
import hashlib
import posixpath
import unicodedata

from .storage import StorageError


def normalized(value):
    text = unicodedata.normalize("NFC", str(value))
    # Inclui controles bidi, separadores de linha e parágrafo, espaços
    # não separáveis e surrogates isolados recebidos por JSON.
    clean = "".join(" " if c.isspace() else c for c in text
                    if c.isspace() or unicodedata.category(c) not in ("Cf", "Cc", "Cs"))
    return " ".join(clean.split())


def field(label, value, *, limit=96, exact=False):
    # Preserve inclusive espaços repetidos em caminhos válidos. O escape das
    # aspas pode ocupar seis caracteres por símbolo, sem ampliar o escopo.
    text = str(value)
    if not exact or not text.isprintable():
        text = normalized(text)
    if not text or (exact and len(text) > limit):
        raise StorageError("simplifique os nomes ou o escopo para conferir a operação no Windows")
    suffix = " … [cortado]" if len(text) > limit else ""
    escaped = text[:limit].replace("«", r"\u00ab").replace("»", r"\u00bb")
    return f"{label}  «{escaped}»{suffix}"


def paths(label, values):
    # An actual file called "nenhuma" must never look like a read-only grant.
    return [field(label, path, limit=320, exact=True) for path in values] or [f"{label}  — nenhuma"]


def _list_summary(values):
    folder = posixpath.commonpath([posixpath.dirname(path) for path in values]) or "."
    try:
        digest = hashlib.sha256(b"".join(path.encode("utf-8") + b"\0" for path in values)).hexdigest()
    except UnicodeError:
        raise StorageError("Confira a codificação dos caminhos da lista.") from None
    return [field("Pasta comum", folder, limit=240, exact=True), field("Lista SHA-256", digest, exact=True)]


def contract(title, name, config, *, workspace=None, scope=None, accounts=(), selection=None):
    agents = scope["agents"] if scope else sorted(config["agents"])
    actions = scope["engine_actions"] if scope else []
    reach = scope.get("request_id", "próximos pedidos neste escopo") if scope else "contrato do projeto"
    lines = [title, field("Projeto", name), field("Alcance", reach),
             field("Operações de engine", ", ".join(actions) or "nenhuma", exact=True, limit=256),
             field("Edições paralelas", "sim" if config.get("parallel_edits", True) else "não"),
             "O conteúdo pode ser enviado ao provedor. Orçamento adicional US$ 0."]
    if workspace:
        lines.append(field("Raiz Git", workspace, limit=320, exact=True))
    if scope and scope["write_roots"]:
        label = "Quantidade de arquivos" if scope.get("conversation_mode") else "Quantidade de caminhos"
        lines.append(field(label, len(scope["write_roots"])))
        lines.extend(_list_summary(scope["write_roots"]))
    for agent in agents:
        client = config["agents"][agent]
        lines.extend([field("Agente", agent), field("Cobrança", client["billing"]),
                      field("Orçamento equivalente", f"US$ {client['max_budget_usd']}"),
                      field("Duração máxima", f"{client['timeout_s']} s"),
                      field("Modelo do contrato", client["model"] or "padrão do cliente"),
                      field("Executável", client["executable"], limit=320, exact=True)])
    if not agents:
        lines.extend(field(label, "sem agente") for label in ("Cobrança", "Orçamento", "Duração", "Modelo"))
    if selection:
        lines.extend([field("Modelo do pedido", selection["model"] or "padrão do cliente"),
                      field("Esforço", selection["effort"] or "padrão do cliente")])
    for account in accounts:
        lines.append(field(f"Conta ({account['agent']})", account["name"], limit=160, exact=True))
    if not accounts:
        lines.append(field("Conta", "sem vínculo neste contrato" if not scope else "sem conta vinculada"))
    if scope:
        lines.append("Acesso de leitura e escrita." if scope["write_roots"] else "Acesso somente para leitura.")
        lines.extend(paths("Escrita permitida", scope["write_roots"]))
    else:
        lines.extend(paths("Pasta de escrita", config["edit_roots"]))
        lines.extend(paths("Pasta de leitura", config.get("read_roots", [])))
    return "\n".join(lines)


def delivery(title, name, rid, run, digest, *, files=None, commit=None, destination=()):
    changes = ((run.get("result") or {}).get("diff") or {}).get("files", []) if files is None else files
    lines = [title, field("Projeto", name), field("Entrega", rid),
             *destination, field("Branch da tarefa", run["branch"], exact=True, limit=240),
             field("Quantidade de arquivos", len(changes)), field("Diff SHA-256", digest, exact=True)]
    if commit:
        lines.append(field("Commit", commit, exact=True))
    if files is not None:
        if changes:
            lines.extend(_list_summary(changes))
        lines.extend(paths("Arquivo", changes))
    return "\n".join(lines)
