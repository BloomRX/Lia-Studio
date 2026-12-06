# Checkpoint — adapter Unreal supervisionado (2026-12-06)

Máquina: Windows 11, Ryzen 5 5500, 16 GB, RX 580. Engine real: **UE 5.9.0 (CL 60738873)** em `F:\UE_5.9`, MSVC 14.44, SDK 10.0.26100.

## Executado nesta máquina (evidência real)
- `verify_alpha.py --part 1..10`: todas PASS no Windows, após corrigir 4 problemas só de Windows (UTF-8 em testes, cancelamento de socket do chat local, saída cp1252 do runner, limite do tamanho de `CLAUDE.md`).
- Descoberta: registro do Windows → `F:\UE_5.9` verificado por `Build.version` e binários. UE 5.7/5.8 aparecem no registro, mas **sem** instalação válida (reportadas como não verificadas).
- Inspeção somente leitura do Relatos (`J:\BloomStudios\Relatos`): módulo `Relatos`, targets `Relatos`/`RelatosEditor`, engine 5.9 associada, Git `codex/relatos-r0` limpo. Nada foi escrito no Relatos.
- Build C++ real via UBT, iniciado pelo adapter, sobre fixture descartável `J:\Lia\Lia-Studio-fixtures\LiaFixture`: **Succeeded** (~55 s).
- Teste real `Automation RunTests System.Core.Math` pelo adapter: **40 aprovados, 0 falhas** (relatório `index.json`).

## Regras de segurança implementadas
- `build`/`test` só rodam com o marcador `.lia-disposable` na raiz; o Relatos é **recusado** (R0). Verificado.
- Veredito de teste vem do relatório da Automation: saída 0 sem relatório ou com 0 testes = `failed`.
- Job Object supervisiona vida/descendentes; **não é sandbox**. O build usa `engine_process.build_env()` (caminhos do sistema e PATH, sem chaves/tokens).

## API local (somente loopback)
`GET /unreal/installs`, `POST /unreal/inspect`, `GET /unreal/runs`, `POST /unreal/run`, `POST /unreal/cancel/<id>` sob `/api/projects/<id>/`.

## NÃO feito / NÃO executado (pendências honestas)
- UI do adapter (só API); executável Windows do Studio não regerado nem testado.
- Vincular projeto Unreal ao projeto do Studio como fluxo de UI (existe `editor_runs`/`inspect_external`; o adapter novo recebe o `.uproject` por chamada).
- Integração real supervisionada com Claude Code/Codex (delegação, sessões, cancelamento, diffs): **não implementada**; transporte CLI continua experimental e runtime desligado, conforme `CLAUDE.md`.
- Hub/Skills/MCP, PIE, empacotamento, UBT para o Relatos real (exige R1), Unreal MCP, QA/evidências ligadas às execuções, worktrees/checkpoints Git, Resource Catalog/Forge.
- Testes do gateway real: NÃO EXECUTADO.

---
# Adendo — Agent Runtime supervisionado (Claude, 2026-12-06)
Divisão com o Codex: `docs/COORDENACAO-PARALELA-CODEX-CLAUDE-2026-12-06.md`.

**Implementado** (`app/lia/agent_runtime.py`, rotas `/agent-runtime` e `/agent-runs/*`, painel em Configuração do projeto):
- Contrato do Dev (desligado por padrão): executáveis `claude.exe`/`codex.exe`, orçamento máx. (US$ 5), tempo máx., raízes liberadas para edição.
- Delegação por Task, com contexto da Task anexado como dado; progresso ao vivo (eventos/ferramentas), cancelamento, retomada de sessão Claude (`--resume`), histórico persistido e `interrupted` após reinício.
- Modo `read_only` (Claude: Read/Grep/Glob, Bash/Web/Agent negados; Codex: sandbox read-only). Modo `edit` só em fixture `.lia-disposable` ou raiz liberada: roda em **git worktree próprio** (`lia/agent/<id>`), gera diff para revisão; aceitar = commit na branch, rejeitar = descarta. **Nunca faz merge.**
- Persiste só metadados e o diff; texto do modelo não é gravado.

**Verificado:** suíte `agent_runtime` (8 testes, CLI falso, repositório Git real) e `verify_alpha` partes 1, 8 e 10 em PASS; painel renderizado no Studio real (Windows); `claude 2.1.325` e `codex-cli 0.164.0` localizados e flags conferidas em `--help`.

**NÃO EXECUTADO:** nenhuma execução real de `claude`/`codex` (custo/conta do Dev; CLAUDE.md exige que o Dev teste atrás do gateway e aprove). Teste sugerido (leitura, ~US$ 0,10): habilitar contrato na UI e delegar uma análise `read_only` em uma fixture. Também não feito: Codex com retomada, coordenação multiagente, Hub/Skills/MCP na delegação, integração do diff do agente com build/teste do adapter Unreal, executável Windows regerado.

## Incremento de vínculo e Automation no Studio local

O adapter consulta o vínculo Unreal de `editor_config.json`, salvo pela rota existente `PUT /api/projects/{pid}/editor-runs/unreal`. `GET /api/projects/{pid}/unreal/workspace` retorna a seleção persistida e a inspeção do projeto. `POST /unreal/run` aceita a revisão desse vínculo em lugar do caminho avulso, e revalida a revisão antes de iniciar o processo. `GET /unreal/runs/{id}` consulta logs parciais e resultado terminal. A lista continua resumida.

O veredito da Automation exige totais coerentes com os registros individuais e que todos os testes tenham concluído com sucesso. Saída zero com relatório ausente, sem testes, contraditório ou incompleto não produz validação aprovada. O veredito da Automation pertence à execução e não altera a Task.

Validação HTTP local em Windows, UE 5.9.0 CL 60738873. Usei armazenamento temporário e a fixture existente `Lia-Studio-fixtures/LiaFixture`, cujo marcador permite modificações. Vinculei `Relatos.uproject`, reabri o armazenamento e confirmei a recusa de execução em R0. O SHA-256 do descritor e a saída de `git status --porcelain=v1 -b` do Relatos coincidiram antes e depois. Na fixture, `Automation RunTests System.Core.Math`, execução `a8cf9f39a089`, concluiu com 40 sucessos, zero falhas, zero pendentes e código de saída zero. A execução estava ligada a uma Task e reapareceu após reabrir o armazenamento.

A integração deste incremento foi exercitada pela API. O fluxo visual completo do Studio, o encaminhamento real de agentes com orçamento zero e o aceite de gameplay continuam pendentes. A evidência da Automation cobre o conjunto System.Core.Math da engine.

SHA-256 do relatório Automation: 0463397142bc83729ffd06a53fdb7a95a947501b63ec9b3d8180ff9a88718a58.

## Evidência ligada ao histórico da Task

Na tela de Configuração do Studio, salvei o vínculo externo do Relatos e confirmei que o campo do descritor continuou preenchido após recarregar a página. O teste usou servidor local e dados temporários, com o Relatos em R0.

Resultados de build e Automation passam a aparecer no histórico geral da Task. Um veredito automático, uma evidência íntegra e uma revisão humana continuam registros distintos. O build registra o hash do descritor usado como referência. A Automation registra o hash e o tamanho dos bytes analisados de `index.json`. Alterar ou remover o arquivo muda a indicação de integridade, sem substituir o veredito histórico. Registros anteriores sem hash aparecem com evidência indisponível. A tela de Configuração ainda concentra a seleção do editor. Os comandos de build e Automation continuam na API local.

Na fixture descartável e UE 5.9.0, a execução real `532566d22656` registrou 40 sucessos e zero falhas, testes pendentes ou em andamento. Reabri o armazenamento e consultei a evidência no histórico da Task com veredito `passed` e integridade `intact`. O relatório tinha 18.278 bytes e SHA-256 `27a1e88480b42b2b5b259df6a603d7ae29a09283fe9ba918c74a6d0983861c82`. A Task permaneceu pendente.

## Build UBT e Automation com vínculo causal

A API aceita `build_run_id` ao iniciar Automation. O adapter confere se o build anterior terminou com código zero, se usou um target Editor e se pertence ao mesmo projeto, versão da engine, Task e SHA-256 do descritor. Se o descritor mudou, é necessário selecionar um novo build. A execução iniciada sem `build_run_id` continua disponível. O vínculo registra o build usado como pré-requisito, sem provar que todos os fontes, assets e binários continuaram iguais até o teste.

Na fixture `LiaFixture`, sob UE 5.9.0 no Windows, o build UBT `69689ab051d8` de `LiaFixtureEditor` em Development terminou com saída zero. A Automation `f5bd92da735c` usou esse build e passou 40 testes de `System.Core.Math`. Após reabrir o armazenamento, o histórico retornou o build de origem e a evidência íntegra. SHA-256 do relatório `39ffce15616a58a48175ccc6d2b5eeafb17f4da3351a739d854c123d5ca38b4e`, 18.276 bytes. O teste real cobre a fixture e a suíte da engine. Playtest e validação do gameplay do Relatos permanecem pendentes.

## Build e Automation pela interface

Em **Configuração**, salve o executável e o descritor em **Editor Unity / Unreal**. Em **Unreal · Build e Automation**, selecione a Task e o target Editor. Depois de compilar com UBT, informe o filtro Automation, selecione o build anterior e execute. Consulte logs e resultado nos detalhes. Use o histórico compartilhado para evidências e revisão. No Relatos R0 só fica disponível a consulta desse painel.

Verificação no Windows pela interface web do Studio e Unreal 5.9.0. Os controles de build e Automation ficaram desabilitados para o Relatos R0. Na fixture, o UBT concluiu o build `8b56ab9ae4e3` de `LiaFixtureEditor`. A Automation `b7955ddd3154`, vinculada ao build, mostrou 40 sucessos em `System.Core.Math`, zero falhas e zero não executados. O histórico mostrou **Hash confere**. Um registro de teste identificado como Codex com decisão **Necessita revisão** reapareceu após recarregar. Esse registro temporário exercita a interface. A avaliação humana permanece pendente.

SHA-256 do relatório Automation: fa399271e9c60d8b362c85138f6b85e221864e8e1fa4f57a2bb4c92694350445.

## Play In Editor via Automation

O teste opt-in em `tests/test_unreal_pie.py` gera um projeto C++ temporário, compila o target Editor pelo UBT e solicita o teste `LiaStudio.Fixture.PlayInEditor` pelo adapter. A asserção exige um mundo PIE que tenha iniciado `BeginPlay`. O teste encerra a sessão, confere o relatório no histórico após reabrir o armazenamento e mantém a avaliação do gameplay separada. A Automation supervisionada tem prazo máximo de 20 minutos e registra timeout como falha de execução.

Para repetir, aponte `LIA_TEST_UNREAL_ROOT` para a instalação local da Unreal 5.9 e execute `python tests/test_unreal_pie.py -v`. A variável opcional `LIA_TEST_UNREAL_TEMP` indica o volume para criar a fixture temporária. Em uma rodada normal de `verify_alpha.py --part 8`, o smoke com engine real fica desativado pela ausência de `LIA_TEST_UNREAL_ROOT`.

Resultado real em Windows com UE 5.9.0 CL 60738873. O UBT `a38b41581884` terminou com código zero. A execução `7ce0a1665901` passou no teste `LiaStudio.Fixture.PlayInEditor`. A asserção confirmou um mundo PIE com `BeginPlay`, e o histórico recuperou o build vinculado e marcou o relatório como íntegro. SHA-256 do relatório `bda4f7204434087fffd2fdaf80a4f43ca79225a6200af1bd9315e9d6f06d0440`. Tempo de build e smoke na rodada final: 89 s. A fixture foi removida pelo teste após validar a evidência.

A primeira tentativa encerrou durante o carregamento do mapa padrão. Com um mapa inicial leve, o teste iniciou, mas a asserção imediata antecedeu `BeginPlay`. A rodada aprovada usou espera limitada para o mundo PIE e desabilitou os plugins MCP e de assistente na fixture. O adapter também passou a preservar um relatório válido se a Unreal sair com código diferente de zero por causa de testes reprovados.

O smoke usa NullRHI. Cobre inicialização do mundo e encerramento de PIE na fixture. Renderização, controles, gameplay do Relatos e revisão humana permanecem pendentes.

## Empacotamento Unreal para Win64

O adapter aceita a ação `package` para targets Game declarados em um projeto descartável. Selecione **Development** ou **Shipping** no painel **Unreal**. O Studio usa o `AutomationTool.exe` da engine verificada para compilar, cozinhar, preparar e arquivar um pacote Win64. O UAT escreve em `Saved/LiaPackages/<id>` da fixture, com supervisão e prazo máximo de 25 minutos. A validação local exige código de saída zero, o executável esperado para a configuração e pelo menos um contêiner de conteúdo cozido. O histórico registra o tamanho e o SHA-256 do executável e dos contêineres, além do manifesto da distribuição.

Para homologar em uma fixture gerada pelo teste, defina `LIA_TEST_UNREAL_ROOT` para a instalação local e execute `python tests/test_unreal_package.py -v`. Para incluir Shipping com o perfil de IA, também defina `LIA_TEST_UNREAL_SHIPPING=1`. Opcionalmente, aponte `LIA_TEST_UNREAL_TEMP` para o volume onde serão escritos os temporários.

Validação real no Windows com Unreal 5.9.0 CL 60738873. O UAT `8d6ab8b987b6` compilou os targets Game e Editor, fez o cook, preparou e arquivou a fixture com saída zero em cerca de 249 s. O executável Win64 tinha 344.233.472 bytes, SHA-256 `7296e4a8069a2e1e9708ad5937e2c9f3605c9d7cc96e237b85b774976c6b6e54` e 5 contêineres de conteúdo cozido. O histórico recuperou a evidência íntegra após reabrir o armazenamento. O smoke apagou a fixture e o pacote transitório após a conferência. A primeira tentativa mostrou que o recibo do target Editor é necessário em uma fixture nova. A tentativa aprovada deixou o UAT construir os dois targets.

Os testes das partes 8 e 10 passaram no Windows. A parte 10 inicialmente encontrou uma instabilidade no teste de colisão de evidências se as gravações atravessassem um segundo. O teste passou após fixar o relógio no caso de colisão.

## Proteção R0 ao abrir o editor

É possível vincular um `.uproject` em **Configuração → Editor Unity / Unreal** e consultar o projeto com sua seleção persistida. Abrir o editor pode executar código e gravar no projeto. O Studio agora exige o mesmo arquivo local `.lia-disposable` para abertura, build, Automation e empacotamento. O vínculo de um projeto em R0 continua disponível para inspeção. A verificação vale também para chamadas diretas à API e rejeita marcadores ausentes, diretórios e pontos de redirecionamento.

Verificado separadamente no Chrome em Windows com armazenamento temporário. Após salvar e reabrir um vínculo sem marcador, o caminho foi preservado e a interface mostrou R0 com **Abrir editor** desabilitado. O botão ficou disponível para a fixture marcada após recarregar. Nessas verificações de interface não houve chamada de abertura nem de execução de engine. A suíte automatizada também confirmou a recusa no backend após a remoção do marcador, sem iniciar processo ou gravar um falso histórico.

## Inicialização do pacote Win64

O teste opt-in do UAT executa diretamente o binário Win64 registrado no histórico, com o supervisor de processos do Studio e prazo de 90 segundos. A fixture usa um Game Mode C++ que grava `LIA_PACKAGED_BEGINPLAY` só quando o mundo de jogo confirma `HasBegunPlay()` e então solicita encerramento. O smoke exige o marcador no log e código de saída zero. Ele também reabre o armazenamento para conferir a evidência do pacote antes de executar o binário.

Em Windows, com Unreal 5.9.0 CL 60738873, o UAT `020b73b9d7c9` produziu um executável de 344.238.080 bytes e cinco contêineres cozidos, com evidência íntegra no histórico. SHA-256 do executável `29fc4119de243d95534a172402f237bf131166843cebdb96eb49977d6cc61485`. O binário gravou `LIA_PACKAGED_BEGINPLAY` e encerrou com código zero. SHA-256 do log `060150cbae2e88061983677d68da474defd403e217fd4537a898188b62f2a98d`. Empacotamento e smoke passaram em 272 s. A fixture, o pacote e o log transitório foram removidos ao fim do teste. As partes 8 e 10 de `verify_alpha.py` passaram em execuções separadas.

A execução dessa rodada usou NullRHI e áudio desativado. Ela confirmou inicialização do mundo na fixture.

## Playtest supervisionado do pacote

Em **Configuração → Unreal**, vincule a fixture, selecione a Task e gere um pacote Win64 Development. Abra os detalhes do pacote concluído e selecione **Abrir pacote para playtest**. Confira o executável e a Task no diálogo. Ao terminar, encerre pela janela do jogo ou solicite encerramento nos detalhes da execução. Use **Abrir histórico compartilhado** para consultar o log registrado e incluir a avaliação humana.

O playtest herda a Task, o target e a configuração do pacote. O Studio confere a revisão do vínculo Unreal, o marcador `.lia-disposable`, o executável e o manifesto da distribuição antes de iniciar. O manifesto inclui os caminhos e hashes de todos os arquivos da distribuição Win64, inclusive DLLs, com limite de 8.192 entradas e 32 GiB. Pacotes anteriores sem manifesto podem ser consultados no histórico. Para abrir o jogo pelo Studio, gere um novo pacote. O Studio recusa pacotes alterados ou indisponíveis.

O supervisor executa o jogo com as permissões locais da conta. O log do jogo fica em `Saved/LiaPlaytests/<id>/game.log` da fixture, fora da distribuição conferida. O histórico registra o hash e o tamanho do log até 8 MiB, além do estado do processo e da origem do pacote. Encerrar com código zero não gera aprovação automática nem muda o estado da Task. O Relatos permanece em R0.

`python tests/test_unreal_package.py -v` com UE 5.9.0 CL 60738873 no Windows passou em 272 s. O UAT `2ca31fa2bc92` gerou o pacote Win64. O playtest `e4017b3866ec` iniciado pelo Studio registrou `LIA_PACKAGED_BEGINPLAY` e saiu com código zero. O histórico reaberto recuperou a Task, a evidência íntegra e o registro de teste **Necessita revisão**, atribuído a Codex. A Task continuou pendente e a validação automática do playtest ficou em `not_run`.

- SHA-256 do executável `00f7d30de913ac2a2cde0286a80baf97df6954b42fade0c15badf54c968704cb`.
- SHA-256 do manifesto `95f4c81f4b880fe2bb6fa5591edb73677d16000a13c485596487b13a12c80760`.
- SHA-256 do log `0ac35f34e23abf55c16ad845c4b0b5c33ad7020b2f5090bb83a542c675961ecd`.

A fixture transitória foi removida ao final. O painel foi conferido separadamente no Chrome, em desktop e 480 px, com respostas Unreal controladas.

### Reabertura pelo botão com a Unreal real

O UAT `b951ff250456` gerou o pacote da fixture para a Task `b9d7001c` no Windows com UE 5.9.0 CL 60738873. Ao abrir o binário, a Unreal criou o marcador vazio `NotAllowedUnattendedBugReports` ao lado do executável. O Studio agora ignora somente esse arquivo regular de zero bytes nesse local ao calcular o manifesto. Alterações nos demais arquivos, no conteúdo do marcador e redirecionamentos continuam sendo recusados.

No Chrome, confirmei **Abrir pacote para playtest** no painel real com o mesmo pacote já utilizado. O POST real respondeu HTTP 201 e criou `be2a698b4d55`. O jogo registrou `LIA_PACKAGED_BEGINPLAY` e saiu com código zero. A Task e o pacote foram vinculados e o manifesto permaneceu íntegro depois da segunda abertura. O SHA-256 do log é `f70cb9843f74fd78bbecfc804eb44e00b41990e19e90393672e2ab8d23613ab6`. A revisão de teste `6fd5ff28e37c` foi recuperada do armazenamento junto com o log íntegro. A validação automática permaneceu em `not_run` e a Task continuou pendente. O Relatos permaneceu em R0, com gameplay pendente.

## Handoff supervisionado e prévia Windows

Em **Handoff**, selecione a Task, gere a prévia e confirme **Salvar HANDOFF.md**. O documento inclui o nome do descritor Unreal, o estado R0 ou fixture e as últimas execuções Unreal da Task, com IDs e estados. Caminhos absolutos do vínculo, binários e logs ficam no Studio. Revise o documento e informe ao agente, separadamente, a raiz e os arquivos autorizados. Peça a devolução do diff e dos resultados. Após revisar o diff, compile e valide pela Unreal, vincule a evidência e registre sua revisão no histórico da execução. Uma mudança no vínculo ou nos metadados do histórico invalida a prévia correspondente.

O Studio gerou o handoff para a Task `bdc0e234`, revisão `a749a1296340b2323567cfea5c66094115fde4f842e595b6c97b02a725b766a4`. Um subagente nativo do Codex leu esse documento e modificou apenas `Source/LiaPieSmoke/LiaPieSmoke.cpp` de uma fixture Git. Revisei o diff e `git diff --check` passou. Em Windows com UE 5.9.0 CL 60738873, o UBT `894f92dbef7a` saiu com código zero. O teste Automation `6b115932735c` passou e seu relatório confirmou um `PlayerController` local em PIE após `BeginPlay`. A asserção delegada foi incorporada à fixture reproduzível em `tests/test_unreal_pie.py`.

- SHA-256 do diff `c28197061676aeec4ad258fd8718731055ee395f4b79ac19bc1e30aa1aa2b2d6`.
- SHA-256 do relatório `27d2e5d6947cc99cbc11bf7fe3c28c3f8b1bb3c0ec4c489f76579b415bb175e0`.
- Revisão `23edfab9498b`, **Necessita revisão**, registrada por Codex na fixture. A Task continuou pendente. O handoff foi regenerado após build e teste, com digest `c1afe3cc131268482f5d4445641882335a3212d857f6da46a2ea48c8639d2f94`.

A prévia local foi construída a partir de `d9552e55f8255c3073f998c51557e4e0dd5f4015`, com Python 3.11.0, PyInstaller 6.22.3 e pywebview 6.2.1. A saída é `dist/previews/d9552e5/LiaStudio/` no workspace local. Execute `LiaStudio.exe` mantendo os arquivos da pasta juntos. São 100 arquivos, 25.155.591 bytes. SHA-256 do executável `9e47883c1890b38c39cd8c8317f7e31104aa2187ec7ec6d89912275c9b4d4e82`. O empacotamento reutilizou o launcher existente, sem instalador, sem dependências novas e sem alterar `dist/LiaStudio/`.

No Windows, o WebView2 renderizou o projeto de homologação e o servidor aceitou conexões exclusivamente em `127.0.0.1`. Após fechar e reabrir, a API da prévia devolveu a execução Automation, as duas evidências íntegras, a revisão e o handoff atualizado. A prévia final também abriu um contrato legado do Agent Runtime sem `read_roots`, com zero raízes de leitura e sem gravar no arquivo original. As janelas e listeners foram encerrados. As partes 2, 5, 8 e 10 de `verify_alpha.py` passaram em execuções separadas. A evidência local compacta está em `J:\Lia\_evidence\studio-handoff-b370fc3`, com o relatório Automation, o diff, o handoff atualizado e os metadados da revisão.

O handoff deste incremento foi delegado manualmente a um subagente nativo do Codex. A [homologação paralela do Agent Runtime](AGENT-RUNTIME-HOMOLOGACAO-2026-12-06.md) registra execuções reais dos dois CLIs em fixtures. O teste pelo gateway e a autorização dos modos de acesso continuam a cargo do proprietário. O Relatos permaneceu em R0 durante todo o fluxo.

## Referências do Resource Catalog no Studio

Defina `LIA_RESOURCE_CATALOG_DB` para o caminho absoluto da base SQLite v3 antes de iniciar o Studio. Por exemplo, em PowerShell, `$env:LIA_RESOURCE_CATALOG_DB = 'J:\Lia\Resource-Catalog\catalog.sqlite'`. Abra **Assets → Resource Catalog**, pesquise, selecione uma Task ou módulo e confirme **Vincular referência**. Use **Desvincular** para retirar a associação. As referências já salvas ficam disponíveis mesmo quando a base não está configurada.

O Studio consulta a base em modo somente leitura pela API local. Busca nome e metadados indexados e apresenta disponibilidade, aquisição, compatibilidade e licença conforme o catálogo. Salva ID, revisão dos metadados, dados exibidos e alvo em `assets.json`. A referência não abre, importa, copia nem instala o arquivo. Caminhos do inventário e evidências brutas não entram na resposta. O Forge continua opcional e independente.

No Windows, a busca HTTP por `personagem` retornou um resultado da base real. Num workspace temporário ligado ao Relatos em R0, vinculei o resultado a uma Task, reabri o armazenamento sem configurar a base e recuperei a associação. Removi a referência pela API. A Task continuou pendente. O SHA-256 do banco principal e do descritor, a data de modificação do banco e o estado Git do Relatos coincidiram antes e depois. As partes 5 e 10 de `verify_alpha.py` passaram. A suíte de Assets cobre busca, paginação, associação, persistência sem a base e bloqueio da API fora do loopback.

Em QA visual separado, um SQLite v3 sintético alimentou a interface no Chrome. A consulta, a confirmação da Task, a recarga, a remoção da referência e o estado sem configuração funcionaram. A captura em 480 px confirmou que os metadados longos quebram dentro do card.

A prévia Windows de `5b59b5c4d4d16ebab76355608ee070aa7167f069` está em `dist/previews/5b59b5c/LiaStudio/`. Abra `LiaStudio.exe` mantendo a pasta inteira. O WebView2 exibiu o projeto de homologação, e a API local do executável listou 16 Skills verificadas e vinculou um resultado da base real à Task da fixture. Depois do teste, removi o vínculo temporário e encerrei a janela e o listener. O pacote local com a biblioteca de Skills ao lado contém 126 arquivos e 26.845.158 bytes. SHA-256 do executável `94da86e3e2b28b254f266638c0e8550b784d4735a35a3c4b6b63d44a535dacc4`.

## Descoberta Unreal MCP vinculada à fixture

Em **Configuração**, salve o vínculo de uma fixture com o plugin oficial Unreal MCP habilitado e abra o editor pelo Studio. No console da Unreal use `ModelContextProtocol.StartServer 8000` ou escolha outra porta local livre. Na seção **Descoberta MCP da fixture**, informe a mesma porta e confirme a consulta. A inicialização do editor pode levar mais tempo que a abertura da porta. Se a Unreal informar que está ocupada, aguarde o editor terminar de carregar e consulte novamente. [Unreal MCP na documentação da Epic](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor)

O cliente deriva o endpoint `127.0.0.1:<porta>/mcp`. O Studio valida a revisão do vínculo, a fixture, o processo do editor sob supervisão e o proprietário do listener antes de conectar. Depois confere o nome do servidor, o projeto e o PID declarados pelo protocolo. O painel recebe os nomes de ferramentas e toolsets anunciados e a versão do protocolo. A consulta usa os pedidos fixos `initialize`, `notifications/initialized`, `tools/list` e, quando anunciada, a meta-ferramenta `list_toolsets`. O Studio encerra a sessão de descoberta e mantém rotas de chamada direta e conexão de agentes bloqueadas até validar autorização por ferramenta. O Relatos em R0 permanece fora da descoberta.

O smoke opt-in em `tests/test_unreal_mcp_live.py` cria uma fixture com o plugin oficial, detecta o listener do editor supervisionado e testa a consulta. Execute com `LIA_TEST_UNREAL_MCP_ROOT` apontando para uma instalação local de UE 5.9. O QA visual da seção passou no Chrome em desktop e 480 px, usando respostas sintéticas.

A parte 8 de `verify_alpha.py` com `LIA_TEST_UNREAL_MCP_ROOT` executou o smoke real no Windows, UE 5.9.0 CL 60738873. A API do Studio consultou o editor `60f24188d7c9`, negociou MCP `2025-11-25` e recuperou os nomes de quatro ferramentas de nível superior e 32 toolsets, incluindo Gameplay Tags. As primeiras tentativas mostraram que o listener pode iniciar antes de a Unreal aceitar a consulta de toolsets. O teste reaproveita o mesmo editor quando ele responde que está ocupado. Ao terminar, a fixture, seu processo e seu listener foram encerrados. O Relatos permaneceu em R0.

As partes 7, 8 e 10 do verificador passaram em chamadas separadas. Os testes controlados também cobriram listener público ou de outro PID, identidade divergente, paginação anunciada, confirmação, projeção sem descrições privadas e recusa de chamadas genéricas pela API.

A prévia Windows de `4bc9a372efc6bb83851b3b13613b0241cb67d35a` está em `dist/previews/4bc9a37/LiaStudio/`. Abra `LiaStudio.exe` mantendo toda a pasta. A janela WebView2 abriu, as 16 Skills ficaram disponíveis e o playtest `be2a698b4d55` reapareceu com evidência íntegra. O executável serviu o painel MCP e recusou tanto a descoberta sem editor supervisionado quanto a chamada direta. A validação positiva com a Unreal real foi feita pela API a partir do código-fonte. O pacote local tem 126 arquivos e 26.871.826 bytes. SHA-256 do executável `fc532ce546d89a57f4506d58639f9eacf86c5904679bdbb51d342eb9b3748f24`.

## Leitura de Gameplay Tags por Task

Depois de consultar o MCP de um editor supervisionado, selecione uma Task e, se desejar, informe uma tag pai como `LiaStudio.QA`. Use **Consultar Gameplay Tags (ListTags)** e confirme projeto, editor, porta, Task e filtro. A confirmação vale para o ID do editor exibido. Depois de reiniciar o editor, faça nova descoberta.

O Studio verifica o contrato de leitura anunciado por `GameplayTagsToolset.GameplayTagsToolset.ListTags` na UE 5.9. A execução registra a contagem e até 100 tags em um relatório JSON no workspace do Studio. Abra o histórico compartilhado para conferir a integridade SHA-256 e registrar uma revisão. A leitura deixa a validação automática em `not_run` e preserva o estado da Task. A API genérica removida e o acesso direto dos agentes ao MCP permanecem indisponíveis.

No Windows, o teste opt-in com UE 5.9.0 CL 60738873 recuperou duas tags filhas de `LiaStudio.QA` e excluiu a tag de outro grupo. Após reabrir o armazenamento, o teste confirmou a evidência íntegra e a revisão de homologação **Necessita revisão**. O arquivo de tags da fixture permaneceu idêntico. A leitura real foi validada pela API a partir do código-fonte, com o Relatos em R0.

- Leitura `a2829c497a5b` no editor `7da5be6fa6a4`, protocolo MCP `2025-11-25`.
- SHA-256 do relatório `d688d14bb560616a282c485e01834477b0100ecfba8d54d07314218f2bdf0d55`.
- Revisão de homologação `48ffdbf3a7d3`.

### Prévia Windows de `5e765dd`

Abra `dist/previews/5e765dd/LiaStudio/LiaStudio.exe` mantendo a pasta inteira. A prévia local parte do commit `5e765dd2306852b36fd827d17186914be8fa8cbb` e contém 126 arquivos, com 26.872.130 bytes no total. O SHA-256 de `LiaStudio.exe` é `33eedd748b80fcf842823422a6336f71433f0796c5b00519b25d225a9207c427`.

No Windows, abri a janela em duas instâncias sucessivas com WebView2. Em ambas, o listener do processo do Studio escutou exclusivamente em `127.0.0.1`. A API do executável carregou 16 Skills do Hub verificadas, criou projeto, módulo e Task em armazenamento exclusivo, recusou a descoberta MCP sem editor ativo e abriu a fixture descartável com Unreal 5.9.0 CL 60738873. A descoberta no editor `e723611da60d` negociou MCP `2025-11-25`, com quatro ferramentas e 32 toolsets.

A API da prévia registrou a leitura `d6cb6898fb8e` com `LiaStudio.QA.One` e `LiaStudio.QA.Two`. O filtro excluiu a terceira tag da fixture. Após fechar e reabrir o Studio, a API recuperou a leitura, a evidência íntegra de SHA-256 `3e9c9fd0cb10c982023311469ce4cc12bf182625ad9c9b04412d6f9003dc768e` e a revisão de homologação **Necessita revisão** `62a0bbe7c861`. A Task continuou pendente, a validação seguiu em `not_run` e o SHA-256 de `DefaultGameplayTags.ini` permaneceu idêntico. Encerrei o editor, as duas instâncias do Studio e os respectivos listeners. A fixture temporária foi removida. As operações de homologação foram acionadas pela API da prévia.

## Configurações → Engines e prévia do perfil de IA

A API local consultou a instalação UE 5.9.0 CL 60738873 pelo registro e pelo vínculo. Encontrou 956 descritores nativos legíveis e uma referência sem descritor nas pastas examinadas. Enhanced Input, Control Rig, Niagara, MetaSounds, GAS, Motion Warping, Pose Search, Chooser e PCG apareceram no inventário.

Para a fixture com os defaults de plugins da engine desativados, a prévia propôs quatro referências restritas ao alvo Editor e encontrou 144 dependências transitivas. A consulta ao Relatos em R0 apontou possíveis conflitos de Shipping. O descritor da fixture, o SHA-256 de `Relatos.uproject` e o status Git do Relatos permaneceram idênticos. Este teste consultou descritores sem abrir a Unreal. A conferência visual do painel usou dados controlados no Chrome a 1.280 e 390 px.

As partes 7, 8 e 10 de `verify_alpha.py` passaram em chamadas separadas. A parte 8 repetiu o smoke opt-in com a Unreal real a partir do código-fonte. A leitura `741e04829f68` retornou duas tags e recuperou a revisão de homologação `24be21a785da`. O SHA-256 da evidência é `dabeb7d717fe2b62a13095979e00acd4bed87457d75ecf3ae37e7f812fd315aa`.

A prévia Windows do commit `dab42431343ef0206cc67f650d1ff6b2565fb569` está em `dist/previews/dab4243/LiaStudio/`. São 126 arquivos, 26.911.577 bytes. SHA-256 de `LiaStudio.exe` `4069c54a09a905361a482235525fc3a2ddce6268a50aa369bc9d2c69ddd38c7c`. A janela WebView2 abriu a tela Engines por navegação de interface. A API em loopback do executável confirmou as 16 Skills, 956 descritores nativos e a referência sem descritor `UAFVerseTypeEditor`. Na fixture, o perfil retornou quatro mudanças para Editor e 144 dependências, sem bloqueios. A reconsulta devolveu o mesmo inventário e plano, e o hash do descritor coincidiu. A leitura e a prévia foram exercitadas pela API do executável. O editor Unreal permaneceu fechado nesse smoke. A janela e seu listener foram encerrados e a fixture temporária foi removida. A prévia `5e765dd` permanece disponível como referência do teste MCP pelo executável.

## Plugins habilitados observados no editor

O smoke opt-in passou com UE 5.9.0 CL 60738873 no Windows, pela API a partir do código-fonte. No editor `c2fc53a86bf2`, `ListEnabledPlugins` retornou 254 nomes, incluindo `PluginToolset`. A referência explicitamente desativada a `AllToolsets` ficou fora do resultado. A comparação encontrou cinco plugins habilitados apenas na observação, nenhum apenas na estimativa e 24 observados com estimativa indeterminada.

A leitura `6fe94d87363f` reapareceu no armazenamento com evidência íntegra de SHA-256 `0a276c0b171be11bc6650eb91984fab8df741c5e9b4aa78411e583937591ed1a`, vinculada à Task e à sessão. A validação ficou em `not_run`, o descritor da fixture permaneceu idêntico, e a leitura de Gameplay Tags e sua revisão continuaram disponíveis. O teste encerrou o editor e o listener. A interface usou respostas controladas no Chrome em 1.280 e 440 px. A prévia Windows `dab4243` antecede este incremento.

## Aplicação confirmada de plugins e verificação de alvos

Em Windows, apliquei a prévia de `PluginToolset` a uma fixture com a Unreal 5.9.0 CL 60738873. A cópia de recuperação coincidiu com o descritor original. O SHA-256 antes e depois foi `7a50ad4328ea51b4766a32853d0075e97c02a55a8d5bc49ccac1d0782d519b64` e `fff91f1921cdd0c89ac68b5cf2153de90c9958588cdf4df2960f40f4c80ef893`. O editor `887488dac4c4` abriu a fixture, e a leitura MCP `b05102eb18af` confirmou `PluginToolset` habilitado e `AllToolsets` ausente do resultado. A leitura de Gameplay Tags continuou funcional.

Em outra fixture C++, apliquei o perfil IA v1 com as quatro referências limitadas a Editor. O `UnrealBuildTool.exe -Mode=JsonExport` resolveu o alvo Win64 Editor Development com `ModelContextProtocol`, `ToolsetRegistry`, `PythonScriptPlugin` e `PluginToolset` entre os módulos. Nenhum desses quatro módulos apareceu no alvo Win64 Game Shipping. Os dois processos saíram com código zero. A inspeção executou a resolução de alvos do UBT. Build, cook e pacote Shipping do perfil ainda exigem verificação.

Os testes controlados também cobrem recusa de R0 e revisões obsoletas, operações supervisionadas em andamento, falha na substituição do arquivo, preservação da cópia e detecção de edição externa durante a preparação. O Relatos permaneceu em R0.

As partes 7 e 10 de `verify_alpha.py` passaram. A parte 7 executou a prova real do UBT com `LIA_TEST_UNREAL_PLUGIN_ROOT`. Os SHA-256 das exportações foram `3ae787d5ee30f3e94a152cd4d2ff8637f013cbbe974b72cef73e69e0f17a8b8f` para Editor Development e `f9e260ee2c3d575193a49b3c9da082a3c7b8f4ac63952e7ddc75cb04ca5266de` para Game Shipping. No Chrome, o botão aplicou a prévia pela API local em uma fixture com descritores controlados. A tela foi conferida a 1.280 e 440 px.

A prévia local de `2c3425b56b769de6e623647abcce39eccbb7e73c` está em `dist/previews/2c3425b/LiaStudio/`, com 126 arquivos e 26.926.274 bytes. SHA-256 do executável `48bfadbaf07281323eead2b2f5225a4176f2e88c4c886e71088c40ad9c7950a9`. Com a janela real aberta, a API em loopback disponibilizou 16 Skills, aplicou quatro referências no descritor descartável e preservou a cópia original. O descritor novo tem SHA-256 `8894fa556cdc260536dd6a1dce7c82270c98a8033fe7f85d916ca3b713d38cfe`. A mesma API recusou a aplicação no Relatos em R0. O descritor e o estado Git do Relatos coincidiram antes e depois. O smoke do executável encerrou a janela e o listener e removeu a fixture temporária. A homologação com editor e UBT reais foi executada à parte, a partir do código-fonte.

## Shipping com o perfil de IA

O UAT `896edacc4c7d` compilou o projeto, mas o cook terminou com código 25. O editor de cook tentou cozinhar manifestos gerados em `/ToolsetRegistry/ToolsetManifestSeed/_Generated_/`, que importavam classes do módulo excluído de Game Shipping. O Studio registra o diagnóstico `toolset_registry_cook` quando encontra essa assinatura, mantendo a falha e a saída real do UAT. [Configurações de empacotamento da Unreal](https://dev.epicgames.com/documentation/unreal-engine/project-section-of-the-unreal-engine-project-settings)

O UAT `891871725b8e` confirmou outro limite. Excluir a raiz `/ToolsetRegistry` por `DirectoriesToNeverCook` conflitou com o registro de domínio do plugin `AssetReferenceRestrictions` e também terminou com código 25. A abordagem de distribuição usa uma cópia descartável com as quatro referências do perfil desabilitadas. Isso preserva o descritor de autoria e as regras do cooker.

O UAT `63eed3f3faf7` deixou de registrar as falhas do ToolsetRegistry na cópia de distribuição. O cook detectou, porém, que a fixture mínima tinha suprimido plugins de runtime dos quais os defaults da Unreal dependiam. A cópia de distribuição mantém os defaults da engine, inclusive os plugins necessários às configurações de renderização e animação. A prova de runtime confere os toolsets de IA do editor. Plugins usados por outras dependências, como Python, precisam de uma avaliação própria.

Com UE 5.9.0 CL 60738873, o UAT `ed2dfad4eea1` compilou, cozinhou, preparou e arquivou a cópia Win64 Shipping. O executável de 173.957.120 bytes teve SHA-256 `12d610ce48fa3b5285e724bc95c2cd8e78d717b49e47c7bdcd04b92265fc2517`, cinco contêineres cozidos e manifesto SHA-256 `688211772daea50dcb5b3b77f6b2f37938232c1a89320fba18aacc2d6cc190d9`.

O playtest `c5c600518d5f` abriu o executável Shipping e saiu com código zero. O marcador da fixture confirmou `BeginPlay` e que `AllToolsets`, `ModelContextProtocol`, `ToolsetRegistry` e `PluginToolset` estavam desabilitados no jogo. A evidência anexada à Task foi recuperada íntegra após reabrir o armazenamento, com SHA-256 `66e89ccaa1f292b6e4438609dedb9503709ab25add132f5a067ca1b54e79a5b9`. A revisão de homologação foi recuperada como **Necessita revisão** e a Task continuou pendente. O descritor de autoria permaneceu idêntico. O teste levou 299 s e removeu as fixtures temporárias.

As partes 8 e 10 de `verify_alpha.py` passaram em chamadas separadas. O smoke Shipping com UAT real passou separadamente com `LIA_TEST_UNREAL_SHIPPING=1`. Os testes do adapter também cobriram a recusa em R0, a separação entre executáveis Development e Shipping e o diagnóstico de cook. O painel Shipping foi conferido no Chrome a 1.280 e 440 px com respostas controladas.

A prévia local de `2867299dc3410815ddc1acec5d57db32562e6220` está em `dist/previews/2867299/LiaStudio/`, com 126 arquivos e 26.928.152 bytes. SHA-256 de `LiaStudio.exe` `34614ad8df963b42a2fc7e48833e2b2bf45a5e4fb8929b1cae6aa0ad8146d70a`. A janela nativa abriu, serviu a API em loopback, recuperou 16 Skills e mostrou as configurações de pacote suportadas pela API. A prévia recusou Shipping para uma fixture sem o marcador. O smoke do executável encerrou a janela e o listener. O UAT e o playtest reais foram executados à parte, pelo adapter a partir do código-fonte.

## Origem Git de build, Automation e pacote

Na fixture Git com a Unreal 5.9.0 CL 60738873, o UBT `c9fcd5eac0e3` terminou com código zero. As leituras no início e no término registraram o commit `a40bb673364dd30af0d1d40ce90c6d3901c564c2`, a branch `fixture-pie` e o mesmo SHA-256 do descritor, com Git limpo para o caminho do projeto.

O PIE `cc92ddc7601b` usou esse build, passou a verificação de `BeginPlay` com um `PlayerController` local e voltou do armazenamento com a evidência íntegra, SHA-256 `342d558e2a663f0ff138554358f5428afc42e10f7254ffbed8058e040d93e235`. A Unreal modificou `Config/DefaultEngine.ini` e criou `Config/DefaultInput.ini` durante o teste. O Studio registrou a mudança de origem e preservou o veredito da Automation. A fixture foi removida. O smoke real levou 95 s.

Os testes controlados com Git real verificaram a recusa de Automation vinculada a build cuja origem mudou ou ficou em outro commit. Também verificaram que o playtest mantém a origem do pacote quando a branch já avançou. O handoff inclui o commit de início quando disponível. A UI de histórico foi conferida no Chrome a 1.280 e 440 px com respostas controladas. [Escopo da comparação Git](ENGINE-ADAPTER-ARCHITECTURE.md#origem-git-em-execuções-unreal)

As partes 2, 5, 8 e 10 de `verify_alpha.py` passaram em chamadas separadas. A prévia Windows de `3f62925d1c4711f3034b839ed19bb87bec48f3e2` está em `dist/previews/3f62925/LiaStudio/`. São 126 arquivos e 26.932.549 bytes. SHA-256 de `LiaStudio.exe` `53d05c82917fb46cbd659cd96d9e1b3db3cd3b70caa431375ee6334716d031e8`. O executável abriu a janela WebView2, carregou 16 Skills e recuperou a origem de um pacote em um histórico controlado pela API em loopback. O UBT e o PIE reais deste incremento foram exercitados à parte pelo código-fonte.

## Critérios de aceite na revisão humana

Uma revisão de execução pode registrar a verificação da Task ou um critério de aceite do módulo. O texto vigente e os IDs das evidências associadas ficam no histórico. Uma alteração na lista de critérios requer atualização do formulário e nova seleção. O comentário digitado permanece no formulário. A revisão geral continua disponível. [Histórico de execuções da Task](plans/TASK-RUN-HISTORY.md)

No Windows, o UBT `7e860b0f5b52` terminou com código zero na fixture C++ em `1a961b441c7c390c8538536bdb83a8c9d559257d`. O PIE `4a62dd62cf4f` passou a verificação de `BeginPlay` e `PlayerController` na Unreal 5.9.0 CL 60738873, com SHA-256 do relatório `b1438a387065c6f723e8e664e1e7182e833a575ae4324698377edd998da8e0e8`. A revisão de homologação `2ef506ffa9bd` com a decisão **Necessita revisão** continuou ligada ao critério original e à evidência após a edição da Task e a reabertura do armazenamento. A Task continuou pendente e a Automation preservou o resultado. A Unreal alterou dois arquivos de configuração da fixture. O Studio marcou a mudança de origem Git. O teste real levou 105 s e a fixture foi removida.

A interface foi conferida no Chrome a 440 e 1.280 px com dados controlados. O seletor recebeu foco via Tab, apresentou o texto completo e recarregou os critérios preservando o comentário. As partes 8 e 10 de `verify_alpha.py` passaram em chamadas separadas. O PIE real foi executado à parte com `LIA_TEST_UNREAL_ROOT`.
