# Adoção da gestão de processos no Lia Studio

O passe de [coordenação determinística](COORDENACAO-DETERMINISTICA.md) usa a
fila, a trava, o histórico e o ledger existentes. O inventário inclui o host
Windows inteiro, mesmo com a fila vazia. Nenhum comando de consulta, tick,
admissão ou digest encerra órfãos. O operador escolhe um PID por aplicação.

## Primeira leitura

Use Python 3.11 base no Windows e a distribuição AletheFila `68ab9d7` conferida.
Defina `ALETHE_QUEUE_PY` para o `queue.py` dessa distribuição. Use a fila
privada já inicializada e uma cópia da política v1 sob controle do operador,
fora do Git. Em bancada, use uma fila vazia exclusiva.

```powershell
$opcoes = @('--dir', $fila, '--policy', $politica)
py -3.11 -B -m app.lia.coord processes @opcoes
py -3.11 -B -m app.lia.coord processes @opcoes --pid $alvo --dry-run
py -3.11 -B -m app.lia.coord report @opcoes --format markdown
py -3.11 -B -m app.lia.coord digest @opcoes --gate-allowlist $gates --dry-run
```

`rows` traz PID, pai, ancestrais do mais próximo ao mais distante, filhos,
criação em FILETIME UTC (`birth`, 100 ns desde 1601), idade, imagem,
conjunto de trabalho em bytes, CPU acumulada em segundos e amostras em
percentual de **um núcleo**. Um PID de pai mais novo que o filho indica
reutilização. A coleta verifica a criação do próprio processo contra o Windows.

A leitura de comando é restrita a ferramentas vinculadas e ao PID selecionado
na sessão Windows local. Selecione somente processos de trabalho conhecidos,
sem segredos nos argumentos. A saída reduz a linha a imagem e indicação de
stdin ou argumentos omitidos. `command_sha256` cobre a linha exata em UTF-16LE.
Comando inacessível ou vínculo divergente impede a ação. A coleta dispensa
ambiente alheio, prompts, logs e diretórios de contas.

## Propriedade e leases

O passe cruza PID e criação com `attempt.child`, `attempt.owner` ativo,
`runner_pid` e `runner_birth`, `gate_lease` e `plan_lease`. O vínculo chega
aos descendentes pela árvore. A política pode declarar raízes e filhos de
sessões externas à fila. Comece com este bloco na política v1.

```json
{
  "version": 1,
  "processes": {
    "allow_terminate": false,
    "max_age_seconds": 3600,
    "cpu_percent": 80,
    "bindings": []
  }
}
```

Preserve as outras seções da política. Se a sombra estiver em curso, coordene
a mudança de hash com o operador. A presença de `processes` ativa também
a triagem de ferramentas órfãs antigas ou sob CPU sustentada sem vínculo
confirmado. Essas pistas aparecem como `unverified_activity` e ficam protegidas.

Cada entrada de `bindings` é uma declaração de propriedade do operador.
Confirme a origem por recibo de lançamento da sessão e pela árvore antes de
preencher os campos. Um nome de executável, um PID isolado e o consumo alto
são insuficientes. Fixe o filho enquanto a origem ainda for comprovável.

| Campo | Conteúdo |
| --- | --- |
| `pid`, `birth`, `command_sha256` | Inteiros de identidade e impressão hexadecimal da leitura conferida |
| `session`, `role` | ID opaco da sessão e papel `coordenacao`, `agente`, `gate`, `shell` ou `worker` |
| `agent`, `task` | IDs opcionais do agente e da tarefa da fila. Para trabalho fora da fila omita `task` |
| `agent_done` | Booleano opcional. Exige `agent` e confirmação da conclusão pelo responsável |
| `lease_until` | Instante ISO 8601 com fuso. Protege a sessão inteira até expirar, mesmo se a raiz saiu |

Use IDs distintos por sessão. Tarefa em execução, reserva aplicável, vínculo
ambíguo e tarefa declarada ausente impedem encerramento. O nome da ferramenta
limita a elegibilidade. A categoria `usuario` inclui processos sem propriedade
confirmada e de outras sessões Windows. Ela e `sistema` são protegidas.

## Decisão e aplicação

1. Confira `divergence` no relatório. `outside_queue` lista atividades sem tarefa
   em execução, inclusive as pistas protegidas. `without_process` lista tarefas
   em execução sem processo correspondente. O digest usa identidade e veredito
   para evitar repetir o aviso a cada variação de idade ou CPU.
2. Exija vínculo direto fixado, dono `coordenacao`, ausência de filhos e de
   lease, e pai morto ou conclusão confirmada do agente ou tarefa.
   Três leituras separadas por cerca de 260 ms exigem identidade estável,
   ausência de transferência de leitura e escrita e filhos inalterados.
   As duas taxas de CPU devem atingir o limite ou a idade deve exceder o
   máximo. A falta de I/O é um indício limitado. Trabalho de cálculo útil
   também pode ficar sem I/O. Verifique o progresso com o responsável.
3. Depois da revisão, habilite `allow_terminate` apenas na política privada
   que contém os vínculos conferidos. Repita a prévia para o PID escolhido.
   O único comando de encerramento é
   `py -3.11 -B -m app.lia.coord processes @opcoes --pid $alvo --apply`.
   Workers são recusados. A ação repete a medição, relê a política sob
   `queue_lock`, reconfere nascimento e comando no mesmo handle e aguarda
   a saída. Ela nunca percorre filhos para encerrá-los.
4. Desabilite a permissão e consulte
   `py -3.11 -B -m app.lia.coord ledger --dir $fila`. Confira o PID e a
   confirmação. Uma falha após a ação pode impedir o recibo. Verifique o
   inventário novamente antes de decidir qualquer outra intervenção.

## Leituras e gates

Cada avaliação de recursos usa nova janela de CPU, RAM, commit, disco,
contadores de VRAM dedicada WDDM e inventário de adaptadores DXGI. A idade
da última coleta aparece em `age_seconds`. Leituras acima de dois segundos
ou futuras seguram a partida. A revalidação também ocorre depois de preparar
o checkout. `checks` registra as decisões. `resources.consumers` mostra os
maiores consumidores atuais por dono e família de executável. Os grupos
se sobrepõem. Use a leitura atual de `report` para atribuir consumo.

O orçamento DXGI do processo não informa a VRAM livre global. Essa grandeza
fica `null` quando desconhecida, com motivo. `vram_adapters` separa o total
e o uso dedicado observado por nó. Definir o piso opcional `limits.vram_mib`
segura despachos se a disponibilidade global for desconhecida.

O despacho recusa `python -` e `python3 -` em segundo plano (`gate_stdin`).
Declare `timeout_seconds` inteiro de 1 a 4294967 no gate. O Job do Alethe
limita a árvore inteira. Ausência ou prazo inválido gera `gate_timeout_invalido`.
O [runner de gates](RUNNER-GATES.md) usa os prazos de parte e de teste direto,
salva `RUNNING` no início e publica `reason` em caso de `BLOCKED`.

O ledger registra o conjunto de trabalho e a taxa de CPU do PID antes da
saída em `released_ram_bytes` e `released_cpu_percent`. São estimativas da
carga retirada. Páginas compartilhadas e trabalho concorrente afetam a
variação real do host, registrada separadamente em `host_delta` (depois menos
antes, RAM disponível em MiB e CPU em pontos percentuais). `recovered` soma
saídas confirmadas, bytes e segundos efetivamente observados sem CPU ou I/O.
O `idle_seconds` da coordenação continua medindo espera entre passes.

## Verificação e rollback

Em TEMP e TMP curtos e privados, execute em série com a distribuição conferida.

```powershell
py -3.11 -B -m unittest tests.test_coord tests.test_coord_alethe tests.test_coord_b tests.test_coord_review tests.test_coord_mutants tests.test_coord_roles tests.test_coord_roles_mutants
```

A fixture Windows cria três filhos próprios em Jobs headless, simula pai
morto e conserva os controles de usuário e lease até a limpeza. O teste do
runner simula o mutex. Os gates completos e a adoção operacional cabem ao
coordenador.

Para suspender intervenções, retire `allow_terminate` ou defina `false`.
Para retirar os vínculos e a triagem opcional, restaure a política anterior,
incluindo os limites. Para reverter o código, drene os passes e restaure a
revisão anterior conferida junto da política compatível. Preserve a fila,
seus leases e os recibos. Nenhuma troca de agendamento é necessária.
Um processo encerrado só pode retornar por nova partida autorizada do dono.
