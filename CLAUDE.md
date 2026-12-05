# Lia Studio

Antes de alterar UI/UX, confira a superfície no [manifesto do Stitch Design Hub](https://github.com/BloomRX/Stitch-Design-Hub/blob/main/docs/REVISOES-VISUAIS.md). Consulte o [fluxo seletivo](https://github.com/BloomRX/Stitch-Design-Hub/blob/main/docs/TRANSFERENCIA-STITCH.md) só para as referências necessárias. Preserve candidatos isolados até o aceite humano. O contrato vigente está em “Referência de design (Stitch)” de `AGENTS.md`.

- Leia `AGENTS.md` para regras comuns de Git, privacidade, Skills, design e retenção. `main` é canônica. Preserve trabalho existente e exija autorização específica para merge, release, instalação ou publicação.
- Core Python usa só stdlib. Dependências opcionais estão fixadas em `THIRD_PARTY_NOTICES.md`. Use apenas Skills do Hub verificadas e fixadas em `.agents/skills/`. `lia-execution-brief` aguarda revisão no Hub.
- Tasks simuladas não abrem gates. O transporte CLI experimental não conecta Agent Runtime nem cria Session real. Mantenha-o desligado até o Dev testar `claude -p` no gateway e aprovar o contrato. `--allowedTools` não é sandbox. Para combos e credenciais, siga as restrições de `AGENTS.md`.
- Rode `python verify_alpha.py --part N`, uma parte por chamada, em sequência. Testes Windows e do gateway real cabem ao Dev. Sem evidência, registre NÃO EXECUTADO. Nunca atribua ao Studio testes/builds que não executou.

| Quando | Consulte |
| --- | --- |
| Iniciar a sessão ou planejar | `docs/LEIA-ME-SESSAO.md`, `docs/GUIA-LIA-STUDIO.md` |
| Marca, UI ou identidade | `docs/BRAND-STANDARDS.md`, `docs/UI-UX-DESIGN-SYSTEM-LIA-STUDIO.md` |
| Distribuição, armazenamento ou nomenclatura | `docs/PADRAO-DA-MARCA.md`, `docs/GLOSSARIO.md` |
| Retomar pesquisas e branches históricas | `docs/BRANCH-CLEANUP-2026-11-26.md`, `docs/research/README.md` |
