# Conversa e entregas no Lia Studio

1. Abra a janela do Studio. Crie uma pasta nova pelo seletor ou abra a raiz de um projeto Git local. O Studio inicia o histórico apenas na pasta nova. Um vínculo Git comum não habilita operações de engine.
2. No Chat, escolha uma conta existente ou entre pelo cliente oficial. A descoberta consulta apenas metadados da pasta. A primeira confirmação autoriza a consulta de status pelo cliente oficial, que pode criar ou atualizar arquivos no perfil. A segunda autoriza a conferência final e o vínculo da identidade com uso exclusivo da assinatura. Remover o vínculo preserva a conta externa. Se a pasta mudou, use **Remover vínculo e localizar novamente**. Perfis com redirecionamentos no primeiro nível ficam indisponíveis até a correção pelo responsável.
3. Escolha os papéis em **Contas e agentes**. A conversa usa `chat`. Para tarefas, o Principal usa `coordinator` e a execução usa o primeiro Codex disponível em `executors`. Claude por assinatura exige terminal interativo. Não há troca automática de cobrança. O modelo local é opcional.
4. A primeira leitura pode pedir autorização. Confira objetivo, arquivos, conta e verificação no plano. **Ajustar** devolve o pedido ao editor. **Autorizar e iniciar** usa a política do projeto e pede uma confirmação se o escopo precisar crescer. A autorização vale para pedidos seguintes no mesmo escopo.
5. O Chat mostra o título e os botões quando chegam o plano, a revisão ou um bloqueio. Você pode continuar digitando. Se rolar para ler mensagens anteriores, volte ao fim da conversa para acompanhar as próximas mudanças.
6. Use **Cancelar tarefa** durante a confirmação, na fila ou durante a execução. Aguarde **Cancelada**. O Studio pede ao supervisor que encerre a árvore de processos da execução. Uma tarefa pode terminar antes do cancelamento. Se ficar **Bloqueada**, confira a causa e o histórico. Nos estados **Cancelada** e **Bloqueada**, use **Rever pedido** para editar a mensagem ou **Tentar de novo** para preservar a tentativa anterior e recomeçar pela leitura. O Studio pede um novo plano para tarefas e solicita confirmação se a autorização vigente não cobrir a operação.
7. Confira o relato, os arquivos e **Ver alterações (diff)**. **Aceitar entrega** confirma a revisão técnica e grava a entrega na branch da tarefa. A branch do projeto continua intacta.
8. Para integrar, salve os arquivos abertos no editor. Confira o destino, os arquivos e o resumo no cartão. Use **Aplicar ao projeto** e confira a raiz Git, a branch local, a base e o SHA completo da entrega na confirmação nativa. A ação exige a janela do Studio e vale só para esse projeto e essa revisão. O agente e o coordenador não podem acionar esse botão. O Studio não publica nem atualiza referências remotas.

## Aplicação local e recuperação

O Studio aceita apenas avanço direto da branch local (`fast-forward`). Antes da confirmação e novamente ao aplicá-la, confere o vínculo Git, a tarefa, o aceite, o diff, o commit e o estado do projeto. Uma mudança de branch ou de base, uma operação Git pendente, arquivos modificados, preparados ou novos impedem a aplicação. Arquivos ignorados também impedem a operação se ocuparem um destino novo. Guarde suas mudanças no Git ou peça outro plano sobre a base atual. O Studio não consegue detectar texto que existe apenas na memória de outro editor.

Durante a conferência, o Studio atualiza os metadados do índice Git quando o conteúdo permanece igual. Essa etapa não prepara mudanças para commit. A conferência recusa submódulos preenchidos ou inacessíveis no projeto ou no worktree da tarefa para evitar a execução de filtros locais do submódulo.

O Studio registra a operação preparada, atualiza o índice e os arquivos com o Git sem hooks e avança a referência local atomicamente, exigindo o SHA anterior. Ao final, reconcilia a entrega com o histórico do projeto. Se a janela fechar durante a operação, reabra o Chat e use **Retomar aplicação**. Se a branch já avançou, o Studio confere e registra o resultado sem reaplicar. Se faltar uma escrita, confira a nova prévia antes de confirmar. Se os arquivos divergirem ou houver uma trava do Git, preserve o trabalho e confira o estado do repositório antes de continuar. O Studio não executa limpeza forçada.

## Janela e confirmação

A sessão HttpOnly é exclusiva da instância. A janela usa `GET /api/setup` e `GET/PUT /api/preferences/roles`. O Bearer do terminal é independente. Na primeira abertura sem verificador, o desktop grava v2 e descarta o segredo. Uma marca vazia identifica a geração automática. A rotação substitui a geração e torna a marca antiga inativa. O Studio preserva verificadores anteriores, inclusive v3 de teste. Para voltar a 673f111 com v3, use `--reset-owner` na versão nova antes da volta. A raiz padrão também precisa ser compatível. O cadastro de contas com vínculos externos continua em v3 até a remoção do último vínculo.

Para adotar, envie `{ref,name}` a `POST /api/setup/accounts/adopt`. Confirme a prévia `inspect_account` e repita o pedido com seu `consent_id`. Confira a identidade na prévia `adopt_account` e repita com o novo `consent_id`. Repetir o corpo inicial só cria outra prévia. Para o Chat, use a prévia em `pending`.

Em cada etapa, envie apenas `{action,subject_digest}` a `POST /api/consents` e consulte `GET /api/consents/<id>`. Aguarde `approved` antes de aplicar. No Chat, confirme com `{action:"confirm",id,subject_digest,consent_id}`. A confirmação vale uma vez por até 90 segundos desde a prévia. Após recusa, expiração ou reinício, solicite outra. Uma confirmação já aberta no Windows impede outra simultânea.

Ao abandonar o pedido, a janela envia `{action:"cancel",subject_digest}` à mesma rota. O cancelamento da tarefa, o descarte do cartão, a substituição da prévia e o fechamento da sessão também revogam a confirmação correspondente. Cancelamento e expiração negam a operação e descartam respostas tardias.

### Quando a Segurança do Windows fica aberta

O Studio nega a operação assim que a confirmação é revogada. A thread responsável pelo pedido chama `IAsyncInfo.Cancel` uma vez se a operação ainda estiver pendente. Ela consulta o estado uma vez após o cancelamento e só chama `Close` em estado terminal. Na máquina de homologação, o executável `4248673` recebeu `S_OK` de `Cancel` e de `Close`, com estado `Canceled`, e a janela continuou aberta. O Windows controla essa janela.

Ao fechar o Studio, se o pedido continuar visível, o aviso deve aparecer em até um segundo.

> Cancele o pedido "Segurança do Windows" que ficou aberto. A operação já foi negada.

Cancele o pedido no Windows e o Studio terminará de fechar sozinho. **Fechar assim mesmo** encerra o Studio e pode deixar o pedido na tela. Ao cancelar uma tarefa ou deixar a confirmação expirar, a mesma orientação aparece uma vez no cartão do Chat se o pedido ainda estiver visível.

O Studio observa apenas janelas novas na sessão em relação ao início do pedido. Não clica, envia mensagens nem encerra o `CredentialUIBroker`. Um desktop seguro pode impedir a observação e outra aplicação pode abrir um pedido no mesmo intervalo. A decisão de negar independe dessa observação.

### Conferência da operação

Os campos entre « » são dados. Confira o projeto, cliente, cobrança, orçamento, duração, modelo, conta, paralelismo, operações de engine e cada caminho de escrita. O Windows recebe os dados do contrato calculado pelo servidor. As instruções e justificativas do modelo ficam fora do diálogo. Ao autorizar uma edição, aceitar ou aplicar pelo Chat, role a confirmação nativa para conferir a lista completa. O resumo mostra a quantidade, a pasta comum (`.` indica a raiz Git) e o SHA-256 dos caminhos na ordem exibida, cada um codificado em UTF-8 e terminado por um byte zero.

No servidor desktop, só o proprietário pode aceitar uma edição, inclusive o aceite técnico de uma tarefa com política vigente. A janela exige confirmação nativa vinculada ao diff. O terminal usa o Bearer do proprietário. A identidade da conta executora, o papel de Principal, a concessão e o ID de aprovação não autenticam o proprietário. No modo coordenador headless, o coordenador local de confiança continua podendo concluir a revisão técnica no escopo concedido. O aceite administrativo continua reservado ao proprietário.

O Windows Hello verifica presença. Depois, a janela exibe a operação completa em um diálogo com recusa por padrão. Na ausência de dispositivo, configuração ou habilitação por política, a janela usa apenas o diálogo. Recusa, cancelamento, bloqueio por tentativas e erro de verificação encerram o pedido. A redefinição do proprietário sempre exige Hello. O diálogo não comprova biometria. Processos do mesmo usuário Windows podem manipular arquivos ou janelas. A reserva do perfil impede a troca da pasta no Windows enquanto a operação está ativa e coordena instâncias do Studio. Clientes externos ainda podem alterar arquivos no perfil.

## Identidade do pacote

`desktop/build_windows.ps1` grava o SHA completo e o estado `clean` ou `dirty` na versão do produto do executável e no código de inicialização do pacote. O estado considera também arquivos novos visíveis ao Git. A janela e o servidor expõem `revision` e `revision_dirty` em `GET /api/health`. O pacote usa o registro da compilação mesmo sem Git instalado. Na execução pelos fontes, a consulta reflete o início do servidor e considera alterações rastreadas.

## Verificação focada

Na raiz, em Windows sem elevação e com TEMP fora da árvore dos fontes, execute `python -B tests/p05/test_conversation_flow.py`. A bancada usa perfil descartável, CLI falsa, confirmação nativa simulada e dois processos do servidor. As suítes complementares são `desktop_flow`, `conversation_tasks` e `project_chat` em `verify_alpha.py`.

Com o Python 3.11 da shell, execute separadamente `python -B tests/test_homologa_janela.py` e `node tests/test_project_chat.cjs`. Para a janela real, o coordenador usa `python -B tools/homologa_janela.py --saida <pasta-externa-exclusiva>`. A bancada verifica a visibilidade antes do clique, cancelamento, recusa com base divergente, avanço local e persistência ao reabrir. Confira a etapa, a última ação e a causa sanitizada em `resultado.json` e no JSON da fase. As capturas e os relatórios ficam fora do Git.

Com `--exe <LiaStudio.exe>`, a bancada confere a tela inicial, expande **Usar conta existente** e verifica se o cartão da conta de teste está visível e habilitado. Salva `pacote-gate.png` antes de selecionar a conta, fecha somente o Studio iniciado e verifica a saída e os descendentes do Job. O resultado é `GATE_HUMANO` (código 3) com o motivo em `pacote/resultado.json`. O pedido real fica pendente de validação humana.

Somente com `--exe <LiaStudio.exe> --com-pedido-real` a bancada aciona o cartão. Nesse ensaio, o coordenador tem até 60 segundos para fechar o Studio com o pedido visível, conferir o aviso e cancelar o pedido no Windows. Confira o fechamento automático sem segundo clique. Em outro ensaio, escolha **Fechar assim mesmo** e cancele manualmente o pedido que restar. A bancada não confirma nada pela pessoa. O resultado continua em `GATE_HUMANO` até a avaliação do coordenador.
