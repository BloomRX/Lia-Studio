# Lia Studio — Engine Adapter Architecture

## 1. Objetivo

Permitir que o Lia Studio seja inicialmente excelente para desenvolvimento de jogos sem ficar arquiteturalmente preso a uma engine específica.

## 2. Camadas

```text
Lia Studio Core
      ↓
Engine Adapter
      ↓
Unreal / Unity / Godot / ...
```

## 3. Contrato inicial

Um Engine Adapter pode expor capacidades como:

```text
detect
inspect
open
launch
build
test
collect_logs
get_project_info
```

Nem toda engine precisa implementar todas imediatamente.

## 4. Unreal

Unreal é uma prioridade inicial, mas deve ser implementado através do adapter, não espalhado pelo core.

O adapter pode descobrir:

- instalação/versão;
- projeto;
- engine version;
- build/test commands;
- editor state quando disponível;
- logs;
- artefatos.

## 5. Engine Adapter ≠ Unreal MCP

São camadas diferentes.

```text
Engine Adapter
  = integração estrutural do Studio com a engine

Unreal MCP
  = ferramenta/capacidade oferecida a um Agent
```

Um projeto pode utilizar ambos.

## 6. Detecção

O Studio deve detectar engines instaladas/projetos disponíveis sem exigir uma engine específica para abrir o Studio.

## 7. Execução

Build, testes e coleta de logs devem passar pelo adapter quando forem responsabilidades da engine.

Shell genérico não deve substituir o contrato do adapter quando uma operação específica da engine existir.

## 8. Extensibilidade

Novos adapters não devem exigir alteração da pipeline, Skills ou sistema de Agents.

## 9. Regra

> **Engine é uma capacidade do Studio, não a identidade do Studio.**

## Inventário local de Unreal

**Configurações → Engines** usa `GET /api/engines/unreal/installs` para instalações conhecidas e a descoberta local de apps para candidatos a Unreal, Godot e Unity. A versão Unreal vem do `Build.version` da instalação vinculada. Um caminho candidato, como o de um Unity Hub, ainda precisa da verificação do adapter correspondente.

`GET /api/projects/<pid>/unreal/plugins` devolve a vista versionada do vínculo. A primeira vista lê `Engine/Plugins`, `Engine/Plugins/Marketplace`, `<projeto>/Plugins`, `<projeto>/Mods` e diretórios adicionais contidos no projeto. O ID vem do descritor local. Múltiplos candidatos para um mesmo ID ficam ambíguos. `Marketplace` e o campo de referência ao catálogo são indícios de localização e proveniência, sujeitos a verificação de aquisição e licença pelo Hub.

Os estados `editor` e `shipping` são estimativas estáticas da configuração Win64. A leitura considera referências do `.uproject`, defaults, dependências com filtros, versões declaradas e disponibilidade dos descritores. Informações do editor, overrides de `.Target.cs`, raízes externas, extensões de plataforma e binários compilados exigem verificação própria. A descoberta local de plugins não executa engine, scripts ou UBT. [Descritores de plugins na Unreal Engine](https://dev.epicgames.com/documentation/en-us/unreal-engine/plugins-in-unreal-engine) · [Filtros de referência a plugins](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Projects/FPluginReferenceDescriptor)

Em uma fixture aberta pelo Studio, o painel Unreal pode registrar os plugins habilitados na sessão. Após a descoberta MCP, selecione uma Task e confirme **Observar plugins habilitados**. A rota local `POST /api/projects/<pid>/unreal/mcp/plugins` exige o ID do editor, a porta, a revisão do vínculo e a confirmação. O adapter consulta apenas o contrato fixo `PluginToolset.PluginToolset.ListEnabledPlugins`, sem argumentos, depois de conferir identidade e anotações de leitura. A observação leva o ID da sessão, a revisão do inventário comparado e as divergências para o histórico da Task, com relatório SHA-256. O gerenciador de plugins da Unreal informa o estado habilitado naquela sessão. Módulos carregados e Shipping exigem verificações próprias. [API IPluginManager da Epic](https://dev.epicgames.com/documentation/unreal-engine/API/Runtime/Projects/IPluginManager)

### Integração do inventário com o Agent Runtime

O adapter é responsável pelos descritores, pelo inventário, pela resolução de dependências e pela prévia. O Claude usa os seguintes limites de integração para sua implementação no Runtime e na conversa. O Hub é responsável por registro, proveniência, compatibilidade e distribuição.

| Dado | Contrato |
| --- | --- |
| Capacidade consultiva | `GET /api/projects/<pid>/unreal/plugins`, API local. Consumir `schema_version: 1`, `binding_revision`, `inventory_revision`, ID, origem, versão e estados necessários. Enviar ao agente apenas os dados relevantes à Task e ao escopo aprovado. |
| Prévia de ativação | `POST /api/projects/<pid>/unreal/plugins/plan` com `binding_revision`, `inventory_revision` e `profile: "unreal-ai-editor"` ou `plugin_ids`. A resposta traz `plan_revision`, mudanças propostas, dependências, arquivos, bloqueios, reinício e riscos. `ready` indica que o cálculo da prévia foi concluído. A decisão e a aplicação ficam em etapas próprias. |
| Pedido na conversa | A interface do Runtime fornece o motivo da solicitação e apresenta os dados retornados pelo adapter. Vincular a decisão ao projeto, à sessão quando pertinente, à capacidade e à revisão do plano. Reutilizar autorização vigente para o mesmo escopo. Nova dependência, alteração de alvo ou mudança de revisão exige reavaliação. |
| Ação de escrita | `POST /api/projects/<pid>/unreal/plugins/apply` aceita os mesmos campos da prévia, `plan_revision` e `confirm: true`. O operador confirma a gravação em **Configurações → Engines** para uma fixture `.lia-disposable`, com o editor fechado. A futura integração com o Runtime depende da autorização efetiva da sessão. |

**Propriedade de arquivos nesta etapa.** Codex mantém `app/lia/unreal_plugins.py`, os endpoints de Engines em `app/server.py` e a superfície de Engines. Claude mantém `app/lia/agent_runtime.py`, a política de autorização e as telas do agente. Como `app/server.py`, `app/static/app.js` e `verify_alpha.py` também são usados por outras áreas, combinar antes de editar a mesma rota ou função. A interface do Agent Runtime pode usar os contratos locais acima sem criar um segundo leitor de plugins ou um segundo aprovador.

### Aplicação e recuperação em fixtures

A aplicação recalcula a prévia, compara as revisões e recusa projetos em R0, planos desatualizados e operações Unreal supervisionadas ativas para a fixture. Os novos vínculos de plugin usam `TargetAllowList: ["Editor"]`. Os campos existentes permanecem no JSON, com formatação normalizada quando necessário. A escrita exige JSON sem chaves duplicadas e substitui atomicamente somente o descritor, após gravar uma cópia exata no diretório `qa/` do projeto do Studio. A resposta informa o caminho relativo da cópia e os hashes SHA-256 anterior e posterior. Os descritores dos plugins instalados permanecem na instalação original.

Feche o editor também quando tiver sido aberto fora do Studio. Para restaurar manualmente, confira o hash da cópia e se o `.uproject` atual corresponde à revisão que deseja desfazer. Com o editor fechado, copie a recuperação sobre o descritor da fixture e atualize o inventário. Se houve alterações posteriores, revise a diferença antes de restaurar. A prévia e sua confirmação cobrem uma aplicação pontual. Autorizações persistentes por perfil, execução pela conversa e validação de pacotes ainda têm etapas próprias.

Na Unreal 5.9, restringir o perfil ao alvo Editor separa os módulos do Game target. O cook usa o editor e ainda pode montar plugins e tentar incluir assets gerados do perfil. Para homologar a distribuição, crie uma fixture separada com os plugins de IA desabilitados após conferir dependências de conteúdo e gameplay. A tentativa de excluir a pasta raiz de `ToolsetRegistry` da lista de cook conflitou com `AssetReferenceRestrictions` nesta instalação. [Diagnóstico e teste da distribuição](UNREAL-ADAPTER-CHECKPOINT-2026-12-06.md#shipping-com-o-perfil-de-ia)

## Origem Git em execuções Unreal

Build, Automation e empacotamento registram o commit Git completo, a branch ou HEAD destacado, a presença de mudanças locais e o SHA-256 do descritor no início e no término. O changelist da Unreal vem da instalação selecionada. A leitura inicial é persistida antes de iniciar o processo. Registros antigos permanecem legíveis.

O playtest recupera a origem gravada no pacote e verifica o manifesto da distribuição. A branch atual pode avançar após o empacotamento. Para vincular um build como pré-requisito da Automation, a origem observada do build deve permanecer estável e um commit diferente já conhecido exige novo build. Os resultados da execução e a revisão humana ficam separados do estado da origem.

As leituras Git usam o caminho do projeto e armazenam metadados, sem listar nomes ou conteúdo de arquivos modificados. Arquivos ignorados pelo Git, mudanças fora desse caminho e alterações intermediárias revertidas podem ficar fora da comparação. Commits e hashes servem para atribuição e comparação. Reprodutibilidade integral exige verificação própria. [Formato do Git status](https://git-scm.com/docs/git-status)
