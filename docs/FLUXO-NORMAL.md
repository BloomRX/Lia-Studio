# Conversa e entregas no Lia Studio

1. Abra a janela do Studio. Crie uma pasta nova pelo seletor ou abra a raiz de um projeto Git local. O Studio inicia o histórico apenas na pasta nova. Um vínculo Git comum não habilita operações de engine.
2. No Chat, escolha uma conta existente ou entre pelo cliente oficial. A descoberta mostra rótulos e ocupação. Só a seleção consulta o status. A confirmação vincula a identidade e o uso exclusivo da assinatura. O perfil fica no lugar e remover o vínculo preserva a conta externa.
3. Escolha os papéis em **Contas e agentes**. A conversa usa `chat`. Para tarefas, o Principal usa `coordinator` e a execução usa o primeiro Codex disponível em `executors`. Claude por assinatura exige terminal interativo. Não há troca automática de cobrança. O modelo local é opcional.
4. A primeira leitura pode pedir autorização. Confira objetivo, arquivos, conta e verificação no plano. **Ajustar** devolve o pedido ao editor. **Autorizar e iniciar** usa a política do projeto e pede uma confirmação se o escopo precisar crescer. A autorização vale para pedidos seguintes no mesmo escopo.
5. Acompanhe a execução no Chat. Confira os arquivos e o diff antes de aceitar. O aceite confirma a revisão técnica e grava a entrega na branch da tarefa. Integrar ao projeto e publicar são ações separadas. O histórico, o plano e a entrega permanecem após reiniciar.

## Janela e confirmação

A sessão HttpOnly é exclusiva da instância. A janela usa `GET /api/setup` e `GET/PUT /api/preferences/roles`. O Bearer do terminal é independente. Um verificador anterior permanece válido.

Para adotar, envie `{ref,name}` a `POST /api/setup/accounts/adopt`. Para o Chat, use a prévia em `pending`. Envie somente `{action,subject_digest}` a `POST /api/consents` e consulte `GET /api/consents/<id>`. Após `approved`, repita a adoção com `consent_id` no corpo ou confirme o cartão com `{action:"confirm",id,subject_digest,consent_id}`. Cada confirmação é revalidada e consumida uma vez. A prévia vence em 90 segundos. Após recusa, expiração ou reinício, solicite outra.

Somente a janela abre o Windows Hello ou, se indisponível, o diálogo modal. O diálogo não comprova biometria. Processos do mesmo usuário Windows podem manipular arquivos ou janelas. A reserva do perfil coordena instâncias do Studio e não controla clientes abertos por fora.

## Verificação focada

Na raiz, em Windows sem elevação e com TEMP fora da árvore dos fontes, execute `python -B tests/p05/test_conversation_flow.py`. A bancada usa perfil descartável, CLI falsa, confirmação nativa simulada e dois processos do servidor. As suítes complementares são `desktop_flow`, `conversation_tasks` e `project_chat` em `verify_alpha.py`.
