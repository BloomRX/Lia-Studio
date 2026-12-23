# Lia Studio — orientação local para Claude Code

Em toda mudança de tela, aplique a Skill [Lia UI/UX Quality](https://github.com/BloomRX/Lia-AgentHub/tree/942689d/skills/lia-ui-ux-quality) do Hub com o módulo `conversa-e-agentes`. Siga a [verificação local](docs/RUNNER-GATES.md#qualidade-da-interface) e separe o que foi comprovado na janela real.

Antes de alterar UI/UX, consulte o [manifesto canônico do Stitch Design Hub](https://github.com/BloomRX/Stitch-Design-Hub/blob/main/docs/REVISOES-VISUAIS.md) e confira a revisão da superfície. Siga o [fluxo seletivo](https://github.com/BloomRX/Stitch-Design-Hub/blob/main/docs/TRANSFERENCIA-STITCH.md) para recuperar apenas as referências necessárias. Mantenha designs candidatos isolados até o aceite humano.

- Produto: Lia Studio. `main` é a base canônica da aplicação e da documentação; branches Arena do Studio são temporárias. Preserve o trabalho existente e confira o estado local antes de editar. Não faça merge, release, instalação ou publicação sem autorização específica. Leia `docs/BRANCH-CLEANUP-2026-11-26.md` para a consolidação e `docs/research/README.md` antes de repetir pesquisas históricas.
- O Core `app/lia/` usa apenas a biblioteca padrão Python. Dependências da shell/build são opcionais, fixadas e registradas em `THIRD_PARTY_NOTICES.md`.
- O Hub distribui as Skills; o Studio lê cópias locais fixadas em `.agents/skills/` (ignoradas pelo Git). O lock cobre 16; `lia-execution-brief` aguarda revisão no Hub. Sem bundle verificado, não instalar nem prometer Skill. Junctions dos hosts são locais.
- Tasks simuladas continuam **SIMULADAS**. O transporte CLI experimental não conecta Agent Runtime, não cria Session real e não abre gate. Deixe runtime desligado até o Dev testar `claude -p` atrás do gateway em sua máquina e aprovar contrato de execução. `--allowedTools` não é sandbox.
- Combos do gateway são declarações do Dev, não fatos verificados. Modos `fallback`, `round-robin` e `fusion` têm riscos distintos; fusion pode somar custos. Sem composição/consentimento, não execute nem faça fallback pago oculto.
- Não leia, copie, registre ou publique credenciais, memórias pessoais, prompts brutos ou streams do modelo sem autorização e política de retenção. Nunca atribua ao Studio testes/builds que não executou.
- Para testes automatizados: `python verify_alpha.py --part N`, **uma parte por chamada**, nunca em paralelo. Testes Windows e do gateway real pertencem ao Dev; sem executá-los, marque NÃO EXECUTADO.

Sessão e planejamento: `docs/LEIA-ME-SESSAO.md` e `docs/GUIA-LIA-STUDIO.md`.
Marca: `docs/BRAND-STANDARDS.md`. UI: `docs/UI-UX-DESIGN-SYSTEM-LIA-STUDIO.md`. Referência de design (Stitch, projeto v2, V1.2.0-FROZEN canônica, `NEEDS_REVIEW` não se implementa): seção "Referência de design (Stitch)" de `AGENTS.md`.
Distribuição e armazenamento desktop: `docs/PADRAO-DA-MARCA.md`. Nomes: `docs/GLOSSARIO.md`.

## Encerramento e retenção

Aplique “Git como fonte de verdade e retenção mínima” em `BloomRX/Lia-AgentHub/AGENTS.md` na preparação e no encerramento de cada missão.

## CI/CD local-first

Antes de testes, builds, push ou CI, siga a [política do Lia Agent Hub](https://github.com/BloomRX/Lia-AgentHub/blob/58c5afe5c05f38d7d89b061d08d3b95e84510c58/docs/operations/LOCAL-FIRST-CI-CD.md) (revisão `58c5afe`, integrada na `main` pela PR #11). Esta referência não autoriza merge, release, instalação ou publicação.
