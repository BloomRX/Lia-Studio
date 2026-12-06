# Revisão das 16 Skills do Hub — conteúdo, licença e proveniência (2026-12-06)

Escopo: leitura do bundle `migration/agent-hub/studio-4e10327` (hash-verificado contra `desktop/hub-skills.lock.json`) e das cópias materializadas em `.agents/skills/`. É uma **revisão do Studio**, não aprovação do Hub: os pacotes continuam rotulados `NAO-REVISADO`.

## Proveniência
- Os 16 `*-origin.json` têm **uma única tupla**: repositório `BloomRX/Lia-Studio`, commit `4e10327…`, mantenedor "Lia Studio", licença `LICENSE` com SHA-256 `96110118…`. Esse hash **confere** com `git show 4e10327:LICENSE` (MIT, "BloomRX e colaboradores da Lia Studio"). A `LICENSE` atual do Studio tem outro hash (`eeff3fea…`): o texto mudou depois do commit de origem; vale a licença registrada no commit. Reconciliar no próximo ciclo de lock é recomendado.
- `sourceCommit` é o commit do Studio, não do Hub (por isso a API do Hub não o encontra); `hubCommit` fixa o bootstrap/CLI que materializa o lote.

## Origem do conteúdo e licença (por `THIRD_PARTY_NOTICES.md` e Lia Research)
| Grupo | Skills | Fonte / licença |
|---|---|---|
| Adaptadas de Claude Code Game Studios | balance-review, bug-triage, design-review, playtest-report, qa-plan, story-readiness, test-evidence-review (7) | `Donchitos/Claude-Code-Game-Studios` fixado em `05ad7c8…`; **MIT** segundo `LR-STUDIO-002` |
| Adaptadas de Mr. Mak Workspace | audio-plan, level-design, ui-plan, vfx-plan, visual-review (5) | `witnesstodark/mr-mak-workspace` em `cf1e126…`; **MIT** (texto em `docs/licenses/MR-MAK-WORKSPACE-MIT.txt`) |
| Autorais do Studio | project-bootstrap, module-planning, project-resume, task-handoff (4) | MIT do Studio |
Cada Skill adaptada liga à fonte por URL fixada em revisão. Nenhum payload de terceiros além de texto de método foi copiado (sem scripts, mídia ou providers).

## Conteúdo (varredura textual)
Padrões buscados: URLs, `curl`, `Invoke-`, `powershell`, `sudo`, `api key`, `token`, `senha`, `password`, `.env`, `rm -rf`, `npm/pip install`. Resultado: só URLs de **atribuição** (12) e as palavras comuns "senha"/"token" em prosa de level design e handoff. Nenhuma Skill contém comando, script, pedido de credencial ou instrução de instalar/publicar. Todas declaram em "Limites de execução" que **não concedem Tool/MCP/shell/rede** e que uma proposta não é teste passado.

## Relevância para Unreal (integração seletiva, sem instalar nada)
Úteis já: `lia-game-qa-plan`, `lia-game-test-evidence-review`, `lia-game-bug-triage`, `lia-task-handoff`, `lia-module-planning`, `lia-project-resume`, `lia-game-level-design`, `lia-game-playtest-report`. Contextuais (arte/áudio/UI/VFX) ficam disponíveis sob sugestão por Task, até 3 por delegação, com texto injetado como **dado** (2500 caracteres cada).

## Skills especializadas em Unreal estudadas pelo Lia Research
`LR-STUDIO-006` (`awesome-gamedev-agent-skills@c6ca6c4`, Apache-2.0): `skills/unreal` com 6 Skills (Blueprint, C++, Enhanced Input, BT/EQS/StateTree, Niagara, packaging) **escritas para UE 5.8**; o próprio autor declara não ter rodado o Unreal Editor nos evals. Decisão: **candidata, não integrada** — exige empacotamento e revisão pelo Hub, `LICENSE`+`NOTICE` viajando com o payload, e verificação contra UE 5.9. Registrada em `docs/hub-registration/unreal-capabilities.inventory.json`. Não instalar nem prometer Skill sem bundle verificado (regra do `CLAUDE.md`).

## Alethe V19 e `lia-agent-orchestration`
Alethe V19 **não está no lote verificado**: permanece por referência (não é chamada). `lia-agent-orchestration` (Lia-Project) está aplicada como texto próprio em `app/lia/agent_brief.py` (brief de 8 campos, retorno de 6, um escritor por caminho, faixas T0–T5 com motivo a partir de T3).
