# Lia Studio pelo terminal

Use PowerShell no checkout da candidata. O Studio sobe sob demanda e serve a API em loopback.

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

A mesma pasta ou descritor recupera o vínculo persistido. Uma pasta ambígua pede o caminho exato do descritor. Os arquivos administrativos ficam em `LIA_PROJECTS_DIR` ou na pasta padrão do Studio. A consulta informa a engine, a instalação verificada quando o adapter a identifica, a raiz e revisão Git e um índice curto de documentos conhecidos. Para ler o texto escolhido, acrescente parâmetros como `?doc=PROJECT_INDEX.md&doc=docs/GDD.md`. Cada resposta inclui os hashes dos arquivos selecionados. Trate o conteúdo como referência do jogo e controle o que será incluído em uma delegação.

`--ensure` usa a porta `8080` ou a definida por `PORT` ou `--port`. A porta precisa pertencer a uma instância compatível com o mesmo armazenamento. Para uma instância já aberta em outra porta, informe essa porta. Para acompanhar a execução do servidor diretamente e encerrá-lo com Ctrl+C, inicie `python run.py`. Mantenha um servidor por armazenamento.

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

Um HTTP 409 traz `blocker.code`, `blocker.category` e `blocker.action`. Depois de resolver, repita a mesma solicitação com o mesmo `request_id`. O registro original permanece consultável. O Studio cria a Task e reutiliza seu módulo operacional. Se já houve execução inicial para esse pedido, devolve o ID em vez de reiniciar o processo. Reutilize o ID de pedido apenas com o mesmo corpo. `title`, o critério opcional `verify` e o hash dos parâmetros ficam no registro administrativo. A instrução bruta segue a política de retenção do runtime.

| Operação | Rota existente |
| --- | --- |
| Acompanhar | `GET $run` |
| Cancelar | `POST $run/cancel` com `{"confirm":true}` |
| Retomar | `POST $project/agent-runs` com `resume_of`, IDs do módulo/Task retornados, agente, modo, instrução, raiz, revisão do contrato e mesma conta/perfil |
| Conferir alterações | `GET $run/diff` |
| Revisão do proprietário | `POST $run/review`, com decisão e confirmação explícita |
| Validar a edição Unreal em fixture | `POST $run/unreal`, com ação `build` e target Editor, ou ação `test` com o filtro e o `build_run_id` associado. Cada operação pede confirmação. |
| Consultar evidência | `GET $project/runs/<id-da-execução-Unreal>` |

O servidor atende um projeto por vez no Agent Runtime. O endpoint de coordenação funciona em loopback e usa as permissões e os perfis locais já existentes. Processos da mesma conta do Windows compartilham a fronteira de confiança da API histórica. O Studio mantém a decisão de aceite no fluxo explícito de revisão, e o resultado da engine fica no histórico da Task.

### Chamadas comparáveis

Em um projeto existente ainda sem operação interna, partindo do mesmo contrato já autorizado, o fluxo anterior exigia vincular o editor, ler contexto separadamente, consultar contas/CLI, criar módulo e Task, consultar a revisão do contrato e solicitar execução. Com o fluxo headless, após localizar o servidor são quatro chamadas para o caminho com contexto e capacidades, uma para vínculo, uma para contexto, uma para capacidades e uma para delegação. Cai de dois cadastros manuais de planejamento para zero. A confirmação do contrato permanece uma etapa do proprietário por escopo autorizado. A consulta de resultado, o aceite do diff e a confirmação da engine continuam etapas próprias quando aplicáveis.
