#!/usr/bin/env python3
"""Autoverificação offline da Lia Studio em uma execução ou em partes curtas.

Os testes usam diretórios temporários. ``python verify_alpha.py`` mantém a
verificação completa; ``--part N`` executa somente um bloco independente para
não sobrecarregar uma sessão de terminal/Copilot no VS Code. Todas as partes
juntas cobrem os mesmos testes da execução completa. Node é opcional e a UI
é explicitamente marcada NÃO EXECUTADA quando indisponível.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "tests"))
from p05 import bench

# Partição explícita de todas as classes Test* e dos métodos HTTP do core.
# Testes criam projetos temporários independentes e não compartilham estado.
CORE_PARTS = (
    ("TestDefaultProjectsDir", "TestStorage", "TestPersistence", "TestBootstrap"),
    ("TestConflicts", "TestPlanning", "TestDecisions", "TestSessions",
     "TestDependencyGraph", "TestHandoff", "TestEvidence"),
    ("TestStages", "TestQaRelease", "TestProvidersEngines", "TestUserSkills",
     "TestSkillReuse"),
    ("TestHttpApi.test_brand_and_same_origin_api_without_wildcard_cors",
     "TestHttpApi.test_cross_site_mutation_is_denied",
     "TestHttpApi.test_rejects_foreign_host_on_loopback",
     "TestHttpApi.test_unknown_module_returns_client_error_not_server_error",
     "TestHttpApi.test_malformed_json_and_unsupported_project_method_are_client_errors",
     "TestHttpApi.test_invalid_persisted_decision_is_a_client_error_not_500",
     "TestHttpApi.test_project_journey_parity",
     "TestHttpApi.test_general_api_is_passive_and_rejects_stale_or_extra_fields",
     "TestHttpApi.test_decisions_api_validates_and_guards_stale_edits"),
    ("TestHttpApi.test_evidence_api_returns_metadata_without_file_body_or_gate_promotion",
     "TestHttpApi.test_alpha_offline_journey_persists_without_promoting_simulation",
     "TestHttpApi.test_bootstrap_api_rejects_second_generation_without_losing_manual_edits",
     "TestHttpApi.test_bad_wizard_planning_and_markdown_link_return_400_without_writes",
     "TestHttpApi.test_handoff_api_preview_requires_current_digest_and_confirmation",
     "TestHttpApi.test_provider_settings_api_rejects_invalid_preferences_without_network",
     "TestHttpApi.test_unreal_profile_is_selectable_but_not_an_engine_adapter"),
    ("TestHttpApi.test_simulated_session_api_is_read_only_and_not_a_validated_result",
     "TestHttpApi.test_dependency_blocker_exposed_and_approval_rejected_over_http",
     "TestHttpApi.test_stage_api_rejects_bypass_and_records_explicit_advance",
     "TestHttpApi.test_corrupt_index_is_visible_and_recoverable_via_api",
     "TestHttpApi.test_tree_export_api_always_refuses_without_disclosing_paths",
     "TestHttpApi.test_storage_recovery_api_requires_confirmation",
     "TestHttpApi.test_skills_api_and_path_validation", "TestLocalModelDiscovery"),
)

# Mesmas chaves na suíte completa e nos blocos: nenhuma dependência de terceiros.
CHECKS = {
    "coord": ("Coordenação determinística", [sys.executable, "tests/test_coord.py"]),
    "coord_alethe": ("Coordenação com Alethe em TEMP", [sys.executable, "tests/test_coord_alethe.py"]),
    "coord_b": ("Coordenação, sombra e troca simulada", [sys.executable, "tests/test_coord_b.py"]),
    "coord_copy": ("Coordenação, histórico e cópias", [sys.executable, "tests/test_coord_copy.py"]),
    "coord_mutants": ("Mutantes da coordenação", [sys.executable, "tests/test_coord_mutants.py"]),
    "coord_review": ("Revisao independente da coordenacao", [sys.executable, "tests/test_coord_review.py"]),
    "coord_roles": ("Contas como fonte unica e papeis independentes (E4/E5)", [sys.executable, "tests/test_coord_roles.py"]),
    "coord_roles_mutants": ("Mutantes das contas e dos papeis (E4/E5)", [sys.executable, "tests/test_coord_roles_mutants.py"]),
    "coord_roles_ui": ("Papeis nas configuracoes (E4/E5)", ["node", "tests/test_coord_roles.cjs"]),
    "sandbox": ("Bancada isolada e controles negativos", [sys.executable, "tests/p05/test_sandbox.py"]),
    "locks": ("C2", [sys.executable, "tests/p05/test_locks.py", "-v"]),
    "runtime_owner": ("Dono exclusivo do armazenamento do Studio", [sys.executable, "tests/p05/test_runtime_owner.py"]),
    "c3a_registry": ("C3a | B11u, B12u, B12v", [sys.executable, "tests/p05/c3a/test_registry.py", "-v"]),
    "c3a_crashes": ("C3a | Recuperação após queda", [sys.executable, "tests/p05/c3a/test_crashes.py"]),
    "c3a_mutants": ("Mutantes C3a v4", [sys.executable, "tests/p05/c3a/mutants.py"]),
    "c3b_kernel": ("C3b | B4u, B5u, B17u e mutantes", [sys.executable, "tests/p05/test_kernel.py", "-v"]),
    "permissions": ("Política efetiva mínima (sem executor)", [sys.executable, "tests/test_permissions.py"]),
    "registry": ("Tool Registry e preflight estático", [sys.executable, "tests/test_tool_registry.py"]),
    "runtime_policy": ("Grants locais aplicados às operações restritas", [sys.executable, "tests/test_runtime_policy.py"]),
    "engine_probe": ("Diagnóstico Godot opt-in com binário falso", [sys.executable, "tests/test_engine_probe.py"]),
    "app_discovery": ("Descoberta local limitada de apps e launchers (fixtures)", [sys.executable, "tests/test_app_discovery.py"]),
    "engine_inspection": ("Descritor de projeto local sem executar engine", [sys.executable, "tests/test_engine_inspection.py"]),
    "unity_inspection": ("Descritor Unity de qualquer versão, sem engine", [sys.executable, "tests/test_unity_inspection.py"]),
    "external_inspection": ("Prévia externa de três engines, sem processos", [sys.executable, "tests/test_external_engine_inspection.py"]),
    "unreal_plugins": ("Inventário Unreal e prévia de perfil Editor por descritores", [sys.executable, "tests/test_unreal_plugins.py"]),
    "attempts": ("Tentativas e eventos locais (sem Runtime)", [sys.executable, "tests/test_attempt_history.py"]),
    "slice": ("Roteiro de fatia vertical (sem jogo/runner)", [sys.executable, "tests/test_vertical_slice.py"]),
    "validation": ("Validação sintática Python local (não gameplay)", [sys.executable, "tests/test_validation_sessions.py"]),
    "agent_cli": ("Transporte CLI experimental com processo falso", [sys.executable, "tests/test_agent_cli.py"]),
    "combo_policy": ("Prévia de combos declarados, sem gateway ou execução", [sys.executable, "tests/test_combo_policy.py"]),
    "combo_canary": ("Canário offline com resposta falsa e registros locais", [sys.executable, "tests/test_combo_canary.py"]),
    "gateway_models": ("Metadados do gateway somente com resposta falsa", [sys.executable, "tests/test_gateway_models.py"]),
    "legacy_ids": ("Compatibilidade de IDs sem ativar Runtime", [sys.executable, "tests/test_legacy_ids.py"]),
    "chat": ("Chat serviço local opt-in com serviço falso", [sys.executable, "tests/test_local_model_chat.py"]),
    "drafts": ("Edição de código com diff, aceite e backup", [sys.executable, "tests/test_code_drafts.py"]),
    "draft_jobs": ("Jobs canceláveis de inferência com HTTP falso", [sys.executable, "tests/test_draft_jobs.py"]),
    "godot": ("Descoberta e descritores Godot", [sys.executable, "tests/test_godot.py"]),
    "engine_process": ("Supervisão Windows da engine", [sys.executable, "tests/test_engine_process.py"]),
    "windows_appcontainer": ("AppContainer e LPAC com processo e canários Windows reais", [sys.executable, "tests/test_windows_appcontainer.py"]),
    "windows_msvc_containment": ("Compilador MSVC real em cópia privada (opt-in)", [sys.executable, "tests/test_windows_msvc_containment.py"]),
    "godot_runs": ("API e histórico Godot com processo controlado", [sys.executable, "tests/test_godot_runs.py"]),
    "agent_brief": ("Brief de 8 campos, faixas por evidência e sugestão de Skills", [sys.executable, "tests/test_agent_brief.py"]),
    "agent_runtime": ("Agent Runtime supervisionado: contrato, worktree, revisão, retomada (CLI falso)", [sys.executable, "tests/test_agent_runtime.py"]),
    "codex_transport": ("Codex App Server com protocolo e processo Windows controlados", [sys.executable, "tests/test_codex_transport.py"]),
    "agent_accounts": ("Contas independentes dos CLIs e persistência local", [sys.executable, "tests/test_agent_accounts.py"]),
    "unreal_package": ("Empacotamento Unreal Win64 (opt-in)", [sys.executable, "tests/test_unreal_package.py"]),
    "unreal_pie": ("Smoke real PIE Unreal (opt-in)", [sys.executable, "tests/test_unreal_pie.py"]),
    "unreal_mcp": ("Descoberta Unreal MCP com servidor controlado", [sys.executable, "tests/test_unreal_mcp.py"]),
    "unreal_mcp_live": ("Descoberta real Unreal MCP (opt-in)", [sys.executable, "tests/test_unreal_mcp_live.py"]),
    "headless": ("Vínculo e contexto headless local", [sys.executable, "tests/test_headless.py"]),
    "headless_recovery": ("Recuperação e reconciliação de entregas headless", [sys.executable, "tests/test_headless_recovery.py"]),
    "development_policy_cli": ("Política de desenvolvimento no terminal do proprietário", [sys.executable, "tests/test_development_policy_cli.py"]),
    "headless_request_cli": ("Solicitar e consultar entregas por pasta e conta", [sys.executable, "tests/test_headless_request_cli.py"]),
    "worker_engine": ("Autocorreção e validação Unreal no turno do worker", [sys.executable, "tests/test_worker_engine.py"]),
    "resource_admission": ("Admissão de processos por pressão do host", [sys.executable, "tests/test_resource_admission.py"]),
    "admission_queue": ("Fila de admissão por conta", [sys.executable, "tests/test_admission_queue.py"]),
    "process_cleanup": ("Encerramento da árvore e dos consoles pelo Job", [sys.executable, "tests/test_process_cleanup.py"]),
    "windows_graphics_pressure": ("Amostragem nativa de GPU e memória gráfica", [sys.executable, "tests/test_windows_graphics_pressure.py"]),
    "resource_archives": ("Preparação seletiva de recursos compactados", [sys.executable, "tests/test_resource_archive_access.py"]),
    "studio_knowledge": ("Conhecimento técnico seletivo com evidência versionada", [sys.executable, "tests/test_studio_knowledge.py"]),
    "knowledge_regression": ("Regressão de Enhanced Input em nova sessão controlada", [sys.executable, "tests/test_knowledge_regression.py"]),
    "unreal_development_resources": ("Templates e recursos de instalações Unreal vinculadas", [sys.executable, "tests/test_unreal_development_resources.py"]),
    "unreal_preflight": ("Verificação do Live Coding do target Unreal", [sys.executable, "tests/test_unreal_preflight.py"]),
    "unreal_adapter": ("Adapter Unreal: descoberta, inspeção, build/teste com supervisor falso", [sys.executable, "tests/test_unreal_adapter.py"]),
    "unreal_toolchain_containment": ("UBT real em cópia privada com contenção Windows (opt-in)", [sys.executable, "tests/test_unreal_toolchain_containment.py"]),
    "unreal_build_containment": ("Build Editor Unreal em cópia privada com contenção Windows (opt-in)", [sys.executable, "tests/test_unreal_build_containment.py"]),
    "unreal_build_execution": ("Supervisão de exportação e replay do UBT com processos controlados", [sys.executable, "tests/test_unreal_build_execution.py"]),
    "unreal_worker_inputs": ("Descoberta e preparação local dos insumos Unreal do worker", [sys.executable, "tests/test_unreal_worker_inputs.py"]),
    "editor_runs": ("Editores Unity/Unreal opt-in com supervisor falso", [sys.executable, "tests/test_editor_runs.py"]),
    "run_history": ("Histórico persistente de execuções", [sys.executable, "tests/test_run_history.py"]),
    "integration": ("Fluxo HTTP integrado sem promover gates", [sys.executable, "tests/test_integrated_flow.py"]),
    "assets": ("Assets locais: metadados, integridade e API", [sys.executable, "tests/test_assets.py"]),
    "asset_requests": ("Pedidos e recibos de asset por tarefa com evidência sintética", [sys.executable, "tests/test_asset_requests.py"]),
    "animation": ("Animação: projeto, keyframes, biblioteca, proveniência e API", [sys.executable, "tests/test_animation_authoring.py"]),
    "animation_ui": ("Timeline e prévia esquemática", ["node", "tests/test_animation_ui.cjs"]),
    "forge_animation": ("Inspeção Forge V1 e integridade dos bytes", [sys.executable, "tests/test_forge_animation.py"]),
    "forge_brief": ("Brief manual Studio → Forge sem execução nem escrita", [sys.executable, "tests/test_forge_brief.py"]),
    "gameplay_loop": ("Hipótese, protótipos e relato manual sem promover gates", [sys.executable, "tests/test_gameplay_loop.py"]),
    "skills": ("Skills: metadados progressivos", [sys.executable, "tests/test_skills_progressive.py"]),
    "start_routes": ("Duas rotas iniciais, sem Agent Runtime", [sys.executable, "tests/test_start_routes.py"]),
    "start_routes_ui": ("Escolha e sugestão das rotas na UI", ["node", "tests/test_start_routes_ui.cjs"]),
    "windows_evidence": ("Relatório Windows sem dados privados ou push implícito", [sys.executable, "tests/test_windows_evidence.py"]),
    "hygiene_report": ("Leitura local do relatório de higiene operacional", [sys.executable, "tests/test_hygiene_report.py"]),
    "desktop": ("Shell desktop sem GUI (loopback e encerramento)", [sys.executable, "tests/test_desktop.py"]),
    "desktop_flow": ("Sessão desktop, consentimento, perfis físicos e mutantes", [sys.executable, "tests/p05/test_desktop_flow.py"]),
    # A classe NativeCLI compila a fixture C# no Job direto de tools/gate_runner.py.
    "homologa_janela": ("Supervisor da janela e mutantes sem GUI",
                        [sys.executable, "tests/test_homologa_janela.py", "Supervisor", "Mutants"]),
    "dependency_layers": ("Dependências por camada e Skills sem cópia", [sys.executable, "tests/test_dependency_layers.py"]),
    "parts": ("Cobertura dos blocos curtos", [sys.executable, "tests/test_verify_parts.py"]),
    "ui_quality": ("Qualidade da interface · verifica_ui.py", [sys.executable, "tests/test_ui_quality.py"]),
    "compile": ("Compilação sintática", [sys.executable, "-m", "compileall", "-q", "app", "desktop.py"]),
    "unreal_ui": ("Painel de build e Automation da Unreal", ["node", "tests/test_unreal_ui.cjs"]),
    "ui": ("Regressão da UI", ["node", "tests/test_ui.cjs"]),
    "v2_ui": ("Componentes compartilhados da UI V2", ["node", "tests/test_v2_ui.cjs"]),
    "preferences": ("Preferências gerais da V2", [sys.executable, "tests/test_preferences.py"]),
    "agent_accounts_ui": ("Contas e agentes nas configurações", ["node", "tests/test_agent_accounts_ui.cjs"]),
    "agent_account_selection": ("Seleção de conta, conversa e coordenação", ["node", "tests/test_agent_account_selection.cjs"]),
    "conversation_ui": ("Conversa por projeto", ["node", "tests/test_conversation_ui.cjs"]),
    "conversation_tasks": ("Plano e consentimento na conversa", [sys.executable, "tests/test_conversation_tasks.py"]),
    "conversation_flow": ("Conversa da janela ao aceite e reinício", [sys.executable, "tests/p05/test_conversation_flow.py"]),
    "project_chat": ("Cartões da conversa V2", ["node", "tests/test_project_chat.cjs"]),
    "project_chat_layout": ("Medidas e cliques reais no navegador sem janela", ["node", "tests/test_project_chat_layout.cjs"]),
    "js": ("Sintaxe JS", ["node", "--check", "app/static/app.js"]),
}

PARTS = (
    ("Core: armazenamento e preparação", ("sandbox", "runtime_owner", "locks", "c3a_registry", "c3a_crashes", "c3a_mutants", "c3b_kernel", "core-1")),
    ("Core: plano, Sessions, handoff e evidências", ("core-2",)),
    ("Core: etapas, QA, Skills e catálogos", ("core-3",)),
    ("HTTP: origem, bloqueios e decisões", ("core-4",)),
    ("HTTP: jornada, documentos, evidências e provedores", ("core-5",)),
    ("HTTP: Sessions, recuperação e descoberta local", ("core-6",)),
    ("Políticas, Tool Registry e diagnóstico de engine", ("permissions", "registry", "runtime_policy", "engine_probe", "app_discovery", "engine_inspection", "unity_inspection", "external_inspection", "unreal_plugins", "godot", "engine_process", "process_cleanup", "windows_appcontainer", "windows_msvc_containment")),
("Tentativas, fatia vertical e parser Python", ("attempts", "slice", "validation", "run_history", "godot_runs", "editor_runs", "unreal_adapter", "unreal_toolchain_containment", "unreal_build_containment", "unreal_build_execution", "unreal_worker_inputs", "headless", "headless_recovery", "development_policy_cli", "headless_request_cli", "worker_engine", "resource_admission", "admission_queue", "windows_graphics_pressure", "resource_archives", "studio_knowledge", "knowledge_regression", "unreal_development_resources", "unreal_preflight", "unreal_pie", "unreal_package", "unreal_mcp", "unreal_mcp_live", "agent_runtime", "agent_accounts", "codex_transport", "agent_brief")),
    ("CLI/combo declarativo, serviço local falsos, diff e Jobs", ("agent_cli", "combo_policy", "combo_canary", "gateway_models", "legacy_ids", "chat", "conversation_tasks", "conversation_flow", "project_chat", "project_chat_layout", "drafts", "draft_jobs")),
    ("Integração, desktop falso, compilação e UI", ("coord", "coord_alethe", "coord_b", "coord_copy", "coord_mutants", "coord_review", "coord_roles", "coord_roles_mutants", "coord_roles_ui",
        "integration", "assets", "asset_requests", "animation", "animation_ui", "forge_animation", "forge_brief", "gameplay_loop", "skills", "start_routes", "start_routes_ui", "windows_evidence", "hygiene_report", "desktop", "desktop_flow", "homologa_janela", "dependency_layers", "parts", "ui_quality", "compile", "ui", "preferences", "v2_ui", "agent_accounts_ui", "agent_account_selection", "conversation_ui", "unreal_ui", "js")),
)


def check(label: str, command: list[str]) -> bool:
    bench.utf8_output()
    print(f"\n== {label} ==", flush=True)
    try:
        # O lançador permanece sem app e sem hooks globais entre checagens.
        external_supervisor = os.name == "nt" and "p05.sandbox" not in sys.modules
        if external_supervisor and "app" in sys.modules:
            raise bench.Violation("P05_EARLY_APP")
        if command == CHECKS["c3a_crashes"][1]:
            # Cada queda e sua recuperação usam dois processos sob a mesma raiz da C0.
            from p05.c3a import test_crashes
            try:
                test_crashes.run()
            except SystemExit as exc:
                print(exc, file=sys.stderr)
                return False
            return True
        script = command[1] if command[0] == sys.executable else None
        with bench.fresh(alethe=script in bench.ALETHE_SUITES, suite=script) as (root, env):
            if script in ("tests/test_unreal_adapter.py", "tests/test_unreal_worker_inputs.py"):
                bench.check_workspace_acl(Path(env["TEMP"]))
            boot = bench.BOOT
            if external_supervisor and script in bench.BASE_SUITES:
                # O mesmo Python nos dois níveis preserva a validação do bootstrap pelo supervisor.
                boot = [str(Path(sys.base_prefix) / "python.exe"), *boot[1:]]
            if script is not None:
                command = [*boot, *command[1:]]
            elif (command[0] != shutil.which("node", path=env["PATH"])
                  or (["node", *command[1:]] not in [cmd for _, cmd in CHECKS.values()]
                      and not bench.node_fixture(command))):
                raise bench.Violation("comando externo ao verificador")
            if external_supervisor:
                # O supervisor recebe só o ambiente descartável.
                status = subprocess.run([*boot, "--supervise", *command], env=env, cwd=ROOT,
                                        stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                        errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
                print(status.stdout, end="", flush=True)
                # Na mesma ordem do stdout: o runner atribui skips a cada checagem.
                print(status.stderr, end="", flush=True)
                passed = status.returncode == 0
            else:
                passed = _supervise(command, env)
            return passed and not (root / ".violation").exists()
    except bench.Violation as exc:
        print(f"Falha de isolamento: {exc}", file=sys.stderr)
        return False
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"Falha na supervisão da verificação ({type(error).__name__}).", file=sys.stderr)
        return False


def _supervise(command, env):
    bench.utf8_output()
    if os.name != "nt":
        return bench.run_group(command, env)
    sandbox = sys.modules.get("p05.sandbox")
    if not getattr(sandbox, "READY", False) or sandbox.ROOT != bench.validate(os.environ):
        raise bench.Violation("supervisor sem isolamento")
    from app.lia import engine_process
    from app.lia.storage import resolve_root
    from app.lia.env_contract import Profile, env_for

    resolve_root()
    # Individual supervisors own interaction handling. The enclosing test Job
    # also contains the intentional offscreen dialog in the Windows regression.
    process = engine_process.start(command, ROOT, env_for(Profile.TOOL, env), unattended=False)
    if command == [*bench.BOOT, "--negative", "N-4"] or bench.node_fixture(command):
        # As duas provas exigem que check_job abaixo recuse o resultado.
        process._expect_descendant = True
    try:
        result = process.wait()
    finally:
        process.close()
    for stream in ("stdout", "stderr"):
        if result[stream]:
            print(result[stream], end="", flush=True, file=getattr(sys, stream))
    if result["truncated"]:
        print("A saída desta verificação excedeu o limite de captura.", file=sys.stderr)
    bench.check_job(process)
    return result["exit_code"] == 0


def run_check(key: str) -> bool:
    bench.utf8_output()
    if key == "core-all":
        return check("Núcleo e jornada HTTP offline", [sys.executable, "tests/test_core.py"])
    if key.startswith("core-"):
        index = int(key.split("-")[1]) - 1
        return check(PARTS[index][0], [sys.executable, "tests/test_core.py", "-v", *CORE_PARTS[index]])
    label, command = CHECKS[key]
    # unittest registra nome e motivo de cada skip em modo detalhado.
    if (command[0] == sys.executable and Path(command[1]).name.startswith("test_")
            and key != "c3a_crashes" and "-v" not in command):
        command = [*command, "-v"]
    if key in ("ui", "v2_ui", "js", "start_routes_ui", "animation_ui", "unreal_ui", "agent_accounts_ui", "agent_account_selection", "conversation_ui", "project_chat", "project_chat_layout", "coord_roles_ui"):
        node = shutil.which("node")
        if not node:
            print(f"\n== {label}: NÃO EXECUTADO (Node.js indisponível) ==", flush=True)
            return True  # não alegar êxito; preservar a opcionalidade histórica
        command = [node, *command[1:]]
    return check(label, command)


def main(argv: Optional[List[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    bench.utf8_output()
    if sys.version_info < (3, 9):
        print("A Alpha exige Python 3.9 ou posterior.")
        return 1
    if argv == ["--list-parts"]:
        for n, (label, _) in enumerate(PARTS, 1):
            print(f"{n}. {label}")
        print("Sem argumentos: suíte completa anterior. DevKit: dois comandos separados em docs/ENTREGA-INTEGRADA-2026-10-17.md.")
        return 0
    if not argv or argv == ["--all"]:
        selected = ("core-all", *CHECKS)
        part = None
    elif len(argv) == 2 and argv[0] == "--part" and argv[1].isdigit() and 1 <= int(argv[1]) <= len(PARTS):
        part = int(argv[1])
        selected = PARTS[part - 1][1]
        print(f"Parte {part}/{len(PARTS)} — {PARTS[part - 1][0]}. Apenas este bloco será executado.", flush=True)
    else:
        print("Uso: python verify_alpha.py [--all | --list-parts | --part N] (N de 1 a 10)", file=sys.stderr)
        return 2
    ok = True
    for key in selected:
        # Executar os demais itens mesmo após falha, para registrar o resultado
        # de todo o bloco sem iniciar automaticamente o próximo.
        passed = run_check(key)
        # Chave fixa do roteiro (sem traceback, caminhos ou conteúdo de teste).
        # O diagnóstico Windows pode informar qual grupo falhou sem publicar logs.
        print(f"CHECK_RESULT {key} {'PASS' if passed else 'FAIL'}", flush=True)
        ok = passed and ok
    if not ok:
        print("\nFALHA: revise os erros acima; não considere esta parte aprovada.")
        return 1
    if part is None:
        print("\nOK: verificações disponíveis passaram. Isto NÃO é aceite de uso nem validação Windows/desktop.")
    else:
        print(f"\nOK: parte {part}/{len(PARTS)} concluída. As outras partes NÃO foram executadas nesta chamada; não é aceite de uso nem validação Windows/desktop.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
