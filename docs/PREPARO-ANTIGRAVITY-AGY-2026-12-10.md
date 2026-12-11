# Preparo da integração Antigravity (agy) — 2026-12-10

Escopo: leitura e preparação. Nenhuma inferência foi executada (`agy -p` não foi chamado). Nenhuma conta foi alterada.

## Verificado localmente
| Item | Estado |
|---|---|
| Executável | `agy` 1.5.28 em `%LOCALAPPDATA%\agy\bin\agy.exe` |
| Autenticação | `agy usage` respondeu com dados da conta (login existente; o comando não gera inferência) |
| Franquia | `Gemini Models — Weekly Limit Remaining 100%`, renova em 2026-12-18T02:23:42Z |
| Modelos | `agy models`: gemini-4-hydrogen em low, medium, high e xhigh |
| Agentes | `agy agents` sem saída |

## Recursos do CLI (pelo `agy --help`)
- Modo não interativo: `-p/--print`, `--output-format text|json|stream-json`, `--input-format stream-json`, `--print-timeout`, `--json-schema`.
- Execução: `--mode accept-edits|auto|plan`, `--dangerously-skip-permissions` (não usar), `--sandbox`, `--settings` (somente sessão).
- Sessão e contexto: `--conversation/--resume`, `-c/--continue`, `--add-dir`, `--project`.
- Modelo: `--model`, `--effort none|low|medium|high|xhigh|max`.
- Protocolo: `agy acp` (Agent Client Protocol, stdio). Não testado.
- MCP e plugins: `agy mcp` e `agy plugin` existem. Não testados.

## Não verificado (pendente)
- Variável ou diretório de perfil isolado do agy (equivalente a `CODEX_HOME`/`CLAUDE_CONFIG_DIR`). Sem isso, o Studio não consegue isolar contas Antigravity.
- Telemetria de tokens e de franquia por execução em modo `stream-json`.
- Confirmação de que o plano atual não cobra créditos extras (o `agy usage` mostra só a franquia semanal).
- Handshake ACP e permissões reais em modo headless.

## Estado no Studio
`app/lia/agent_accounts.py` só conhece `codex` e `claude`. A integração entra depois de estabilizar as contas Codex, como definido na missão. Ela deve seguir o contrato atual de contas (perfil isolado, identidade, `subscription_only`) e não criar um orquestrador novo.

## Atualização 2026-12-10 (documentação oficial, leitura apenas)
- `agy login --status` retornou autenticado (OAuth Google), código 0. Não gera inferência.
- Headless (`agy -p`): `--output-format json|stream-json` com `usage` por execução (`input_tokens`, `output_tokens`, `cache_read_tokens`, `total_tokens`). Sem custo em USD.
- Sessões: `-c/--continue` e `--conversation <id>`. Sem terminal e sem autenticação prévia, a execução falha com `authentication required`.
- Permissões: sem prompt interativo. Ações que pediriam aprovação são negadas com aviso em stderr e código 0. `--dangerously-skip-permissions` aprova tudo (não usar).
- **Bloqueio de arquitetura:** a documentação consultada NÃO informa variável nem diretório para isolar perfil ou credenciais (equivalente a `CODEX_HOME`/`CLAUDE_CONFIG_DIR`). As credenciais ficam no keyring do sistema. Sem isolamento, o Studio não tem como manter contas Antigravity independentes. Decisão pendente: aceitar uma conta única, ou aguardar documentação de perfil.
- Páginas ainda não lidas: `/docs/install/` (autenticação), `/docs/settings?tab=cli`, `/docs/cli/commands/usage`.
