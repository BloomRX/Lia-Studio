# Ciclo de vida, recuperação e compatibilidade

O índice `lia_index.json` mantém a versão 2. Na primeira transição, o Studio
grava `lia_lifecycle.json` e `lia_lifecycle.json.bak` na raiz. A referência
fica em `%LOCALAPPDATA%\Lia\Studio\cache\lifecycle-ref\<sha>.json`. O nome
usa o SHA-256 do caminho real normalizado com `normcase`, codificado em UTF-8.
Mantenha o mesmo usuário, caminho e `LOCALAPPDATA` ao alternar versões.
O aviso de encerramento sujo pode existir antes da primeira transição.

## Quando a escrita fica bloqueada

1. Abra **Configurações → Dados locais → Integridade**. Veja o ID, a causa e
   o estado proposto. Feche operações em andamento. Se aparecer
   `recovery_required`, preserve o rascunho, verifique espaço e permissões,
   reinicie o Studio e confira a Integridade antes de repetir a ação.
2. Em `diverged`, compare o projeto, a pasta e o índice com a cópia que deseja
   manter. Se a projeção estiver correta, use **Aceitar estado do índice**,
   informe a credencial local do proprietário e confirme. Aceitar
   `arquivado` mantém o bloqueio de edição até reabrir o projeto.
3. Alternativamente, com o Studio fechado, use `python run.py --accept-index ID`
   no terminal privado do proprietário, com a raiz selecionada em
   `LIA_PROJECTS_DIR`. O comando exige autenticação sem eco, posse exclusiva
   da raiz e a palavra `ACEITAR`. Nunca passe o segredo como argumento.
4. Se a ação estiver indisponível, verifique pasta ausente, vínculos, projetos
   aninhados, IDs repetidos, quarentena ou estado incompatível. Não aceite uma
   pasta que não reconheça. Recupere uma cópia coerente em caso de dúvida.

O aceite faz uma cópia exclusiva dos bytes do registro, da referência e do
backup disponível em `lifecycle-ref/<sha>.recovery-<id>/` antes do journal P1.
Falha de cópia impede o aceite. O campo `recovery_log` conserva até 64 eventos
com data UTC, sequência, ação e, quando aplicável, ID do projeto, estado e
identificador de backup. As cópias ficam locais e podem conter caminhos.
Controle o acesso como faria com os próprios projetos. O Studio não as envia
nem remove automaticamente.

### Falha de gravação do registro

Durante uma gravação do ciclo de vida, o Storage mantém a trava da raiz
e tenta novamente só a troca atômica que falhou com `OSError`. São no
máximo três tentativas por arquivo, com esperas de 20 e 50 ms. A cada
espera, relê o registro, o backup, a referência e o índice. Confere a raiz,
os bytes das três fontes, o formato e o hash do índice e a unicidade dos IDs.
Se a troca já ocorreu, continua da fase seguinte. Se nada mudou, repete a
troca com os mesmos bytes. Antes de liberar a operação, revalida o resultado.
Um aceite, uma projeção no índice ou uma remoção de pasta não são reenviados.

A retomada bem-sucedida gera um evento `registry-retry` em `recovery_log`,
com o número de esperas em `retries`. No journal P1 a auditoria segue para
a confirmação, preservando o checksum. Nas outras fases a auditoria pode
avançar a sequência sem alterar a época do projeto. A tentativa e a recusa
também geram avisos locais sem caminhos ou conteúdo dos arquivos. Uma queda
antes da confirmação pode deixar só o aviso.

Se a gravação continuar falhando ou a releitura mostrar outra versão,
o Studio mantém as escritas de projeto bloqueadas com `recovery_required`.
Uma fase anterior pode ter sido concluída. Preserve os arquivos e confira o
estado ao reabrir. A retomada limitada não se aplica a falhas da cópia de
preservação do aceite, da escrita do índice, da limpeza de quarentena ou
dos demais documentos.

## Matriz de compatibilidade

O antigo é o armazenamento de `c653bb5494a84b42bab8d6c1fcd2431370bbfff2`.
Alterne versões somente após liberar a trava `.lia-server`.

| Origem | Ao abrir no antigo | Ao abrir no novo |
|---|---|---|
| Índice legado, sem registro | Lê, grava e arquiva pelo índice | Lê sem migração no primeiro acesso e materializa v2 na transição |
| Registro válido de esquema 1 | Ignora o registro | Migra para 2 na reconciliação, mantendo exclusões terminais |
| Registro de esquema 2 | Ignora registro, referência, preferências e pastas de quarentena. Preserva os campos extras da entrada ao atualizar | Confere sequência, hash, referência, pendências e identidade física |
| Novo → antigo → novo | Alterações de arquivo ficam no projeto. Arquivar e reabrir mudam o índice | Mudança comprovada atualiza o registro, cria nova linhagem e registra `legacy-index`. O índice e os documentos ficam intactos |
| Antigo exclui ou cria um ID após materializar o registro | O antigo não mantém os recibos da versão nova | Um ID ausente fica divergente sem recriar a pasta. Um ID desconhecido requer revisão explícita |

O registro e a referência passam a incluir `anchor` com geração aleatória,
identidade física da raiz, hash do índice e testemunhas por projeto. A
sequência cresce a partir da maior sequência conhecida. A mudança automática
exige o par confirmado, pasta segura com a mesma identidade e os mesmos
campos da entrada, exceto `archived`, `status` e `updated`. Os pares aceitos
são `false/ativo` e `true/arquivado`. A data não pode preceder a criação.
Uma reversão isolada de `lia_index.json` com a mesma identidade e campos
também satisfaz esse teste. O Studio aceita a projeção, inclusive uma
reabertura, e registra `legacy-index` com `prior`, `target`,
`evidence: "same-directory"` e `origin: "unknown"`. A prova de restauração
do par usa `evidence: "restored-pair"`. Nenhuma dessas provas identifica
o programa que gravou a alteração. Versões sem testemunhas, alterações simultâneas de
metadados, encerramento sujo e casos ambíguos exigem revisão se houver
divergência. Uma exclusão terminal prevalece mesmo que o ID volte ao índice.

**Quarentena.** O Studio tenta retomar `staged` e `index_removed` ao abrir.
Feche arquivos em uso e confira permissões antes de reiniciar. `blocked`
exige inspeção do backup e das pastas. `untracked` identifica uma pasta com o
padrão de quarentena na raiz sem registro ativo. O diagnóstico conta
pendências sem percorrer essas árvores ou estimar espaço em bytes. A
referência pode reservar IDs em quarentena, sem guardar instruções para
apagar caminhos. Um aceite não remove uma quarentena.

## Rollback consistente

1. Feche Studio, servidor e coordenador. Confirme a liberação da trava.
   Anote caminho, usuário, versão, hash do índice e presença da referência.
2. Copie a raiz inteira, incluindo arquivos ocultos e backups, para outro
   local privado. No Windows, use `robocopy "<raiz>" "<backup>\raiz" /E /COPY:DAT /DCOPY:T /XJ /R:0 /W:0`.
   Copie também as pastas externas referenciadas e a referência desta raiz
   ou registre que ainda não existia. Verifique os hashes e a completude.
3. Para voltar, preserve separadamente o estado posterior. Com o Studio
   fechado, reponha a cópia em uma pasta vazia no caminho original e
   restaure a referência correspondente. Se antes não havia referência,
   guarde a posterior junto ao estado posterior. Preserve as referências
   dos demais armazenamentos. Não sobreponha árvores de gerações diferentes.
4. Confira os hashes, abra a versão antiga, verifique um documento e reabra
   um projeto arquivado. Feche-a antes de conferir a Integridade no novo.
   O teste `tests/p05/compat_versions.py` exercita essa sequência em cópias.

Se apenas a raiz voltar, o novo reconhece um índice inicial conhecido sem
registro ou uma geração anterior em uma raiz substituída. Preserva a referência
anterior em backup, renova a geração e mantém a sequência acima das fontes
restantes. Em uma cópia do par confirmado, o índice ou seu backup imediato
pode comprovar a restauração mesmo após uma reabertura pelo antigo. Na
regressão sem prova de substituição física, vale a projeção confirmada da
referência. Registros corrompidos não contam como ausentes. Uma referência
ilegível exige restaurar o par. Nunca apague o registro para liberar escrita.

## Contratos HTTP

- `GET /api/storage/health` mantém `issues` e `quarantine_count`. Em loopback,
  uma divergência elegível informa `target` e `revision`. A lista adicional
  `legacy_index_evidence` mostra decisões automáticas do histórico retido
  com `project_id`, `seq`, `prior`, `target`, `evidence` e `origin`. Não
  acrescenta bloqueios a `issues`. Eventos antigos sem prova explícita são
  omitidos. Fora do loopback a lista é vazia e `revision` é omitida.
- `POST /api/storage/accept-index` recebe exatamente
  `{"project_id":"ID","revision":"<64 hex>","confirm":true}`.
  A revisão vincula registro, índice, raiz e pasta. É também a chave de
  repetição. A resposta 200 contém `project_id`, `state` e `replayed`.
  O kernel mantém até 64 recibos por projeto. Uma revisão vencida retorna
  409. Confira novamente a Integridade antes de confirmar outra versão.
- `POST /api/projects/<id>/export` recebe
  `{"documents":["GDD.md","SCOPE.md"],"confirm":true}` e devolve em 200 um
  JSON `{"schema_version":1,"project_id":"ID","documents":{"GDD.md":"…","SCOPE.md":"…"}}`.
  Salve a resposta em local privado. Também são aceitos `PROJECT_BRIEF.md`,
  `REFERENCIAS.md` e `RELEASE.md`. O limite conjunto de 4 MiB em UTF-8 é
  aplicado aos originais antes das máscaras.
  Revise os textos antes de compartilhá-los. O conteúdo livre pode ser sensível.

Os dois POSTs exigem servidor e cliente em `127.0.0.1` e autorização Bearer
do proprietário. O modo coordenador não habilita essas operações. Falta de
autorização retorna 403, corpo inválido ou falta de confirmação retorna 400,
revisão malformada retorna 428, bloqueio de projeto retorna 409 e encerramento
retorna 503. Falha persistente da gravação do registro ou mudança detectada
na retomada retorna 409 com `code: "recovery_required"` e orientação em
`error`, inclusive na operação que detectou a falha. Outras falhas de
resultado incerto podem retornar 500. Confira a Integridade antes de repetir.
As respostas não incluem caminhos nem tokens internos.

### Máscaras no texto exportado

Se detectar a credencial do proprietário, o Studio recusa a exportação
inteira com 400. Para os demais padrões substitui o trecho por `[***]` na
cópia entregue, mantendo o documento local intacto. A lista inclui

- atribuições com `=` ou `:`, inclusive valores entre aspas, para chaves
  de API, chaves de acesso, segredos, tokens e senhas, como `api_key`,
  `X-API-Key`, `client_secret`, `AWS_SECRET_ACCESS_KEY` e `password`
- Bearer e JWT de três segmentos com cabeçalho iniciado por `eyJ`
- identificadores AWS com prefixos `AKIA` e `ASIA`, Google `AIza`, GitHub
  `ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_` e `github_pat_`, chaves iniciadas
  por `sk-`, inclusive `sk-proj-` e `sk-ant-`, GitLab `glpat-` e Slack `xox…-`
- blocos PEM, inclusive certificados. Se faltar o fechamento, o restante
  do documento também fica oculto.

O filtro é heurístico. Pode mascarar exemplos, texto comum e até nomes de
campos. Segredos sem rótulo, fragmentados ou com codificação diferente podem
passar. Revise a cópia antes de compartilhá-la.

### Por que o formato de exportação mudou

O commit `f058bfc464c6a07654d7edb4b6c38df556392ac0` retirou uma cópia
recursiva experimental condicionada a uma variável de ambiente. A versão
anterior classificava nomes, extensões e cabeçalhos SQLite. Isso não garante
que um arquivo privado renomeado, um log ou outro artefato local seja seguro
para entrega. Foi prudente manter a árvore bloqueada. A recusa de toda
exportação é dispensável para documentos selecionados. O formato novo usa
lista fechada, verificação de vínculos e identidade, leitura sob L1 e lease
até o fim da resposta HTTP. Não inclui catálogo, históricos, arquivos
arbitrários ou o caminho de origem. O contrato antigo com `dest_dir` recebe
400 em loopback e não cria destinos. A exportação não substitui o backup.

## Desempenho observado

O revisor independente mediu a criação de **200 projetos** com Python 3.11,
em duas rodadas alternadas com a máquina ociosa.

| Versão | Rodada 1 | Rodada 2 |
|---|---:|---:|
| `78de37e` | 19,97 s | 17,70 s |
| `a3c9d397` | 7,91 s | 7,44 s |

### Medição própria do Codex

Medição de 21/12/2026 em Windows x64 build 26200, Ryzen 5 5500, 12
processadores lógicos, temporários em NTFS, Python 3.11.0 de 64 bits.
Antes corresponde a `78de37e776d3aae00cbf19df56a9fdf062bcf310`. Depois
corresponde a `a3c9d397`. Para 200 projetos o Codex mediu 20,25 s e 7,26 s
em uma rodada separada. As tabelas abaixo detalham essa medição própria.
Nenhuma dessas rodadas mede o custo da autocura desta revisão.

Uma execução por versão, uma raiz descartável por N, sem registro materializado
e sem projetos externos. Cada criação é uma amostra, do primeiro projeto até N.
Em seguida vêm 50 listagens e 50 gravações de 1.000 caracteres em GDD.md
nos primeiros 50 projetos. Tempos por operação em ms, p95 pela posição
arredondada para cima. Razão = antes / depois. Valores abaixo de 1 indicam
maior latência. A máquina era compartilhada e as rodadas não controlam a
carga de outros processos.

| N | Operação | Mediana antes | Mediana depois | Razão | p95 antes | p95 depois | Razão |
|---:|---|---:|---:|---:|---:|---:|---:|
| 50 | Criação | 42,590 | 31,306 | 1,360× | 55,943 | 38,951 | 1,436× |
| 50 | Lista | 1,343 | 1,337 | 1,004× | 2,174 | 1,980 | 1,098× |
| 50 | Escrita | 46,666 | 40,756 | 1,145× | 69,109 | 46,318 | 1,492× |
| 100 | Criação | 57,411 | 33,666 | 1,705× | 94,106 | 39,694 | 2,371× |
| 100 | Lista | 1,662 | 1,535 | 1,083× | 2,255 | 2,596 | 0,869× |
| 100 | Escrita | 51,907 | 45,444 | 1,142× | 58,380 | 49,746 | 1,174× |
| 200 | Criação | 94,055 | 36,110 | 2,605× | 177,962 | 47,167 | 3,773× |
| 200 | Lista | 3,652 | 3,228 | 1,131× | 4,898 | 4,011 | 1,221× |
| 200 | Escrita | 52,579 | 52,461 | 1,002× | 69,265 | 62,103 | 1,115× |
| 400 | Criação | 157,782 | 49,294 | 3,201× | 237,881 | 61,251 | 3,884× |
| 400 | Lista | 5,272 | 5,837 | 0,903× | 7,509 | 7,627 | 0,985× |
| 400 | Escrita | 68,447 | 67,860 | 1,009× | 82,198 | 79,133 | 1,039× |

| Projetos | Criação total antes (ms) | Depois (ms) | Razão |
|---:|---:|---:|---:|
| 50 | 2.072,446 | 1.547,644 | 1,34× |
| 100 | 5.887,963 | 3.304,100 | 1,78× |
| 200 | 20.247,684 | 7.264,006 | 2,79× |
| 400 | 56.889,941 | 19.648,710 | 2,90× |

A criação usa uma observação da raiz por operação, dispensa resolver
individualmente irmãos comuns de nome exato e mantém a verificação completa
para ausências, aliases, caminhos externos, quarentenas e pontos de
reanálise. O teste de ancestrais usa conjuntos e a cadeia de pais.
O custo de criar o lote ainda inclui ler e regravar um índice crescente.
A escrita filtra os candidatos pelo nome e só reaproveita a validação do
índice anterior quando o SHA dos bytes relidos coincide. Mantém as verificações
da raiz, o gancho de autorização, o backup e as trocas atômicas.

Para N=200 a mediana de escrita variou apenas 0,118 ms. Não há evidência de
ganho relevante nesse indicador. A listagem de 400 projetos ficou 0,565 ms
mais lenta na mediana. Como referência de revisão local, propõe-se p95
inferior a 100 ms por criação ou escrita até 400 projetos nesta máquina
e neste perfil. O maior p95 dessas operações foi 79,133 ms. Esse limite
é uma proposta para detectar regressões, sem efeito nos gates. Não inclui
o custo de transições, árvores de engines ou um registro já populado.

Na execução separada com `--profile`, 50 escritas em N=200 consumiram
3,959 s com a instrumentação. Foram 500 aberturas de arquivo (1,185 s de
tempo interno), 150 sincronizações (0,187 s), 150 substituições (0,149 s)
e 50 codificações do índice (0,885 s de tempo acumulado). A sincronização
sozinha não explica a latência. O custo inclui validar o documento, trocar
o Markdown, preservar a versão anterior do índice e gravar a nova. O perfil
adiciona custo às chamadas Python e não entra na comparação de medianas.
