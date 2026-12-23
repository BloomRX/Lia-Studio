# Lia Studio — instruções universais para agentes

Em toda mudança de tela, aplique a Skill [Lia UI/UX Quality](https://github.com/BloomRX/Lia-AgentHub/tree/b1cd117/skills/lia-ui-ux-quality) do Hub com o módulo `conversa-e-agentes`. Siga a [verificação local](docs/RUNNER-GATES.md#qualidade-da-interface) e separe o que foi comprovado na janela real.

Antes de alterar UI/UX, consulte o [manifesto canônico do Stitch Design Hub](https://github.com/BloomRX/Stitch-Design-Hub/blob/main/docs/REVISOES-VISUAIS.md) e confira a revisão da superfície. Siga o [fluxo seletivo](https://github.com/BloomRX/Stitch-Design-Hub/blob/main/docs/TRANSFERENCIA-STITCH.md) para recuperar apenas as referências necessárias. Mantenha designs candidatos isolados até o aceite humano.

Este arquivo é o ponto de entrada comum para Arena Agent Mode, Codex e outros agentes que reconheçam `AGENTS.md`.

1. Leia `CLAUDE.md` para as instruções específicas de execução e convenções mantidas pelo projeto.
2. Leia `docs/BRAND-STANDARDS.md` para identidade, linguagem, nomes e princípios comuns do ecossistema Lia.
3. Leia `docs/UI-UX-DESIGN-SYSTEM-LIA-STUDIO.md` para o contrato visual do Studio.
4. Leia `docs/LEIA-ME-SESSAO.md` e `docs/GUIA-LIA-STUDIO.md` antes de mudanças amplas.

Não copie regras de produto para o padrão global. Não instale agentes, provedores ou dependências, não inicie custos nem use credenciais sem autorização explícita. Mantenha o estado de testes e funcionalidades fiel às evidências.

## Referência de design (Stitch)

- Projeto ativo desde 02/12/2026: [Lia Ecosystem Design Foundation v2](https://stitch.google.com/projects/16024010420848713258), ID `16024010420848713258`, modo nativo Stitch Agent. O projeto anterior (`2609333465053449490`) é só referência histórica.
- A Lia Design Foundation V1.2.0-FROZEN continua sendo a especificação canônica até a aprovação formal de uma sucessora.
- Não implemente automaticamente designs que ainda não foram aprovados. Direção criativa, design, UI/UX, componentes e prototipagem ficam com ChatGPT + Stitch Agent. Implementação, integração, validação funcional e testes ficam com Claude + Codex.
- Não presuma que as capacidades do Stitch anterior valem no modo Stitch Agent. O estado da integração (MCP com 18 ferramentas, leitura ao vivo de 02/12/2026, o que foi recuperado e os limites) está em `J:\Lia\Stitch-Design-Hub\docs\LIA-STITCH-ACTIVE-PROJECT.md`, e os IDs das telas e do design system em `J:\Lia\Stitch-Design-Hub\specs\STITCH-V2-RETRIEVAL-MAP.json`, ambos fora deste repositório. Consulte só a tela ou o componente necessário (não baixe o projeto inteiro) e não implemente telas `NEEDS_REVIEW` sem aprovação humana. No Claude Code deste computador, o servidor `stitch` do perfil do usuário é um intermediário somente leitura (só `get_project`, `get_screen`, `list_screens`, `list_projects`, `list_design_systems` e `download_file`; escrita é recusada) e o subagente `stitch-reader` consulta o design sem encher o contexto; gerar, editar ou apagar no Stitch é do Dev e do Stitch Agent. Detalhes em `J:\Lia\Stitch-Design-Hub\docs\LIA-STITCH-CLAUDE-INTEGRATION.md`.

# Lia Studio — orientação local para Codex

- Produto: Lia Studio. `main` é a base canônica da aplicação e da documentação. Confira o HEAD e a árvore antes de editar; preserve alterações locais e não use branches removidas como base. Sessões Arena do Studio são temporárias e devem ser integradas antes de encerrar sua branch. Não faça merge, release, instalação ou publicação sem autorização específica.
- Leia `docs/BRANCH-CLEANUP-2026-11-26.md` e o índice `docs/research/README.md` antes de repetir pesquisas preservadas. Relatórios históricos não substituem o estado atual do código nem as decisões posteriores.
- Preserve a autonomia do Studio: Lia Project e agentes externos não são dependências obrigatórias sem decisão explícita.
- O Core `app/lia/` usa apenas a biblioteca padrão Python. Dependências da shell/build são opcionais, fixadas e registradas em `THIRD_PARTY_NOTICES.md`.
- O Agent Hub gerencia todas as Skills distribuídas. O Studio consome somente materializações locais fixadas em `.agents/skills/` (ignoradas pelo Git); as junctions dos hosts continuam locais. O lock atual cobre 16 Skills; `lia-execution-brief` aguarda revisão fixada pelo Hub. Sem bundle conferido, não instalar nem prometer Skill disponível.
- Tasks simuladas continuam **SIMULADAS**. O transporte CLI experimental não conecta Agent Runtime, não cria Session real e não abre gate. Deixe runtime desligado até o Dev testar `Codex -p` atrás do gateway em sua máquina e aprovar contrato de execução. `--allowedTools` não é sandbox.
- Combos do gateway são declarações do Dev, não fatos verificados. Modos `fallback`, `round-robin` e `fusion` têm riscos distintos; fusion pode somar custos. Sem composição/consentimento, não execute nem faça fallback pago oculto.
- Não leia, copie, registre ou publique credenciais, memórias pessoais, prompts brutos ou streams do modelo sem autorização e política de retenção. Nunca atribua ao Studio testes/builds que não executou.
- Para testes automatizados: `python verify_alpha.py --part N`, **uma parte por chamada**, nunca em paralelo. Testes Windows e do gateway real pertencem ao Dev; sem executá-los, marque NÃO EXECUTADO.
- Para testes headless e investigação de processos no Windows, siga [Supervisão de processos no Windows](docs/SUPERVISAO-PROCESSOS-WINDOWS.md). Intercepte a criação de console nas fixtures e confirme a propriedade antes de encerrar processos.

Consulte `docs/LEIA-ME-SESSAO.md` e `docs/GUIA-LIA-STUDIO.md` quando iniciar uma sessão ou planejar mudanças.
Consulte `docs/PADRAO-DA-MARCA.md` quando decidir linguagem, apresentação ou identidade visual.
Consulte `docs/GLOSSARIO.md` quando nomear conceitos, arquivos ou interfaces.

## Encerramento e retenção

Aplique “Git como fonte de verdade e retenção mínima” em `BloomRX/Lia-AgentHub/AGENTS.md` na preparação e no encerramento de cada missão.

## CI/CD local-first

Antes de testes, builds, push ou CI, siga a [política do Lia Agent Hub](https://github.com/BloomRX/Lia-AgentHub/blob/58c5afe5c05f38d7d89b061d08d3b95e84510c58/docs/operations/LOCAL-FIRST-CI-CD.md) (revisão `58c5afe`, integrada na `main` pela PR #11). Esta referência não autoriza merge, release, instalação ou publicação.
