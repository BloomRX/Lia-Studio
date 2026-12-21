# Coordenação determinística · verificação local

Em 21/12/2026, a bancada executou Python 3.11.0 no Windows restrito, na branch `studio/coord-deterministico`. O HEAD da fase A é `b0ace3fcb62866621772936a1a785f96d2169685`, sobre `78de37e`. A fase B está na árvore de trabalho, sem commit. O SHA do HEAD identifica a base. Os resultados abaixo incluem as alterações locais.

## Reprodução em série

Defina `$distFila` como a raiz da dist AletheFila `68ab9d7`, `$distHub` como a raiz da dist do Hub `f5a9e59`, `$operacao` como a raiz privada da missão e `$temporario` como diretório gravável e privado fora do Git. Não use a fila operacional como argumento de um passe de teste.

```powershell
$env:TEMP = $temporario
$env:TMP = $temporario
$env:ALETHE_QUEUE_PY = Join-Path $distFila 'tools/alethe-queue/queue.py'
$env:COORD_QUEUE_SNAPSHOT = Join-Path $operacao 'fila/queue.json'
$env:DESPACHO_ORIGINAL = Join-Path $operacao 'noite-1214/despachar.py'
$env:HUB_HIGIENE = Join-Path $distHub 'src/lia_agenthub/adapters/higiene.py'
py -3.11 -B -m unittest tests.test_coord tests.test_coord_alethe tests.test_coord_b tests.test_coord_copy tests.test_coord_mutants tests.test_resource_admission
```

O teste de compatibilidade usa a origem somente em `shutil.copyfile`. Cria o arquivo de lock em TEMP e confere igualdade byte a byte da cópia após cada comando. A seleção legada roda em memória, com recuperação e efeitos interceptados. O teste do Hub aplica o diff via `git apply` em uma cópia descartável do arquivo. Os demais casos usam filas novas em TEMP. A integração intercepta Git, sensores e o Agendador, recusa conexões e execução de planos e só permite filhos Python da fixture pelo Job do Alethe. Os pré-requisitos opcionais precisam estar todos presentes para a contagem completa.

| Entrada conferida | SHA-256 |
|---|---|
| AletheFila · queue.py | `e80cca07208b2b4ca16080e0a955075029fc02363b8b72d9e24d66ece9571b1b` |
| Runner · orchestrate.py | `0e9ec62fec92df6f243fd36289a1ac773cf98d80c64c3004432ece3b7a776e05` |
| Cadastro original · despachar.py | `5d9eb5b8e0511fb20ceefd18e32fab44e192dde8e2047f7c881613743077ffb5` |

## Resultados da bancada

A suíte focada executou 49 testes em 23,242 s na repetição final, sem falha ou omissão. A cobertura inclui as três admissões independentes com um bloqueio, liberação de dependente, revogação durante a preparação, queda antes do filho e após o resultado, espera sem inferência, RAM insuficiente com filho real ainda reservado no Job, recuperação conservadora, digest incremental, recusa de gatilho concorrente, sombra com concordância e divergência, troca e reversão simuladas. O controle de higiene foi testado sem encerrar processos reais.

A origem já tinha 815 registros na coleta, acima dos 814 do levantamento. A cópia medida tinha 757 sucessos, 38 falhas, 19 bloqueios e 1 execução. As contagens permaneceram idênticas. O legado e a prévia escolheram zero gates nessa amostra. Isso cobre a compatibilidade e não comprova um ciclo produtivo de sombra.

| Medida histórica na cópia | Valor |
|---|---:|
| Tentativas com desfecho | 804 |
| Falhas de tentativa com despacho | 36 |
| Intervalos conhecidos | 801 |
| Lacunas entre intervalos, em segundos | 541665,16 |
| Tokens observados | 55558246 |
| Cobertura de tokens | 671 / 796 |
| Tentativas por conta P1, P2, P3, P4 | 195, 230, 111, 152 |
| Ocorrências históricas reconhecidas na abertura do cursor | 51 |
| Novidades em duas consultas consecutivas | 0 |
| Decisões de consulta evitadas no ensaio | 2 |
| Chamadas de modelo pela coordenação | 0 |

Os dois registros de falha sem despacho contam no estado da fila. A cobertura inclui tentativas legadas sem recibo como desconhecidas. A comparação reproduzível usa `baseline --apply`, `digest` e `compare` na mesma bancada. As amostras de recursos e a espera entre consultas variam. As duas consultas não produziram recibos novos. O delta de tokens é `null`. A coleta de bancada não mede economia financeira nem uso real posterior.

### Mutantes

A suíte exige uma falha de asserção por mutante e recusa erro inesperado como prova. Todos os 38 mutantes foram detectados com os pré-requisitos acima.

| Grupo | Quantidade | Alterações exercitadas |
|---|---:|---|
| Funções puras | 8 | Marca de worker, bloqueio global, dependência, autorização, RAM, cursor, tokens desconhecidos e janela faltante |
| Fila da fase A | 7 | Chave repetida, revogação, negação, nova leitura da política, notificação repetida, lançamento ocioso e inferência no relatório |
| Fase B | 21 | Parser oficial, carimbo, validade, consulta do Agendador, definição e verificação XML, instâncias, lease, divergência, ativação, criação sem sobrescrever, ciclos, reconciliação, baseline, gate legado, ociosidade, comparação, filtro e entrada do vigia, modo de cadastro e exportação RPC |
| Proposta para o Hub | 2 | Omissão de lease de plano e desvio da consulta de uso antes de encerrar |

## Verificador do Studio e pendências

Use `py -3.11 -B verify_alpha.py --part N`, uma parte por chamada, aguardando a saída antes da próxima. O verificador usa o ambiente isolado P05.

- **Parte 1 pendente.** Na primeira execução, G8 recusou três leituras de ambiente. O inventário passou a classificar as chaves do processo da CLI e a marca de worker passou a ser constante conferida com o runner. A repetição isolada abaixo e os 34 testes do bloco de propriedade passaram. Na segunda execução integral, `BarrierTests.test_b20_policy_and_accounts` excedeu o limite original de 180 s em `tests/p05/test_locks.py`. O bloco de 21 testes de travas havia passado na primeira rodada. Não houve alteração de prazo nem aprovação por combinação de rodadas.
- Partes 2, 3, 4, 5 e 6 concluídas com 30, 19, 9, 7 e 11 testes, respectivamente. Omissões do harness de 4, 1, 0, 1 e 0.
- Partes 7 e 8 não executadas nesta bancada. Incluem perfis nativos AppContainer no Windows e commits em repositórios de fixture, respectivamente.
- Parte 9 concluída com 59 testes e 2 omissões.
- Na primeira execução da parte 10, o verificador acusou cinco suítes de coordenação sem registro e recusou o caminho indireto do Node. A repetição passou com as suítes registradas e o diretório real do mesmo executável no início do PATH somente no processo de teste. A parte 10 isolada omitiu 31 casos opt-in da coordenação e um de rotas. A execução separada dos 49 testes acima inclui os casos opt-in.
- `git diff --check`, análise sintática dos adaptadores Python e inspeção dos caminhos públicos passaram. O sandbox recusou a inicialização de Bash e Dash em `CreateFileMapping` com erro Win32 5. A sintaxe dos dois scripts de shell e sua execução permanecem para a bancada externa.

```powershell
py -3.11 -B -c "import sys,verify_alpha as v; sys.exit(not v.check('G8', [sys.executable,'tests/p05/test_runtime_owner.py','Unit.test_g8_launch_inventory']))"
$nodeDir = py -3.11 -B -c "from pathlib import Path; import shutil; print(Path(shutil.which('node')).resolve().parent)"
$anterior = $env:PATH
try {
    $env:PATH = "$nodeDir;$anterior"
    py -3.11 -B verify_alpha.py --part 10
} finally {
    $env:PATH = $anterior
}
```

No Git Bash do operador, confira os scripts antes da substituição.

```bash
bash -n docs/adaptadores/tick.sh
bash -n docs/adaptadores/vigia-fila.sh
```

**HOMOLOGAÇÃO NO WINDOWS REAL e uso efetivo pendentes.** O coordenador deve executar os gates completos no código integrado, inclusive `test_queue.py` da dist e as dez partes do Studio em série, validar Git e locks entre processos, drenagem e retomada, conferir a sombra com gates reais, obter a decisão do dono e só então trocar os gatilhos e os adaptadores. Comprovar 24 horas de decisões guiadas pelo digest com o ledger e o comparativo. Nenhum agendamento foi alterado, nenhuma migração foi ativada e a proposta para o Hub aguarda revisão no repositório de destino. Consulte o [procedimento de operação e rollback](COORDENACAO-DETERMINISTICA.md).

## Revisão independente

A revisão independente (candidato `53ad1be`) aplicou 34 mutantes direcionados; 15 sobreviveram à suíte original. Os testes permanentes estão em `tests/test_coord_review.py`.

- Mortos agora (31 de 34): tentativas esgotadas no grafo e no digest, reserva como último recurso, direção do backoff, lacuna na sombra, ativar após a sequência da fila mudar, marcador do lease, divergência de `heavy_lock`, `mapping != initial_labels` entre plano e partida, validade `observed <= end <= now` em `generate`, `-I -B` no argv do gate e a guarda de worker em `execute` (sem variável opt-in).
- Sobreviventes equivalentes ou de baixo risco (3), sem teste por decisão:
  - `ledger.record` sem `os.fsync`: durabilidade só é observável com queda real do sistema; o conteúdo gravado é o mesmo.
  - `resources.decision` sem `commit_mib` na validação: a ausência vira `TypeError` adiante, nunca uma admissão; o efeito observável é idêntico.
  - `_tick.revalidate` sem `authorized is not True`: o plano já exclui tarefas não autorizadas e o `queue_lock` impede alteração entre plano e partida; a checagem é defesa em profundidade e o comportamento externo está coberto por `test_x8`.


