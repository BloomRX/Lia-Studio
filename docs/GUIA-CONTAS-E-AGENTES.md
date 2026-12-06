# Contas e agentes no Windows

## Primeiro uso

1. Abra o Lia Studio no Windows. Em **Configurações → Contas e agentes**, escolha o agente e dê um nome à conta. Cadastre cada conta separadamente. O Studio detecta os CLIs oficiais já instalados.
2. Clique em **Conectar** e conclua a autenticação no terminal ou no navegador aberto pelo CLI. Feche o terminal ao terminar. Volte ao Studio e clique em **Verificar**. O Studio mostra o tipo de acesso e os dados que o CLI disponibiliza.
3. Confira a cobrança na conta do provedor. No ChatGPT, verifique saldo de créditos e recarga automática em **Configurações → Uso** ou no Codex em **Usage & Billing**. No Claude, desative os créditos de uso em **Configurações → Uso**. Marque **Usar somente franquia incluída** no Studio após a conferência. O Studio recusa uma execução Codex quando a franquia está indisponível, esgotada ou o provedor informa créditos adicionais disponíveis. [Créditos no ChatGPT](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans) e [créditos de uso no Claude](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans).
4. Em um projeto de teste, abra **Conversas e agentes** e aprove o contrato do Agent Runtime com a forma de cobrança **Assinatura**, o executável oficial e as raízes Git autorizadas. Escolha Task, agente, conta, modo, modelo e esforço quando disponíveis. Os modos atuais são leitura ou edição em worktree para revisão. Use uma fixture descartável para validações que gravam arquivos.
5. No Codex, acompanhe a execução no Studio. A resposta fica disponível em memória, e o histórico guarda a conta, o perfil, a sessão e o resultado. No Claude Code, o Studio abre o terminal oficial para o usuário enviar o contexto preparado e conversar diretamente com o CLI. O Studio acompanha o processo e pode capturar o diff da edição sob supervisão. Fechar o terminal registra sua saída. O resultado da conversa continua no CLI. [Política de integração do Claude Code](https://code.claude.com/docs/en/legal-and-compliance).

Em **Execuções**, escolha **Retomar sessão** para usar a mesma Task, workspace, conta e perfil de autenticação. O Claude Code tenta retomar a conversa se ela tiver sido criada no terminal. Para iniciar outra conversa, use uma nova delegação. Para duas etapas Codex, escolha explicitamente a conta de cada passo. O Studio executa os passos em sequência e interrompe a coordenação quando um passo falha. A abertura do Claude Code é supervisionada individualmente.

## Autenticação e dados

- O Codex usa `CODEX_HOME` por perfil e o armazenamento de credenciais gerenciado pelo próprio CLI. Status, modelos e franquia vêm das chamadas oficiais `account/read`, `model/list` e `account/rateLimits/read` do App Server por stdio. [Autenticação do Codex](https://learn.chatgpt.com/docs/auth) e [Codex App Server](https://learn.chatgpt.com/docs/app-server).
- O Claude Code usa `CLAUDE_CONFIG_DIR` por perfil. O Studio confere o diretório devolvido por `claude auth status` antes de operar no perfil. O plano e a expiração aparecem quando informados. Modelos habilitados e franquias variam pela conta e podem ser consultados no próprio Claude. [CLI Claude Code](https://code.claude.com/docs/en/cli-reference) e [modelos, uso e limites](https://support.claude.com/en/articles/14552983-models-usage-and-limits-in-claude-code).
- O cadastro e o histórico local guardam identificadores opacos. A conferência de identidade usa um código derivado do identificador informado pelo CLI, com chave própria de cada perfil. Uma identidade ausente ou alterada impede usar a conta. Os diretórios dos perfis ficam sob `%LOCALAPPDATA%\LiaStudio\AgentProfiles`, fora dos projetos e de suas exportações. A API das contas só está disponível em loopback. Os tokens ficam sob controle dos CLIs.
- **Desconectar** encerra apenas a autenticação do perfil selecionado. **Reautenticar** encerra a autenticação anterior e inicia um perfil novo. Assim, uma sessão anterior continua no histórico e requer o perfil original para retomar. **Remover** retira o cadastro após desconectar e preserva o histórico. A preferência de conta padrão vale para cada agente.
- As configurações e execuções antigas continuam disponíveis. Registros anteriores à identificação da conta permanecem legados e seus IDs de sessão não são transferidos para perfis cadastrados. O chat de modelo local mantém o fluxo próprio. APIs pagas continuam recusadas pelo contrato.
- Perfis distintos controlam a autenticação. A execução mantém as restrições existentes de workspace, ferramentas e Job Object. Valide somente repositórios e operações confiáveis e aprovados pelo Dev.

## Validação e escopo

Os testes locais usam perfis vazios, adaptadores controlados e um console Windows de teste. A homologação de login, inferência sob assinaturas reais e cobrança requer o proprietário e uma conta com uso adicional desativado. A ampliação de funcionalidades Unreal fica em pausa durante esta entrega. Relatos permanece em R0.

## Prévia Windows da candidata

Abra `dist/previews/86a2343/LiaStudio/LiaStudio.exe` no checkout da candidata e mantenha a pasta do executável inteira. A distribuição local foi gerada do commit `86a2343e45c588a8ad2ce9b4f06a7edb0ed3b353`, com 132 arquivos, 27.050.657 bytes e 16 Skills verificadas do Hub. O SHA-256 de `LiaStudio.exe` é `02906ddd75aa8651c72eca3aca5ea5169f8a12f86b58803253365ed15dbf55d8`.

Abri a janela WebView2 duas vezes no Windows, em armazenamento exclusivo de teste. Pela API em loopback do executável, cadastrei quatro perfis Codex e dois Claude, renomeei e defini uma conta padrão, pausei outra, verifiquei a desconexão e removi um cadastro individual. As preferências foram recuperadas após o reinício, e a API recusou uma alteração com origem externa. Os dois processos e seus listeners foram encerrados, e a fixture de dados foi removida.

Os executáveis reais Codex CLI 0.164.0 e Claude Code 2.1.325 reconheceram seis perfis vazios em diretórios distintos. A regressão de execução com CLIs controlados verificou a seleção de conta, a retomada com identidade vinculada, a recusa com perfil trocado ou franquia indisponível e a separação entre a abertura do terminal Claude e a conversa. A interface foi conferida no Chrome com dados controlados a 440 e 1.280 px. O login e uma conversa nas assinaturas reais seguem pendentes de autorização e validação pelo proprietário.

As partes 7, 8 e 10 de `verify_alpha.py` passaram em chamadas separadas na candidata. A parte 7 também exercitou um console Windows descartável sob o supervisor e verificou que a saída interativa ficou no terminal. Os testes opt-in de engines e provedores reais permaneceram desativados neste gate.
