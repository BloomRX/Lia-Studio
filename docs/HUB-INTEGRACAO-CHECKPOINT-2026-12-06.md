# Checkpoint — integração Agent Hub, cadeias persistentes e fronteiras (2026-12-06)

Escopo do Claude (runtime de agentes, Hub/Skills, persistência, UI operacional). Adapter Unreal é do Codex e não foi alterado aqui.
Custo: nenhuma execução com LLM real nesta rodada ("uso extra" da conta não confirmado como desativado). Tudo abaixo usou fixtures sintéticas e um **CLI sintético** (`J:\Lia\Lia-Studio-fixtures\_fake_cli\claude.exe`, NÃO é o Claude).

## Hub e Skills
- `sourceCommit 4e10327…` é commit do **Studio** (proveniência do conteúdo, conferida nos `*-origin.json`), não do Hub; por isso a API do GitHub do Hub não o encontra. O lock passou a registrar `hubCommit` + `hubFiles` (hash do bootstrap/CLI) e `prepare_hub_skills.ps1` recusa checkout divergente. Nenhuma verificação foi contornada.
- Lote materializado e verificado **16/16** (hash do manifesto, locks e árvore); recibo `.hub-install.json`. Pacotes continuam **NÃO REVISADOS por humano** (verificados por hash, não aprovados).
- O executável novo, com o lote materializado ao lado (`.agents\skills`), lista 16 Skills do Hub e sugere por Task (`lia-game-qa-plan`, termo «teste»). O pacote Studio **não embute** Skills.
- Alethe V19: por referência apenas (não está no lote verificado). `lia-agent-orchestration` aplicada como texto próprio: brief de 8 campos, retorno de 6, faixas T0–T5 (T3+ exige motivo), um escritor por caminho.
- **MCP:** o único descritor no Hub é o do Google Stitch (design, remoto); não há MCP de Unreal verificado. Não integrado; o runtime segue com `--strict-mcp-config`. A ausência não bloqueia o adapter Unreal.

## Cadeias, timeout, recuperação
- Cadeias multiagente persistem a cada passo (`agent_chains.json`); após reinício aparecem como `interrupted`; `resume` reinicia do primeiro passo não concluído (o resumo curto do passo anterior é só em memória e se perde).
- `reconcile`: execução `running` sem processo vira falha `interrupted` persistida; em edição, o diff parcial do worktree é capturado como checkpoint (revisão pendente).
- Timeout real: teste com processo Windows real (PowerShell dormindo) sob Job Object — `timeout`, sem processo ativo remanescente.

## Fronteiras (honestas)
`read_roots` é **autorização de workspace, não isolamento de leitura**; Codex lê fora do workspace (não confinável); allowlists/worktrees/Job Object não são sandbox. Novas travas: recusa de raiz de disco, perfil do usuário (e ancestrais) e pastas de credenciais/CLIs (`.ssh`, `.aws`, `.claude`, `.codex`…) ao salvar o contrato e ao delegar; recusa de repositório que **rastreia** arquivos com nome de credencial (`.env`, `*.pem`, `id_rsa`…; só nomes, nunca conteúdo). Ambiente do CLI sem chaves de API/URL base.

## Homologação do percurso pelo executável novo (build de export limpo do HEAD `…` + commits seguintes)
Dados isolados em `_studio_state3`. Percurso (via API HTTP do exe + inspeção da UI no navegador do app): projeto → módulo/Task → contrato (assinatura sintética) → sugestão → agente **sintético** em `edit` (worktree `lia/agent/…`) → diff → **build UE 5.9 `exit_zero`, 0 erros** → **Automation `System.Core.Math` `exit_zero`** → cadeia de 2 passos concluída → **reinício do exe**: execuções, vínculos Unreal e cadeia persistiram → rejeição (worktree removido).
**NÃO EXECUTADO:** agente LLM real nesta rodada; cliques humanos na janela WebView2 (a UI foi inspecionada em navegador contra o mesmo servidor do exe); interrupção real de cadeia em voo no exe (coberta por teste unitário); instalação em VM limpa; assinatura; testes do gateway real. `verify_alpha.py` partes 1–10: PASS, uma por chamada, nesta máquina.

## Observação de coordenação
Havia alterações não commitadas de outro agente em `app/lia/hub_skills.py`, `desktop/hub-skills.lock.json` (campo `treeSha256`) e testes de Skills; **não foram incluídas** nos meus commits nem no build.
