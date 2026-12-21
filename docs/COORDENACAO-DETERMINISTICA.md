# Coordenação determinística no Lia Studio

## Fases A e B

`python -B -m app.lia.coord` executa um passe local em Python 3.11. A fila privada do Alethe é a fonte de tarefas, tentativas e resultados. A única operação que inicia trabalho é `admit --apply`, limitada a um gate Python local já autorizado. Planos de agentes aparecem como propostas de alocação. O Agent Runtime permanece desligado.

| Componente existente | Reutilizado como | Delta |
|---|---|---|
| AletheFila `68ab9d7` · `queue.py`, `README.md`, `test_queue.py` | `queue_lock`, `Queue`, `tick`, `block/unblock`, histórico de `queue.json` e reconstrução de `events.jsonl` | Seleção sob a mesma trava, grafo, chave idempotente no evento de despacho e testes com fila temporária |
| Alethe · `dispatch_gate`, `recover`, `studio_gate.py` | Allowlist, hashes de controles, slot pesado, Job Object, recibos, recuperação pelo operador e verificação serial do Studio | Revalidação da política e da autoridade antes do filho. A execução de `studio_gate.py` permanece pendente no Windows do operador |
| Alethe · `accounts.json`, `COSTS`, `assess_quota`, `quota_backoff`, `quota_before/after` | Identidade de P1–P4, custos small/medium/large, margem em ambas as janelas e percentuais históricos | Cache gerado sob demanda, validade, revogação, ausência explícita e reserva separada |
| Studio · `resource_admission.py`, `agent_budget.py` | `status()` para RAM e CPU, reservas do processo e `totals()` sobre recibos | Commit, disco, processos, piso de RAM e cobertura dos valores observados |
| Studio · `kernel.py`, `headless.py`, `headless_request_cli.py`, `agent_runtime.py` | Contratos de admissão, identidade do pedido, escopo, autoridade vigente e uma execução por conta | Preserva os contratos descritos em [Uso headless](USO-HEADLESS.md) e [Orquestração](AI-EXECUTION-ORCHESTRATION.md). Nenhuma chamada HTTP, concessão ou aceite pelo adaptador |
| Agent Hub · recibos, envelope e higiene | Identidade estável, projeção sem duplicação, ausência explícita e coleta local em um passe | Hashes por sinal e contadores agregados. Sem instalar o Hub ou habilitar limpeza |
| LR-STUDIO-012 · Mr. Mak | Fronteira entre decisão e trabalho operacional | Digest de falha, bloqueio humano, conflito, revisão pronta e ociosidade com causa |
| Operação · `tick.sh`, `vigia-fila.sh`, `despachar.py`, `perfis_locais.py` | IDs, dependências, cadastro com autorização e perfis dedicados | [Adaptadores candidatos](adaptadores/) para homologação |
| Operação · `franquia-real.py`, `inventario-ambiente.py` | Duas janelas de franquia e princípio de observação local | Entrada por cache e métricas do SO. Nenhuma consulta periódica por processo de IA |

Referências locais do Hub para [#19](https://github.com/BloomRX/Lia-AgentHub/pull/19) e [#21](https://github.com/BloomRX/Lia-AgentHub/pull/21) incluem `9553a42`, `4d7b8fe` (recibo de contexto), `66bbb8e` (envelope) e `23ecb64` (higiene). A integração usa os contratos, sem copiar árvores ou presumir aceite remoto.

## Operação local

Use a distribuição conferida do AletheFila. Informe o caminho de `tools/alethe-queue/queue.py` em `ALETHE_QUEUE_PY` ou `--queue-py`. O adaptador verifica o SHA-256 da fila e do runner antes da importação. A fila deve ter sido inicializada pela CLI original. Use diretórios locais privados fora do Git, com controles e política sob custódia do operador.

No PowerShell, `$fila` identifica a fila privada, `$politica` o JSON do operador e `$gates` o caminho absoluto da allowlist fora da fila.

```powershell
$opcoes = @('--dir', $fila, '--policy', $politica, '--gate-allowlist', $gates)
python -B -m app.lia.coord plan @opcoes
python -B -m app.lia.coord admit @opcoes --dry-run
python -B -m app.lia.coord digest @opcoes --dry-run
python -B -m app.lia.coord report --dir $fila --format markdown
python -B -m app.lia.coord report --dir $fila
python -B -m app.lia.coord ledger --dir $fila
```

- `plan` e `admit` sem `--apply` são prévias. `available` lista os IDs liberados no grafo e autorizados, `dispatch` mostra a seleção local, `proposals` as alocações simuladas de planos e `waiting` os impedimentos. A reserva de um plano simulado jamais tem precedência sobre um gate.
- `admit --apply` exige Windows, operador fora de worker, política, allowlist e lease ativo. Código 0 da CLI indica que o passe terminou. Confira o resultado do gate em `report`. Erro de acesso ou validação da entrada retorna 2.
- `digest` consome as novidades e registra só as impressões digitais em `coord-digest.json`. Use `--dry-run` para inspecionar sem avançar. Mantenha as mesmas fontes de política e allowlist entre consultas. O hash cobre os itens entregues. Uma lista vazia dispensa contato com o coordenador.
- `report` usa histórico e última medição, inclusive para tarefas legadas. JSON é o padrão. `ledger` devolve a última linha confirmada ou `null`.

### Política privada v1

Exemplo de autorização. Retire os antigos campos manuais `observed_at`, `5h` e `week` de cada perfil antes de migrar. A política recusa esses campos. Uma conta sem leitura válida fica indisponível.

```json
{
  "version": 1,
  "limits": {
    "ram_mib": 3072, "commit_mib": 3072, "disk_mib": 3072,
    "cpu_percent": 95, "margin_mib": 1024, "quota_ttl_seconds": 600
  },
  "deny": ["P4"],
  "profiles": {
    "P1": {
      "allowed": true, "revoked": false, "billing": "subscription", "credits": false
    }
  },
  "tasks": {
    "validar": {"key": "validar-v1", "gate": "verificar", "review": true},
    "plano": {"profiles": ["P1", "P2"]}
  }
}
```

Use IDs opacos de até 64 caracteres compatíveis com o Alethe. Cada entrada de `tasks` referencia uma tarefa existente. A chave padrão é o ID. O campo `gate` vincula o ID ao gate auditado da allowlist. Um gate sem `profiles` é puramente local. Se houver lista de perfis, o gate exige capacidade e autorização de uma das contas, sem receber credenciais ou acesso a uma sessão pelo adaptador.

O Alethe mapeia P1–P4 em `accounts.json`. Para habilitar a reserva, declare `reserve_home` absoluto e distinto, perfil `reserva` com os mesmos requisitos e candidatura na tarefa. A reserva concorre depois das candidatas principais. Para planos, a seleção respeita também os perfis originais da fila. Uma conta em uso, revogada, em `deny`, sem permissão, com créditos ou cobrança incompatível fica de fora. Só concorrem observações válidas nas duas janelas, com saldo acima do custo e da reserva do Alethe. Uma renovação vencida exige nova observação.

A admissão reserva pelo menos 3 GiB de RAM após a margem de partida. `GlobalMemoryStatusEx` e `GetSystemTimes` vêm do Studio. `GetPerformanceInfo` informa compromisso disponível e contagem de processos, sem ler argumentos. `max_processes` é um teto opcional. O disco medido é o da fila e o Alethe verifica os volumes do gate. Sob pressão moderada a decisão `reduzir` limita a uma nova seleção. Sem margem ou sinal necessário, `segurar` preserva as execuções em curso.

### Autorização e retomada

Cadastre dependências e autorizações pela CLI do Alethe. Para gates, o operador usa `add-gate ID --gate NOME --authorized` somente após auditar a definição. A Fase A aceita o próprio Python com `-I -B`, seguido do caminho absoluto do script local `.py` coberto pelo hash da allowlist e seus argumentos fixos. Mantenha timeout, diretório de trabalho e arquivos de controle explícitos. O script roda sob a conta e o ambiente do operador. Use um ambiente sem segredos e apenas controles confiáveis, sem rede, inferência ou efeitos externos. O Job limita a vida dos processos e não isola código hostil.

O passe usa `Queue.tick(gates_only=True)` sem allowlist para reconciliar reservas. A subclasse preserva os planos ativos para seu supervisor original, evitando ler sessões. Em seguida, `dispatch_gate` recebe somente a seleção aprovada. O Alethe revalida a definição e os arquivos, mantém o lock pesado e registra o evento antes de iniciar o filho. O Studio revalida política, perfil e recursos. A chave fica no mesmo evento, junto do rótulo da conta quando aplicável.

- Apenas `authorized` booleano verdadeiro admite trabalho. `block` e `unblock` pertencem à fila. Um bloqueio propaga-se pela dependência e deixa livres as demais tarefas. Sucesso libera dependentes no próximo passe, salvo `review` pendente ou `conflict` explícito.
- `review: true` sinaliza revisão após sucesso. A revisão e sua baixa cabem ao responsável. `superseded_by` marca tarefa superada e denuncia referências antigas. Ciclo, ID ausente e dependência superada exigem correção explícita.
- Um despacho registrado consome a chave mesmo após reinício. Se o resultado ficar incerto, preserve a reserva e use a recuperação documentada do Alethe. Uma nova execução intencional exige novo cadastro autorizado e nova chave. O ledger não decide se um processo já iniciou.
- O adaptador não concede autoridade headless, não faz merge, publicação nem ações externas e não aprova decisões artísticas. O `tick` original executado à parte não consulta esta política. Não alterne despachantes na mesma fila.

### E1 · Gerar a franquia sob demanda

Na raiz do Studio, com Python 3.11 base, use `py -3.11 -B -m app.lia.coord quota @opcoes --apply`. O arquivo derivado `coord-quota.json` recebe apenas chaves opacas de perfil, origem, carimbos e janelas. Sem `--apply` o comando mostra a cobertura. O passe consome esse arquivo e a autorização vigente. Não há leitura de sessões nem processo periódico de IA.

O gerador usa o último `quota_after` do histórico para cada perfil do mapa. Usa o início da tentativa como limite conservador da idade da observação. Para aproveitar uma resposta mais recente do coletor oficial, acrescente `--telemetry $exportacao`. A exportação privada é um objeto por rótulo com `profile` igual a `"codex-" + api.profile_key(home)[:16]`, `observed_at` ISO com fuso na hora da coleta e `result` contendo os limites de `account/rateLimits/read`. O parser do Studio verifica créditos e percentuais. O texto resumido do coletor antigo perde informações e não deve ser transcrito. Ausência, leitura parcial, vencimento, renovação, conflito de perfil ou timestamp futuro impedem o uso daquela leitura. A validade termina no primeiro reset ou no TTL, o que chegar primeiro.

### E2 · Sombra e troca de autoridade

Somente o operador autorizado faz a troca. Rode os comandos da seção primeiro em bancada isolada com agendador simulado. Nunca aponte o Agendador do host para uma cópia de produção. No host real, reserve uma janela sem tick manual ou outro cadastro durante a troca. Mantenha o agendamento de planos intacto.

1. Audite as tarefas e os controles. Além do formato isolado da fase A, duas formas legadas admitem aprovação explícita por tarefa. Defina `legacy_digest` com o SHA-256 integral de `api.gate_digest(gate)` conferido pelo operador, igual ao registrado pela fila. São aceitos `python.exe -B studio_gate.py DIRETORIO` com script absoluto e controle de `verify_alpha.py`, ou `python.exe -B -m unittest discover -s DIRETORIO -p test_queue.py` restrito à distribuição fixada com os dois controles. Audite também o Python e o ambiente desses gates sem `-I`.
2. Rode `shadow --apply` antes do primeiro ciclo e depois de cada execução concluída de `Lia-Alethe-Gates`. O passe guarda a previsão e a sequência. A próxima consulta compara os eventos de gate posteriores com essa previsão. O contador do Agendador impede contabilizar duas vezes a mesma execução. O legado não identifica o autor no evento. Atribuição requer desativar outros chamadores de gates durante a medição. A fila antiga pode realizar vários gates no mesmo tick. O passe limita um por vez e registra qualquer diferença.
3. Examine `details` no ledger. Exija N ciclos, ao menos um despacho concordante, nenhuma divergência e configuração idêntica. Após investigar uma diferença, reinicie a série com `shadow --apply --reset-shadow`. O histórico permanece. O exemplo usa três ciclos.
4. Após autorização do dono, desabilite o gatilho antigo, deixe os processos terminarem e só então ative o passe. Os comandos abaixo são instruções de operação. A entrega não executa a troca.

```powershell
py -3.11 -B -m app.lia.coord shadow @opcoes --apply
# Repetir após cada ciclo. Somente após revisão e autorização do dono
schtasks.exe /Change /TN Lia-Alethe-Gates /Disable
if ($LASTEXITCODE -ne 0) { throw 'Gatilho anterior não desativado' }
py -3.11 -B -m app.lia.coord activate @opcoes --cycles 3 --apply
```

O passe usa o XML do Alethe, identidade interativa, privilégio mínimo, `pythonw.exe` base, cinco minutos e `IgnoreNew`. A ativação recusa tarefa antiga ativa, instâncias pendentes, alteração na sequência, ação de outra fila e agendamento divergente. Só concede `coord-dispatcher.json` após verificar o XML instalado. Cada despacho revalida esse lease e o Agendador sob `queue_lock`, inclusive após preparar o checkout. Falha de consulta impede a partida. O Windows não oferece uma transação entre as tarefas. Se a troca parar no meio, preserve a fila e use o rollback.

Para reverter, execute `py -3.11 -B -m app.lia.coord rollback @opcoes --apply` com os mesmos caminhos. O comando desativa o passe verificado, exige drenagem, retira o lease e reativa o gatilho anterior. Se houver instância em curso, aguarde a saída e repita. Não remova locks manualmente.

### E3 · Consulta do coordenador e medição

```powershell
py -3.11 -B -m app.lia.coord baseline @opcoes --apply
py -3.11 -B -m app.lia.coord digest @opcoes
py -3.11 -B -m app.lia.coord compare --dir $fila
```

Confira as pendências históricas com `digest --dry-run` antes do primeiro `baseline --apply`. Se o cursor ainda não existir, o baseline marca somente falhas e bloqueios humanos anteriores como conhecidos e informa a quantidade em `historical_signals`. Revisões, conflitos e ociosidade continuam visíveis. Repetir o baseline começa outra janela de medição e preserva o cursor. Depois, só a consulta central de digest consome as novidades. O cursor não depende do modelo. A CLI retorna `items` e seu SHA-256, sem motivos livres, logs ou planos. Uma consulta vazia encerra a intervenção. Use `--dry-run` para prévia sem consumo nem medição. `compare` usa o último baseline e a última linha completa confirmada, com deltas e contagem por operação. Não mede o host novamente.

`coord-ledger.jsonl` fica junto da fila, sob a trava do Alethe. Cada linha contém recursos, decisões, IDs, motivos e totais antes/depois. `calls_avoided` conta uma decisão determinística por tarefa avaliada no passe ou uma decisão de ociosidade se a lista estiver vazia. É um contador operacional, sem equivalência comprovada em tokens ou dinheiro. `model_calls` da coordenação é zero.

A utilização por conta conta tentativas com resultado e rótulo conhecido. Tokens vêm apenas de `worker_receipts`, com cobertura explícita. Ausência total é `null`, zero informado é zero. Os percentuais antes/depois podem incluir atividade externa. O intervalo entre o fim de um passe ocioso e o início do próximo alimenta `idle_seconds`. Esse intervalo mede a espera da coordenação, inclusive entre reinícios.

Cada consulta consumida registra hash e número de itens. Uma consulta vazia acrescenta uma decisão evitada. O baseline inclui lacunas entre intervalos de tentativas concluídas (`history_idle_seconds` e cobertura `timed_attempts`). As lacunas podem incluir tentativas sem carimbo. São distintas do tempo ocioso medido entre passes. As amostras de recursos começam na coleta. Não se infere RAM histórica a partir dos recibos.

Nos [adaptadores](adaptadores/), configure caminhos absolutos em `COORD_STUDIO`, `COORD_PYTHON`, `COORD_POLICY`, `COORD_GATES`, `ALETHE_QUEUE_PY` e `ALETHE_QUEUE_DIR`. O cadastro usa também `DESPACHO_HOMES` e `DESPACHO_ORIGINAL` apontando à cópia privada intacta do cadastrador verificado. Preserve seu SHA-256 e separe-o do adaptador. O cadastro reutiliza `_verificar_escrita`, o limite de uma chamada e `Queue.add` na mesma seção crítica. Nenhum teste cadastra planos na fila operacional.

- `bash tick.sh` reconcilia com lançamento proibido. `bash tick.sh status --id ID` consulta estados.
- `bash vigia-fila.sh ID ...` usa lock por conjunto de IDs, reconcilia e filtra a prévia do digest sem avançar o cursor central. `--seco DIRETORIO ID ...` apenas consulta a fila inicializada em `DIRETORIO/fila`.
- `franquia-real.py` encaminha a importação sob demanda. A cópia do coletor pode acumular `(f"P{n}", B/h, dt.datetime.now(dt.timezone.utc), r)` imediatamente após cada resposta `r = wait(2)` e chamar `publicar(leituras)` uma única vez. A resposta fica em memória. Só as janelas normalizadas vão ao cache. O operador troca os originais somente após homologação.
- A [proposta de higiene](propostas/higiene-leases.patch) se destina ao Hub `f5a9e59`. Configure `ALETHE_QUEUE_DIR` no ambiente do processo de higiene. A ausência da fila ou de uma leitura segura suspende o encerramento. O Hub conserva a revalidação própria e mantém o mesmo lock da fila até o fim da ação. A dist permanece inalterada.

## Verificação reproduzível

No Windows, use Python 3.11, `TEMP` e `TMP` fora do checkout e `ALETHE_QUEUE_PY` apontando para a distribuição fixada. Execute em série, com prazo externo de 120 segundos.

```powershell
py -3.11 -B -m unittest -v tests.test_coord tests.test_coord_alethe tests.test_coord_b tests.test_coord_copy tests.test_coord_mutants tests.test_resource_admission
```

O harness usa a CLI original em processo, uma fila temporária nova por caso e filhos Python com prazo de oito segundos. O Git da fixture é simulado. Em contexto de worker, o cadastro de gates da fixture usa a API de teste e a CLI operacional deve recusar o despacho. A suíte de mutação altera funções somente em memória. Sem Windows ou distribuição configurada, os casos de integração são omitidos e o gate completo permanece pendente.

## Aceite operacional pendente

Consulte os [comandos, resultados e limites da bancada](COORDENACAO-DETERMINISTICA-EVIDENCIAS.md). A fase B exige homologação no Windows real, sombra, troca autorizada e 24 horas de uso efetivo comprovado pelo ledger. O passe mantém desligado o despacho de planos até decisão do dono sobre transporte, escopo e orçamento.
