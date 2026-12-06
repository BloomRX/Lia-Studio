# Checkpoint — adapter Unreal supervisionado (2026-12-06)

Máquina: Windows 11, Ryzen 5 5500, 16 GB, RX 580. Engine real: **UE 5.9.0 (CL 60738873)** em `F:\UE_5.9`, MSVC 14.44, SDK 10.0.26100.

## Executado nesta máquina (evidência real)
- `verify_alpha.py --part 1..10`: todas PASS no Windows, após corrigir 4 problemas só de Windows (UTF-8 em testes, cancelamento de socket do chat local, saída cp1252 do runner, limite do tamanho de `CLAUDE.md`).
- Descoberta: registro do Windows → `F:\UE_5.9` verificado por `Build.version` e binários. UE 5.7/5.8 aparecem no registro, mas **sem** instalação válida (reportadas como não verificadas).
- Inspeção somente leitura do Relatos (`J:\BloomStudios\Relatos`): módulo `Relatos`, targets `Relatos`/`RelatosEditor`, engine 5.9 associada, Git `codex/relatos-r0` limpo. Nada foi escrito no Relatos.
- Build C++ real via UBT, iniciado pelo adapter, sobre fixture descartável `J:\Lia\Lia-Studio-fixtures\LiaFixture`: **Succeeded** (~55 s).
- Teste real `Automation RunTests System.Core.Math` pelo adapter: **40 aprovados, 0 falhas** (relatório `index.json`).

## Regras de segurança implementadas
- `build`/`test` só rodam com o marcador `.lia-disposable` na raiz; o Relatos é **recusado** (R0). Verificado.
- Veredito de teste vem do relatório da Automation: saída 0 sem relatório ou com 0 testes = `failed`.
- Job Object supervisiona vida/descendentes; **não é sandbox**. O build usa `engine_process.build_env()` (caminhos do sistema e PATH, sem chaves/tokens).

## API local (somente loopback)
`GET /unreal/installs`, `POST /unreal/inspect`, `GET /unreal/runs`, `POST /unreal/run`, `POST /unreal/cancel/<id>` sob `/api/projects/<id>/`.

## NÃO feito / NÃO executado (pendências honestas)
- UI do adapter (só API); executável Windows do Studio não regerado nem testado.
- Vincular projeto Unreal ao projeto do Studio como fluxo de UI (existe `editor_runs`/`inspect_external`; o adapter novo recebe o `.uproject` por chamada).
- Integração real supervisionada com Claude Code/Codex (delegação, sessões, cancelamento, diffs): **não implementada**; transporte CLI continua experimental e runtime desligado, conforme `CLAUDE.md`.
- Hub/Skills/MCP, PIE, empacotamento, UBT para o Relatos real (exige R1), Unreal MCP, QA/evidências ligadas às execuções, worktrees/checkpoints Git, Resource Catalog/Forge.
- Testes do gateway real: NÃO EXECUTADO.
