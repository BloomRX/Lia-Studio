# Unreal MCP oficial — investigação e integração (2026-12-06)

Escopo: ambiente Windows do Dev (UE 5.9.0 CL 60738873 em `F:\UE_5.9`) e o projeto `J:\BloomStudios\Relatos` (**somente leitura**; R0 mantido, nada foi alterado nele). Documentação consultada: *Unreal MCP in Unreal Editor* (UE 5.9, rotulado **Experimental** pela Epic).

## O que existe no ambiente (verificado)
| Item | Estado |
|---|---|
| Plugins do motor | `ModelContextProtocol`, `AIAssistant`, `ToolsetRegistry`, `AllToolsets` (+ ~55 toolsets) presentes em `Engine\Plugins\Experimental` (versão 1.0, `EnabledByDefault` true) |
| `Relatos.uproject` | `ModelContextProtocol`, `AIAssistant`, `AllToolsets`, `Fab` listados como **`Enabled: false`**; `PythonScriptPlugin`/`ToolsetRegistry` não declarados |
| Config de clientes no Relatos | `.mcp.json` (`unreal-mcp`, http `127.0.0.1:8000/mcp`) e `.codex/config.toml` (mesma URL). Nenhum segredo |
| Servidor no momento da investigação | Porta 8000 **fechada**, nenhum editor aberto: a configuração do Relatos está preparada, mas o servidor não roda porque os plugins estão desabilitados no `.uproject` |
| `Config/*.ini` do Relatos | Sem entradas de MCP/Toolsets/Assistant |

Habilitar os plugins no Relatos exige editar o `.uproject` (modificação do projeto real): **não feito; precisa de autorização do Dev**.

## Teste real em fixture descartável (cópia `LiaFixtureMcp`, plugins habilitados)
Editor `-nullrhi` com `-ModelContextProtocolPort=8011`. Resultados:
- `initialize`: `serverInfo.name = unreal-mcp`, versão `5.9.0-60738873`, protocolo `2025-11-25`, `_meta` com `projectName`, `projectDirectory`, `processId`, `engineVersion`.
- Modo *tool search* (padrão): `tools/list` devolve só **4 meta-ferramentas** — `list_toolsets`, `describe_toolsets`, `describe_tools`, `call_tool`. Com `AllToolsets` nesta fixture, `list_toolsets` listou **111** toolsets (o Codex, com outro conjunto de plugins na sua fixture, observou 32; o número depende dos plugins habilitados).
- `describe_toolsets` aceita `toolset_names`; cada ferramenta traz `annotations.accessMode` = `read` | `write` e, nos schemas, `readOnlyHint`. `EditorToolset.LevelToolset`: 36 ferramentas, 23 de escrita.
- `call_tool` com `toolset_name` + `tool_name` curto: leitura (`GetCurrentLevel`, `FindActors`) e **escrita** (`AddToSceneFromClass` criou um `PointLight` no mundo em memória) funcionaram; releitura confirmou o ator.
- Sem autenticação; só loopback; o servidor executa uma chamada por vez na thread do jogo.

## Decisões de arquitetura
1. **Referência de comunicação e descoberta: `app/lia/unreal_mcp.py` (Codex)** — editor supervisionado pelo Studio, porta conferida contra o PID do editor, identidade por `projectName` + `processId`, só loopback, prazo curto. Foi mantida como única implementação.
2. Meu cliente genérico (`describe`/`call` com política e histórico) foi **retirado** do código para não haver duas implementações; os achados abaixo foram preservados aqui e em `docs/hub-registration/unreal-capabilities.inventory.json`.
3. **Descoberta seletiva**: usar o modo *tool search* — listar nomes, descrever **poucos toolsets**, pedir schema só da ferramenta que será usada (`describe_tools`). Nunca despejar os 111 toolsets no contexto.
4. **Política por ferramenta (recomendada ao adapter do Codex, que já faz isso com `ListTags`)**: autorizar ferramentas individuais por contrato (nome, `accessMode=read`, schema esperado) antes de executar; escrita/`unknown` só em fixture `.lia-disposable`, com confirmação e identidade do editor conferida.
5. **Agent Runtime**: o anexo **direto** do MCP aos agentes (Claude/Codex) está **recusado** (`autorização por ferramenta`): `call_tool` é uma só ferramenta e não dá para escopá-la por nome, então liberar o MCP ao agente seria liberar escrita arbitrária no editor, fora do worktree e do diff. O código de argv (`--mcp-config`, `enabled_tools`) permanece dormente e coberto por teste: descoberta apenas, `call_tool` somente com `mcp_write`. Compilação, testes e processos permanecem no adapter.
6. **Escrita via MCP não é coberta pela revisão de diff** (altera o editor vivo e o projeto no disco).

## Registro de capacidade no Agent Hub (preparado, não publicado)
`docs/hub-registration/unreal-capabilities.inventory.json` (formato do contrato de inventário do Hub, `complete: false`): (a) servidor `unreal-mcp` da Epic, **descoberto do ambiente, não de catálogo** (`sourceClass: runtime-observed`, hash do descritor do plugin, licença/redistribuição *pendentes*); (b) o pacote de Skills de Unreal visto no host (não auditado); (c) as 6 Skills `skills/unreal` do `awesome-gamedev-agent-skills` estudadas pelo Lia Research (Apache-2.0, escritas para **UE 5.8**, autor não rodou o Unreal Editor; exigem LICENSE+NOTICE e revisão do Hub). Publicar/ingerir no Hub é uma ação do Dev.

## Limites e NÃO EXECUTADO
Não testado: MCP no Relatos (plugins desabilitados; modificação não autorizada); agente real usando MCP; MCP via Assistente do editor; Terminal plugin. Toolsets de terceiros (Fab) não avaliados. O MCP é **experimental** e sem autenticação: qualquer processo local pode chamá-lo enquanto o editor estiver aberto.

## Homologação do candidato e0c90c7 (exe empacotado, fixture descartável, 2026-12-06)
Executado pelo Studio (LiaStudio.exe do candidato, estado isolado, `fake claude` sintético, sem LLM real):
- Vincular projeto Unreal, Task, Skill sugerida, contrato de agente, execução `edit` em worktree (diff pendente), `reject` limpa o worktree.
- Editor supervisionado + `POST /unreal/mcp/discover`: 4 ferramentas de nível superior; 100 toolsets listados (limite do Codex); chamada direta `/unreal-mcp/call` recusada.
- Adapter no worktree do agente: **build exit_zero e test exit_zero** com o editor fechado. Com o editor supervisionado aberto, o build falhou com exit 6 (`Unable to build while Live Coding is active`) e o teste com exit 1: comportamento do UBT, não regressão. **Fechar o editor antes de compilar** (a UI deve avisar; ponto aberto para o adapter do Codex).
- Reinício do exe: histórico de runs, revisão e runs Unreal recuperados do disco.
NÃO EXECUTADO: agente LLM real, MCP no Relatos, ListTags pelo exe (WIP do Codex ainda não commitado), MCP direto do agente, instalação limpa em VM.
