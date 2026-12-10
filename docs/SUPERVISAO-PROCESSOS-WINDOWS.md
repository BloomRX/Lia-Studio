# Supervisão de processos no Windows

## Execução não assistida em 9 de dezembro

O registro operacional do Windows associou 18 eventos 2011 a cópias privadas de `UnrealEditor-Cmd.exe` nas fixtures, entre 02h06 e 13h50, horário de Brasília. Todos apontaram TCP 1985. O evento informa que o Firewall bloqueou a escuta e não conseguiu notificar o usuário. Os registros 25508 e 26236 delimitam essa amostra. Na fonte instalada da UE 5.9, `TraceLog/Private/Trace/Control.cpp` escolhe 1985 e tenta portas alternativas se a primeira estiver ocupada. `WindowsTrace.cpp` usa endereço IPv4 curinga. O MCP oficial usa outro listener. Desativar a inicialização do UnrealTraceServer, por si só, deixa o listener interno de TraceLog no binário.

Também havia duas regras criadas pelo fluxo de consulta ao usuário para o `UbaCli.exe` de uma pasta `lia-rc-*` descartável. A regra pertence ao caminho completo do executável. Uma nova pasta representa outro aplicativo para esse mecanismo do Windows. Os três perfis consultados tinham Firewall ativo, entrada bloqueada por padrão e notificações habilitadas. Esses registros identificam as aplicações. O Windows não forneceu uma contagem confiável de cliques ou um vínculo de cada janela com uma Task. [Regras de aplicativo no Windows](https://learn.microsoft.com/en-us/windows/security/operating-system-security/network-security/windows-firewall/rules)

### Preparação de uma rodada

No terminal habitual, confira os projetos vinculados de uma vez. O exemplo guarda o relatório fora dos repositórios.

```powershell
$plano = Join-Path $env:TEMP 'lia-preparacao.json'
python run.py --prepare-unattended 'J:\Jogos\ProjetoA' 'J:\Jogos\ProjetoB' | Set-Content -Encoding utf8 -LiteralPath $plano
Get-Content -Raw -LiteralPath $plano
```

O relatório identifica CLIs do contrato, transportes interativos, cópias de engine já preparadas e a política efetiva por executável. O coordenador escuta em `127.0.0.1`. O App Server usa stdio. O MCP exige listener loopback, PID supervisionado e identidade do projeto e diretório. A compra de franquia, aceite de licença, login, Windows Hello e recuperação do proprietário continuam no cliente ou terminal apropriado. O runtime verifica a conta selecionada antes da delegação. Um pedido por `--delegate` que dependa do console Claude da assinatura registra a dependência na Task antes de abrir o cliente. Uma consulta com `--result` recupera o impedimento.

Cada projeto é conferido separadamente. A saída mostra a instalação e o toolchain verificados para a Unreal, o vínculo disponível para Godot ou Unity e os impedimentos de cada pasta. `host` informa se a sessão local permite iniciar workers e se o Git está no PATH usado pelo executor. `clients[].readiness` separa executável ausente, console oficial obrigatório e autenticação a conferir no lançamento. A coleta pode ocorrer com o coordenador ativo e consulta as regras de Firewall em uma chamada não interativa, com manifesto temporário removido ao final. O relatório não abre a engine ou uma sessão de inferência.

Ctrl+C durante a inspeção do Firewall encerra o Job de consulta, remove o manifesto temporário e devolve o relatório com `cancelled: true` e código de saída 130.

Para contratos de assinatura, `clients[].authorized_accounts` mostra os nomes contemplados pelas concessões vigentes daquela raiz Git. O cadastro local indica conta desabilitada, identidade ainda sem verificação ou confirmação de uso exclusivo da assinatura pendente. A consulta deixa os perfis de autenticação fechados. O estado `authentication_check_at_launch` indica que o cliente oficial ainda precisa confirmar a autenticação e a franquia no lançamento. Uma política revogada deixa de fornecer contas ao relatório.

Para Godot e Unity, `engine_installation` distingue a seleção de outro projeto ou worktree (`project_mismatch`), o editor ou descritor inacessível (`unavailable`) e a ausência de vínculo (`binding_required`). A preparação e a consulta do coordenador usam a mesma inspeção estática. O estado `configured` indica que o executável e o descritor selecionados passaram pela conferência local. A versão em execução, a licença e o gameplay dependem dos respectivos clientes.

Para preparar a cópia privada da Unreal antes de abrir um turno, acrescente `--prepare-toolchain`. O Studio usa a raiz Git autorizada inclusive quando o jogo fica em uma subpasta. Durante a cópia, reconfere o projeto e a autorização de build ou testes. Confere novamente a raiz Git e a autorização antes de publicar os arquivos ou disponibilizar um cache existente. Revogar a política interrompe a preparação daquele projeto, descarta a cópia parcial e permite processar as outras pastas. Ctrl+C cancela a rodada. Falta de espaço fica registrada em `reason`. O worker confere a integridade da cópia quando a utiliza.

Para build e PIE em AppContainer sem capacidades de rede, o Windows pode registrar um bloqueio de entrada e o teste pode produzir evidência normalmente. Nenhuma regra de liberação é necessária. A opção `optional_block_for_contained_editor` permite antecipar a negativa para aquela cópia privada. O diagnóstico histórico UBA tem um controle fora do AppContainer e exige uma negativa efetiva antes de iniciar esse controle. Com os opt-ins já documentados da Unreal e do Windows SDK, a preparação materializa esse pequeno conjunto de binários em uma pasta identificada pelo conteúdo. O teste reutiliza a mesma pasta e verifica o conteúdo antes de cada uso.

Quando a rodada exigir essa preparação administrativa, o proprietário revisa o relatório e executa uma única operação em um terminal elevado, no checkout conferido. O script só cria regras **de bloqueio de entrada** para os executáveis privados reconhecidos. Ele verifica a política efetiva e recusa colisões. Uma aplicação parcial pode ser repetida. A remoção verifica a identidade das regras locais do Studio. Os workers continuam no terminal comum.

A verificação considera os estados de aplicação informados pelo Windows. Uma regra pode estar aplicada no perfil ativo e ter outros perfis inativos. Se o Windows também registrar uma restrição que impeça aplicar a regra, o relatório indica `inactive` e o lote de criação para antes de gravar. [Estado de aplicação no ActiveStore](https://learn.microsoft.com/en-us/windows/win32/fwp/wmi/wfascimprov/msft-netfirewallrule)

Se o processo de preparação cair durante a cópia, a próxima preparação recupera o lock do Windows e confere o nome reservado, o volume, o identificador da pasta e a data de criação gravados no início. Somente uma pasta temporária correspondente pode ser removida. Uma substituição feita pelo proprietário invalida o registro. Cópias antigas sem identificação e gerações já publicadas ficam preservadas.

```powershell
.\tools\Prepare-Unattended.ps1 -PlanFile "$env:TEMP\lia-preparacao.json" -Action Inspect
.\tools\Prepare-Unattended.ps1 -PlanFile "$env:TEMP\lia-preparacao.json" -Action Apply
# Ao aposentar as cópias da rodada
.\tools\Prepare-Unattended.ps1 -PlanFile "$env:TEMP\lia-preparacao.json" -Action Remove
```

Para homologar o provedor real do Windows sem usar um projeto, o proprietário pode executar `.\tests\fixtures\firewall_policy_native.ps1` em um terminal administrativo com a revisão do Studio já conferida. O teste usa uma cópia inerte de um executável do Windows sob uma pasta exclusiva em Program Files. Inspeciona a ausência da regra, aplica o bloqueio, confere a política efetiva, repete a aplicação e remove a regra e a pasta. A saída JSON registra essas verificações. Se houver conflito ao remover a regra, o teste conserva a cópia e informa o caminho. Essa homologação é opcional e independente da preparação dos workers.

### Durante a execução

| Dependência | Tratamento do backend |
| --- | --- |
| UAC e elevação do executável | O runtime recusa delegação a partir de processo elevado. Uma criação recusada com Win32 740 fica no resultado. O Studio não solicita elevação ao worker. |
| Console e diálogos Win32 | O supervisor usa entrada fechada ou o protocolo previsto. Duas observações do mesmo diálogo do Job, com um botão de decisão Win32 visível e habilitado, produzem `windows_dialog_required`. O supervisor encerra a árvore desse Job e guarda a saída disponível. Um diálogo de progresso com apenas Cancelar pode prosseguir. |
| Erros críticos Win32 | O coordenador e o comando de preparação configuram o modo de erro antes de iniciar auxiliares. O processo e seus filhos recebem erros críticos e falhas da API legada `OpenFile` por retorno, sem a caixa do sistema. |
| Falta de autenticação, franquia ou configuração | A verificação usa o perfil escolhido. O pedido operacional e o último bloqueio ficam na Task. Outra conta exige seleção explícita. |
| SDKs, ferramentas e recursos do host | O adapter verifica executáveis e versões. O cenário contido usa cópias privadas e reserva de recursos. Falta transitória de memória usa a espera já existente e continua sujeita a cancelamento e revogação. |
| Git automático | A materialização e a captura do diff não assistidas usam o Git controlado de snapshots. Hooks, monitores externos e filtros ficam inativos. O Studio usa os objetos locais e conserva a configuração do repositório. |
| Engine e diálogos do projeto | Godot 4 usa `--headless` no modo não assistido. Unity usa `-batchmode -nographics -quit`. Unreal usa `-unattended -NoCrashDialog`, desabilita transportes auxiliares e solicita HTTP em loopback. A inicialização manual do Editor continua disponível. |
| Interrupção de uma ferramenta durante o turno | O App Server recebe o resultado da ferramenta e um pedido de interrupção do turno. A sessão, os arquivos e o histórico permitem revisão e retomada. Uma Task independente mantém sua própria admissão. |
| Resposta do MCP oficial da Unreal 5.9 | Durante a inicialização do Editor descartável, o adapter aguarda quando a Epic confirma que uma tarefa lenta impediu a chamada e que nenhum dado foi alterado. Antes de repetir, reconfere o processo, o projeto, o contrato da ferramenta e a autorização. Um diálogo modal confirmado interrompe o turno com `unreal_editor_dialog_required`. Erros ambíguos encerram a tentativa de escrita. |
| Entrada humana solicitada pelo Codex | Um pedido de entrada ou de elicitação MCP da sessão ativa registra `app_server_human_input_required`. O transporte interrompe o turno, guarda a sessão e o checkpoint e descarta o conteúdo da solicitação. A retomada é explícita. |
| Live Coding | O adapter consulta o mutex do executável de Editor identificado pelo recibo do target. O UBT continua conferindo o próprio makefile e o Studio preserva o diagnóstico no histórico quando ele recusa o build. Uma instalação em outro caminho pode permanecer aberta. |

O prazo operacional continua encerrando o turno e seu processo. A ferramenta confiável do Studio conserva sua reserva enquanto finaliza a limpeza e aparece em `tool_cleanup`. A varredura preparatória do AppContainer já aceita cancelamento. Quando o cancelamento chega depois de um grant, o supervisor conclui a revogação das ACLs e o ciclo de vida do perfil antes de fechar o registro do worker. Um impedimento humano confirmado permanece no resultado mesmo se o cliente encerrar o turno antes de confirmar a interrupção.

A sondagem de janelas cobre diálogos Win32 no desktop acessível ao supervisor. Uma interface personalizada, um consentimento do Windows no desktop seguro ou uma espera sem sinal inequívoco pode chegar ao prazo operacional. O código conserva a classificação observada. Mensagens 2011 podem ocorrer mesmo durante uma operação concluída com êxito. [Enumeração de janelas](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-enumwindows) · [Modo de erro herdado](https://learn.microsoft.com/en-us/windows/win32/api/errhandlingapi/nf-errhandlingapi-seterrormode) · [Protocolo do Codex](https://learn.chatgpt.com/docs/app-server#toolrequestuserinput)

Os demais produtos Lia podem adotar o mesmo contrato de processo, resultado retomável e preparação administrativa específica ao executável. A lição `lia-windows-firewall-private-copies` está no catálogo de conhecimento do Studio com escopo de ecossistema e pode ser recuperada por `windows_firewall_preparation_required` sem vínculo de engine. Ela aponta para as evidências do incidente. Cada adapter precisa conferir os listeners e as dependências da ferramenta a que se aplica.

## Incidente de 7 de dezembro de 2026

A aba deixada aberta pelo Windows Terminal exibia `0x800700e8` e o comando Python que imprimia `terminal fixture`. O comando pertencia ao teste de console interativo em `tests/test_engine_process.py`. O teste passava `console=True` e acionava `CREATE_NEW_CONSOLE` dentro de uma suíte headless. O Windows Terminal foi iniciado como host delegado de console, fora da árvore da fixture. `0x800700e8` corresponde a `ERROR_NO_DATA` na API Win32, que indica um pipe em fechamento. O texto na aba e a chamada no teste identificam a origem da janela. A ordem interna em que o host fechou o pipe permanece desconhecida. [Códigos Win32](https://learn.microsoft.com/en-us/windows/win32/debug/system-error-codes--0-499-) · [Criação de processos](https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags)

A equipe encerrou apenas a janela, depois de verificar que ela tinha uma única aba com o comando e o erro da fixture. A auditoria verificou processos de Python, Node, Codex, Claude, Unreal, compiladores e hosts de console. Não havia editor Unreal ou compilador ativo na amostra. Um Python sem pai visível correspondia a um coordenador do Studio ouvindo no loopback e respondendo na API. Os processos de desenvolvimento e os hosts sem vínculo comprovado permaneceram em execução. Essa amostra registra o estado observado naquele momento.

## Auditoria de processos silenciosos

A segunda amostra cruzou nome, comando, PID, pai, horário de criação, presença de janela e portas em escuta. O Windows Terminal já não estava em execução. Os processos de Node e Codex observados pertenciam ao aplicativo de desenvolvimento. Os listeners pertenciam ao sistema ou a aplicações conhecidas. O Python identificado depois do início do ensaio Unreal pertencia à fixture em andamento. A amostra não identificou órfãos que pudessem ser encerrados com segurança.

A revisão de código encontrou uma janela de falha entre a criação suspensa e a associação ao Job. Se o supervisor morresse nesse intervalo, o filho ficava suspenso fora do Job. O launcher padrão e o AppContainer agora usam `PROC_THREAD_ATTRIBUTE_JOB_LIST` para associar o filho ao Job na própria criação. O supervisor verifica a associação antes de retomar a thread. Uma regressão mede a saída por handle quando o supervisor morre imediatamente após a criação. [Atributos Win32 de criação](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute)

As consultas de autenticação legadas e as operações Git do runtime, da revisão de origem e dos snapshots usam a mesma supervisão no Windows. As operações que dependem de diferenças Git recebem os bytes integrais, inclusive acima do limite da prévia de logs. O gate Electron do Forge inicia Node, Python e Electron sob um Job dedicado. O teste de prontidão usa um Job externo para manter sob responsabilidade da fixture o servidor que o bootstrap libera após o handoff. A regressão de limpeza também confirma que outro processo Python simultâneo continua ativo.

O supervisor lê os contadores do Job depois de confirmar o encerramento da árvore e antes de fechar o handle. O histórico Unreal registra `resource_usage` quando disponível. A duração cobre a supervisão até o encerramento da árvore. O tempo de CPU soma os processos contabilizados pelo Windows. O pico de memória do Job e a folga física do host são medidas distintas. Os limites de admissão permanecem os mesmos. [Contadores do Job](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information) · [Pico de memória do Job](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_extended_limit_information)

## Prática para agentes e testes

- A regressão de cancelamento de uma operação do worker executa um utilitário local com entrada por pipe e o AppContainer do adapter. A fixture verifica o handle antes e depois do cancelamento, a liberação da área e a recuperação do resultado `cancelled` ao reabrir o armazenamento. Os auxiliares Git e PowerShell da fixture de autocorreção também passam pelo supervisor headless.
- Use `EngineProcess` com pipes para operações headless no Windows. Crie o filho suspenso e associado ao Job no mesmo `CreateProcessW`. Use `run_command()` para consultas com prazo e saída binária, e `close()` se uma falha impedir a entrega do processo à thread de supervisão.
- Teste a seleção de `CREATE_NEW_CONSOLE` interceptando a chamada de criação. Reserve a janela real para fluxos explicitamente interativos, como autenticação no cliente oficial. A opção `-NonInteractive` do PowerShell controla interação com o shell. A criação da janela depende das flags Win32.
- Registre o resultado do processo e verifique o término dos descendentes da fixture por handles. Cubra saída com erro, timeout, cancelamento, falha após iniciar o filho e queda do supervisor. Um pipe fechado em modo headless pode retornar 109, 232 ou 233 no lado de leitura. Modele o final do stream separadamente do código de saída.
- Trate servidores persistentes como transferência explícita de responsabilidade. No Windows, o Job do bootstrap recolhe os descendentes se a tentativa falhar ou o supervisor sumir antes da prontidão. Após validar o serviço no loopback, o launcher transfere a vida útil para o próprio servidor. O encerramento normal usa a API do coordenador e verifica trabalhos em andamento.
- Para investigar órfãos em uma máquina compartilhada, confira comando, pai, horário de criação e estado de execução ou escuta. Exija vínculo inequívoco com a execução antes de encerrar um processo. Um host compartilhado, um PID sem pai disponível ou um processo antigo exige mais evidência.

O Job Object controla a vida útil do processo. Acesso a disco, rede e credenciais tem controles próprios. Outros produtos Lia que criam subprocessos no Windows podem aproveitar o padrão de lançamento suspenso, Job com encerramento por handle e fixtures sem console, especialmente em CLIs supervisionados e validadores. Servidores persistentes e integrações explicitamente interativas precisam manter seus próprios fluxos de prontidão e encerramento. [Job Objects](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
