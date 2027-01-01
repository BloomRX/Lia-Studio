# Lia Studio — orientação local para Claude Code

Leia [AGENTS.md](AGENTS.md) para Stitch, retenção, CI local-first e supervisão de processos. A `main` é a base canônica. Confira o estado local, preserve alterações e só faça merge, release, instalação ou publicação com autorização. Consulte `docs/BRANCH-CLEANUP-2026-11-26.md` e `docs/research/README.md` antes de repetir pesquisas históricas.

- Core `app/lia/`: somente biblioteca padrão Python. Dependências opcionais da shell/build ficam fixadas em `THIRD_PARTY_NOTICES.md`.
- O Hub distribui as Skills. O Studio lê cópias fixadas em `.agents/skills/`, fora do Git. O lock cobre 16. `lia-execution-brief` aguarda revisão no Hub. Exija bundle verificado e mantenha junctions locais.
- Tasks simuladas continuam **SIMULADAS**. O transporte CLI experimental não ativa Runtime real, Session ou gate. Mantenha o runtime desligado até o Dev testar `claude -p` atrás do gateway e aprovar o contrato. `--allowedTools` não é sandbox.
- Combos do gateway são declarações do Dev. Preserve consentimento e custos explícitos. Fusion pode somar custos.
- Proteja credenciais, memórias pessoais, prompts brutos e streams. Exija autorização e política de retenção antes de ler, copiar, registrar ou publicar esses dados.
- Rode `python verify_alpha.py --part N`, uma parte por chamada, em sequência. Gate automatizado local: `python -B tools/run_qa.py`. Registre Windows ou gateway real como NÃO EXECUTADO quando faltarem provas.

Sessão e planejamento: `docs/LEIA-ME-SESSAO.md` e `docs/GUIA-LIA-STUDIO.md`. Marca e UI: `docs/BRAND-STANDARDS.md` e `docs/UI-UX-DESIGN-SYSTEM-LIA-STUDIO.md`. Distribuição e armazenamento desktop: `docs/PADRAO-DA-MARCA.md`. Nomes: `docs/GLOSSARIO.md`.
