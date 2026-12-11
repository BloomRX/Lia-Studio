# Studio vs. uso direto do Codex — rodada comparável (2026-12-11)

Tarefa real do Relatos (R1), idêntica nas duas rodadas: teste offline de `Scripts/R1/GenerateLabMotion.py`, base `bd2c853`, worktrees separados, conta Codex 1 (plano team), `gpt-6.2-sol`, esforço `low`. Enunciados: `TASK.md` e `FOLLOWUP.md` (correção da comparação por CRLF). O checkout `relatos/r1-integration` e suas 9 alterações locais não foram tocados.

| Métrica | A — Codex CLI direto | B — Lia Studio |
|---|---|---|
| Preparação do worktree | 40,6 s (`git worktree add`) | 78,9 s base (disputa de disco com A) + worktree do agente criado pelo Studio dentro da execução |
| Configuração por tarefa | Montar comando: `CODEX_HOME`, `-s`, sandbox Windows, `--json`, stdin fechado | Projeto + módulo + Task + contrato (0,3 s via API; na UI, formulários) |
| Configuração inicial (uma vez) | Login do CLI | App, cadastro e verificação das contas (já feitos antes da rodada) |
| Implementação, turno 1 | 101,1 s | 94,7 s (admissão sem espera) |
| Retomada, turno 2 | 20,5 s (`exec resume <thread_id>` copiado do JSON) | 18,7 s (`resume_of` = ID da execução) |
| Tokens, turno 1 | entrada 310.043 (cache 269.696), saída 2.873 | entrada 313.371 (cache 284.160), saída 2.638 |
| Tokens acumulados após o turno 2 | entrada 432.080, saída 3.338 | entrada 450.013, saída 3.024 |
| Franquia | não reportada por execução | não reportada (`quota_consumption: not_reported`); plano e janelas visíveis em Contas |
| Intervenções humanas | 1 retrabalho de configuração (processo preso em stdin, ~10 min perdidos) + 1 pedido de correção | 1 pedido de correção |
| Resultado após turno 1 | 3/4 testes (CRLF) | 3/4 testes (CRLF) |
| Resultado final | 4/4, escopo `Scripts/R1`, glTF intacto | 4/4, escopo `Scripts/R1`, glTF intacto |
| Conflitos | nenhum | nenhum |
| Acompanhamento e retomada | JSONL local; ID da sessão manual; aviso de aprovação no `resume` | histórico persistido com conta, sessão, tokens, diff (`/diff`) e resposta (`/reply`) |

## Observações
- A falha de CRLF é pré-existente: `GenerateLabMotion.py` sai com erro em qualquer checkout novo no Windows (`core.autocrlf=true` do sistema e `text=auto`). Os dois agentes diagnosticaram isso sozinhos.
- Defeitos do Studio vistos na rodada: a página do projeto diz "Agent reais ainda não estão conectados" e "Ainda não há Sessions" com execução ativa; o estado de autenticação das contas some ao reiniciar; só uma instância por diretório de dados (o exe falha com mensagem genérica se outra estiver aberta); admissão por memória recusou execuções com 1,35 GB livres num host de 16 GB com outros apps abertos; conta Claude `subscription_only=false`.
- Não medido nesta rodada: concorrência entre contas, cancelamento, troca de conta por limite, build/Automation Unreal (no checkpoint, preparação de 10 a 27 min por rodada).

Branches criadas no repositório do Relatos (sem merge): `bench/A-gltf-test`, `bench/B-base`, `lia/agent/8125ea1d8bd2`. Worktrees em `J:\Lia\_bench` e no projeto "Bench B Relatos gltf" do Studio.
