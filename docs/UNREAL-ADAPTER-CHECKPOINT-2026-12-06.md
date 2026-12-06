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

---
# Adendo — Agent Runtime supervisionado (Claude, 2026-12-06)
Divisão com o Codex: `docs/COORDENACAO-PARALELA-CODEX-CLAUDE-2026-12-06.md`.

**Implementado** (`app/lia/agent_runtime.py`, rotas `/agent-runtime` e `/agent-runs/*`, painel em Configuração do projeto):
- Contrato do Dev (desligado por padrão): executáveis `claude.exe`/`codex.exe`, orçamento máx. (US$ 5), tempo máx., raízes liberadas para edição.
- Delegação por Task, com contexto da Task anexado como dado; progresso ao vivo (eventos/ferramentas), cancelamento, retomada de sessão Claude (`--resume`), histórico persistido e `interrupted` após reinício.
- Modo `read_only` (Claude: Read/Grep/Glob, Bash/Web/Agent negados; Codex: sandbox read-only). Modo `edit` só em fixture `.lia-disposable` ou raiz liberada: roda em **git worktree próprio** (`lia/agent/<id>`), gera diff para revisão; aceitar = commit na branch, rejeitar = descarta. **Nunca faz merge.**
- Persiste só metadados e o diff; texto do modelo não é gravado.

**Verificado:** suíte `agent_runtime` (8 testes, CLI falso, repositório Git real) e `verify_alpha` partes 1, 8 e 10 em PASS; painel renderizado no Studio real (Windows); `claude 2.1.325` e `codex-cli 0.164.0` localizados e flags conferidas em `--help`.

**NÃO EXECUTADO:** nenhuma execução real de `claude`/`codex` (custo/conta do Dev; CLAUDE.md exige que o Dev teste atrás do gateway e aprove). Teste sugerido (leitura, ~US$ 0,10): habilitar contrato na UI e delegar uma análise `read_only` em uma fixture. Também não feito: Codex com retomada, coordenação multiagente, Hub/Skills/MCP na delegação, integração do diff do agente com build/teste do adapter Unreal, executável Windows regerado.
