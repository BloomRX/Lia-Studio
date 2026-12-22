#!/usr/bin/env python3
"""Launcher da Lia Studio.

Inicia o servidor local (stdlib puro). Para abrir a interface, acesse o endereço
impresso no terminal. Para empacotar no destino Windows, envolva este script com
Tauri/Electron ou gere um executável (PyInstaller/Nuitka) — a camada visual é a
mesma servida aqui.

Uso:
    python run.py            # porta 8080 (ou env PORT)
    HOST=0.0.0.0 PORT=8080 python run.py  # somente para preview/rede confiável
"""
import argparse
import getpass
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.lia import engine_process
from app.lia.env_contract import ContractError, Profile, emit_error, env_for, owner_guard, redact
from app.lia.local_server import OWNER_TOKEN, active, enroll_owner, reset_owner
from app.lia.storage import StorageError, default_projects_dir, resolve_root, storage_id  # noqa: E402


def coordinator_environment(parent, port):
    return env_for(Profile.COORDINATOR, parent, {"HOST": "127.0.0.1", "PORT": str(port)})


def _headless_status(port, expected_store):
    # On Windows, a connection to a vacant loopback port can time out.
    with socket.socket() as probe:
        if os.name == "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            pass
        else:
            return None
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
    try:
        try:
            connection.connect()
        except ConnectionRefusedError:
            return None
        connection.request("GET", "/api/headless/status")
        response = connection.getresponse()
        payload = json.loads(response.read(4097))
    except (OSError, ValueError, http.client.HTTPException):
        raise ValueError("a porta está em uso por um serviço incompatível") from None
    finally:
        connection.close()
    identity = {"api": "lia-studio-headless", "version": 1, "store": expected_store}
    if response.status != 200 or not isinstance(payload, dict) or any(payload.get(key) != value for key, value in identity.items()):
        raise ValueError("a porta está em uso por outro serviço ou por outro armazenamento do Studio")
    return payload


def _instance(port, expected_store):
    payload = _headless_status(port, expected_store)
    if payload is None:
        return False
    if payload.get("mode") != "coordinator":
        raise ValueError("o modo do proprietário está ativo nesta porta; encerre-o antes de iniciar o coordenador")
    return True


def _service_port(root, fallback, *, require_claim=False):
    busy, info = active(root)
    if not busy:
        if require_claim:
            raise ValueError("a operação exige que o serviço ativo detenha o armazenamento local")
        return fallback
    if info is None:
        raise TimeoutError("aguarde a descoberta da instância do Studio")
    if info["host"] != "127.0.0.1" or not 1 <= info["port"] <= 65535:
        raise ValueError("o armazenamento já está em uso por um Studio fora de loopback")
    return info["port"]


def ensure(port):
    root = default_projects_dir()
    expected_store = storage_id(root)
    port = _service_port(root, port)
    if _instance(port, expected_store):
        return {"url": f"http://127.0.0.1:{port}", "state": "reused"}
    env = coordinator_environment(os.environ, port)
    script = Path(__file__).resolve()
    # Fixar a mesma raiz absoluta mesmo se a seleção do pai era relativa.
    command = [sys.executable, str(script), "--coordinator", "--coordinator-root", str(root)]
    owner_guard.reject(command)
    bootstrap = (engine_process.start(command, script.parent, env, handoff=True)
                 if os.name == "nt" else None)
    launcher = None if bootstrap else subprocess.Popen(
        command, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    handed_off = False
    try:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            try:
                listening_port = _service_port(root, port)
                if _instance(listening_port, expected_store):
                    if bootstrap:
                        bootstrap.handoff()
                    handed_off = True
                    return {"url": f"http://127.0.0.1:{listening_port}", "state": "ready"}
            except TimeoutError:
                pass  # A competing startup can own the port before it answers.
            time.sleep(0.15)
        raise ValueError("o Studio não respondeu dentro do prazo")
    finally:
        if bootstrap:
            bootstrap.close()
        elif not handed_off and launcher.poll() is None:
            try:
                launcher.terminate()
            except ProcessLookupError:
                pass
            try:
                launcher.wait(timeout=4)
            except subprocess.TimeoutExpired:
                try:
                    launcher.kill()
                except ProcessLookupError:
                    pass
                try:
                    launcher.wait(timeout=4)
                except subprocess.TimeoutExpired as exc:
                    raise ValueError("o encerramento do servidor recém-iniciado não foi confirmado") from exc


def stop(port):
    root = default_projects_dir()
    expected_store = storage_id(root)
    port = _service_port(root, port)
    if not _instance(port, expected_store):
        return {"state": "stopped"}, 0
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("POST", "/api/headless/stop", '{"confirm":true}', {"Content-Type": "application/json"})
        response = connection.getresponse()
        payload = json.loads(response.read(8192))
        if response.status != 202:
            return payload, 1
    finally:
        connection.close()
    from app.lia.runtime_owner import SHUTDOWN_SECONDS
    deadline = time.monotonic() + SHUTDOWN_SECONDS + 1
    while time.monotonic() < deadline:
        busy, _ = active(root)
        if not busy:
            return {"state": "stopped"}, 0
        time.sleep(0.15)
    return {"error": "o serviço ainda está encerrando"}, 1


def _confirm_owner_reset(root):
    print(redact(f"Armazenamento: {root}"))
    print("A credencial anterior será invalidada e as autorizações emitidas antes da redefinição serão suspensas.")
    try:
        return input("Digite REDEFINIR CREDENCIAL para continuar com o Windows Hello: ") == "REDEFINIR CREDENCIAL"
    except (EOFError, KeyboardInterrupt):
        return False


def _owner_console():
    # Write the one-time handoff to the controlling terminal, outside stdout/stderr.
    device = "CONOUT$" if os.name == "nt" else "/dev/tty"
    return open(device, "w", encoding="ascii")


def _policy_port(root, fallback):
    port = _service_port(root, fallback, require_claim=True)
    status = _headless_status(port, storage_id(root))
    if not status or status.get("mode") not in ("coordinator", "owner"):
        raise ValueError("a política exige uma instância local ativa do Lia Studio neste armazenamento")
    if status.get("owner_channel") != "available":
        raise ValueError("a instância ativa não oferece o canal do proprietário")
    return port


def _policy_bad_request(response, limit):
    # A porta local pode responder com texto arbitrário. Só reproduzir diagnósticos
    # fixos da política, nunca os valores devolvidos em campos livres.
    from app.lia.project_source import UNRECOGNIZED

    fallback = "a instância local recusou os dados da política"
    raw = response.read(limit + 1)
    try:
        payload = json.loads(raw) if len(raw) <= limit else None
    except (ValueError, RecursionError):
        return fallback
    reason = payload.get("error") if isinstance(payload, dict) else None
    public = {
        UNRECOGNIZED,
        "informe um descritor diretamente quando a pasta não identificar um jogo único",
        "a pasta tem muitas entradas; informe o descritor diretamente",
        "selecione o descritor Unreal, Godot ou Unity",
        "descritor externo inválido, vazio ou acima de 256 KiB",
        "descritor inválido; nenhum projeto ou engine foi executado",
        "caminho local ausente ou inacessível",
        "componente de caminho local inválido",
        "use um caminho absoluto e local, sem UNC ou atalhos de caminho",
        "links, junctions e pontos de redirecionamento não são permitidos",
        "o projeto precisa estar em uma pasta local de desenvolvimento",
        "o projeto precisa estar em um repositório Git local elegível",
        "o projeto e o armazenamento do Studio devem estar em pastas separadas",
        "a raiz Git e o armazenamento do Studio devem estar em pastas separadas",
        "a pasta se sobrepõe a um projeto ou worktree",
        "mais de um projeto do Studio já usa este editor; resolva o vínculo existente",
        "o descritor mudou durante a confirmação; gere outra prévia",
        "reabra o projeto antes de definir a política",
        "informe uma lista de nomes distintos de contas existentes",
        "accounts: a conta informada não está cadastrada",
        "accounts: um nome não identifica uma conta única",
        "accounts: a conta precisa estar habilitada, autenticada e limitada à assinatura",
        "accounts: o executável oficial de um agente não foi localizado",
        "accounts: um executável autorizado está indisponível",
        "informe de 1 a 24 arquivos para o escopo de edição",
        "informe caminhos de arquivos relativos à raiz Git",
        "caminho de edição inválido; use arquivos relativos à raiz Git",
        "o escopo contém caminhos de edição sobrepostos",
        "os caminhos de edição excedem o tamanho do escopo",
        "engine_actions inválido no escopo de desenvolvimento",
        "nesta política, as operações de engine exigem projeto Unreal",
    }
    return reason if isinstance(reason, str) and reason in public else fallback


def _submit_development_policy(port, token, body):
    limit = 64 * 1024
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    connection.set_debuglevel(0)
    try:
        connection.request("POST", "/api/headless/development-policy", json.dumps(body),
                           {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status not in (200, 201):
            action = {
                403: "verifique a credencial local do proprietário",
                404: "a instância ativa ainda não oferece a configuração por política",
                409: "a configuração mudou ou entra em conflito com a política atual; revise a prévia",
                503: "o serviço local está indisponível para configurar a política",
            }.get(response.status, "a instância local recusou a política")
            if response.status == 400:
                action = _policy_bad_request(response, limit)
            raise ValueError(f"HTTP {response.status}: {action}")
        raw = response.read(limit + 1)
        if len(raw) <= limit:
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = None
            if isinstance(payload, dict):
                return payload
        raise ValueError("resposta inválida ao configurar a política")
    except (OSError, http.client.HTTPException):
        raise ValueError("não foi possível confirmar a resposta da instância local") from None
    finally:
        connection.close()


def _policy_summary(policy, state, token):
    workspace, accounts = policy.get("workspace"), policy.get("accounts")
    roots, actions = policy.get("write_roots"), policy.get("engine_actions")
    revision = policy.get("revision")
    if (policy.get("state") != state
            or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision)
            or not isinstance(workspace, str) or not Path(workspace).is_absolute()
            or not isinstance(accounts, list) or not accounts
            or any(not isinstance(item, dict) or not isinstance(item.get("name"), str)
                   or item.get("agent") not in ("codex", "claude") for item in accounts)
            or not isinstance(roots, list) or not roots or any(not isinstance(path, str) for path in roots)
            or not isinstance(actions, list) or any(action not in ("build", "test", "mcp_read", "mcp_add_tag") for action in actions)
            or type(policy.get("additional_budget_usd")) is not int or policy["additional_budget_usd"] != 0):
        raise ValueError("resposta inválida da política ou orçamento adicional diferente de zero")
    summary = {"workspace": workspace, "accounts": [{"name": item["name"], "agent": item["agent"]} for item in accounts],
               "write_roots": roots, "engine_actions": actions, "additional_budget_usd": 0}
    if token in json.dumps([summary, revision], ensure_ascii=False):
        raise ValueError("resposta inválida ao configurar a política")
    return summary


def _private_owner_token():
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("Credencial local do proprietário: ")
    except getpass.GetPassWarning:
        raise ValueError("a credencial exige um terminal que permita digitar sem eco") from None
    except (OSError, ValueError):
        raise ValueError("não foi possível ler a credencial local no terminal") from None
    if not OWNER_TOKEN.fullmatch(token):
        raise ValueError("credencial local em formato inválido")
    return token


def _accept_index(root, pid):
    from app.lia import local_server
    from app.lia.runtime_owner import owned_runtime

    token = _private_owner_token()
    if not local_server.owner_authorized("Bearer " + token, local_server.owner_verifier(root)):
        raise StorageError("operação reservada ao proprietário local")
    with owned_runtime(root, None, "cli") as owner:
        store = owner.storage
        if not local_server.owner_authorized("Bearer " + token, local_server.owner_verifier(root)):
            raise StorageError("a autorização mudou")
        issue = next((i for i in store.lifecycle_issues() if i["project_id"] == pid and i.get("revision")), None)
        if issue is None:
            if store.get_entry(pid) and store.kernel.current(pid)["state"] in ("open", "archived"):
                print("O estado do projeto já está confirmado. Nenhum aceite necessário.")
                return 0
            raise StorageError("sem divergência recuperável para este projeto. Confira a Integridade.")
        state = "ativo" if issue["target"] == "open" else "arquivado"
        print(redact(f"Projeto {pid}. O Studio fará um backup e aceitará o estado {state} do índice."))
        if input("Digite ACEITAR para confirmar: ") != "ACEITAR":
            return 1
        store.recover_index_state(pid, issue["revision"], confirm=True)
        print("Estado do índice aceito. Backup e decisão registrados.")
        return 0


def development_policy(args):
    root = default_projects_dir()
    port = _policy_port(root, args.port)
    token = _private_owner_token()
    body = {"path": str(Path(args.development_policy).absolute()), "accounts": args.account,
            "write_roots": args.write_root, "engine_actions": args.engine_action or []}
    # Recheck the original store after waiting for private input.
    if _policy_port(root, args.port) != port:
        raise ValueError("a instância local mudou durante a configuração")
    preview = _submit_development_policy(port, token, body)
    summary = _policy_summary(preview, "preview", token)
    print("Revise a política de desenvolvimento proposta.")
    print(redact(json.dumps(summary, ensure_ascii=False, indent=2)))
    if input("Digite APLICAR para confirmar: ") != "APLICAR":
        print("Configuração cancelada.")
        return 1
    if _policy_port(root, args.port) != port:
        raise ValueError("a instância local mudou após a prévia")
    applied = _submit_development_policy(port, token, {**body, "confirm": True, "revision": preview["revision"]})
    if _policy_summary(applied, "configured", token) != summary:
        raise ValueError("o serviço respondeu com uma política diferente da prévia")
    print("Política de desenvolvimento configurada.")
    return 0


def _request_port(root, fallback):
    port = _service_port(root, fallback, require_claim=True)
    status = _headless_status(port, storage_id(root))
    if not status or status.get("mode") not in ("coordinator", "owner"):
        raise ValueError("a solicitação exige uma instância local ativa do Lia Studio neste armazenamento")
    return port


def _run_request(args):
    from app.lia import headless_request_cli

    root = default_projects_dir()
    port = _request_port(root, args.port)

    def confirm_service():
        if _request_port(root, args.port) != port:
            raise ValueError("a instância ativa mudou; repita os mesmos argumentos")

    body = headless_request_cli.request_body(args.objective, args.verify or "", args.write_path or [])
    result, code = headless_request_cli.perform(
        root, port, args.delegate or args.result, args.account[0].strip(), body,
        label=args.request_label or "", specs=args.spec or [], submit=args.delegate is not None, confirm_service=confirm_service,
    )
    print(redact(json.dumps(result, ensure_ascii=False, indent=2)))
    return code


def _prepare(owner, paths, **options):
    from app.lia.headless_request_cli import _linked_project
    from app.lia.windows_unattended import preparation

    # Validar o lote inteiro antes de iniciar uma preparação com efeitos.
    # Pastas ausentes continuam sendo erros individuais, sem nova tentativa.
    eligible, blocked = [], []
    for index, path in enumerate(paths):
        try:
            pid = _linked_project(owner.storage, path)
        except (OSError, StorageError, ValueError) as exc:
            reason = "descritor ou vínculo local inacessível" if isinstance(exc, OSError) else str(exc)
            blocked.append((index, {"project": path, "status": "blocked", "reason": reason}))
            continue
        owner.kernel.check_preparation(pid)
        eligible.append(path)
    report = preparation(owner.storage, eligible, **options)
    for index, row in blocked:
        report["projects"].insert(index, row)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(prog="run.py", allow_abbrev=False, add_help=False,
                                     description="Servidor local do Lia Studio", exit_on_error=False)
    parser.add_argument("-h", "--help", action="store_true", help="mostra esta ajuda e encerra")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--ensure", action="store_true", help="reutiliza ou inicia o serviço do coordenador")
    modes.add_argument("--prepare-unattended", nargs="+", metavar="PASTA", help="confere em lote a preparação dos projetos para execução não assistida")
    parser.add_argument("--prepare-toolchain", action="store_true",
                        help="prepara a cópia privada da Unreal antes dos turnos de agente")
    modes.add_argument("--coordinator", action="store_true", help="roda somente a API do coordenador em primeiro plano")
    parser.add_argument("--coordinator-root", help=argparse.SUPPRESS)
    modes.add_argument("--stop", action="store_true", help="encerra o serviço do coordenador quando ocioso")
    modes.add_argument("--init-owner", action="store_true", help="gera a credencial local do proprietário antes de iniciar o serviço")
    modes.add_argument("--reset-owner", action="store_true", help="redefine a credencial local com confirmação e Windows Hello")
    modes.add_argument("--accept-index", metavar="ID", help="confirma o estado de um projeto divergente com o Studio fechado")
    modes.add_argument("--development-policy", metavar="PASTA", help="configura a política de desenvolvimento no serviço local ativo")
    modes.add_argument("--delegate", metavar="PASTA", help="delega um objetivo à conta selecionada conforme a política vigente")
    modes.add_argument("--result", metavar="PASTA", help="consulta o resultado usando os mesmos argumentos da delegação")
    parser.add_argument("--account", action="append", metavar="NOME", help="nome exato de uma conta já cadastrada; pode ser repetido")
    parser.add_argument("--write-root", action="append", metavar="CAMINHO", help="escopo de edição relativo à raiz Git; pode ser repetido")
    parser.add_argument("--engine-action", action="append", choices=("build", "test", "mcp_read", "mcp_add_tag"), help="operação Unreal autorizada; pode ser repetida")
    parser.add_argument("--objective", metavar="TEXTO", help="objetivo da solicitação")
    parser.add_argument("--verify", metavar="CRITÉRIO", help="critério de verificação opcional")
    parser.add_argument("--write-path", action="append", metavar="ARQUIVO", help="arquivo relativo à raiz Git; indica uma edição e pode ser repetido")
    parser.add_argument("--spec", action="append", metavar="ARQUIVO", help="especificação versionada da edição; pode ser repetido")
    parser.add_argument("--request-label", metavar="RÓTULO", help="distingue solicitações independentes para o mesmo objetivo")
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", "8080"))
    try:
        args, unknown = parser.parse_known_args()
    except argparse.ArgumentError:
        parser.error("argumentos inválidos; consulte --help")
    if unknown:
        parser.error("argumentos inválidos; consulte --help")
    if args.coordinator_root is not None and (not args.coordinator or not Path(args.coordinator_root).is_absolute()):
        parser.error("a raiz do coordenador exige --coordinator e caminho absoluto")
    try:
        root = resolve_root(args.coordinator_root)
    except ContractError as error:
        emit_error(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 1
    try:
        owner_guard.reject(sys.argv[1:])
    except ContractError:
        parser.error("a credencial local deve ser digitada no terminal privado")
    if args.help:
        parser.print_help()
        return 0
    if args.coordinator:
        selected = coordinator_environment(os.environ, args.port)
        os.environ.clear()
        os.environ.update(selected)
    if args.prepare_toolchain and not args.prepare_unattended:
        parser.error("use --prepare-toolchain com --prepare-unattended")
    if not 1 <= args.port <= 65535:
        parser.error("porta deve estar entre 1 e 65535")
    if args.delegate is not None or args.result is not None:
        if not (args.delegate or args.result) or not args.objective or len(args.account or []) != 1 or not args.account[0].strip():
            parser.error("informe a pasta, exatamente um --account e o --objective")
        if args.write_root or args.engine_action:
            parser.error("use --write-path para indicar arquivos; --write-root e --engine-action pertencem à política")
        if args.spec and not args.write_path:
            parser.error("use --spec com --write-path para informar o escopo de edição")
        try:
            return _run_request(args)
        except (OSError, StorageError, ValueError) as error:
            emit_error(json.dumps({"erro": str(error)}, ensure_ascii=False))
            return 1
    if any(option is not None for option in (args.objective, args.verify, args.write_path, args.spec, args.request_label)):
        parser.error("use --objective, --verify, --write-path, --spec e --request-label com --delegate ou --result")
    if args.development_policy is not None:
        if not args.development_policy or not args.account or not args.write_root:
            parser.error("informe a pasta, ao menos um --account e um --write-root")
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("execute a operação no terminal privado do proprietário")
        try:
            return development_policy(args)
        except (EOFError, KeyboardInterrupt):
            emit_error("Configuração cancelada.")
        except (OSError, StorageError, ValueError) as error:
            emit_error(str(error))
        return 1
    if args.account or args.write_root or args.engine_action:
        parser.error("use --account, --write-root e --engine-action com --development-policy")
    if args.accept_index is not None:
        from app.lia.kernel import KernelError
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("execute a operação no terminal privado do proprietário")
        try:
            return _accept_index(root, args.accept_index)
        except (EOFError, KeyboardInterrupt):
            emit_error("Recuperação cancelada.")
        except (OSError, ValueError, StorageError, KernelError) as error:
            emit_error(str(error))
        return 1
    if args.prepare_unattended:
        import signal
        from threading import Event
        from app.lia.engine_process import configure_headless_errors
        from app.lia.runtime_owner import owned_runtime
        configure_headless_errors()
        cancelled = Event()
        last_stage = None

        def progress(stage, _count, _files, _bytes, _total):
            nonlocal last_stage
            if stage != last_stage:
                emit_error(f"Preparação local da Unreal: {stage}", flush=True)
                last_stage = stage

        handler = signal.signal(signal.SIGINT, lambda *_: cancelled.set())
        try:
            root = default_projects_dir()
            if not root.is_dir():
                raise StorageError("vincule o projeto ao Studio antes de conferir suas dependências")
            with owned_runtime(root, None, "cli") as owner:
                report = _prepare(owner, args.prepare_unattended, warm_toolchain=args.prepare_toolchain,
                                  is_cancelled=cancelled.is_set, progress=progress)
            print(redact(json.dumps(report, ensure_ascii=True, indent=2)))
            return 130 if cancelled.is_set() else 0
        except (OSError, ValueError, StorageError) as error:
            emit_error(str(error))
            return 1
        finally:
            if handler is not None:
                signal.signal(signal.SIGINT, handler)
    if args.init_owner or args.reset_owner:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("execute a operação no terminal privado do proprietário")
        try:
            with _owner_console() as console:
                root = default_projects_dir()
                token = reset_owner(root, confirm=lambda: _confirm_owner_reset(root)) if args.reset_owner else enroll_owner(root)
                print("Guarde a credencial do proprietário em local privado. Ela é exibida uma única vez.", flush=True)
                print(token, file=console, flush=True)
        except StorageError as error:
            emit_error(str(error))
            return 1
        except OSError:
            emit_error("Não foi possível concluir a operação de credencial no terminal privado.")
            return 1
        return 0
    if args.ensure or args.stop:
        try:
            result, code = stop(args.port) if args.stop else (ensure(args.port), 0)
            print(redact(json.dumps(result)))
        except (OSError, StorageError, ValueError) as error:
            print(redact(json.dumps({"error": str(error)}, ensure_ascii=True)))
            return 1
        return code

    if args.coordinator:
        from app.lia.engine_process import configure_headless_errors
        configure_headless_errors()
    from app import server
    try:
        server.run(host=os.environ.get("HOST", "127.0.0.1"), port=args.port, coordinator_only=args.coordinator,
                   projects_dir=root)
    except (OSError, StorageError, ValueError) as error:
        emit_error(json.dumps({"error": str(error)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
