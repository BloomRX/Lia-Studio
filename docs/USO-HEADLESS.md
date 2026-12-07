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
