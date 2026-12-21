# Coordenação determinística no Lia Studio

## Fase A

`python -B -m app.lia.coord` executa um passe local em Python 3.11. A fila privada do Alethe é a fonte de tarefas, tentativas e resultados. A única operação que inicia trabalho é `admit --apply`, limitada a um gate Python local já autorizado. Planos de agentes aparecem como propostas de alocação. O Agent Runtime permanece desligado.

| Componente existente | Reutilizado como | Delta |
|---|---|---|
| AletheFila `68ab9d7` · `queue.py`, `README.md`, `test_queue.py` | `queue_lock`, `Queue`, `tick`, `block/unblock`, histórico de `queue.json` e reconstrução de `events.jsonl` | Seleção sob a mesma trava, grafo, chave idempotente no evento de despacho e testes com fila temporária |
| Alethe · `dispatch_gate`, `recover`, `studio_gate.py` | Allowlist, hashes de controles, slot pesado, Job Object, recibos, recuperação pelo operador e verificação serial do Studio | O adaptador confere a política novamente antes do filho. A execução integral de `studio_gate.py` fica para a Fase B |
| Alethe · `accounts.json`, `COSTS`, `assess_quota`, `quota_backoff`, `quota_before/after` | Identidade de P1–P4, custos small/medium/large, margem em ambas as janelas e percentuais históricos | Cache fornecido pelo operador, validade, revogação, ausência explícita e reserva separada |
| Studio · `resource_admission.py`, `agent_budget.py` | `status()` para RAM e CPU, reservas do processo e `totals()` sobre recibos | Commit, disco, processos, piso de RAM e cobertura dos valores observados |
| Studio · `kernel.py`, `headless.py`, `headless_request_cli.py`, `agent_runtime.py` | Contratos de admissão, identidade do pedido, escopo, autoridade vigente e uma execução por conta | Preserva os contratos descritos em [Uso headless](USO-HEADLESS.md) e [Orquestração](AI-EXECUTION-ORCHESTRATION.md). Nenhuma chamada HTTP, concessão ou aceite pelo adaptador |
| Agent Hub · recibos, envelope e higiene | Identidade estável, projeção sem duplicação, ausência explícita e coleta local em um passe | Hashes por sinal e contadores agregados. Sem instalar o Hub ou habilitar limpeza |
| LR-STUDIO-012 · Mr. Mak | Fronteira entre decisão e trabalho operacional | Só falha, bloqueio humano, conflito ou revisão pronta entram no digest |
| Operação · `tick.sh`, `vigia-fila.sh`, `despachar.py`, `perfis_locais.py` | IDs, dependências, cadastro com autorização e perfis dedicados | CLI de passe único com aviso local. Integração dos scripts reservada à Fase B |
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
- `admit --apply` exige Windows, operador fora de worker, política e allowlist. Código 0 da CLI indica que o passe terminou. Confira o resultado do gate em `report`. Erro de acesso ou validação da entrada retorna 2.
- `digest` consome as novidades e registra só as impressões digitais em `coord-digest.json`. Use `--dry-run` para inspecionar sem avançar. Mantenha as mesmas fontes de política e allowlist entre consultas. O hash cobre os itens entregues. Uma lista vazia dispensa contato com o coordenador.
- `report` usa histórico e última medição, inclusive para tarefas legadas. JSON é o padrão. `ledger` devolve a última linha confirmada ou `null`.

### Política privada v1

Exemplo de estrutura. Os valores de franquia são fictícios e deliberadamente antigos. Substitua apenas por observações do responsável, com fuso explícito. O próprio arquivo é o cache sob demanda. Ausência de leitura válida segura a seleção do perfil.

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
      "allowed": true, "revoked": false, "billing": "subscription", "credits": false,
      "observed_at": "2000-01-01T00:00:00Z",
      "5h": {"remaining_percent": 65, "resets_at": "2000-01-01T05:00:00Z"},
      "week": {"remaining_percent": 42, "resets_at": "2000-01-07T00:00:00Z"}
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

### Medição

`coord-ledger.jsonl` fica junto da fila, sob a trava do Alethe. Cada linha contém recursos, decisões, IDs, motivos e totais antes/depois. `calls_avoided` conta uma decisão determinística por tarefa avaliada no passe ou uma decisão de ociosidade se a lista estiver vazia. É um contador operacional, sem equivalência comprovada em tokens ou dinheiro. `model_calls` da coordenação é zero.

A utilização por conta conta tentativas com resultado e rótulo conhecido. Tokens vêm apenas de `worker_receipts`, com cobertura explícita. Ausência total é `null`, zero informado é zero. Os percentuais antes/depois podem incluir atividade externa. O intervalo entre o fim de um passe ocioso e o início do próximo alimenta `idle_seconds`. Esse intervalo mede a espera da coordenação, inclusive entre reinícios.

A própria linha do ledger é o canal local. Consuma `notification` somente quando preenchida. O aviso aparece ao entrar na espera ou mudar a lista de IDs. Não há daemon, agendamento, polling de conta ou chamada do coordenador.

## Verificação reproduzível

No Windows, use Python 3.11, `TEMP` e `TMP` fora do checkout e `ALETHE_QUEUE_PY` apontando para a distribuição fixada. Execute em série, com prazo externo de 120 segundos.

```powershell
python -B -m unittest -v tests.test_coord tests.test_coord_alethe tests.test_coord_mutants tests.test_resource_admission
```

O harness usa a CLI original em processo, uma fila temporária nova por caso e filhos Python com prazo de oito segundos. O Git da fixture é simulado. Em contexto de worker, o cadastro de gates da fixture usa a API de teste e a CLI operacional deve recusar o despacho. A suíte de mutação altera funções somente em memória. Sem Windows ou distribuição configurada, os casos de integração são omitidos e o gate completo permanece pendente.

## Fase B pendente

1. Integrar o passe aos pontos de entrada de `_ops`, substituir a leitura direta da fila pelo vigia e eliminar caminhos de despacho concorrentes. Preservar a verificação de sobreposição de escrita de `despachar.py`.
2. Fazer o responsável pela franquia atualizar o cache sob demanda com hora, validade, ambas as janelas e revogações. Não abrir um cliente de IA em ciclo.
3. Validar no Windows do operador, fora de worker, o cadastro, a revisão Git real, os locks entre processos, a retomada com prova de drenagem e os gates locais aprovados, incluindo as partes do Studio em série. Registrar as evidências em destino externo autorizado.
4. Manter planos de agentes desligados até decisão do dono sobre transporte, escopo e orçamento. A política de coordenação não substitui a autorização do Studio.
