# Homologação final da candidata integrada (2026-12-06)

Revisão: `candidate/integrada-20261206` @ `3e04d97` (contém a `main` e a arena até `8d31892`). Executável: `dist/previews/3e04d97/LiaStudio/LiaStudio.exe` (SHA-256 `e0b56c2e…c862fc`, PyInstaller onedir, `.agents/skills` + `desktop/hub-skills.lock.json` ao lado). Fixtures sintéticas descartáveis; agente = `claude` falso (sem LLM real, custo zero); Relatos em R0, intocado.

**Fora desta revisão:** alterações do Codex ainda **não commitadas** na árvore principal (`unreal_adapter.py`, `unreal_plugins.py`, `unreal.js`). Não foram integradas nem testadas aqui; entram quando ele commitar (re-merge + suítes + novo exe).

## Evidência desta revisão
- `verify_alpha.py --part 1..10`: **10/10 PASS** (uma parte por chamada, sequencial) em 3e04d97.
- Exe construído da revisão exata (`git archive` + spec local). O spec local não embute o lock do Hub: o lock foi copiado para `desktop/` ao lado do exe (como `--add-data` faria). Sem isso, Skills vêm vazias.
- Janela WebView2 real (título "Lia Studio", 1280×850, 32 processos msedgewebview2): Home renderizada (captura `window-v3.png`, fora do repo).
- Fluxo via API do exe: projeto → Task → vínculo Unreal (fixture) → Skills sugeridas (`lia-game-test-evidence-review`, `lia-module-planning`) → editor supervisionado → descoberta MCP (4 ferramentas, 100 toolsets) → **ListTags** (leitura, contrato por ferramenta, concluído) → chamada MCP direta recusada → agente `edit` (diff pendente) → **build exit_zero, test exit_zero** (editor fechado) → reinício do exe: runs, revisão e histórico recuperados → `reject`.
- Inventário de plugins (`GET /unreal/plugins`: 957 plugins) e plano do perfil `unreal-ai-editor` (`no_changes` na fixture que já os habilita; é prévia, não aplica).

## Modos de permissão e aprovação
**Implementado:** `read_only` (Claude: Read/Grep/Glob; Codex: sandbox read-only) e `edit` (worktree, `acceptEdits`/`workspace-write`); `confirm:true` em toda delegação; revisão obrigatória do diff (aceitar = commit no worktree, sem merge; rejeitar descarta); CLIs com `approval_policy="never"` — **o agente não pede aprovação interativa**, a aprovação é do Studio, antes (confirm) e depois (diff); allowlist de ferramentas por escopo; guardas de credenciais/pastas sensíveis; MCP direto de agente recusado. Nada disso é sandbox: `--allowedTools`, worktree, `read_roots` e Job Object não isolam.
**Proposto, não implementado:** relé de pedidos de permissão do CLI para a UI, autorização por ferramenta MCP para agentes, escrita MCP com revisão, sandbox real.

## Matriz de capacidades
| Capacidade | Estado |
|---|---|
| Vincular Unreal, Task, Skills (16, não revisadas) | Funciona (exe) |
| Configurações → Engines, inventário/plano de plugins | API ok; clique na UI **não testado** no exe nesta rodada (cobertura por testes JS da parte 10) |
| Unreal MCP descoberta + ListTags | Funciona em fixture |
| Agent Runtime `edit`/`read_only`, diff, aceitar/rejeitar | Funciona (agente sintético) |
| Build/Teste pelo adapter | Funciona **com editor fechado**; com o editor do Studio aberto o UBT falha (Live Coding, exit 6) |
| Persistência/retomada após reinício | Funciona |
| Agente LLM real | **NÃO EXECUTADO** (zero custo; depende do Dev) |
| MCP no Relatos / modificar Relatos / R1 | **NÃO EXECUTADO** (R0; plugins desabilitados no `.uproject`) |
| Escrita MCP por agente | Recusada por design |
| Instalador, VM limpa, assinatura | Não existe |

## Pendências que impedem uso real
1. Nenhum agente real foi testado: o Dev deve rodar `claude -p` atrás do gateway e aprovar o contrato (custos/assinatura).
2. Usar Relatos exige autorização do Dev para habilitar `ModelContextProtocol`/`AllToolsets` no `.uproject` (não feito).
3. Compilar exige fechar o editor supervisionado antes; a UI ainda não avisa.
4. Re-merge das alterações pendentes do Codex.

## Atualização d3ce6fe (2026-12-06)
- Integrados 1b539d7, 2c3425b, 7f333e0 (Codex). WIP posterior do Codex (adapter, UI, testes) segue sem commit e **fora** desta revisão; a conclusão da frente dele não pôde ser confirmada (não há sessão dele acessível).
- Build oficial: `desktop/build_windows.ps1 -IncludeMaterializedSkills [-SkillsSource <dir>]` copia as 16 Skills só se o recibo do Hub e os hashes batem com o lock; o lock vai via `--add-data`. Sem cópia manual. Exe: `dist/previews/d3ce6fe/LiaStudio/LiaStudio.exe`.
- `unreal_preflight`: build/teste/pacote são recusados com orientação se houver UnrealEditor aberto (no exe: recusado com o editor do Studio aberto; fechado, build e test exit_zero).
- Partes 1–10 de `verify_alpha.py` PASS em b76df0a; o exe é de d3ce6fe (só mudou script de build). Fluxo no exe repetido: Skills, descoberta MCP, ListTags, agente, diff, build/test, reinício, reject; inventário/plano de plugins. Captura da janela: `window-d3ce6fe.png`.
- Limitações abertas: ver roadmap (modos, aprovação em execução, ativação de plugins, escrita MCP). Aplicar plugins pela UI não foi exercitado neste exe.
