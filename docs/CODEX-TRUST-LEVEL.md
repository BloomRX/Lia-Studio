# Confiança de projeto no Codex App Server 0.174.0

## Causa

**Observado em 11/12/2026.** Com `CODEX_HOME` vazio, as sondas `initialize`, `account/read`, `account/rateLimits/read` e `thread/start` não criaram `config.toml`. Durante um turno com `workspace-write` em um workspace Git novo, o App Server gravou apenas `[projects.'<workspace>']` com `trust_level = "trusted"`, mesmo com o override `-c projects...trust_level`. Na chamada seguinte, a política anterior de `check_local_config` bloqueou qualquer `config.toml` de perfil com `LocalConfigBlocked` antes de iniciar o processo. A evidência do turno real vem do coordenador. [Relatório operacional](<J:/Lia/_ops/missoes-20261211/CONSOLES-relatorio.md>)

**Inferido.** O padrão observado indica que o caminho do turno gravável persiste a confiança separadamente da configuração efetiva. Na CLI instalada `0.174.0`, `codex --help`, `codex app-server --help` e `codex exec --help` descrevem `-c` como override de leitura. A ajuda de `exec` documenta a persistência de `--trust` mesmo com `--ephemeral`, além de `--ignore-user-config` e `--ignore-rules`. A ajuda do App Server lista o override, mas não oferece esses três flags. O `README.md` instalado aponta para a documentação pública. A rotina exata que grava a confiança durante o turno e todas as condições que a acionam seguem sem confirmação local. [App Server](https://learn.chatgpt.com/docs/app-server)

## Mitigação

O Studio aceita um `config.toml` de perfil regular de até 4 KiB, validado como UTF-8 por `tomllib`, com uma única tabela `projects`. Cada chave dessa tabela é um caminho absoluto, com uma única propriedade `trust_level` de valor `"trusted"` ou `"untrusted"`. O Studio recusa arquivo inválido, chaves extras, `hooks.json`, `rules`, links simbólicos e pontos de redirecionamento. Em Python sem `tomllib`, um perfil com `config.toml` continua bloqueado.

O Codex pode carregar configuração, hooks e rules de projeto quando há confiança. O Studio verifica `.codex` no workspace, no `cwd` e até a raiz Git de cada um, inclusive no primeiro lançamento e com registros de confiança de outros projetos. Assim a proteção cobre tanto a persistência no primeiro turno quanto variações de caminho usadas pelo Codex. A exceção existente aceita somente o endpoint Unreal estático em loopback, com porta consistente e MCP nativo desabilitado. O App Server confirma a configuração efetiva antes de abrir o turno. [Configuração avançada do Codex](https://learn.chatgpt.com/docs/config-file/config-advanced), [Referência de `trust_level`](https://learn.chatgpt.com/docs/config-file/config-reference)

## Alternativas e riscos residuais

- **Cópia descartável do perfil.** Preservar a sessão autenticada exigiria copiar credenciais para outro diretório. Isso amplia a exposição e deixa uma segunda cópia se a limpeza falhar.
- **Perfil pré-confiável gravado pelo Studio.** Anteciparia a concessão durável de confiança, exigiria coordenar gravações com o Codex e continuaria exigindo a inspeção de `.codex`. A mitigação escolhida apenas valida o arquivo que o Codex já gravou.
- A inspeção local é pontual. Alterações externas entre a verificação e o carregamento pelo Codex continuam possíveis. Se o arquivo acumular mais de 4 KiB ou o Codex alterar seu formato, o Studio voltará a bloquear a execução. A regressão usa um App Server simulado, sem conta ou inferência. O turno autenticado com o binário oficial ficou **NÃO EXECUTADO** nesta tarefa.
