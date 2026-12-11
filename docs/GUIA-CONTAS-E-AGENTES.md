# Contas e agentes no Windows

## Primeiro uso

1. Abra o Lia Studio no Windows. Em **Configurações → Contas e agentes**, escolha o agente e dê um nome à conta. Cadastre cada conta separadamente. O Studio detecta os CLIs oficiais já instalados.
2. Clique em **Conectar** e conclua a autenticação no terminal ou no navegador aberto pelo CLI. Feche o terminal ao terminar. Volte ao Studio e clique em **Verificar**. O Studio mostra o tipo de acesso e os dados que o CLI disponibiliza.
3. Confira a cobrança na conta do provedor. No ChatGPT, verifique saldo de créditos e recarga automática em **Configurações → Uso** ou no Codex em **Usage & Billing**. No Claude, desative os créditos de uso em **Configurações → Uso**. Marque **Usar somente franquia incluída** no Studio após a conferência. O Studio recusa uma execução Codex quando a franquia está indisponível, esgotada ou o provedor informa créditos adicionais disponíveis. [Créditos no ChatGPT](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans) e [créditos de uso no Claude](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans).
4. Em um projeto de teste, abra **Conversas e agentes** e aprove o contrato do Agent Runtime com a forma de cobrança **Assinatura**, o executável oficial e as raízes Git autorizadas. Escolha Task, agente, conta, modo, modelo e esforço quando disponíveis. Os modos atuais são leitura ou edição em worktree para revisão. Use uma fixture descartável para validações que gravam arquivos.
5. No Codex, acompanhe os eventos e as ferramentas na lista de **Execuções** enquanto o processo estiver ativo. Use **Cancelar** para solicitar a interrupção. A resposta fica disponível em memória, e o histórico guarda a conta, o perfil, a sessão e o resultado. No Claude Code, o Studio abre o terminal oficial para o usuário enviar o contexto preparado e conversar diretamente com o CLI. O Studio acompanha o processo e pode capturar o diff da edição sob supervisão. Fechar o terminal registra sua saída. O resultado da conversa continua no CLI. [Política de integração do Claude Code](https://code.claude.com/docs/en/legal-and-compliance).

Em **Execuções**, escolha **Retomar sessão** para usar a mesma Task, workspace, conta e perfil de autenticação. Após um timeout, o Studio oferece a retomada se o CLI já informou o identificador da sessão. A tentativa original continua registrada como falha. O Claude Code tenta retomar a conversa se ela tiver sido criada no terminal. Para iniciar outra conversa, use uma nova delegação. Para duas etapas Codex, escolha explicitamente a conta de cada passo. O Studio executa os passos em sequência e interrompe a coordenação quando um passo falha. A abertura do Claude Code é supervisionada individualmente.

Em uma execução de edição ligada a uma fixture Unreal, abra **Verificação Unreal do worktree**. Informe o target Editor, compile e escolha esse build para executar a Automation com o filtro do projeto. Os links abrem a execução, os logs e as evidências no histórico da Task. O resultado da Automation e a revisão do diff são registrados separadamente.

## Autenticação e dados

- O Codex usa `CODEX_HOME` por perfil e o armazenamento de credenciais gerenciado pelo próprio CLI. Status, modelos e franquia vêm das chamadas oficiais `account/read`, `model/list` e `account/rateLimits/read` do App Server por stdio. [Autenticação do Codex](https://learn.chatgpt.com/docs/auth) e [Codex App Server](https://learn.chatgpt.com/docs/app-server).
- O Claude Code usa `CLAUDE_CONFIG_DIR` por perfil. O Studio confere o diretório devolvido por `claude auth status` antes de operar no perfil. O plano e a expiração aparecem quando informados. Modelos habilitados e franquias variam pela conta e podem ser consultados no próprio Claude. [CLI Claude Code](https://code.claude.com/docs/en/cli-reference) e [modelos, uso e limites](https://support.claude.com/en/articles/14552983-models-usage-and-limits-in-claude-code).
- O cadastro e o histórico local guardam identificadores opacos. A conferência de identidade usa um código derivado do identificador informado pelo CLI, com chave própria de cada perfil. Uma identidade ausente ou alterada impede usar a conta. Os diretórios dos perfis ficam sob `%LOCALAPPDATA%\LiaStudio\AgentProfiles`, fora dos projetos e de suas exportações. A API das contas só está disponível em loopback. Os tokens ficam sob controle dos CLIs.
- **Desconectar** encerra apenas a autenticação do perfil selecionado. **Reautenticar** encerra a autenticação anterior e inicia um perfil novo. Assim, uma sessão anterior continua no histórico e requer o perfil original para retomar. **Remover** retira o cadastro após desconectar e preserva o histórico. A preferência de conta padrão vale para cada agente.
- As configurações e execuções antigas continuam disponíveis. Registros anteriores à identificação da conta permanecem legados e seus IDs de sessão não são transferidos para perfis cadastrados. O chat de modelo local mantém o fluxo próprio. APIs pagas continuam recusadas pelo contrato.
- Perfis distintos controlam a autenticação. A execução mantém as restrições existentes de workspace, ferramentas e Job Object. Valide somente repositórios e operações confiáveis e aprovados pelo Dev.

## Atualizar o catálogo Codex

**Contas e agentes** mostra a versão e o caminho do executável que consulta o catálogo. No Windows, o Studio procura o binário do pacote npm associado ao `codex.cmd` do `PATH` antes da instalação em `%APPDATA%\npm`. Se o CLI mudar, use **Verificar e atualizar catálogo** em cada conta. O Studio consulta o `model/list` para o perfil escolhido e usa os modelos e níveis de esforço retornados pelo provedor. GPT-6.2 Astra e Sol exigem Codex CLI 0.166.0 ou superior e acesso no plano ou workspace. [Documentação oficial do Codex](https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex).

Em **Conversas e agentes**, o contrato do projeto mantém o caminho aprovado para executar. Se o Studio detectar outro Codex, selecione **Usar o Codex detectado** e confirme o contrato para alinhar os dois. O caminho do executável é independente do perfil autenticado.

## Consultar modelos e franquia do Claude Code

Em **Configurações → Contas e agentes**, confira a versão e o caminho do Claude Code. Use **Verificar autenticação** para confirmar a conta e **Consultar modelos e uso no Claude Code** para abrir o terminal oficial no perfil escolhido. O Studio abre a sessão sem enviar uma mensagem. [Referência do CLI](https://code.claude.com/docs/en/cli-reference).

- Digite `/model` para abrir o seletor de modelos disponíveis à conta. Use as setas esquerda e direita para ver os níveis de esforço que o modelo oferece. Saia do seletor se quiser apenas consultar. [Comandos oficiais](https://code.claude.com/docs/en/commands).
- Digite `/usage` para consultar a janela de cinco horas, a franquia semanal, os limites por modelo e os horários de renovação que o Claude mostrar para o plano. A página **Configurações → Uso** do Claude também apresenta esses dados para a conta aberta no navegador. [Franquias e janelas de utilização](https://support.claude.com/en/articles/11647753-how-do-usage-and-length-limits-work).

`claude auth status` fornece autenticação e, quando disponíveis, plano e expiração do login. O catálogo da assinatura e seus contadores ficam no cliente oficial. O SDK tem descoberta de modelos para integrações programáticas, sujeitas às regras de autenticação da Anthropic. Em **Conversas e agentes**, deixe modelo e esforço em branco para usar o padrão do CLI ou informe uma opção conferida no terminal. [Política oficial de integração](https://code.claude.com/docs/en/legal-and-compliance).

## Higiene operacional

Em **Configurações → Contas e agentes → Supervisão**, o Studio lê o resumo `higiene-resumo-v1` e exibe o estado (OK, Atenção, Alerta ou Indisponível), a idade do relatório, o estado da coleta do host, os recursos, as contagens, as anomalias, as ações, os recursos recuperados e o inventário somente relatado. A consulta local usa `python -m lia_agenthub higiene --once --json` em modo de observação. O código 1 sinaliza Alerta. O código 2 sinaliza Atenção com coleta incompleta quando o resumo é válido e Indisponível quando não há resumo válido. **Atualizar** consulta o painel novamente, com cache de 60 segundos e prazo de 20 segundos para a coleta. `LIA_HIGIENE_RELATORIO` pode apontar para um arquivo JSON local. Para localizar um checkout do Agent Hub fora da estrutura de pastas habitual, defina `LIA_AGENTHUB_ROOT` com o caminho absoluto do checkout.

## Validação e escopo

Os testes locais usam perfis vazios, adaptadores controlados e um console Windows de teste. A homologação de login, inferência sob assinaturas reais e cobrança requer o proprietário e uma conta com uso adicional desativado. A ampliação de funcionalidades Unreal fica em pausa durante esta entrega. Relatos permanece em R0.

Na Arena, a prova da ligação entre Task e QA usou uma edição controlada em worktree Git descartável. Após a revisão do diff, o UBT `4c115b1f7aae` compilou o commit `cb4b5dee08d4aab4449a4ba73ae50dfcd790d656` com código zero. A Unreal 5.9.0 executou o PIE `64bf386e4aea` com esse build. A Automation confirmou `BeginPlay` e `PlayerController`, com SHA-256 `7d99d2203fa8e5e4090540ff99e711312538948f73a0b7c11a93d4b26cbbcb13`. O histórico recuperou a evidência, a revisão de fixture `14cb7c8c9bb6` e a relação com a Task após reabrir o armazenamento. A engine atualizou arquivos de configuração da fixture durante o teste. O commit do checkout de origem permaneceu igual.

Na candidata, `python tests/test_unreal_pie.py -v` passou em 194 s com a Unreal 5.9.0 instalada em `F:/UE_5.9`. O UBT `c9a823a11b96` compilou o commit `53a961ca219c49dcd262ab3407d021ed46685577` do worktree aprovado com código zero. A Automation `LiaStudio.Fixture.PlayInEditor` passou na execução `a1e62370a741`, confirmou `BeginPlay` com um `PlayerController` local e produziu o relatório de SHA-256 `8cf1866f22cb0ba5a1a60619798bf4f3c23c6211b67a9c5bc4fa861f39550843`. O Studio recuperou do disco o vínculo com a delegação, o build, a evidência íntegra e a revisão `6e8dabfb4593` com o texto original do critério. O teste registrou as alterações feitas pela engine em dois arquivos de configuração da fixture. A edição do agente foi produzida por um processo controlado. A Task continuou pendente após o teste e a revisão.

## Prévia Windows da candidata

Abra `dist/previews/6db730f/LiaStudio/LiaStudio.exe` na candidata e mantenha a pasta do executável inteira. A prévia foi gerada do commit `6db730fa5d14ed194c3b64807b9fb4550c7b6955`, com 132 arquivos, 27.073.243 bytes e 16 Skills verificadas do Hub. O SHA-256 do executável é `158ac3fa9da6206b5374e04a62bb31626ee339fca8cc988f103a21fe7f2c2313`.

No Windows, a prévia abriu no WebView2 e recuperou o timeout real anterior sem reescrever o registro. Passaram 33 testes do Agent Runtime, oito de Contas e agentes e as regressões da interface de seleção de conta e do painel Unreal. O teste de retomada e o teste de timeout do supervisor usaram CLIs ou processos controlados.

A prévia `0f990ae80c78d2e80b4a894c86bed20c3f00230a` foi usada nas homologações abaixo. Seu executável tem SHA-256 `effec6860cf138ab3c69db3c6a646d7c9a385ec3d40a9d0681d79b9986e523f7`.

No Windows, abri a prévia `0f990ae` no WebView2 duas vezes em armazenamento temporário. A Task persistiu após reiniciar, a API consultou os históricos e o Agent Runtime verificou as 16 Skills empacotadas. O launcher encerrou seu servidor local nas duas aberturas. As partes 2, 8 e 10 de `verify_alpha.py` passaram em chamadas independentes.

A prévia `0f990ae` também reabriu duas vezes o histórico de uma execução PIE real em fixture descartável. As consultas locais do executável recuperaram a delegação controlada, o build UBT `92a45c7b0e3c`, o PIE `45e96ae1f8e1`, a evidência íntegra com SHA-256 `0e30dc7a78fc7854deb39433dd359fe10b9bea24b0b777d2bda7cd73951e20b5` e a revisão de teste `40cd235216db`. As duas consultas devolveram os mesmos dados.

## Delegação real com o Codex

Com autorização do proprietário, a prévia `0f990ae` selecionou a conta padrão Codex, o GPT-6.2 Sol e o esforço `low` devolvido pelo catálogo do CLI. A verificação oficial confirmou a identidade vinculada e a disponibilidade da franquia e não informou créditos adicionais. A execução `048a93de2144`, na Task `8d65a849` do projeto descartável `be473b0d8d9d`, abriu uma sessão e expirou após 100 s sem editar o arquivo. O cadastro das contas e o checkout de origem da fixture permaneceram intactos.

A revisão `6db730f` registra no timeout os metadados da saída parcial e mantém o ID informado pelo CLI. O teste de regressão verificou a retomada com o mesmo perfil após reabrir o armazenamento e a preservação do resultado terminal anterior. O teste com processo Windows verificou que o supervisor encerrou o processo e preservou o ID emitido antes do timeout. O histórico da tentativa anterior continua sem ID de retomada, pois foi registrado pela prévia anterior. Claude Code ficou fora do teste real por falta de franquia. Após o timeout, o proprietário optou por manter a homologação com fixtures.

## Homologação da consulta Claude Code

A consulta original usou a prévia `04b0e0688351fa12a842e0fb8a7f85c8214ccc4c`, com 132 arquivos e 27.058.904 bytes. O SHA-256 do executável é `48f201f74201fa12c9d0e95e62631ec67fda0d18fad733171855e5d730f7d35f`.

No Windows, a prévia identificou Claude Code 2.1.325 e Codex 0.174.0. A API local verificou a conta Claude já cadastrada e abriu o terminal oficial no perfil selecionado. O cadastro persistido permaneceu byte a byte idêntico. A validação verificou a abertura para consulta manual. Os valores de `/model` e `/usage` ficam no terminal e não foram coletados. Os oito testes de contas e a parte 10 de `verify_alpha.py` passaram na candidata. O Chrome verificou a interface a 440 e 1.280 px, incluindo acesso ao atalho via Tab.

## Homologação do catálogo Codex

A prévia do commit `4a097531e83103887a53ef3a030777d2fb2da051` teve 132 arquivos e 27.056.447 bytes. O SHA-256 do executável é `62dc7ab665cf07699aec88d40896704f6fc1bffeb73e9f69ebc0fb30717a5b99`.

No Windows, o pacote npm em `%APPDATA%\npm` retornou seis modelos com o CLI 0.164.0. O pacote associado ao `codex.cmd` do terminal, no prefixo `%LOCALAPPDATA%\Programs\node-v24.22.2-win-x64`, retornou oito em cada um dos quatro perfis consultados, incluindo GPT-6.2 Astra e GPT-6.2 Sol. O catálogo oficial informou `low`, `medium`, `high`, `xhigh`, `max` e `ultra` para os dois modelos. A janela WebView2 e a API em loopback da prévia repetiram a consulta e preservaram o cadastro byte a byte. Dois perfis continuaram com limite de uso. A verificação consultou metadados e não iniciou inferência.

## Progresso, revisão e cancelamento

A prévia `d11f08d` foi gerada do commit `d11f08db3e82e7f0fceef10a68adc2471a9b6e81`, com 132 arquivos, 27.051.404 bytes e 16 Skills verificadas do Hub. O SHA-256 do executável é `6a1f234d099c13a9e6806eafd8ad7d1bb0fd2d1396c2a08aee9f0a583c617f8f`.

Com a prévia aberta no WebView2, exercitei pela API local uma Task, uma conta de teste e a Skill verificada `lia-task-handoff`. Um executável controlado em C# emitiu eventos e editou um arquivo em worktree descartável. A lista exibiu o progresso em execução. O diff `90b56141bd310ac7dea1697377d900f9dad94c01ff013877de42edc7cf955615` da execução `44ffc3dd5098` foi aprovado no commit `7771017` do worktree. O supervisor registrou cancelamento com código `1223` para `0b5b988511e0`, e o Studio retomou a sessão vinculada em `a7aee4c5090c`. O histórico e o diff retornaram após fechar e reabrir a prévia. A resposta em memória deixou de estar disponível após reiniciar. Os processos e seus listeners foram encerrados, e as fixtures temporárias foram removidas.

No mesmo executável, salvei e recuperei o vínculo de inspeção do Relatos em um armazenamento temporário, com a instalação Unreal 5.9.0 CL 60738873 de `F:\UE_5.9`. A revisão do vínculo foi `d8dd5a340ca1bec94ab98a7869a423009e3c0b5dab79e3866871ec94c6642623`. O SHA-256 de `Relatos.uproject` ficou em `3543c8e827580291f29be02b1a25ff25e962e5d7774ddd3ac188bd4c31d85d12` e o Git permaneceu limpo em `c7f614b3d5b495ea9d04846b32cfc98becf98578`. O Studio realizou a inspeção estática em R0.

As partes 7 e 8 de `verify_alpha.py` passaram em chamadas separadas nesta revisão. A parte 8 executou 32 testes do Agent Runtime, incluindo `AgentRuntimeTest.test_windows_http_delegation_lists_progress_reviews_diff_and_cancels` com processo Windows descartável. A validação de autenticação e conversas com as assinaturas reais continua pendente.

## Homologação inicial de contas

A prévia anterior `86a2343e45c588a8ad2ce9b4f06a7edb0ed3b353` permanece em `dist/previews/86a2343/LiaStudio/` como referência da homologação inicial. O SHA-256 do executável é `02906ddd75aa8651c72eca3aca5ea5169f8a12f86b58803253365ed15dbf55d8`.

Abri a janela WebView2 duas vezes no Windows, em armazenamento exclusivo de teste. Pela API em loopback do executável, cadastrei quatro perfis Codex e dois Claude, renomeei e defini uma conta padrão, pausei outra, verifiquei a desconexão e removi um cadastro individual. As preferências foram recuperadas após o reinício, e a API recusou uma alteração com origem externa. Os dois processos e seus listeners foram encerrados, e a fixture de dados foi removida.

Os executáveis reais Codex CLI 0.164.0 e Claude Code 2.1.325 reconheceram seis perfis vazios em diretórios distintos. A regressão de execução com CLIs controlados verificou a seleção de conta, a retomada com identidade vinculada, a recusa com perfil trocado ou franquia indisponível e a separação entre a abertura do terminal Claude e a conversa. A interface foi conferida no Chrome com dados controlados a 440 e 1.280 px. O login e uma conversa nas assinaturas reais seguem pendentes de autorização e validação pelo proprietário.

As partes 7, 8 e 10 de `verify_alpha.py` passaram em chamadas separadas na candidata. A parte 7 também exercitou um console Windows descartável sob o supervisor e verificou que a saída interativa ficou no terminal. Os testes opt-in de engines e provedores reais permaneceram desativados neste gate.
