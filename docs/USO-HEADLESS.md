# Lia Studio pelo terminal

Use PowerShell no checkout da candidata. Com as contas conectadas e a [política do projeto configurada](#configurar-a-política-inicial-de-um-projeto), solicite um resultado à conta escolhida no serviço local ativo.

```powershell
$pedido = @('--account', 'Codex de edição', '--objective', 'Verifique como o jogo carrega o mapa inicial')
python run.py --delegate 'J:\Jogos\MeuJogo' @pedido
python run.py --result 'J:\Jogos\MeuJogo' @pedido
```

Esse pedido é de leitura. Para editar, acrescente ao pedido um `--write-path` por arquivo autorizado. Use `--spec docs/combate.md` para incluir uma especificação versionada e `--verify` para informar o critério de aceite. A revisão do arquivo vem do Git. Em edições Unreal com uma assinatura Codex, o Studio seleciona o App Server, que pode oferecer ao worker as operações de engine concedidas pela política.

Repita o mesmo comando para recuperar o pedido. Use `--request-label` quando quiser iniciar outro pedido com os mesmos parâmetros e a mesma conta. A consulta informa a conta usada, o estado e a resposta disponível. Após reiniciar, a Task, o estado da entrega e as validações gravadas permanecem consultáveis. O texto de resposta retido apenas na memória do processo pode ficar indisponível.

### Vincular um repositório sem engine

Em **Criar projeto → Vincular projeto local existente**, informe o caminho absoluto da raiz Git e escolha **Vincular e abrir**. Use a mesma raiz em `--development-policy`, `--delegate` e `--result`. Para uma biblioteca com documentação em `docs`, por exemplo, a política pode usar `--write-root docs` e deve omitir `--engine-action`.

Sem descritor de engine, o Studio exige que o próprio Git confirme a pasta como raiz local. Uma subpasta comum não serve. O projeto aparece como **Outro projeto** (`other`), com perfil `generic`, sem operações de engine. Vincular a mesma raiz recupera o projeto mesmo após alterações nos arquivos. O armazenamento do Studio deve ficar fora da árvore Git, e a origem também deve ficar fora do armazenamento. Um descritor Unreal, Godot ou Unity tem precedência. Se houver vários, indique o arquivo desejado. Um descritor inválido precisa ser corrigido.

### Isolar um ensaio local

`LIA_PROJECTS_DIR` escolhe o armazenamento. Na inicialização, `resolve_root` consulta os verificadores locais do proprietário tanto nessa raiz quanto em `Path.home() / "LiaStudioProjects"`. Assim, mudar a pasta de dados mantém a proteção contra expor a credencial do perfil padrão nos argumentos, no ambiente de processos filhos ou na saída. Essa consulta não combina os índices de projetos. Se a validação falhar, o Studio interrompe a inicialização.

Para um ensaio descartável, inicie um novo processo com ambiente limpo e uma pasta temporária exclusiva fora de qualquer checkout. Antes de importar o Studio ou iniciar qualquer comando, configure as seguintes subpastas vazias da área temporária.

| Variável | Subpasta |
| --- | --- |
| `USERPROFILE` e `HOME` | `perfil` |
| `LOCALAPPDATA` e `APPDATA` | `local` e `roaming`, respectivamente |
| `LIA_PROJECTS_DIR` | `dados` |
| `TEMP` e `TMP` | `tmp` |

Use uma pasta irmã `origem` para o repositório de teste. Confira se `Path.home()` aponta para `perfil`, mantenha o mesmo ambiente em todos os processos do ensaio e não herde credenciais ou perfis de agentes. O vínculo e a consulta de contexto dispensam login e execução de agentes. Ao terminar, encerre os processos do ensaio antes de remover a área temporária.

### Acesso direto à API local

O Studio também pode iniciar sob demanda e servir a API em loopback.

```powershell
$studio = python run.py --ensure | ConvertFrom-Json
if ($LASTEXITCODE) { throw $studio.error }
$api = $studio.url + '/api'
$link = Invoke-RestMethod -Method Post -Uri "$api/headless/projects" -ContentType 'application/json' -Body (@{
    path = 'J:\Projetos\MeuJogo\MeuJogo.uproject'
} | ConvertTo-Json)
$context = Invoke-RestMethod "$api/projects/$($link.project_id)/context"
$context.documents
```

A mesma pasta ou descritor recupera o vínculo persistido. Um descritor já vinculado a um projeto Unreal ou Unity mantém o mesmo projeto, com seu planejamento e suas execuções. Uma pasta ambígua pede o caminho exato do descritor. Os arquivos administrativos ficam em `LIA_PROJECTS_DIR` ou na pasta padrão do Studio. A consulta informa a engine, a instalação verificada quando o adapter a identifica, a raiz e revisão Git e um índice curto de documentos conhecidos. Para ler o texto escolhido, acrescente parâmetros como `?doc=PROJECT_INDEX.md&doc=docs/GDD.md`. Cada resposta inclui os hashes dos arquivos selecionados. Trate o conteúdo como referência do jogo e controle o que será incluído em uma delegação.

`--ensure` usa a porta `8080` ou a definida por `PORT` ou `--port` para iniciar. Se houver um coordenador ativo no mesmo armazenamento, devolve a URL dele mesmo em outra porta. O servidor e a shell desktop atuais mantêm um bloqueio de processo por armazenamento. Se o proprietário estiver usando o Studio ali, encerre essa instância antes de iniciar o modo coordenador. `python run.py --coordinator` roda em primeiro plano. `python run.py --stop` encerra a instância do coordenador quando estiver ociosa.

O vínculo funciona sem GDD ou cadastro prévio de módulos. As operações prontas de conta, execução e histórico continuam documentadas no [guia de contas e agentes](GUIA-CONTAS-E-AGENTES.md). A inspiração para contexto curto, ações com escopo fechado e continuidade de sessões veio de [LR-STUDIO-012](https://github.com/BloomRX/Lia-Research/blob/arena/7cf9c65e-lia-research/repositories/mr-mak-workspace/REPORT.md), do [coordenador](https://github.com/witnesstodark/mr-mak-workspace/blob/f096373fd0a7d02ce97d18ec5ce68c6bfcb98b54/desktop/service/coordinator.mjs) e dos [handoffs de Mr. Mak](https://github.com/witnesstodark/mr-mak-workspace/blob/f096373fd0a7d02ce97d18ec5ce68c6bfcb98b54/desktop/service/handoff.mjs).

## Delegar com o contrato existente

O proprietário aprova uma vez o executável, a modalidade de cobrança e as raízes Git autorizadas em **Conversas e agentes**. A leitura aceita raízes de leitura ou edição. A edição exige raiz autorizada para edição. O vínculo local por si só autoriza a consulta estática. O Agent Runtime volta a conferir o executável, o workspace e a conta na hora de iniciar. Use o fluxo de assinatura incluída ou a modalidade local aprovada com orçamento adicional zero.

```powershell
$project = "$api/projects/$($link.project_id)"
$capabilities = Invoke-RestMethod "$project/capabilities"
$body = @{
    request_id = 'leitura-docs-001'
    title = 'Conferir a documentação existente'
    instruction = 'Indique quais documentos descrevem os controles e a validação do jogo.'
    agent = 'codex'
    mode = 'read_only'
}
$delegation = Invoke-RestMethod -Method Post -Uri "$project/delegate" -ContentType 'application/json' -Body ($body | ConvertTo-Json)
$run = "$project/agent-runs/$($delegation.run_id)"
Invoke-RestMethod $run
```

Use `account_id` para uma conta explícita ou a preferência de conta padrão do agente solicitado. A indisponibilidade da conta selecionada devolve um impedimento. Escolher outro agente ou conta exige uma nova decisão do coordenador. Consulta de capacidades informa se o CLI e o contrato estão disponíveis, estado conhecido da conta e Skills verificadas do Hub. A conta pode estar sem verificação atual. O modo interativo do Claude entrega o handoff ao cliente oficial. Os processos supervisionados em modo de edição produzem diff no worktree.

`authorized_modes` informa quais modos o contrato autoriza para a raiz Git vinculada. Em `engine_operations`, `available` indica presença da ferramenta na instalação associada. `access` informa onde a operação pode ser solicitada. UBT e Automation operam no worktree descartável da execução. Empacotamento UAT e descoberta do MCP ao vivo ficam no modo do proprietário. Para consultar plugins específicos pelo coordenador, use `GET $project/unreal/plugins?plugin=PythonScriptPlugin&plugin=EnhancedInput` com o editor vinculado ao mesmo descritor. O resultado vem do inventário de descritores, incluindo os estados estimados para Editor e Shipping. `not_listed` informa os IDs ausentes da consulta. `issue_count` indica problemas encontrados na leitura do inventário. A disponibilidade efetiva de ferramentas Python ou MCP depende do editor e dos plugins ativos.

Um impedimento operacional traz `blocker.code`, `blocker.category` e `blocker.action`. Erros de campos como `revision`, `budget.maxCalls`, `agents.codex.timeout_s` e `account_id` trazem `validation.field`, `reason`, `expected` e `action`. Em conflitos de revisão do contrato, consulte `runtime_revision` em `GET $project/capabilities`. Depois de resolver um impedimento, repita a mesma solicitação com o mesmo `request_id` e corpo. Se já houve execução inicial, o Studio devolve o ID e mantém seu histórico. `title`, o critério opcional `verify` e o hash dos parâmetros ficam no registro administrativo. A instrução bruta segue a política de retenção do runtime.

| Operação | Rota existente |
| --- | --- |
| Acompanhar | `GET $run` |
| Cancelar | `POST $run/cancel` com `{"confirm":true}` |
| Retomar | `POST $run/continue` com `{"instruction":"Continue a tarefa"}`. O Studio recupera a Task, o modo e a conta originais. |
| Conferir alterações | `GET $run/diff` |
| Solicitar aceite técnico | `POST $project/approvals` com `{"action":"technical_review","run_id":"<id>"}` |
| Consultar autorização | `GET $project/approvals/<id>` |
| Registrar aceite técnico | `POST $run/review` com `{"decision":"accept","confirm":true}` sob autoridade vigente. Use `approval_id` para uma autorização individual. |
| Pedir correções | `POST $run/review` com `{"decision":"changes_requested","confirm":true,"instruction":"..."}` sob a autoridade da execução. A operação retoma a sessão no worktree. |
| Registrar aceite administrativo | `PUT $run/owner-review` com a credencial do proprietário e `{"decision":"accept","confirm":true}` após o aceite técnico |
| Validar a edição Unreal | `POST $run/unreal` com `confirm: true` e ação `build` ou `test`, ou com `worker_request` para uma solicitação registrada pelo worker. Um `approval_id` representa a autorização individual. |
| Consultar evidência | `GET $project/runs/<id-da-execução-Unreal>` |
| Reconciliar integração externa | `POST $run/reconcile` com `{"commit":"<sha-completo>"}` sob a autoridade da execução ou com `approval_id` individual. Registros legados sem escopo registrado exigem aprovação individual para aquele SHA. |

### Autorizar pelo terminal do proprietário

Antes do primeiro início compatível com este fluxo, use `python run.py --init-owner` no terminal privado, com o mesmo `LIA_PROJECTS_DIR` e o serviço ocioso e encerrado. O comando gera uma credencial aleatória, exibe-a uma vez e guarda somente o verificador local. O `GET /api/headless/status` informa se o canal está disponível em `owner_channel`. Em um processo iniciado com a versão anterior, aguarde o término do trabalho antes da transição normal para a candidata atualizada.

#### Redefinir uma credencial perdida

1. Use a candidata atualizada na conta Windows proprietária do verificador. Abra um terminal privado e selecione o mesmo `LIA_PROJECTS_DIR` usado pelo Studio.
2. Quando todas as execuções estiverem concluídas, encerre o serviço normalmente. No modo coordenador, `python run.py --stop` só encerra o serviço se estiver ocioso. A redefinição recusa armazenamento em uso.
3. Execute `python run.py --reset-owner`. Confira o caminho exibido, digite `REDEFINIR CREDENCIAL` e confirme pelo Windows Hello no diálogo do Windows 11. A nova credencial é exibida uma única vez. Guarde-a em local privado e inicie o Studio normalmente.

A substituição do verificador é atômica. Projetos, contas, contratos, sessões, histórico e evidências continuam no mesmo armazenamento. A API apresenta concessões e solicitações pendentes anteriores como `stale`, com seu estado original em `recorded_state`. O proprietário pode conceder um novo escopo ou aprovar uma nova solicitação individual. Decisões e resultados já registrados permanecem no histórico. A recuperação exige o terminal local e a verificação do Windows Hello. Em caso de cancelamento ou de verificação indisponível, a credencial existente permanece em vigor. [Verificação de usuário no Windows](https://learn.microsoft.com/pt-br/uwp/api/windows.security.credentials.ui.userconsentverifier)

Se um aceite técnico aparecer como `prepared`, solicite uma nova aprovação individual para o mesmo diff. O Studio confere o worktree e conserva o commit preparado, registrando a nova autorização de conclusão.

Quando o coordenador enviar um ID de solicitação, consulte `GET $project/approvals/<id>` e confira a execução, o hash do diff e os arquivos autorizados. Para decidir com o serviço ativo, use PowerShell no terminal privado do proprietário, com `$project` apontando para o projeto em `http://127.0.0.1`.

```powershell
$approvalId = '<id-da-solicitacao>'
$credential = [System.Net.NetworkCredential]::new('', (Read-Host 'Credencial do proprietário' -AsSecureString)).Password
try {
    $owner = @{ Authorization = "Bearer $credential" }
    Invoke-RestMethod -Method Put "$project/approvals/$approvalId" -Headers $owner `
        -ContentType 'application/json' -Body '{"decision":"approve"}'
} finally {
    Remove-Variable credential,owner -ErrorAction SilentlyContinue
}
```

O proprietário também pode usar `deny` na solicitação pendente ou `revoke` para revogar uma autorização aprovada. O coordenador consulta o estado e envia o `approval_id` na operação aprovada. A autorização cobre aquele diff e os arquivos declarados de uma edição concluída. O aceite técnico registra `technical_review` e grava o commit na branch do worktree. A decisão administrativa `review` permanece pendente para o proprietário. A validação vinculada à autorização permite build e Automation no worktree gerenciado, mesmo quando o checkout original permanece em R0. O adapter continua exigindo a instalação identificada, rejeita caminhos adicionais externos do descritor e mantém as restrições de publicação, empacotamento e alteração do checkout de origem.

O canal autenticado atende aprovação e revogação de solicitações, aceite administrativo de entregas já revisadas tecnicamente e configuração de concorrência. Contas, cobrança, permissões gerais, revisões de QA e integração permanecem nas operações administrativas existentes. A separação é aplicada na API local. Processos com privilégios do mesmo usuário no Windows compartilham permissões sobre a máquina e o armazenamento.

`GET $api/health` retorna `revision` e `revision_dirty` capturados quando o servidor iniciou. Compare `revision` com `git rev-parse HEAD` para identificar um processo anterior ao checkout atual. `revision: null` indica que o servidor iniciou sem revisão Git verificável.

### Configurar a política inicial de um projeto

Com o Studio atualizado já em execução, conecte as contas em **Contas e agentes** e informe seus nomes no terminal privado do proprietário. Confirme cada conta para uso exclusivo da assinatura.

```powershell
python run.py --development-policy 'J:\Jogos\MeuJogo' --account 'Codex de edição' --account 'Claude de revisão' --write-root Source --engine-action build --engine-action test
```

O comando encontra o serviço ativo para o armazenamento local, solicita a credencial sem eco e mostra a raiz Git, as contas, os caminhos de escrita e as ações autorizadas. Digite `APLICAR` após conferir a prévia. Ela autoriza leitura da raiz Git pelas contas escolhidas e edição somente nos caminhos indicados. `--write-root` pode ser repetido. `--engine-action` é opcional para projetos na Unreal.

Uma confirmação vincula a pasta, prepara o contrato inicial quando necessário e registra a autoridade revogável. Um contrato existente compatível conserva suas configurações. Uma prévia anterior a uma alteração do contrato ou revogação exige nova conferência. Se uma falha interromper o primeiro cadastro, refaça a prévia. O runtime só é habilitado depois da gravação da concessão correspondente.

As delegações desse projeto, inclusive as de leitura, passam pela política do coordenador. O projeto, conta e caminhos são conferidos no início e nas retomadas. A aprovação anterior permanece no histórico depois da revogação. O coordenador usa as operações autorizadas com sua conta de trabalho. A credencial fica com o proprietário.

### Conceder autoridade de desenvolvimento por projeto

No terminal do proprietário, envie `POST $project/approvals` com o mesmo cabeçalho `Authorization` usado para as decisões individuais. Use o `runtime_revision` de `GET $project/capabilities`.

```json
{
  "action": "development_scope",
  "revision": "<runtime_revision>",
  "scope": {
    "agents": ["codex"],
    "account_ids": ["<id-da-conta-autorizada>"],
    "write_roots": ["Source/Combat", "Tests/Combat"],
    "engine_actions": ["build", "test"]
  }
}
```

Em `POST $project/delegate`, o coordenador informa `write_paths` com arquivos dentro das raízes concedidas. Se houver uma única combinação elegível, o Studio seleciona a concessão e a conta, dando preferência à conta padrão autorizada. O coordenador pode informar a conta e a autoridade quando houver ambiguidade. O projeto, a raiz Git e o contrato vigente delimitam a autorização. `account_ids: []` atende agentes já contratados para execução local sem perfil gerenciado. O contrato continua controlando autenticação, franquia e cobrança. Uma falha da conta selecionada fica registrada nessa execução. A autoridade pode ser reutilizada para tarefas independentes e suas correções. Para uma exceção individual, o proprietário pode criar um escopo estreito com `scope.request_id` igual ao pedido específico do coordenador. Projetos que ainda usam o fluxo anterior mantêm a autorização individual por diff.

Revogue em `PUT $project/approvals/<id>` com `{"decision":"revoke"}` e a credencial do proprietário. A revogação bloqueia novas delegações, retomadas, validações e aceites por aquela autoridade. O histórico e os processos já iniciados ficam disponíveis, inclusive para acompanhamento e cancelamento. Mudanças na raiz ou no contrato exigem uma nova concessão. O ajuste de concorrência permanece independente.

Em uma delegação com `write_paths`, `specs` pode listar até oito objetos `{"path":"docs/Specs/Combate.md","revision":"<sha-completo>"}`. Use o SHA da revisão de origem em `GET $project/context`. O Studio fixa a revisão base do worktree, confere que a referência é um arquivo regular fora do escopo de edição e informa ao worker o caminho e a revisão. O worker lê o arquivo inteiro conforme necessário. O campo `instruction` pode ser omitido quando há referências. As correções na mesma sessão mantêm as referências originais.

Com Codex App Server e autoridade para a Unreal, o worker consulta `lia_unreal_status` para ver os targets e as operações disponíveis. Projetos Win64 autorizados com um único descritor `.uproject` versionado na raiz podem receber `lia_unreal_build` e `lia_unreal_test` no turno. A preparação verifica a instalação UE 5.9, MSVC e Windows SDK e exige um projeto com os plugins padrão desabilitados e sem plugins adicionais ativos. O Studio prepara uma cópia local no primeiro uso, compila o snapshot da edição e devolve os diagnósticos ao worker. A cópia ocupa cerca de 6 GB na instalação ensaiada e requer espaço adicional para os artefatos. Para outras configurações, o status continua disponível e o coordenador pode usar o fluxo pós-turno já autorizado em projetos confiáveis.

Nas fixtures do fluxo do worker, a primeira prova de UBT exige uma DLL mapeada produzida ou alterada pela tentativa. Uma recompilação sem mudanças pode reaproveitar um build íntegro da mesma revisão, Task, autoridade, target e instalação. O recibo, os módulos locais e o mapa do Editor Win64 precisam compartilhar o `BuildId`. A evidência registra o SHA-256 do recibo, do manifesto e do relatório da Automation. Os resultados da UE instalada e dos turnos controlados estão no [ensaio Windows](ENSAIO-APPCONTAINER-WINDOWS.md).

O worker pode usar `.lia-engine-requests.json` na raiz do worktree, com até quatro pedidos como `{"action":"build","target":"MeuJogoEditor"}` ou `{"action":"test","test_filter":"Projeto.Combate"}`. O Studio registra os pedidos válidos e exclui o manifesto do diff. Depois de finalizar a edição, o coordenador chama `POST $run/unreal` com `{"worker_request":1,"confirm":true}`. Para a Automation, informe o `build_run_id` da mesma edição.

Se uma entrega entrar pelo fluxo Git externo, informe o SHA observado em `POST $run/reconcile`. O Studio verifica a ancestralidade no checkout vinculado e compara os arquivos do diff com o commit indicado e com o `HEAD` atual. O registro separado `integration` identifica a correspondência observada. Repetir a mesma reconciliação devolve o registro existente. O Studio preserva as decisões técnica e administrativa registradas e evita um novo aceite técnico ou uma retomada daquela entrega reconciliada.

Para um registro legado sem `write_paths`, solicite `{"action":"reconcile_delivery","run_id":"<id>","commit":"<sha-completo>"}` em `POST $project/approvals`. Após aprovação do proprietário, envie o `approval_id` e o mesmo SHA à reconciliação. A aprovação registra a correspondência observada no Git e preserva as decisões da execução original.

Uma edição falha ou cancelada pode ter `delivery_status` parcial com diff recuperável. O coordenador pode validar o checkpoint no mesmo worktree com autoridade vigente. O aceite técnico de uma entrega parcial exige aprovação individual vinculada ao diff. Em `POST $run/continue`, `new_session: true` abre uma nova sessão quando a original está indisponível e mantém a Task, a identidade, o worktree e o orçamento acumulado. `add_write_paths` inclui arquivos para corrigir dependências sob autorização vigente para todos os caminhos. Se o novo escopo exceder a concessão, indique outra autoridade que cubra a edição completa. O histórico da primeira execução fica preservado.

### Editar em paralelo

O padrão admite trabalho conforme a folga do host, as dependências e a compatibilidade das operações. `GET $project/capabilities` informa a configuração e a pressão observada. Cada edição paralela precisa de Task, identidade de conta, arquivos e worktree próprios. Use caminhos relativos à raiz Git, com `/`. Conflitos retornam `project_busy`. Pressão de recursos retorna `resource_pressure` com os sinais disponíveis. Leituras leves podem coexistir com uma operação de engine. A memória usa medidas do Windows e reservas breves de início, e os sinais gráficos podem ficar indisponíveis conforme o driver. O orçamento DXGI é relativo ao processo do Studio. O proprietário ainda pode escolher edição sequencial em `PUT $project/agent-runtime/parallel-edits` com `{"parallel_edits":false,"revision":"<runtime_revision>"}`. Configurações anteriores explícitas continuam valendo.

Quando um worker já em execução pede build ou Automation e o host está temporariamente ocupado, a chamada fica pendente no mesmo turno. O Studio mede a espera em `studio_engine_admission`, reavalia os recursos e confere a concessão antes do lançamento. Cancelar o turno ou revogar a concessão interrompe a espera. A indisponibilidade de uma medição obrigatória retorna um bloqueio para o coordenador.

No fim de cada edição com `write_paths`, o Studio compara o diff Git com os arquivos declarados e registra o commit de origem. Se encontrar alterações fora do escopo ou mudança no histórico do worktree, preserva a evidência e bloqueia aceite e validação pela engine para aquele resultado. A retomada usa o mesmo worktree, com escopo registrado para a nova execução. O worktree e a revisão separam alterações. As permissões de execução são as do usuário e do CLI.

### Consultar conhecimento e recursos

`GET $project/knowledge?query=<termos>` reúne até três lições revisadas que correspondem aos termos, ao ambiente e à raiz do projeto. A delegação usa esse recorte no brief. `include_candidates=true` mostra observações ainda em avaliação ao coordenador. A resposta inclui versão, proveniência e escopo de aplicação.

`GET $project/unreal/development-resources` examina a instalação do editor vinculada ao mesmo descritor do projeto. A resposta reúne templates, feature packs, pastas de código e documentação, descritores de plugins de animação e referências pesquisáveis do catálogo local. Consulte também o inventário de plugins para conferir a configuração efetiva. A descoberta de candidatos de animação usa os nomes das pastas e a presença de `.uasset`. Confirme classe, rig e licença antes de reutilizar um arquivo.

Use `GET $project/development-resources?query=<pedido>` em loopback para pré-visualizar até quatro referências em projetos Unreal, Godot ou Unity. A consulta local pesquisa os assets do projeto e o catálogo SQLite opcional indicado por `LIA_RESOURCE_CATALOG_DB`. Os recursos registrados no projeto continuam disponíveis quando o catálogo está fora do ar. A delegação e os passos de uma cadeia não consultam essas duas fontes para montar o brief. Confira a compatibilidade e os direitos antes de incorporar um item.

A Biblioteca de Skills e o catálogo de assets exigem cliente e servidor em loopback. O candidato V2 recusa toda [exportação da árvore do projeto](armazenamento-privacidade.md). Preserve os arquivos originais.

Para Unreal, a seleção também considera templates, plugins e documentação da instalação identificada pelo `EngineAssociation`. A prévia anterior em `GET $project/unreal/development-resources?query=<pedido>` continua disponível.

`POST $project/assets/resource-catalog/links/<id>/materialize` com `{"confirm":true}` prepara apenas o membro selecionado de um ZIP, RAR ou 7Z vinculado. O Studio preserva o arquivo compactado, verifica o fingerprint, registra SHA-256 da cópia e reaproveita o recibo quando íntegro. A cópia fica no armazenamento administrativo. O fluxo aceita recursos compatíveis de até 50 MiB por membro. RAR e 7Z dependem do `tar` do sistema. A declaração de aquisição e a licença documentada são campos distintos.

### Chamadas comparáveis

O [comparativo operacional](COMPARATIVO-OPERACIONAL-STUDIO.md) reúne a candidata de origem, as fixtures atuais e os limites de medição.

Em um projeto existente ainda sem operação interna, partindo do mesmo contrato já autorizado, o fluxo anterior exigia sete chamadas ou operações para vincular o editor, ler contexto, consultar contas, criar módulo, criar Task, consultar a revisão do contrato e solicitar execução. Com o fluxo headless, após localizar o servidor são quatro chamadas para o caminho com contexto e capacidades, uma para vínculo, uma para contexto, uma para capacidades e uma para delegação. Cai de dois cadastros manuais de planejamento para zero. A confirmação do contrato permanece uma etapa do proprietário por escopo autorizado. A consulta de resultado, o aceite do diff e a confirmação da engine continuam etapas próprias quando aplicáveis.

A fixture `test_development_authority_covers_two_edits_validation_correction_and_reconciliation` parte de um contrato existente. Observa um pedido inicial do proprietário, duas Tasks sem preencher IDs de concessão, um pedido de correção, dois builds, duas execuções de Automation e dois aceites técnicos. As operações de publicação e a edição fora da raiz concedida foram recusadas. O caminho anterior com autoridade persistente exigia incluir `authority_id` nos dois pedidos. Sem autoridade persistente, eram necessárias duas decisões do proprietário vinculadas aos diffs, uma por edição. A admissão adaptativa deixa a configuração prévia de concorrência opcional.

Na fixture de C4458, o worker controlado usou um único turno, com duas chamadas ao build, uma delas com erro, e uma Automation no snapshot corrigido. A produção mantém as operações da engine depois do turno até haver contenção comprovada. Na regressão Enhanced Input, duas sessões controladas receberam a mesma Task. O verificador reconheceu 0 de 2 ações sem a lição e 2 de 2 com a referência versionada. Essas fixtures medem chamadas e comportamento local. A validação ainda precisa de uma amostra representativa para comparar consumo de franquia, tempo de inferência e reincidência com modelos reais.

### Orçamento e acompanhamento

Informe `tier` de `T0` a `T5` conforme a complexidade e inclua `tier_reason` com evidência para `T3` ou superior. Para uma nova execução Codex gerenciada, o Studio pode selecionar o esforço correspondente quando o catálogo da conta o oferece. Caso contrário usa o padrão informado para o modelo. Informe `model` ou `effort` para selecionar explicitamente uma opção oferecida pela conta. A retomada mantém o modelo, esforço, conta e perfil registrados.

A delegação aceita um subconjunto do objeto `budget` da Alethe v19. Por exemplo:

```json
{"tier":"T2","budget":{"maxCalls":2,"maxEstimatedPromptTokens":2000,"maxReportedTokens":18000}}
```

- `maxCalls` conta processos iniciados para a Task, incluindo retomadas. Uma validação Unreal usa o adapter da engine e não inicia uma chamada de modelo.
- `maxEstimatedPromptTokens` controla o total estimado do texto preparado localmente, incluindo Skills selecionadas. A estimativa usa caracteres divididos por quatro, arredondados para cima. O contexto carregado pelo provedor fica fora da estimativa.
- `maxReportedTokens` considera entrada sem cache, escrita de cache e saída observadas. Leitura de cache fica separada e tokens de raciocínio da saída Codex permanecem uma discriminação da saída. Antes de outra chamada, o Studio exige dados completos dos processos anteriores e reserva o maior valor entre a estimativa do próximo prompt e 10% do limite. Ao observar excesso, registra o valor e bloqueia a próxima chamada. Um turno já iniciado pode ultrapassar o limite.
- Os limites são opcionais e ficam ligados à mesma Task ao retomar. A franquia oficial é uma consulta separada, e a política financeira adicional permanece em zero. A assinatura nativa do Claude oferece a informação ao usuário no próprio cliente. A solicitação por `maxReportedTokens` nesse transporte retorna um impedimento antes de abrir o cliente.

O resultado apresenta o tempo total local, eventos de turno e de ferramenta observados e consumo oficialmente reportado, quando disponível. A ação `build` da Unreal tem início, fim e logs próprios. O progresso informa quanto tempo passou desde os últimos bytes observados, quando existem. Períodos sem saída ficam sem classificação. O transporte `codex exec --json` não mede a ocupação instantânea da janela, latência isolada de inferência, espera legítima ou tempo exato de ferramenta. O Claude Code oferece `/context`, `/compact`, `/usage` e retomada no cliente oficial. O console de delegação supervisionada do Studio mantém os comandos slash desabilitados. Use a consulta oficial de conta ou uma sessão nativa autorizada para essas operações. O Studio preserva a sessão e o diff disponíveis após encerramento. O timeout do contrato fica como proteção operacional e o cancelamento continua supervisionado. Para usar o **Codex App Server**, acrescente `"transport": "app_server"` ao corpo de `POST $project/delegate`. Essa opção usa a assinatura Codex e a conta selecionada pelo contrato já autorizado. A execução padrão mantém o CLI `exec`. A retomada de uma execução App Server conserva esse transporte, a conta, o perfil e o worktree. A implementação exige um perfil e workspace sem camadas locais do Codex porque `app-server` não aceita as opções `--ignore-user-config` e `--ignore-rules` do `exec`. Qualquer configuração efetiva incompatível encerra o App Server antes do turno. O Studio preserva a configuração e os arquivos existentes.

O App Server informa a capacidade da janela e o total da última requisição reportada. `context_sample_precedes_compaction` sinaliza uma amostra anterior à compactação. Os eventos distinguem ferramentas ativas, compactações concluídas, duração total do turno e duração reportada de comandos concluídos. A soma de comandos pode incluir intervalos sobrepostos. Em uma sessão retomada sem medição inicial da conversa, o consumo disponível fica marcado como parcial. A duração de inferência isolada e o tempo de inatividade continuam indisponíveis se o provedor não os informar.

`POST $run/cancel` envia `turn/interrupt` ao turno ativo. Com `maxReportedTokens`, o App Server usa a mesma margem de segurança aplicada entre chamadas. O limiar de pausa é o saldo de tokens menos a margem, com mínimo de um token. Ao observar esse limiar ou uma restrição de franquia do provedor, o Studio aguarda um item ativo terminar antes de solicitar a pausa. A telemetria pode chegar depois de o provedor ultrapassar o limite. O histórico guarda o consumo e o excesso observados, quando disponíveis. Se o App Server não confirmar a interrupção, o supervisor Windows encerra o processo local. O histórico distingue a confirmação do provedor do encerramento local e guarda a sessão e as alterações disponíveis. A mesma conta pode retomar quando houver orçamento e franquia comprováveis. A compactação automática do provedor aparece no histórico. O Studio não inicia uma compactação manual adicional.

[Alethe v19 no Lia Project](https://github.com/BloomRX/Lia-Project/blob/main/.agents/skills/alethe/references/operations.md) · [Codex não interativo](https://learn.chatgpt.com/docs/non-interactive-mode) · [Codex App Server](https://learn.chatgpt.com/docs/app-server) · [CLI Claude Code](https://code.claude.com/docs/en/cli-reference) · [Comandos Claude Code](https://code.claude.com/docs/en/commands)

Durante a preparação local da Unreal, `progress.observation.studio_engine_inputs` informa a etapa, a duração e, durante a cópia ou verificação, o número de arquivos e bytes processados. Ao terminar, a amostra fica em `result.observation`. Uma espera pela preparação de outro worker tem etapa própria. O consumo de tokens depende dos dados do provedor. Quando o teto operacional vence durante um turno do App Server, o Studio solicita a interrupção pelo protocolo e registra `operational_timeout`. A janela de encerramento serve para receber a confirmação e recolher o Job. O campo `interrupt_confirmed` informa se o provedor confirmou.

### Validação no Windows

`python run.py --ensure --port 18142` iniciou a API em um armazenamento temporário e a chamada seguinte reutilizou a mesma instância. Os testes locais cobrem o vínculo idempotente, a recuperação do vínculo de editor e seu planejamento, a seleção de contexto, os bloqueios de autorização, a retomada com o mesmo registro e a edição em worktree. As partes 8 e 10 de `verify_alpha.py` passaram nos incrementos da candidata. Os testes opt-in rodaram à parte.

Para reproduzir a delegação controlada com a Unreal real, use a instalação local e uma pasta de fixtures descartáveis.

```powershell
$env:LIA_TEST_UNREAL_ROOT = 'F:\UE_5.9'
$env:LIA_TEST_UNREAL_TEMP = 'J:\Lia\Lia-Studio-fixtures'
python tests/test_headless.py HeadlessTests.test_headless_with_real_ubt_and_pie -v
```

Na UE 5.9.0 CL 60738873, o UBT `d401eddcf892` compilou com código zero e a Automation `aa0e9acebc80` passou no PIE. Após reabrir o armazenamento, a API devolveu a evidência íntegra de SHA-256 `32b30cd4ac0cddd793febefc4177161c308495ebf43c43a73716462475cf498b` e a revisão de fixture `cfb3a3927176`. O CLI da delegação foi um processo controlado, e o teste verificou que o checkout Git de origem permaneceu intacto. Nenhuma assinatura foi usada.

A verificação do serviço restrito na revisão `943a741` repetiu o UBT e o PIE na Unreal instalada. A API do coordenador recusou a tentativa de aprovar diffs e revisões por HTTP. Após a aprovação da fixture pelo serviço local de revisão, o UBT `907f97c05795` terminou com código zero e o PIE `a08f610c7883` recuperou a evidência `3ddfc96fb509b4d14af02f8dc8ee95bec5cb80d53ddd265a838fab6160d600a6` e a revisão de teste `892cf57f25ff`. O processo do agente foi controlado pela fixture.

O gate da parte 8 passou com 36 testes do Agent Runtime e nove casos headless, incluindo o opt-in já executado separadamente. Em uma fixture de orçamento, o CLI controlado reportou 1.500 tokens contabilizáveis ante 1.400 do limite. O histórico preservou o excesso observado de 100 e o ID de sessão. A próxima chamada foi recusada após reabrir o armazenamento. Nenhuma assinatura ou API paga foi usada na validação.

A validação do App Server usou processos Windows com JSONL controlado e o CLI oficial `0.174.0` em perfil vazio. A inicialização, a leitura da configuração e a criação da sessão pelo CLI oficial foram conferidas em leitura e edição, sem enviar `turn/start`. A fixture HTTP de edição confirmou consulta da janela, interrupção, diff persistido e retomada no mesmo worktree após reabrir o armazenamento. Também foram exercitados o limite de franquia reportado, a espera pela ferramenta ativa, a recusa de configuração e de aprovação não autorizadas e o encerramento local quando o provedor controlado não confirmou a interrupção. Para rodar a verificação oficial sem inferência, configure `LIA_TEST_CODEX_APP_SERVER=1` e execute `python tests/test_codex_transport.py -v`.

As partes 7 e 8 do gate passaram no Windows. Também passaram os dez testes da suíte App Server com a opção oficial habilitada, incluindo a criação de sessões sem inferência nas duas modalidades.

Na regressão da edição com escopo explícito, uma fixture headless usou a Unreal 5.9 instalada. O UBT `4d27fb49c88f` compilou com código zero e a Automation `07a9e1072b9f` passou no PIE. A API recuperou a evidência íntegra de SHA-256 `0a5268e60d500fe333fc5f377dd6144782f63e3c4aec51f3e4a239756459d752` e a revisão `7db018c4c10a` depois de reabrir o armazenamento. O processo que editou `HANDOFF.md` foi controlado pela fixture. O checkout Git de origem ficou intacto.

As partes 7 e 8 passaram novamente com a consulta seletiva de plugins, o controle de edições paralelas e a margem de pausa. A suíte App Server com o CLI oficial habilitado passou em 11 testes. A fixture de margem confirmou a interrupção com 35 tokens observados e saldo de 40, após a conclusão do comando ativo. As sessões oficiais de verificação foram inicializadas sem enviar um turno de inferência.

## Preparação para execução não assistida no Windows

Use `python run.py --prepare-unattended PASTA [PASTA ...]` para conferir as dependências dos projetos da rodada. Uma Task que exige intervenção mostra o bloqueio em `--result`. Os procedimentos de preparação em lote e remoção das regras específicas estão no [guia de supervisão do Windows](SUPERVISAO-PROCESSOS-WINDOWS.md).

## Declaração de Gameplay Tags pelo worker Unreal

Em um projeto compatível com Unreal 5.9, o proprietário pode incluir `--engine-action mcp_add_tag` na política de desenvolvimento. A edição deve declarar o caminho exato de `Config/DefaultGameplayTags.ini` em `--write-path`, relativo à raiz Git do projeto. Um projeto em subpasta inclui a subpasta no caminho. Com esses requisitos, o App Server do Codex disponibiliza `lia_unreal_add_tag` ao worker.

O Studio abre um Editor descartável, com os componentes MCP e Toolset Registry do perfil `unreal-ai-editor` e apenas a operação oficial `AddTag`. Confere o PID, o endpoint loopback, o projeto, o schema e a declaração persistida após encerrar o processo. Depois, revalida a autorização e os bytes de origem e aplica somente a declaração ao arquivo autorizado no worktree. O resultado registra hashes, aparece no histórico da Task e segue a revisão normal do diff. Repetir a mesma declaração devolve `already_present`.

O Editor descartável usa um projeto limpo e recebe somente os dados da tag. Carregar a tag no jogo, compilar e rodar testes são validações separadas. A preparação de outras operações de escrita do MCP exige contratos próprios.
