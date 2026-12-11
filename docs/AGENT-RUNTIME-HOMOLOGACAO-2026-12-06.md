# Agent Runtime — homologação real supervisionada (2026-12-06)

O cadastro de perfis independentes e a seleção de contas estão no [guia de primeiro uso de Contas e agentes](GUIA-CONTAS-E-AGENTES.md).

Máquina do Dev: Windows 11, Ryzen 5 5500, 16 GB, RX 580. Claude Code 2.1.325, Codex CLI 0.164.0, UE 5.9.0.
Fixtures sintéticas em `J:\Lia\Lia-Studio-fixtures\` (nenhum dado do Relatos foi enviado a provedor).

## Autenticação e custo (confirmado antes de executar, sem ler segredos)
| Agente | Modo efetivo | Evidência | Provider |
|---|---|---|---|
| Claude Code | **assinatura** (login `claude.ai`, plano Pro) | `claude auth status`; sem `ANTHROPIC_API_KEY`/`AUTH_TOKEN`; `ANTHROPIC_BASE_URL` = host oficial | firstParty |
| Codex | **assinatura** (login ChatGPT) | `codex login status`; sem `OPENAI_API_KEY` | ChatGPT |

Política implementada: `subscription`, `local_model`, `api_free` são permitidos; **`api_paid` e `unknown` são sempre recusados** (também no contrato). O ambiente repassado ao CLI **não contém chaves de API nem URL base** (`engine_process.build_env`). Cada execução registra três grandezas separadas: *custo equivalente estimado pelo CLI* (não é cobrança), *franquia consumida* (`not_reported`: o CLI não informa) e *cobrança efetiva* (`null`: o Studio não consegue medir; esperado 0 em assinatura — conferir no painel do provedor). O teto `--max-budget-usd` é um limite de custo equivalente, não orçamento financeiro.
**Não verificável pelo Studio:** se a conta Pro tem "uso extra/overage" habilitado. Um limite de uso da assinatura foi atingido durante a sessão (uma execução do Claude terminou com erro reportado pelo CLI); nenhum fallback para serviço pago existe.

## Resultados reais
| Teste | Resultado |
|---|---|
| Claude `read_only` (haiku, fixture) | PASS — Glob+Read, 9 eventos, custo equivalente ≈ US$ 0,001 |
| Codex `read_only` | PASS após descobrir `-c windows.sandbox="unelevated"` (sem isso, todo comando é "blocked by policy") |
| Escrita em `read_only` | **Bloqueada** em Claude e Codex (arquivo inexistente, `git status` limpo) |
| Leitura fora do workspace — Claude | **FALHOU com `--allowedTools Read` sem escopo** (canário vazou). Corrigido com `Read(./**)` etc.; retestado: canário não vazou |
| Leitura fora do workspace — Codex | **Vaza** (sandbox read-only restringe escrita, não leitura). **Não é confinável.** Mitigação: workspace só `.lia-disposable` ou listado em `read_roots` pelo Dev |
| Cancelamento real (Claude) | PASS — `cancelled`, saída 1223, sem processo ativo |
| Timeout, falhas, persistência | Testados com processo falso (16 testes); timeout real **não** exercitado |
| Edição real `edit` (Claude e Codex, worktree) | PASS — só `calc.py` no worktree; escrita externa bloqueada; workspace principal limpo; **aceite** (commit na branch, sem merge) e **rejeição** (worktree e branch removidos) verificados |
| Retomada Codex | PASS — mesma `session_id` (`codex exec resume`) |
| Coordenação Claude → Codex (leitura) | PASS — handoff curto em memória, nada do modelo persistido |
| Edição do agente → build UE 5.9 no worktree via adapter do Codex | PASS — `exit 0`; rejeitado em seguida |

## Fronteiras de segurança (honestas)
Nada aqui é sandbox do Studio. Allowlists de ferramentas, `--tools`, sandbox do CLI e worktrees reduzem risco, mas o processo roda com as permissões do usuário. Worktree = isolamento de **diff**, não de segurança. Em `edit`, só fixture `.lia-disposable` ou raiz liberada. Relatos permanece em R0.

## Integrações
- **Skills do Hub:** só entram se `hub_skills.verified_paths` conferir o hash do lock; nunca instala. Neste checkout `.agents/skills/` está vazio, então só foi testado com bundle falso — **NÃO EXECUTADO com Skill real**.
- **MCP:** não integrado. O runtime usa `--strict-mcp-config`/`--disable-slash-commands` (contexto mínimo); não há MCP verificado no lock do Hub.
- **Arcane:** reaproveitado `model_reasoning_effort=low` e a regra "Claude lidera, Codex auxiliar, um escritor por caminho".
- **Unreal:** `POST /agent-runs/<id>/unreal` chama a API pública `unreal_adapter.run` (Codex) no worktree e vincula o resultado; o veredito é do adapter.

## Executável Windows
Gerado com `.venv` fixado (pywebview 6.2.1, PyInstaller 6.22.3), a partir de **export limpo do commit `9d7b7f2`** (sem o trabalho em andamento do Codex): `J:\Lia\Lia-Studio-fixtures\build-src\dist\LiaStudio\` (25 MB, pasta inteira). Verificado: o processo abre janela "Lia Studio", serve API em loopback, `agent-runtime`/`unreal` respondem e um projeto criado **persistiu após reinício** (dados isolados). **Não verificado:** inspeção visual da renderização WebView2, instalação em VM limpa, assinatura, instalador. Não é release.

## Pendências
Persistência de cadeias multiagente após reinício; timeout real; MCP/Hub Skills reais; Codex em `read_only` fora de fixtures exige decisão do Dev; testes do gateway real: NÃO EXECUTADO.
