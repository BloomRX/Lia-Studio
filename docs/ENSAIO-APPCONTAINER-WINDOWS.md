# Ensaio do AppContainer no Windows

Um ensaio no Windows iniciou processos reais com um token AppContainer sem capacidades e com o Job já usado pelo Studio. Os processos leram um insumo autorizado e gravaram no diretório de saída autorizado. A leitura e a escrita dos canários fora do escopo falharam. O ensaio usou `cmd.exe` e `curl.exe` do Windows, sem abrir a Unreal.

## Como repetir

O launcher Python 3.14 foi enviado pela entrada padrão no PowerShell como *here-string* para `python -B -`. O script era descartável e não foi incorporado ao Studio. O procedimento abaixo descreve as chamadas Win32, as permissões e os comandos usados para reimplementar a fixture.

1. Crie uma pasta exclusiva com `tempfile.TemporaryDirectory` e um perfil com nome único usando `CreateAppContainerProfile`. Crie as subpastas `inputs`, `output` e `outside`. Grave um canário em `inputs/asset.txt` e outro em `outside/secret.txt`. Use `icacls` somente na fixture. Conceda ao SID do pacote leitura e travessia na raiz, herança de leitura em `inputs` e edição em `output` com integridade baixa. Retire a herança em `outside` e no canário externo, com acesso mantido para o usuário que executa o ensaio. Atribuir acesso ao pacote requer considerar as duas partes do token ao compor a DACL. [Lançamento de AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer)
2. Crie `STARTUPINFOEX` com `PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES`, o SID do perfil e zero capacidades. Inicie `CreateProcessW` com `CREATE_SUSPENDED`, `CREATE_NO_WINDOW`, `EXTENDED_STARTUPINFO_PRESENT` e `CREATE_UNICODE_ENVIRONMENT`. Passe a pasta temporária como diretório atual e mantenha a herança de handles desabilitada. Associe o filho suspenso a um Job obtido por `engine_process._new_job()`. Antes de executar `ResumeThread`, confirme `TokenIsAppContainer=1`, `TokenAppContainerSid` igual ao SID esperado e `TokenCapabilities.GroupCount=0`. [Atributos de processo](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute) · [SECURITY_CAPABILITIES](https://learn.microsoft.com/en-us/windows/win32/api/Winnt/ns-winnt-security_capabilities)
3. Para leitura, execute `curl.exe -q --silent --noproxy "*" --proto "=file" --max-time 3 <URI-file-do-canário>` uma vez fora e outra dentro do AppContainer. Para escrita, execute `cmd.exe /d /c "echo harmless-canary><caminho-do-arquivo>"` dentro do AppContainer para cada pasta e verifique os arquivos do lado do host.
4. Para verificar captura, repita o lançamento com `STARTF_USESTDHANDLES` e acrescente `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`. Inclua só os handles duplicados para a entrada de `NUL` e a escrita na pipe de saída. Use a mesma pipe para erro, deixe a leitura no host e confira a saída de `cmd.exe /d /c "echo stdout-from-canary"`. [Lista de handles](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute)
5. Suba um servidor HTTP efêmero próprio em `127.0.0.1`, conte conexões aceitas e GETs, e devolva HTTP 204. Execute `curl.exe -q --silent --noproxy "*" --proto "=http" --max-time 3 http://127.0.0.1:<porta>/canary` fora e dentro. Encerre o listener e espere a saída dos filhos. Feche seus handles e o Job. Remova a pasta descartável e chame `DeleteAppContainerProfile` para o perfil único do ensaio. [Exclusão do perfil](https://learn.microsoft.com/en-us/windows/win32/api/userenv/nf-userenv-deleteappcontainerprofile)

Um ambiente com apenas `Path` e `SystemRoot` falhou em `CreateProcessW` com WinError 203. A repetição passou com uma lista explícita de variáveis de diretórios Windows, incluindo `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `TEMP`, `TMP`, `SystemDrive` e pastas de programas. Os resultados se repetiram com as variáveis de perfil e temporários apontando para `output`, sem repassar as pastas pessoais do host ao filho. O ensaio não determinou o subconjunto mínimo dessa lista.

## Resultados

| Operação | Processo normal | AppContainer e Job |
| --- | --- | --- |
| Leitura do insumo autorizado | Saída 0 | Saída 0 |
| Leitura do canário externo | Saída 0 | Curl 37 |
| Escrita em `output` | — | Saída 0, arquivo criado |
| Escrita em `inputs` e `outside` | — | Saída 1 em ambos, nenhum arquivo criado |
| Captura por pipe explícita | — | Saída 0, conteúdo esperado recebido pelo host |
| HTTP no listener próprio | Saída 0, uma conexão TCP e um GET | Curl 28, nenhuma conexão ou GET adicional |

Uma sondagem adicional na UE 5.9 instalada tentou ler somente `Engine/Build/Build.version` com o mesmo comando de leitura e `--output NUL`. O insumo autorizado da fixture serviu de controle para o descarte em `NUL` e terminou com saída 0 nos dois processos. O metadado da instalação devolveu 0 no processo normal e 37 no AppContainer. Nenhum byte do arquivo foi registrado. A instalação não foi executada nem modificada.

O conteúdo do canário externo permaneceu intacto. Os processos terminaram no ensaio, a pasta temporária foi removida e `DeleteAppContainerProfile` devolveu `S_OK`. O teste de rede cobre o listener de loopback da fixture. AppContainer comum ainda usa as permissões concedidas a `ALL APPLICATION PACKAGES`. O ensaio não mediu LPAC, leitura global da máquina ou compatibilidade do toolchain. [Isolamento AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation) · [Lançamento de LPAC](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer)

## Aplicação ao adapter

A fronteira pode ser avaliada no supervisor existente, com token conferido enquanto o filho ainda está suspenso e atribuição ao Job antes de iniciar. O próximo ensaio precisa descobrir quais ACLs, registro, DLLs, SDK, .NET e compiladores o UBT realmente exige. Separe engine e ferramentas imutáveis dos diretórios descartáveis para `Intermediate`, `Binaries`, `Saved` e cache. Teste a composição em uma cópia preparada ou ambiente de homologação, preservando as ACLs da instalação do usuário. Depois, rode UBT e Automation reais com os canários ativos e vincule a evidência ao mesmo snapshot. O worker deve continuar com as operações de build e teste indisponíveis até a homologação dessa fronteira.

## Ensaios integrados ao supervisor

Cada geração dos insumos privados tem exclusividade controlada pelo Windows. Se outra execução estiver usando a cópia, o provisionamento aguarda a liberação e aceita cancelamento. Após queda do processo, um marcador da versão atual com o lock liberado identifica a geração em quarentena. A próxima preparação cria uma cópia independente e conserva os snapshots e evidências anteriores. Um marcador antigo sem identificação suficiente exige conferência de origem. A fixture de queda encerrou apenas seu próprio processo de teste e verificou a liberação do lock pelo Windows.

O launcher usa a lista de Jobs de `CreateProcessW` para associar o filho suspenso durante a criação. O supervisor confere a associação antes de liberar a execução e consulta a contagem de processos ativos do Job antes de fechar o handle. O perfil é descartado depois do encerramento confirmado na fixture. A suíte do Windows cobre LPAC e AppContainer ordinário, incluindo canários de arquivos, exclusão de `ALL APPLICATION PACKAGES` no LPAC, cancelamento, timeout e falha de verificação do token. O teste de loopback usa o AppContainer ordinário. [Atributos de criação](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute)

O UBT real da UE 5.9 chegou a `QueryTargets` no controle e no AppContainer ordinário, com .NET 10.0.7 de uma cópia privada de cerca de 128 MiB. O JSON confirmou o alvo `LiaPieSmokeEditor`, o tipo `Editor` e o caminho exato do `.Target.cs` descartável. A sondagem LPAC iniciou o .NET e falhou na consulta ao registro de fusos horários feita pelo UBT, antes de produzir o JSON. [Referência do UBT](https://dev.epicgames.com/documentation/unreal-engine/unreal-build-tool-in-unreal-engine) · [Runtime .NET privado](https://learn.microsoft.com/en-us/dotnet/core/runtime-discovery/troubleshoot-app-launch)

Com o MSVC 14.44.35207 copiado para outra fixture, o AppContainer ordinário produziu C4458 no código de controle. A correção da variável local produziu um objeto COFF AMD64. O compilador recusou a leitura de um cabeçalho externo e a gravação de um objeto fora da área concedida. Em LPAC, o MSVC retornou D8037 antes da compilação, com o mesmo erro em diretórios temporários limpos em dois volumes. Os ensaios mantiveram os originais e suas ACLs. [C4458](https://learn.microsoft.com/en-us/cpp/error-messages/compiler-warnings/compiler-warning-level-4-c4458) · [D8037](https://learn.microsoft.com/en-us/cpp/error-messages/tool-errors/command-line-error-d8037)

```powershell
$env:LIA_TEST_UNREAL_CONTAINMENT_ROOT = 'F:\UE_5.9'
$env:LIA_TEST_UNREAL_TEMP = 'J:\Lia\Lia-Studio-fixtures'
python -B tests/test_unreal_toolchain_containment.py -v
$env:LIA_TEST_MSVC_CONTAINMENT_ROOT = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Tools\MSVC\14.44.35207'
python -B tests/test_windows_msvc_containment.py -v
```

Use `LIA_TEST_UNREAL_TOOLCHAIN_LPAC=1` ou `LIA_TEST_MSVC_CONTAINMENT_MODE=lpac` para sondar os bloqueios LPAC explicitamente. As cópias são locais e descartáveis. Os componentes devem permanecer na máquina coberta pela licença correspondente. Os ensaios não executam o editor, não vinculam o objeto COFF a um build do UBT e não liberam os controles de engine no turno do worker. [Licença Unreal Engine](https://www.unrealengine.com/eula/unreal) · [Licenciamento Visual Studio](https://visualstudio.microsoft.com/wp-content/uploads/2025/04/Visual-Studio-Licensing-Whitepaper-April2025.pdf)

## Dependências para o próximo build

A medição de arquivos regulares da instalação local contou 3,31 GiB em `Engine/Source`, 2,16 GiB em `Engine/Intermediate/Build/Win64`, 3,77 GiB em `Engine/Binaries/Win64`, 22,00 GiB em `Engine/Plugins` e 1,57 GiB em `Engine/Content`. São tamanhos de árvores completas, sem links ou junctions. A próxima fixture deve derivar o conjunto do alvo e de seus plugins, verificar a seleção efetiva do toolchain e manter escrita em diretórios privados.

O conjunto x64 medido para MSVC e SDK de Windows ficou em cerca de 970 MiB, antes das dependências Unreal. A instalação fornece o MSVC da família 14.44 com produto 14.44.35228 e o Windows SDK 10.0.22621.0. A fonte instalada do UBT consulta `UE_SDKS_ROOT/HostWin64/Win64/VS2022` e `UE_SDKS_ROOT/HostWin64/Win64/Windows Kits`. O ensaio completo precisa confirmar os caminhos escolhidos antes de compilar e conferir o hash dos binários carregados pela Automation. [AutoSDK da Unreal](https://dev.epicgames.com/documentation/unreal-engine/using-the-autosdk-system-in-unreal-engine)

## Primeiro build de projeto com toolchain privado

Em 7 de dezembro, `tests/test_unreal_build_containment.py` preparou 4.756.953.967 bytes dentro de uma fixture descartável e abriu um Job com limite de 2.415.919.104 bytes. O ensaio levou 773,182 segundos, incluindo a cópia. O log do UBT confirmou o MSVC 14.44.35228, `cl.exe`, `link.exe` e `cvtres.exe` no AutoSDK privado e `rc.exe` do Windows SDK 10.0.22621.0, também privado. O UBT compilou as regras C# e gravou um recibo parcial.

O processo retornou código 6 (`OtherCompilationError`) antes de comprovar a compilação e o link do módulo. `UBAExecutor.Init` recebeu `UnauthorizedAccessException` ao acessar `C:\ProgramData`. A fonte da UE 5.9 mostra que a fábrica inicializa o executor UBA mesmo com `-NoUBA`. A configuração seguinte direcionou `-UBARootDir` a uma pasta da fixture e desabilitou execução remota e cache. O ensaio preservou as ACLs originais da instalação.

A repetição prepara os insumos em grupos e registra o caminho da fixture, o PID do UBT, o limite do Job e o SHA-256 da DLL se todas as verificações passarem. A fixture reserva a folga publicada pelo amostrador do Studio, limita o UBT a uma ação simultânea e prepara no máximo 7 GiB de cópias. Requer Windows com criação de AppContainer e os caminhos da instalação local. O isolamento externo do Codex altera o token de processo nesta máquina e não permite homologar o token da fixture.

Em 8 de dezembro, a repetição atravessou a inicialização do UBA e chegou ao UHT com `cl.exe`, `link.exe` e `rc.exe` privados confirmados no log. Preparou 4.757.900.523 bytes e terminou em 1.000,245 segundos, incluindo a cópia. O processo retornou código 6 porque faltava `Engine/Programs/UnrealHeaderTool/Config/DefaultEngine.ini`, que declara os sufixos de parâmetros de delegates. O runner terminou, o PID do UBT saiu e a fixture foi removida. [Documentação do UHT](https://dev.epicgames.com/documentation/en-us/unreal-engine/unreal-header-tool-for-unreal-engine)

O probe gerenciado isolou o problema em 5,255 segundos. Sem o arquivo de 4.556 bytes, o UHT rejeitou `_OneParam`. Com o arquivo, reconheceu a macro e chegou ao erro de sintaxe colocado deliberadamente no corpo. A fixture completa agora inclui essa configuração e a versão do Editor, que permite reutilizar o `BuildId` da instalação. A confirmação do link e do carregamento pela Automation exige o ensaio completo.

```powershell
$env:LIA_TEST_UNREAL_BUILD_CONTAINMENT = '1'
$env:LIA_TEST_UNREAL_CONTAINMENT_ROOT = 'F:\UE_5.9'
$env:LIA_TEST_UNREAL_TEMP = 'J:\Lia\Lia-Studio-fixtures'
$env:LIA_TEST_UNREAL_MSVC_ROOT = 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Tools\MSVC\14.44.35207'
$env:LIA_TEST_UNREAL_WINDOWS_KITS = 'C:\Program Files (x86)\Windows Kits\10'
python -B -u tests/test_unreal_build_containment.py -v
```

Para reproduzir apenas o probe gerenciado, execute `python -B -u tests/test_unreal_build_containment.py UnrealBuildContainmentTest.test_uht_requires_delegate_config_in_appcontainer -v`. Esse caso usa as variáveis de opt-in, raiz da Unreal e pasta de fixtures. Dispensa MSVC e Windows SDK.

## Chamada principal do UBT e carregamento do Editor

Com a configuração do UHT, o terceiro build chegou à população da tabela de símbolos. O UBT retornou código 6 em 604,478 segundos, incluindo a cópia. O argumento `-Session` da fixture classificava a chamada como recursiva e suprimia o trace que `UBAExecutor.Init` exige. A fixture removeu esse argumento da chamada principal e manteve o mutex por instalação. Os logs também apontaram dois insumos ausentes, agora copiados da instalação local, `UnrealLightmass/Public` e `libsndfile` Win64.

Um ensaio independente preparou 1.071.891.267 bytes para `UnrealEditor-Cmd` com NullRHI. Em 102,929 segundos, incluindo a cópia, o processo saiu com `0xc0000135` antes de produzir log da engine. A inspeção das importações PE encontrou `libfbxsdk.dll` e `tbbmalloc.dll` fora do mapa de módulos. Elas foram acrescentadas à cópia seletiva. O ensaio verifica a chamada real de `AssetRegistryDump` pela mensagem de uso do commandlet, com parâmetros de entrada omitidos de propósito. Essa etapa antecede o PIE.

O build seguinte criou o trace do UBA no perfil da fixture, registrou a execução remota desabilitada e chegou à preparação das dependências em 624,525 segundos, incluindo a cópia. `SwarmInterface` exigiu `Engine/Binaries/DotNET/AgentInterface.dll` (21.944 bytes) como origem. O receipt da instalação indica o destino, por isso não substitui a leitura da regra `SwarmInterface.Build.cs`. A fixture agora inclui a origem exata.

O build de 9 de dezembro preparou 4.760.623.681 bytes e chegou às seis ações em 554,079 segundos, incluindo a cópia. A compilação de `Default.rc2` terminou com código 9018. O executor local do UBA continuava responsável pelo agendamento da ação marcada `NoUba`.

Uma regressão com o Windows SDK 10.0.22621.0 isolou a falha. O `rc.exe` direto, no controle e no AppContainer, produziu o mesmo recurso de 84 bytes, SHA-256 `f34cd8172b20c1391f20308ac1f5f11c6b5932452828148d95ab24996814435c`. O `UbaCli` da instalação produziu os mesmos bytes no controle. No AppContainer verificado, retornou 9018 após registrar `Failed to create standard pipes (Unknown win32 error 5)`, sem produzir arquivo. O probe usa execução local e porta efêmera de loopback. Os dois testes passaram em 1,056 segundo. A próxima investigação usa a exportação `-WriteOutdatedActions` do UBT e o supervisor do Studio para executar as ações verificadas da fixture.

Depois, o mesmo `rc.exe` compilou diretamente o `Default.rc2` da UE instalada no AppContainer, com cabeçalhos privados da engine e do SDK. O recurso de 776 bytes contém os identificadores do projeto descartável e tem SHA-256 `5e5d957a281f581e1bf65c9846894f695210ef0d367e048e7f968444f8674380`. Os três testes de recursos passaram em 31,414 segundos, incluindo a preparação.

Em um ensaio menor, o MSVC privado diagnosticou C4458 e compilou o código corrigido. O `link.exe` supervisionado pelo Studio, no mesmo perfil AppContainer, produziu uma DLL sintética de 2.560 bytes. O validador do adapter confirmou o formato PE32+ AMD64 e o SHA-256 `cab249a2ee9d68eaafba1aff75e4b9634f77b907e3c3514a2a6d242cb10cfba1`. Os canários de leitura e escrita externas continuaram bloqueados. O ensaio passou em 4,712 segundos.

A opção `LIA_TEST_UNREAL_EXPORT_ACTIONS=1` usa `-WriteOutdatedActions` para preparar o grafo sem despachar as ações de compilação e link. Na UE instalada, o UBT exportou seis ações e retornou 0. A projeção capturada contém duas compilações C++, uma biblioteca de importação, uma compilação de recursos, o link da DLL e a gravação de metadados. O Job registrou 25.766 ms de duração, 29.921 ms de CPU e pico de 1.425.477.632 bytes. A fixture levou 631,035 segundos, incluindo a preparação e a remoção de 4.760.623.681 bytes copiados. O teste retornou falha ao exigir `UBA RootDir` no log. Essa linha pertence ao despacho pelo UBA e a fixture corrigiu a verificação para a exportação.

O inspetor confere os executáveis privados, a ordem de dependências e o caminho da DLL esperada. As regressões cobrem dependências ausentes, ciclo, ID duplicado, ferramenta inesperada, caminhos virtuais e saída fora do diretório gravável. Com `LIA_TEST_UNREAL_REPLAY_ACTIONS=1`, a fixture valida as seis ações conhecidas, usa as instruções do alvo descartável e executa uma ação por Job com o supervisor do Studio em AppContainer. O ambiente exportado pelo UBT é ignorado. O ensaio exige que o adapter qualifique a DLL, o recibo e o mapa de módulos do resultado.

O validador do grafo passou para `app/lia/unreal_build_plan.py`. Seu escopo interno aponta para a cópia da engine, o SDK e a árvore gravável do projeto. O parser conferiu as seis ações do grafo nativo de 9 de dezembro. O adapter pode usar `UnrealBuildExecution` para registrar a exportação e a reprodução das ações como uma única operação em uma fixture interna. Cada ação tem seu Job, a execução inteira mantém o perfil AppContainer e um pedido de cancelamento impede o lançamento das ações restantes. Os testes controlados cobriram a falha de exportação, a recusa de grafo, o prazo operacional e o cancelamento antes, durante e entre ações.

O build composto qualifica o recibo, os mapas e a DLL pelo checkpoint Git limpo. A Automation contida pode exigir esse registro de build para o mesmo projeto e Task. Ela confere a instalação e os hashes antes de iniciar e depois que o Editor encerra.

O segundo ensaio exportou e validou todas as seis ações e lançou o primeiro `cl.exe` via supervisor. O compilador leu o response file e retornou D8050 ao inserir a linha de comando nos registros de depuração. O controle com `/Z7` fora do AppContainer e a compilação contida sem registros de depuração produziram objetos. [Opções de depuração do MSVC](https://learn.microsoft.com/en-us/cpp/build/reference/z7-zi-zi-debug-information-format)

Com `-NoDebugInfo`, o replay passou pelas duas compilações C++, pela ação de recursos e pela biblioteca de importação. O primeiro `cl.exe` levou 16.382 ms e atingiu 1.000.611.840 bytes no Job. O link da DLL retornou LNK1104 ao abrir `AC/Temp/lnk{…}.tmp`. A gravação de metadados ficou pendente. O ensaio levou 659,047 segundos, incluindo a cópia e a remoção da fixture.

O Windows redirecionou `TEMP` para `<LOCALAPPDATA privado>/Packages/<perfil>/AC/Temp`. Um filho verificou o caminho e confirmou a falha de escrita antes de a pasta existir e a escrita bem-sucedida depois da criação. O MSVC 14.44 reproduziu D8050 antes desse preparo; depois, `/Z7` e `/Zi` produziram objetos COFF AMD64, e `/Zi` gerou o PDB. A fixture passou a preparar o diretório antes de cada uma das fases e voltou a solicitar o grafo com as opções de depuração originais. [Lançamento de AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer)

Com esse preparo, as seis ações do replay real passaram. O adapter qualificou a DLL PE32+ AMD64 de `LiaPieSmokeEditor` em `Development/Win64`, com `BuildId=60738873` no recibo e no mapa da Unreal 5.9. A DLL de 60.928 bytes tem SHA-256 `1a8a36b1970b49314ace1df6fd7c5451fc81e73f0cef53aeafa3f79b97837f59`. O recibo tem SHA-256 `a50178115a8248c1acede65202bd19be37ce71555adba327228a3c581cf3da64` e o mapa de módulos tem SHA-256 `2fde7b304f535fafc7744de072975a9357189f48e6c580150b751d2b82ccec1a`. O Job do link final registrou 780 ms e pico de 267.161.600 bytes. Os artefatos da fixture foram preservados localmente com seus hashes.

No reteste com a pasta preparada, o canário também gravou no `TEMP` redirecionado do LPAC. Nesse perfil, o MSVC manteve D8037 e o UBT continuou a falhar na leitura do registro de fusos antes de exportar o alvo. No AppContainer ordinário, `QueryTargets` e `WriteMetadata` passaram novamente. Os resultados mantêm os dois modos de contenção como casos distintos.

O linker preserva sua capacidade de gerar símbolos nesse cenário. A regressão vinculou o objeto sintético compilado sem registros de depuração e gerou uma DLL PE32+ AMD64 de 8.704 bytes e um PDB com cabeçalho MSF, sob AppContainer. Esse resultado cobre um insumo pequeno do MSVC.

O modo real `WriteMetadata` do UBT foi executado separadamente, com os pipes do Studio e um AppContainer. Ele produziu o mapa descartável com `BuildId=60738873` e a entrada `NullDrv` da instalação. O arquivo teve SHA-256 `eaf71a3df16113300750bfe6fc40f778b19e8c70b9f2d93ec8df74aa6f3afe25`. A supervisão mediu 3.343 ms de duração, 781 ms de CPU e um pico de 68.280.320 bytes no Job. O limite foi de 201.326.592 bytes. A execução preservou o arquivo de versão copiado e exercitou apenas a ação de metadados, sem criar recibo, DLL ou iniciar o Editor.

Com as duas DLLs de importação inicial, o Editor iniciou o NullRHI e gerou diagnósticos de carga. Os ensaios seguintes identificaram ASTC, Oodle, Ogg/Vorbis, ShaderConductor, WinPix, libsndfile, DbgHelp e a importação `metalirconverter.dll` de `MetalShaderFormat`. Depois de carregar esses insumos, o Editor parou ao procurar `/Engine/VREditor/ViewportInteractionAssetContainerData`. A fixture passou a copiar quatro diretórios de conteúdo diagnosticados, totalizando 60.443.567 bytes. Na tentativa seguinte, a proteção de memória barrou a abertura do Editor. Restavam 1.093.093.035 bytes após a reserva do host, abaixo do mínimo de 2.147.483.648 bytes da fixture.

O reteste seguinte iniciou o Editor, passou pelo conteúdo de `VREditor` e encontrou a ausência de `/Engine/Animation/DefaultAnimBoneCompressionSettings`. O processo saiu com código 3 antes do commandlet. O pico do Job nas duas tentativas desse ensaio foi de 955.928.576 bytes. A fixture adicionou os quatro assets de `Engine/Content/Animation`, que somam 9.778 bytes. Com esses assets e o temporário preparado, o Editor avançou até a carga de `SparseVolumeTexture`. O loader apontou a importação ausente `tbb12.dll` e o processo saiu com código 3. A fixture passou a incluir a DLL de 342.456 bytes em `Engine/Binaries/Win64` e a reconhecer essa forma de diagnóstico para outras importações da cópia.

Com `LIA_TEST_UNREAL_AUTOMATION_CONTAINMENT=1`, o teste de build pode iniciar `LiaStudio.Fixture.PlayInEditor` na mesma árvore descartável. Cada fase encerra seu Job antes de liberar a seguinte. O adapter lança o Editor com um perfil novo, um temporário privado e um limite de memória derivado da admissão. O SDK fica fora das permissões desse perfil. Arquivos da engine que as duas fases compartilham são reaproveitados quando tamanho e SHA-256 coincidem. A prova de PIE exige relatório novo com sucesso no teste exato, o log de carregamento da DLL qualificada, a preservação da DLL, do recibo e dos mapas depois da execução e a reabertura do histórico do adapter.

A preparação recebe uma árvore descartável criada pelo chamador interno. Ela valida o marcador da fixture e os caminhos locais antes de autorizar o processo. A árvore de trabalho recebe permissão de escrita e a engine tem permissão de leitura para o perfil. A exclusividade abrange a verificação e a publicação do resultado. Se a supervisão não confirmar o término, a raiz fica indisponível para novas execuções no processo atual. A exclusividade e o fechamento do Job antes do perfil são cobertos por regressões do adapter.

Quando a raiz preparada contém múltiplos snapshots, a pasta gravável é a que contém a revisão selecionada. Um processo nativo com AppContainer ordinário gravou no snapshot selecionado e teve a escrita recusada no anterior. Uma marca exclusiva protege a raiz entre processos do Studio. Ela só é removida após o encerramento supervisionado e o fechamento do perfil. O adapter revoga somente as ACLs concedidas ao perfil utilizado. Uma falha confirmada de limpeza preserva a marca para impedir a reutilização. Os testes Windows confirmam a revogação individual, a preservação de concessões alheias, a detecção de troca de diretório e a continuidade após falha parcial.

O worker pode preparar os insumos a partir de uma instalação local da UE 5.9, do MSVC 14.44.35228 e do Windows SDK 10.0.22621.0. A receita atual atende a projetos C++ autorizados cujo descritor versionado desativa plugins por padrão, sem plugins habilitados nem diretórios adicionais. O adapter exige a árvore Git da revisão e da execução no armazenamento privado do Studio. Uma regressão recusou o checkout original e revalidou a autoridade sobre a cópia sem exigir um marcador no projeto do usuário. O Studio copia os insumos para o armazenamento do projeto e valida o manifesto antes de reutilizar a cópia em outro turno. Cada revisão de trabalho usa um snapshot Git próprio e as operações Git do snapshot desativam filtros externos, hooks e acesso a protocolos remotos. A autorização e o snapshot são verificados novamente antes de iniciar a operação nativa.

No build do worker, `QueryTargets` roda no mesmo perfil, após o replay. O cache do Editor é publicado somente se o UBT confirmar o target local e o Job encerrar. A Automation usa as evidências do build do mesmo snapshot e o adapter conserva o resultado de ambos. Para homologar com o provedor controlado e a Unreal instalada, use os caminhos de uma instalação local e de uma área descartável, com pelo menos 7 GiB para insumos e artefatos.

O build `d7d0fd18a81b` ficou na inicialização do UBT antes de produzir `Build.log`. A fixture tinha um caminho de 203 caracteres para o perfil temporário. Em testes pareados, o UBT com esse comprimento atingiu a proteção de 17 segundos tanto com a DLL nativa em um caminho de 120 caracteres quanto de 197. Com o perfil em 125 caracteres, as mesmas duas variantes abriram o log e devolveram em 1,94 e 1,82 segundos o diagnóstico esperado para uma entrada de metadados deliberadamente ausente. A operação de compilação travada foi encerrada após confirmar executável, pai, horário e ID da fixture.

O Studio deriva um nome curto do ID da execução e da árvore Git completa e verifica as identidades originais ao iniciar e ao conferir a entrega. Antes de abrir o UBT, calcula o comprimento do caminho redirecionado de `Trace.uba` em unidades UTF-16, escolhe um nome de pasta menor quando necessário e explica a limitação se ambas as formas excederem a capacidade Win32. O histórico de snapshots anteriores continua consultável.

A regressão nativa `test_compact_home_allows_native_ubt_to_write_trace_and_metadata` exerceu o caminho compacto com o UBT instalado. O processo escreveu o trace e um manifesto que contém o módulo `NullDrv` e o `BuildId 60738873`. O manifesto teve SHA-256 `eaf71a3df16113300750bfe6fc40f778b19e8c70b9f2d93ec8df74aa6f3afe25`. O Job durou 4,649 segundos. O teste completo passou em 20,280 segundos.

```powershell
$env:LIA_TEST_UNREAL_WORKER_ROOT = 'F:\UE_5.9'
$env:LIA_TEST_UNREAL_TEMP = 'J:\Lia\Lia-Studio-fixtures'
python -B -u tests/test_worker_engine.py WorkerEngineTest.test_native_unreal_worker_diagnoses_corrects_and_runs_pie -v
```

Esse opt-in usa o cliente de agente controlado e uma instalação real da Unreal 5.9. O roteiro solicita uma declaração de Gameplay Tag ao MCP oficial e provoca C4458 no primeiro build. Após a correção, confere a reutilização do recibo e pede o PIE. A Automation exige um jogador local e procura a tag no mundo em execução. A última verificação reabre o histórico e compara o SHA-256 do arquivo de tags com o snapshot compilado. [Resultado do turno de 9 de dezembro](CHECKPOINT-MISSAO-STUDIO.md#execução-não-assistida-e-unreal-em-9-de-dezembro)

No primeiro ensaio combinado, o log registrou `InternalLoadLibrary` para a DLL `LiaPieSmoke` na fixture e confirmou a inicialização do Editor. A execução saiu com código 3 antes do relatório. A cópia chegou a 5.986.088.274 bytes e o ensaio durou 839,257 segundos, incluindo a remoção da fixture. O log registrou dependências de materiais fora do conjunto copiado. A repetição usou os mesmos bytes da DLL preservada, com os hashes da DLL, do recibo e do mapa verificados. O UBT privado preparou `TargetInfo.json` e o Editor reutilizou o cache. A repetição encontrou insumos adicionais em `ArtTools`. A fixture inclui os diretórios diagnosticados e recupera sidecars de pacotes da engine citados pelo loader dentro dos limites de tempo e disco.

Depois de incluir os materiais, o Editor chegou ao comando de Automation. O contexto de crash registrou `0xc06d007e` em `UnrealEditor-MeshUtilities.dll`, que corresponde a uma falha de carga diferida. A inspeção PE com `dumpbin /dependents` confirmou `embree4.dll` como dependência diferida do módulo e `tbb12.dll` como importação do Embree. A fixture passou a incluir ambas. [Exceções de carga diferida do MSVC](https://learn.microsoft.com/en-us/cpp/build/reference/error-handling-and-notification?view=msvc-170)

No reteste com Embree, o Editor contido carregou a DLL preservada do build, registrou a entrada do teste na fila e executou `LiaStudio.Fixture.PlayInEditor`. O relatório registrou um sucesso, zero falhas e o evento de `BeginPlay` com um `PlayerController` local. O processo retornou 0. O Job do Editor durou 31.230 ms e atingiu 1.388.015.616 bytes. Depois do PIE, os hashes da DLL, do recibo e dos mapas conferiram com a verificação antes do teste. O relatório tem SHA-256 `6322f05505b1c3f394df0c5f4d3b59a6b7086afd98b6d6f4fa89ee4432e63c57`. Esse reteste reaproveitou os binários já produzidos pelo replay real em uma nova fixture.

A passagem combinada posterior, iniciada em `b72c034`, compilou e executou a mesma DLL na mesma fixture. O UBT exportou seis ações, todas terminaram com código 0 e o Editor confirmou o carregamento do módulo gerado. O teste de PIE registrou um sucesso, zero falhas e `BeginPlay` com `PlayerController` local. Os hashes do build conferiram depois do PIE. A DLL de 60.928 bytes tem SHA-256 `84746fc3499e499b7b1a90d4499294b2008cef343702931e8f31491889d5ad93`. O relatório tem SHA-256 `a69f1146a431f001668a23f06378497ba39972aac53ad4eb4e4ca78604f22b5a`.

O ensaio combinado levou 979,594 segundos e preparou 6.044.536.205 bytes. O Job do UBT durou 33,092 segundos, os seis Jobs de replay somaram 27,024 segundos e o Job do Editor durou 35,487 segundos. Os picos de memória foram 1.549.561.856 bytes no UBT, 1.001.615.360 bytes na ação de replay mais pesada e 1.404.284.928 bytes no Editor. A duração do ensaio inclui preparação, verificações e remoção da fixture. Esse ensaio usou o launcher experimental do Editor que estava em `b72c034`.

Na execução `5ece49cfeabf`, o adapter da candidata lançou a Unreal 5.9.0 com `prepared_root`, usando 1.426.621.693 bytes de insumos e os binários preservados do build que produziu a DLL `1a8a36b1970b49314ace1df6fd7c5451fc81e73f0cef53aeafa3f79b97837f59`. A Automation confirmou o carregamento da DLL e registrou um sucesso com `PlayerController` local. Os artefatos conservaram os hashes antes e depois da execução. O adapter registrou `completed`, código 0, validação `passed` e contenção `appcontainer`. O Job durou 32,851 segundos, registrou dois processos e atingiu 1.391.321.088 bytes.

A reabertura do armazenamento devolveu o mesmo registro terminal. O relatório original de 1.398 bytes foi preservado localmente com SHA-256 `ec0a1a66aed84d5b6e2e6baf03bd3ae6279363ae0a2a374557f17e0b3e5326e7`. A cópia local do registro do Studio tem SHA-256 `de55dc631fd899cba00a82e0e85a301b3137321a6a340235c6845d23ccb06517`. A fixture foi removida após a validação. Essa execução verificou a Automation pelo adapter sobre o artefato preservado.

O ensaio do build composto pelo adapter criou os registros `bc3dccc9a95a` e `1a66f7bd969d` para a Task `02d81a15` da fixture. A Unreal 5.9.0 exportou seis ações do UBT e produziu a DLL de 60.928 bytes, SHA-256 `aef0cb1af51d00f2e41de52a0cebacbe997c12b5fb4246bffbe8acd028970fe9`. O build confirmou checkpoints limpos do mesmo commit Git. O PIE vinculou o manifesto SHA-256 `c54819a66ad0845d84d60ec245f4a9c588d2fab0b4c88db428e013bdd5f04f38`, carregou a DLL produzida e registrou um sucesso, zero falhas e `BeginPlay` com `PlayerController` local. A reabertura do armazenamento confirmou os dois registros e o vínculo.

O build composto durou 45,995 segundos e atingiu 1.680.728.064 bytes de pico em seus Jobs. O Editor durou 30,499 segundos e atingiu 1.385.635.840 bytes. O ensaio completo levou 853,108 segundos e preparou 6.046.837.949 bytes. A fixture foi removida no fim e a consulta de processos vinculados ao seu caminho ficou vazia. O relatório original tem SHA-256 `b76275b070d9df31834860af46e1789907cb136e067c29ec6ab6e657c908a9d5`. Os registros e o módulo foram copiados para a pasta local de evidências.

Com as variáveis de caminhos da fixture já configuradas, habilite o ensaio combinado assim.

```powershell
$env:LIA_TEST_UNREAL_EXPORT_ACTIONS = '1'
$env:LIA_TEST_UNREAL_REPLAY_ACTIONS = '1'
$env:LIA_TEST_UNREAL_AUTOMATION_CONTAINMENT = '1'
python -B -u tests/test_unreal_build_containment.py UnrealBuildContainmentTest.test_ubt_builds_project_dll_using_private_toolchain_in_appcontainer -v
```

Quando uma tentativa informa arquivos ausentes, os probes verificam os caminhos e reutilizam a área privada para a retomada. A origem deve ser um arquivo da instalação local correspondente a `Engine/Binaries` ou a `Engine/Content`, conforme o diagnóstico. A validação rejeita travessia de diretório, streams alternativos e reparses. O loop prossegue se houver novos arquivos e espaço dentro do teto, com diagnóstico de tamanho limitado e prazo operacional. O tratamento pertence às fixtures.

```powershell
$env:LIA_TEST_UNREAL_EDITOR_CONTAINMENT = '1'
python -B -u tests/test_unreal_build_containment.py UnrealBuildContainmentTest.test_unreal_editor_dispatches_a_commandlet_in_appcontainer -v
```
