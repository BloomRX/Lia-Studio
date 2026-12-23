# Gates locais do Lia Studio

`tools/gate_runner.py` coordena os comandos de QA no Windows. A definição de cada
parte continua em [verify_alpha.py](../verify_alpha.py). O resultado vale para
o SHA e para os testes automatizados registrados. Aceite de produto, homologação
Windows e autorização de publicação continuam separados.

O workflow [Studio Windows](../.github/workflows/studio-windows.yml) exige links simbólicos com `LIA_EXIGE_LINKS=1` para validação no GitHub, sem substituir a homologação no Windows do proprietário.

## Qualidade da interface

A parte 10 de `verify_alpha.py` inclui `ui_quality`. Para conferir só a triagem offline,
rode `python -B -S tests/test_ui_quality.py -v` com Python 3.11 ou superior.
O teste usa `skills/lia-ui-ux-quality/scripts/verifica_ui.py` sob `.agents/` ou,
durante a revisão, sob o checkout irmão `hub-uiux-final/` do Lia-AgentHub em `942689d`.
A bancada confere o SHA-256 e entrega apenas esse arquivo ao processo isolado.
Ausência ou divergência bloqueia a verificação. Não há instalação nem acesso à rede.

A comparação de `app/static` com `tests/ui-base.json` falha por ocorrência nova.
A prova negativa simula uma violação em memória. Após corrigir avisos, compare primeiro
com a base anterior e revise as remoções antes de atualizar a base com `--gravar-base`.
Não inclua desvios novos para fazer o teste passar. A triagem estática não cobre
o DOM gerado por JavaScript nem substitui a homologação na janela real.

A base em `942689d` retém duas categorias verificadas contra o Studio em `78dff2e`.

- `cor-literal` reúne 28 cores preexistentes nos editores de animação, incluindo quatro que a nova análise de CSS passou a detectar. A migração desses editores fica fora desta mudança de conversa.
- `sem-dica` corresponde ao campo de arquivo oculto de `animation.html`. A pessoa usa o botão visível “Importar rascunho”.

## Uso

Na raiz do checkout, confira o plano e rode a suíte do orquestrador em Python 3.11.
Esses dois comandos dispensam pasta de evidências e usam apenas leitura do
checkout. Os testes simulam os processos e os recibos.

```powershell
py -3.11 -B tools/gate_runner.py --list
py -3.11 -B -m unittest tools.test_gate_runner
```

Para o gate real, use um checkout limpo com os commits históricos locais, Git
no PATH, venv 3.11 existente e Node. No exemplo, defina `$venv` com a raiz do
venv, `$node` com o executável, `$temporarios` com uma raiz curta e `$saida`
com uma pasta **nova** e exclusiva da rodada. Use caminhos absolutos autorizados
fora de worktrees para as duas últimas variáveis. O runner cria essas pastas.

```powershell
$python = Join-Path $venv 'Scripts/python.exe'
& $python -B tools/gate_runner.py --node $node --temp-root $temporarios --evidence $saida
```

O Conductor pode passar o venv explicitamente. Escolha um destino novo em cada
chamada. O exemplo abaixo autoriza uma repetição por falha.

```powershell
$recibo = py -3.11 -B tools/gate_runner.py --venv $venv --node $node --temp-root $temporarios --evidence $saida --retry --json
$rc = $LASTEXITCODE
$resultado = $recibo | ConvertFrom-Json
```

| Código | Estado | Interpretação |
| --- | --- | --- |
| 0 | `PASS` | Plano completo, sem falhas ou pulos obrigatórios, SHA estável e árvore limpa. Pode haver pulos opcionais identificados. |
| 1 | `FAIL` | O plano terminou com falha bloqueante. |
| 2 | `BLOCKED` | Configuração, recursos, integridade, supervisão ou cobertura impedem aprovação. |
| 3 | `INCOMPLETO` | O plano terminou sem outra falha, com pelo menos um teste obrigatório pulado. |

Para execução, exija código 0 **e** `status == "PASS"`. Ausência de JSON válido
bloqueia a integração. `--list --json` devolve apenas o inventário. Para investigar
uma parte, acrescente `--part 8`, por exemplo. A opção aceita repetição. O restante
fica `NAO-EXECUTADA` e o resultado global fica bloqueado. Uma parte desconhecida
bloqueia antes de qualquer teste.

## O que é executado

1. O orquestrador lê a declaração literal `PARTS` por AST. Executa
   `verify_alpha.py --part N` uma vez por processo, sempre em série. Confere
   as chaves de `CHECK_RESULT` na ordem declarada e o encerramento do bloco.
2. A parte 10 inclui `Supervisor` e `Mutants` de `tests/test_homologa_janela.py`.
   Em seguida, `homologa_cli` roda a classe `NativeCLI` do mesmo arquivo em
   um Job exclusivo com TEMP próprio. Ela compila e testa o cliente fictício
   com o compilador local do .NET Framework, sem abrir a janela e sem ampliar
   as permissões da bancada P0.5.
3. Roda diretamente `tests/p05/test_kernel.py`, `test_runtime_owner.py`,
   `test_sandbox.py` e `compat_versions.py` com `-v`. O kernel importa
   `recovery.py`. Esse auxiliar fica fora da lista de scripts.
4. Roda `tests/p05/history.py` sem filtro para cobrir todas as revisões de
   `bench.HISTORY`, inclusive `80e9b54`. Exige o marcador histórico `RED`
   de cada par revisão/caso na ordem de `history.CASES`.

O Python selecionado recebe `-I -B -X utf8`. Um preâmbulo curto configura o
ambiente e chama o script por `runpy` como `__main__`. Cada processo entra no
Job do [supervisor do Studio](SUPERVISAO-PROCESSOS-WINDOWS.md), com entrada
fechada e captura de stdout e stderr. Os controles internos da [bancada
P0.5](../tests/p05/README.md) continuam ativos, inclusive as fixtures de diálogo.
O prazo interno de 180 s do B20 permanece inalterado.

### Coordenação e cópias de teste

Defina `ALETHE_QUEUE_PY` com o caminho absoluto de `tools/alethe-queue/queue.py`
da distribuição conferida. A parte 10 recebe esse caminho pelo preâmbulo.
A bancada copia apenas o script e o `orchestrate.py` correspondente para cada
suíte de `bench.ALETHE_SUITES`. O adaptador confere os hashes. A variável
do filho aponta à cópia. A lista anterior excluía `coord_b`, `coord_review`,
`coord_mutants` e `coord_copy` mesmo quando o verificador recebia o caminho.

Essas quatro suítes e seus supervisores usam o `python.exe` base da venv 3.11
com o mesmo bootstrap `-I -S -B -X utf8`, Job, TEMP e controles P0.5. A raiz
do checkout entra em `sys.path` após os controles. O Agendador simulado exige
Python base e consulta a existência do `pythonw.exe` irmão para compor o XML.
A bancada admite apenas os metadados desse executável.

Para os cinco casos com insumos adicionais, passe `--coord-fixtures $copias`.
Use uma pasta absoluta exclusiva fora de Git com arquivos regulares independentes,
previamente autorizados e sem credenciais, sessões, prompts ou dados pessoais.
Nunca indique a fila em uso. Os nomes abaixo são fixos. A bancada só entrega
cópias no TEMP das suítes indicadas. As variáveis privadas do host não são herdadas.

| Arquivo em `$copias` | Variável na fixture | Suítes |
| --- | --- | --- |
| `despachar.py` | `DESPACHO_ORIGINAL` | `coord_b`, `coord_review` e um mutante em `coord_mutants`. O adaptador verifica o SHA-256. |
| `higiene.py` | `HUB_HIGIENE` | `coord_copy` e `coord_mutants`. O Git só pode aplicar a proposta fixada de higiene na cópia descartável de `coord_copy`. |
| `snapshot-v1.json` | `COORD_QUEUE_SNAPSHOT` | `coord_copy`. Cópia sanitizada da fila v1 com pelo menos 814 tarefas compatíveis com a fixture. |

```powershell
$env:ALETHE_QUEUE_PY = Join-Path $distFila 'tools/alethe-queue/queue.py'
& $python -B tools/gate_runner.py --node $node --temp-root $temporarios --evidence $saida --coord-fixtures $copias
```

Consulte as [revisões e hashes dos insumos](COORDENACAO-DETERMINISTICA-EVIDENCIAS.md).
Sem cópias, os pulos correspondentes continuam obrigatórios. Uma pasta indicada
mas inexistente bloqueia a partida. A autorização para preparar os insumos cabe
ao responsável pela rodada.

## Admissão e isolamento

- O runner verifica versão, prefixo do venv e resolução efetiva de Python, Node
  e Git. Monta o PATH com esses diretórios e os do sistema. Usuário, perfil e
  temporários dos filhos apontam para a área descartável. O ambiente usa lista
  positiva, exclui `GEMINI_API_KEY`, `GOOGLE_API_KEY` e `NODE_COMPILE_CACHE`, e
  define `NODE_DISABLE_COMPILE_CACHE=1` na entrada dos scripts. A bancada cria
  seus próprios ambientes restritos para os descendentes. Nenhum opt-in de
  engine ou provedor do host é herdado.
- O TEMP herdado pode estar vazio ou profundo. `--temp-root` é obrigatório.
  Reserve até 30 unidades UTF-16 para a raiz. O sufixo exclusivo ocupa até dez.
  Cada tentativa usa TEMP e TMP iguais, com limite de 40 no caminho final,
  validação de escrita e remoção após conferir a identidade. A raiz permanece.
  A pasta da tentativa recebe Controle Total só para o usuário que a criou:
  a bancada rebaixa a integridade das pastas de trabalho (`icacls
  /setintegritylevel`) e isso exige WRITE_OWNER. Uma raiz curta com apenas
  Modificar pode negar essa operação com código 5. O preflight testa WRITE_OWNER
  e WRITE_DAC numa subpasta que herdou a permissão, sem modificar a raiz.
  Ao executar `verify_alpha.py` diretamente, a bancada herda a ACL do TEMP
  informado e verifica ambos os direitos antes de `unreal_adapter` e
  `unreal_worker_inputs`. Sem eles, a preparação pode falhar antes de sinalizar
  a partida do worker. Aumentar o tempo de espera não concede a permissão.
- O runner, o verificador e o supervisor configuram stdout e stderr em UTF-8,
  inclusive quando chamados por importação com pipes em outra página de código.
- Um mutex global com o caminho normalizado reserva o worktree. Antes de cada
  rodada, o PowerShell consulta o CIM local por contagens de verificadores,
  scripts diretos e engines vinculados ao caminho. Uma chamada relativa sem
  raiz identificável pode bloquear outro checkout por precaução. A consulta é
  uma amostra. Processos iniciados fora do runner depois dela não participam do
  mutex. O runner só encerra os Jobs que criou.
- Antes e depois do plano, e antes de cada rodada, exige o mesmo HEAD e
  `git status --porcelain=v1 --untracked-files=all --ignore-submodules=none`
  vazio. As amostras não detectam uma alteração desfeita entre consultas.
- A admissão usa [os limites do Studio](../app/lia/coord/resources.py).
  `--ram-mib`, `--commit-mib` e `--disk-mib` começam em 3072 MiB cada.
  O piso de RAM é 3072. O disco considera o menor valor livre entre checkout,
  temporários e evidências. CPU a partir de 95%, medição obrigatória ausente
  ou recurso insuficiente bloqueiam novas partidas.
- `--jobs` varia de 1 a 5, com padrão 1. Só os testes diretos podem compartilhar
  uma rodada. Para cada vaga adicional o runner exige mais uma reserva do
  tamanho do piso de RAM, também disponível em commit. A decisão de redução
  do Studio limita a rodada a um processo. A próxima rodada aguarda toda a
  anterior. `--part-timeout` e `--direct-timeout` valem por processo, em
  segundos, com padrões 1500 e 900.

## Classificação e repetição

Uma falha explícita de teste ou check recebe `produto`. Um resultado incompleto,
um erro sem assinatura suficiente ou um timeout sem medição conclusiva recebe
`nao-classificada`. Ambos bloqueiam. Um executável comprovadamente ausente ou
um TEMP vazio ou longo demais no preflight recebe `ambiente-comprovado` e
bloqueia a partida. A falta de Node também bloqueia se o verificador sinalizar
que a UI ficou sem execução.

Durante o teste, o supervisor amostra CPU, RAM e commit a cada dois segundos.
Para atribuir um timeout externo à carga, exige as três últimas amostras
com CPU de pelo menos 95% nos dez segundos finais, sem falha explícita
concorrente. Para o B20 exige também erro único no teste da barreira,
`TimeoutExpired` do worker de 180 s, somente `locks` em FAIL, inventário
completo e amostras durante `C2` perto do fim daquele check. A prova guarda
o limiar e as três medições. A regra mede carga concomitante ao timeout.

Por padrão há uma tentativa. `--retry` autoriza no máximo uma nova execução
isolada da mesma parte ou teste direto, com novo preflight, no mesmo SHA.
Se a segunda falhar, o resultado é `produto`. Se passar, só recupera uma
primeira falha com `ambiente-comprovado`. As duas tentativas ficam no recibo.
Falha de supervisão ou mudança de árvore impede a repetição.

## Evidências externas

| Arquivo | Conteúdo |
| --- | --- |
| `HASH-TESTADO.txt` | HEAD e limpeza antes de lançar testes e ao encerrar, quando o Git está disponível e o worktree foi reservado. |
| `preflight.json` | Comando, executáveis, versões, limites, processos, volumes, admissão e amostras Git. |
| `resumo.txt` e `resumo.json` | Estado por parte, tentativas, rc, ran, checks, FAIL, skipped, duração, classificação, contagens por suíte e recibo opcional do Python base. O JSON inclui argv, ambiente selecionado, contadores do Job e medições. |
| `partN.txt`, `kernel.txt` e equivalentes | Saídas da primeira tentativa em UTF-8. Repetições usam `*.retry.txt`. |

### Como ler os pulos

Em cada tentativa, `suites` associa cada chave de `CHECK_RESULT` aos resumos
desde o marcador anterior. Nos testes diretos a chave é o nome da etapa.
`ran` inclui os pulados e `skipped` conta as omissões. Quando ambos são iguais
e positivos e a saída não foi truncada, o JSON indica `fully_skipped: true`
e o texto destaca **[INTEIRAMENTE PULADA]**. Sem contagem, zero não comprova
execução. O total `ran` da tentativa mantém a soma de `Ran` do unittest.
As contagens por suíte incluem também `tests` do Node. Ambos os níveis
contabilizam skips de unittest e Node.

O padrão é `OBRIGATORIA`, inclusive para suítes novas e testes diretos. Um único
pulo obrigatório basta para impedir aprovação. O runner termina o plano e marca
a parte e a rodada como `INCOMPLETO`. Uma falha explícita tem precedência, inclusive
em suíte opcional. Bloqueios de infraestrutura e planos parciais continuam
`BLOCKED`. O runner não repete uma parte apenas por pulo. Um recibo do Python
base e um retry bem-sucedido não apagam uma omissão obrigatória.

Os dois resumos mostram totais por categoria em todas as tentativas
(`skip_totals` no JSON). Cada suíte tem `requirement` e uma lista `skips` com
`test`, `reason`, `requirement` e, para cada pulo opcional, `enable`.
`coverage_omitted` indica as suítes com pulos obrigatórios ou sem comprovação
exigida do Alethe. As sete suítes do Alethe exigem também contagem positiva,
OK final e saída íntegra. Saída truncada impede aprovação.

O verificador pede `-v` ao unittest. O runner reconhece também TAP e o formato
spec do Node. Se só existir a contagem, como nos logs antigos, cada pulo recebe
um número e a indicação de detalhe ausente. Um pulo sem identificação em uma
suíte mista permanece obrigatório. Uma contagem depois do último marcador
aparece em `sem_suite`. Preserve os logs para comparação por `tests/p05/skips.py`.

#### Integrações opcionais

Somente as cinco suítes abaixo são inteiramente `OPCIONAL`. A bancada não herda
os opt-ins. Para uma verificação externa autorizada, use Windows, Python 3.11,
a raiz e `tests` no `PYTHONPATH` e temporários exclusivos fora de Git. Defina
as variáveis para as cópias e ferramentas autorizadas, confira os requisitos
do teste e execute o comando indicado no campo `enable`. O gate não inicia
essas integrações ao receber variáveis do host.

| Suíte | Entradas de ativação |
| --- | --- |
| `unreal_toolchain_containment` | `LIA_TEST_UNREAL_CONTAINMENT_ROOT`, `LIA_TEST_UNREAL_TEMP` e, para LPAC, `LIA_TEST_UNREAL_TOOLCHAIN_LPAC=1` |
| `windows_msvc_containment` | `LIA_TEST_MSVC_CONTAINMENT_ROOT`, `LIA_TEST_UNREAL_WINDOWS_KITS` e, para os casos Unreal, `LIA_TEST_UNREAL_CONTAINMENT_ROOT` |
| `unreal_mcp_live` | `LIA_TEST_UNREAL_MCP_ROOT` |
| `unreal_pie` | `LIA_TEST_UNREAL_ROOT` |
| `unreal_package` | `LIA_TEST_UNREAL_ROOT` |

Em `unreal_build_containment`, `unreal_plugins`, `unreal_development_resources`,
`headless` e `worker_engine`, só os métodos reais de Unreal enumerados em
`OPTIONAL_TESTS` recebem dispensa. Os demais casos continuam obrigatórios,
inclusive pulos por symlink, plataforma, Godot e App Server. Assim, no Windows
o caso exclusivo de Linux em `editor_runs` por si só impede o PASS enquanto
essa regra estiver em vigor. O runner não concede privilégios nem habilita
provedores para eliminar pulos.

### Recibo opcional do Python base

Na [execução isolada da coordenação](ADOCAO-PROCESSOS.md#verificação-e-rollback),
use `-m unittest -v` com Python base 3.11 e preserve o log externo. Confira
árvore limpa e o mesmo `git rev-parse HEAD` antes e depois. Em `$reciboBase`,
use o caminho absoluto de um JSON UTF-8 fora de Git com exatamente estes campos.

| Campo | Origem |
| --- | --- |
| `head` | SHA completo da execução base, em minúsculas. |
| `python` | Versão do interpretador base, por exemplo `3.11.8`. |
| `status` | Resultado final do unittest, `OK` ou `FAILED`. |
| `ran`, `skipped` | Inteiros do resumo. Exige `ran > 0` e `0 ≤ skipped ≤ ran`. |
| `log_sha256` | Hash do log completo, obtido com `(Get-FileHash -LiteralPath $logBase -Algorithm SHA256).Hash.ToLowerInvariant()`. |

```powershell
& $python -B tools/gate_runner.py --node $node --temp-root $temporarios --evidence $saida --base-receipt $reciboBase
```

O runner bloqueia antes dos testes se o anexo for inválido ou o SHA interno
divergir do HEAD conferido. O nome do arquivo não comprova a revisão.
O campo `base_receipt` e a linha **Python base** mantêm o resultado externo
separado, inclusive em caso de `FAILED`. O runner valida os campos e compara o
SHA, sem reler o log ou atestar sua origem. O anexo não altera o veredito do
plano, não compensa skips nem soma contagens de execuções sobrepostas.

Para reproduzir, use o SHA, a raiz, os executáveis e o vetor `command` do
recibo, substituindo apenas o destino já ocupado por outra pasta nova.
Os caminhos locais ficam no recibo externo. Mantenha os arquivos fora do Git.
