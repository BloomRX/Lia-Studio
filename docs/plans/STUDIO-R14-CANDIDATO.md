# Lia Studio R14 — candidato de planejamento e playtest

Base `e840f8e638c15e78fd792db095c6f6ec30d764f6`. Handoff do Stitch Design Hub `50c8eb7`, referências `node_3227406528499307514` e `node_12600199572322803217`. Candidato isolado, com aceite visual humano pendente.

- A fase do projeto apresenta o percurso do GDD às evidências. Os links preservam a fase em visualização e usam os registros do projeto.
- Uma tarefa no plano abre o formulário do brief com o vínculo selecionado. A prévia textual usa o endpoint local existente. Revisão e transferência para o Forge continuam manuais.
- A mesma tarefa abre a configuração Godot local com o vínculo selecionado. O executável e o projeto são os que o usuário salvou. Cada início precisa de confirmação.
- A ficha de uma execução encerrada permite vincular evidência, registrar revisão humana e abrir o QA com o contexto da execução. O QA começa em **planejado**. A execução e seu código de saída, a validação automática e os relatos manuais mantêm registros distintos.

## Evidência Windows

Windows com WebView2 `158.0.4370.61`, pywebview `6.2.1`, Python `3.11.0` e Godot `4.7.2` já instalados. O ensaio abriu `desktop.py` em EdgeChromium com projeto sintético e pasta de dados isolada.

| Verificação | Resultado |
| --- | --- |
| Abrir GDD direto da fase, editar, salvar e criar tarefa no plano | PASS Windows real |
| Abrir brief com tarefa preselecionada, conferir prévia local e cadastrar fixture no catálogo após confirmação | PASS Windows real |
| Cancelar a confirmação de execução do Godot sem criar execução no histórico | PASS Windows real |
| Confirmar execução, capturar saída da cena de teste e código zero, mantendo validação como não executada | PASS Windows real |
| Vincular arquivo de evidência, registrar revisão pendente e salvar QA manual no contexto da execução | PASS Windows real |
| Encerrar janela do Studio com código zero | PASS Windows real |
| `python verify_alpha.py --part 8` com `LIA_TEST_GODOT_EXE` apontando para o executável local de console | PASS. 47 testes aprovados e 2 skips. Cenários Godot reais de término, saída e cancelamento aprovados. |
| `python verify_alpha.py --part 10` | PASS. 17 grupos aprovados com um skip em rotas iniciais. O gate `dependency_layers` havia encontrado 2.855 bytes em `CLAUDE.md`, acima do limite de 2.200. Agora o arquivo tem 1.854 bytes e aponta para as regras comuns em `AGENTS.md` e para a documentação canônica. A asserção foi preservada. |
| `node --check app/static/app.js`, `node tests/test_ui.cjs`, `git diff --check` | PASS automatizado |

No Windows de desenvolvimento, o script reproduzível é `J:/Lia/_evidence/studio-r14-candidato/native-r14.mjs`, executado com Node a partir da raiz do candidato. O resultado consolidado, o log e a captura estão na pasta `2026-12-05T06-56-11-265Z` do mesmo diretório. As evidências contêm somente o exemplo e a cena de smoke. O teste cobre o caminho de desenvolvimento do desktop. Empacotamento, importação do brief no Forge, playtest de produção e aceite humano estão pendentes.

## Experimentar no próprio Windows

Execute `./desktop/preview_windows.ps1` na raiz do candidato. O script usa a `.venv` do worktree quando disponível. Para reaproveitar outro ambiente que já tenha as dependências da shell, execute `./desktop/preview_windows.ps1 -PythonExecutable 'C:\caminho\da\.venv\Scripts\python.exe'`.

A prévia usa WebView2 em modo privado e salva projetos e configurações em `%LOCALAPPDATA%\LiaStudioPreview\<id-do-worktree>\projects`. O script exibe o caminho ao abrir. Abrir de novo o mesmo worktree reutiliza os dados da prévia. Comece com o exemplo ou um projeto descartável. Configurar no Studio a pasta de um projeto ou de um Godot existente continua sendo uma escolha explícita.

O atalho local `J:/Lia/_evidence/studio-r14-candidato/Experimentar Lia Studio R14.lnk` já aponta para o candidato e para a venv existente. `preview-window-report.json` registra o PASS no Windows PowerShell 5.1 com WebView2 real, Health API em loopback, diretórios herdados ignorados, zero projetos no perfil inicial e porta fechada após encerrar a janela.
