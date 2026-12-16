# Aceite M2 — tarefa Unreal real, Studio vs. Codex direto (2026-12-11)

Tarefa idêntica (`J:\Lia\_bench\UE_TASK.md`): teste de Automation `Relatos.R1.AnimationProfileCompleteness` em C++, build `RelatosEditor` Win64 Development e execução do filtro. Ambiente: clones locais independentes do Relatos em `bd2c853` (`J:\Lia\_bench\relatos-homolog` e `relatos-homolog-B`); o repositório do Relatos não foi alterado. Conta Codex 1, `gpt-6.2-sol`, esforço `medium`.

## Rodada A — Codex CLI direto (concluída)
- Tempo: 711 s (11,9 min) de ponta a ponta, 1 turno, 57 comandos, sem intervenção humana durante a execução.
- Tokens: entrada 5.490.919 (cache 5.403.008), saída 15.122, raciocínio 2.994.
- Resultado: teste criado; `AssetRegistry` adicionado como dependência privada do editor em `Relatos.Build.cs`; `Content/` preservado.
- Build: `Build.bat` bloqueado pelo sandbox (rotação do trace do UBT fora do workspace). O agente contornou exportando o grafo do UBT e executando as 23 ações manualmente; todas com código 0.
- Automation: 2 perfis, 30 campos; `Result={Fail}` com clipes nulos reais (`AP_R1_Quinn`: Pivot, BreathingAdditive; `AP_R1_Manny`: BreathingAdditive). O editor saiu com código 0 apesar da falha.
- Observação: o contorno do build fora do caminho normal é frágil e não auditado. A segurança depende só do sandbox do CLI.

## Rodada B — via Lia Studio (pendente)
Bloqueada pela autorização do proprietário: canal do proprietário `unconfigured`; requer `run.py --init-owner` e `run.py --development-policy … --engine-action build --engine-action test` pelo proprietário. O projeto `eb82c119a8de` já está vinculado ao clone B.
