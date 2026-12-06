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

## Homologação do percurso pelo executável novo (build de export limpo do commit `66ca84a`)
Dados isolados em `_studio_state3`. Percurso (via API HTTP do exe + inspeção da UI no navegador do app): projeto → módulo/Task → contrato (assinatura sintética) → sugestão → agente **sintético** em `edit` (worktree `lia/agent/…`) → diff → **build UE 5.9 `exit_zero`, 0 erros** → **Automation `System.Core.Math` `exit_zero`** → cadeia de 2 passos concluída → **reinício do exe**: execuções, vínculos Unreal e cadeia persistiram → rejeição (worktree removido).
**NÃO EXECUTADO:** agente LLM real nesta rodada; cliques humanos na janela WebView2 (a UI foi inspecionada em navegador contra o mesmo servidor do exe); interrupção real de cadeia em voo no exe (coberta por teste unitário); instalação em VM limpa; assinatura; testes do gateway real. `verify_alpha.py` partes 1–10: PASS, uma por chamada, nesta máquina.

## Conferência da árvore no leitor do Studio

O leitor agora compara cada árvore do recibo com o `treeSha256` fixado no lock do Studio e confere os hashes dos arquivos locais. Um arquivo alterado continua indisponível mesmo se o recibo local for atualizado para corresponder. Links e junctions são recusados. O preparo compara cada `treeSha256` com o manifesto individual antes de chamar o Hub. Instalações existentes continuam utilizáveis quando a árvore corresponde.

No Windows, comparei o manifesto e os 16 locks do bundle local `studio-4e10327` com os hashes fixados. As 16 Skills materializadas apareceram no catálogo. Para uma Task descartável de planejamento de QA, o Studio sugeriu `lia-game-qa-plan` e montou o contexto a partir da Skill conferida. SHA-256 desse contexto `198d9c47a1ebb71850406f479f77e4903cc6e4762acf6c555881b8b89a66eb51`. O runtime permaneceu desligado durante a verificação local. As partes 2 e 10 de `verify_alpha.py` passaram com a conferência de integridade e a regressão para recibo regravado.

A prévia de `bb2339c3ae54b2d8d1b304884e815e74f773f04f` está em `dist/previews/bb2339c/LiaStudio/`. Abra `LiaStudio.exe` mantendo a pasta inteira. O binário e a biblioteca local ao lado totalizam 124 arquivos e 25.226.373 bytes. SHA-256 do executável `962b6d4b0361236f9f1c1d4d8817ee2278e12c877613fd150e14095c5104ed84`. O WebView2 renderizou a fixture, a API em loopback listou as 16 Skills, sugeriu `lia-game-qa-plan` e recuperou o playtest `be2a698b4d55` com o log íntegro e a revisão `6fd5ff28e37c`. A biblioteca é uma materialização local conferida e fica fora do binário.

A parte 8 de `verify_alpha.py` passou após corrigir o cancelamento solicitado no intervalo entre o registro da Session de validação Python e a disponibilidade do subprocesso. O teste HTTP força essa ordem e exige que a Session termine cancelada. A fixture Unreal permanece disponível localmente para reproduzir a abertura pelo botão. Os registros compactos da rodada estão em `_evidence/studio-real-playtest-be2a698b4d55.json` e `.png`, sob `J:\Lia`.
