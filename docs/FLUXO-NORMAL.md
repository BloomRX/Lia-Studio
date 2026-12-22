# Conversa e entregas no Lia Studio

1. Abra a janela do Studio. Crie uma pasta nova pelo seletor ou abra a raiz de um projeto Git local. O Studio inicia o histórico apenas na pasta nova. Um vínculo Git comum não habilita operações de engine.
2. No Chat, escolha uma conta existente ou entre pelo cliente oficial. A descoberta consulta apenas metadados da pasta. A primeira confirmação autoriza a consulta de status pelo cliente oficial, que pode criar ou atualizar arquivos no perfil. A segunda autoriza a conferência final e o vínculo da identidade com uso exclusivo da assinatura. Remover o vínculo preserva a conta externa. Se a pasta mudou, use **Remover vínculo e localizar novamente**. Perfis com redirecionamentos no primeiro nível ficam indisponíveis até a correção pelo responsável.
3. Escolha os papéis em **Contas e agentes**. A conversa usa `chat`. Para tarefas, o Principal usa `coordinator` e a execução usa o primeiro Codex disponível em `executors`. Claude por assinatura exige terminal interativo. Não há troca automática de cobrança. O modelo local é opcional.
4. A primeira leitura pode pedir autorização. Confira objetivo, arquivos, conta e verificação no plano. **Ajustar** devolve o pedido ao editor. **Autorizar e iniciar** usa a política do projeto e pede uma confirmação se o escopo precisar crescer. A autorização vale para pedidos seguintes no mesmo escopo.
5. Acompanhe a execução no Chat. Confira os arquivos e o diff antes de aceitar. O aceite confirma a revisão técnica e grava a entrega na branch da tarefa. Integrar ao projeto e publicar são ações separadas. O histórico, o plano e a entrega permanecem após reiniciar.

## Janela e confirmação

A sessão HttpOnly é exclusiva da instância. A janela usa `GET /api/setup` e `GET/PUT /api/preferences/roles`. O Bearer do terminal é independente. Na primeira abertura sem verificador, o desktop grava v2 e descarta o segredo. Uma marca vazia identifica a geração automática. A rotação substitui a geração e torna a marca antiga inativa. O Studio preserva verificadores anteriores, inclusive v3 de teste. Para voltar a 673f111 com v3, use `--reset-owner` na versão nova antes da volta. A raiz padrão também precisa ser compatível. O cadastro de contas com vínculos externos continua em v3 até a remoção do último vínculo.

Para adotar, envie `{ref,name}` a `POST /api/setup/accounts/adopt`. Confirme a prévia `inspect_account` e repita o pedido com seu `consent_id`. Confira a identidade na prévia `adopt_account` e repita com o novo `consent_id`. Repetir o corpo inicial só cria outra prévia. Para o Chat, use a prévia em `pending`.

Em cada etapa, envie apenas `{action,subject_digest}` a `POST /api/consents` e consulte `GET /api/consents/<id>`. Aguarde `approved` antes de aplicar. No Chat, confirme com `{action:"confirm",id,subject_digest,consent_id}`. A confirmação vale uma vez por até 90 segundos desde a prévia. Após recusa, expiração ou reinício, solicite outra. Uma confirmação já aberta no Windows impede outra simultânea.

Os campos entre « » são dados. Confira o projeto, cliente, cobrança, orçamento, duração, modelo, conta, paralelismo, operações de engine e cada caminho de escrita. O Windows recebe os dados do contrato calculado pelo servidor. As instruções e justificativas do modelo ficam fora do diálogo. A confirmação preserva os valores originais no cálculo do resumo. Se não couber todo o escopo, reduza o pedido.

No servidor desktop, só o proprietário pode aceitar uma edição, inclusive o aceite técnico de uma tarefa com política vigente. A janela exige confirmação nativa vinculada ao diff. O terminal usa o Bearer do proprietário. A identidade da conta executora, o papel de Principal, a concessão e o ID de aprovação não autenticam o proprietário. No modo coordenador headless, o coordenador local de confiança continua podendo concluir a revisão técnica no escopo concedido. O aceite administrativo continua reservado ao proprietário.

O Windows Hello verifica presença. Depois, a janela exibe a operação completa em um diálogo com recusa por padrão. Na ausência de dispositivo, configuração ou habilitação por política, a janela usa apenas o diálogo. Recusa, cancelamento, bloqueio por tentativas e erro de verificação encerram o pedido. A redefinição do proprietário sempre exige Hello. O diálogo não comprova biometria. Processos do mesmo usuário Windows podem manipular arquivos ou janelas. A reserva do perfil impede a troca da pasta no Windows enquanto a operação está ativa e coordena instâncias do Studio. Clientes externos ainda podem alterar arquivos no perfil.

## Identidade do pacote

`desktop/build_windows.ps1` grava o SHA completo e o estado `clean` ou `dirty` na versão do produto do executável e no código de inicialização do pacote. O estado considera também arquivos novos visíveis ao Git. A janela e o servidor expõem `revision` e `revision_dirty` em `GET /api/health`. O pacote usa o registro da compilação mesmo sem Git instalado. Na execução pelos fontes, a consulta reflete o início do servidor e considera alterações rastreadas.

## Verificação focada

Na raiz, em Windows sem elevação e com TEMP fora da árvore dos fontes, execute `python -B tests/p05/test_conversation_flow.py`. A bancada usa perfil descartável, CLI falsa, confirmação nativa simulada e dois processos do servidor. As suítes complementares são `desktop_flow`, `conversation_tasks` e `project_chat` em `verify_alpha.py`.
