# Coordenação paralela — Codex × Claude Code (2026-12-06)

## Situação registrada antes da divisão
O Claude já entregou e commitou (`07f26da`, `0a402ec`) um adapter Unreal **funcional**: descoberta, inspeção, build UBT e testes Automation, com trava `.lia-disposable`. Isso é preservado como base; o Codex **evolui** esse código, não o reinicia. Estado e evidências: `docs/UNREAL-ADAPTER-CHECKPOINT-2026-12-06.md`.

## Propriedade de arquivos
| Dono | Arquivos |
|---|---|
| **Codex** (backend Unreal) | `app/lia/unreal_adapter.py`, `tests/test_unreal_adapter.py` e novas suítes `tests/test_unreal_*.py`, fixtures em `J:\Lia\Lia-Studio-fixtures\` |
| **Claude** (runtime/orquestração/UI) | `app/lia/agent_runtime.py`, `tests/test_agent_runtime.py`, `agent_cli.py`, `app/static/**`, rotas `/agent-*` |
| **Compartilhados — alteração mínima, aditiva, commit isolado** | `app/server.py` (cada um só seu bloco de rotas: `/unreal/*` Codex, `/agent-*` Claude), `app/lia/storage.py` (só acrescentar nomes de arquivo), `app/lia/engine_process.py`, `verify_alpha.py` (uma linha por suíte) |

## Contratos estáveis (não quebrar sem avisar no commit)
- `unreal_adapter.run(storage, pid, data, installs=None)` → dict com `id`, `status`; `list_runs`, `cancel`, `inspect_project`, `discover_installs`, `read_automation_report`. Registro persistido em `unreal_runs.json` (campos fixos em `_FIELDS`); novos dados do Codex vão dentro de `result`.
- O runtime do Claude **consome** o adapter apenas por essas funções (para anexar resultado de build/teste à revisão), nunca altera o módulo.
- `engine_process.start(argv, cwd, env=None)` e `build_env()` são contrato compartilhado.
- Trava de segurança inegociável: build/teste só em projeto `.lia-disposable`; Relatos permanece em R0.

## Regras de convivência
Commits pequenos e com prefixo (`feat(unreal)` Codex; `feat(agents)` Claude). `git pull --rebase` na branch antes de editar arquivo compartilhado. Testes: `verify_alpha.py --part N`, um por vez.
