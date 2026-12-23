# Contas e papéis no Lia Studio

## Autoridade e limites

O Studio registra em `agent_accounts.json` a declaração de uso exclusivo da franquia. A data fica em `agent_account_declarations.json`, por ID de conta, sob a mesma trava. Ao abrir um cadastro de desenvolvimento com `declared_at`, o Studio separa as datas para manter a compatibilidade com a versão anterior. Se o arquivo de datas estiver ausente, inválido ou em versão desconhecida, **Mais ações** mostra “data indisponível”. Retirar a declaração, mudar de identidade, desconectar ou remover a conta elimina a data correspondente.

A declaração não comprova a cobrança do provedor. Selecionar uma conta para um papel não altera a conta padrão nem concede acesso a um projeto.

O Conductor lê o registro pelo contrato local v1. A fila durável continua no AletheFila `68ab9d7`. O passe faz propostas, sem chamar modelos. Somente gates locais já autorizados seguem o fluxo de [coordenação determinística](COORDENACAO-DETERMINISTICA.md). A adoção abaixo não instala nada, não muda agendamentos e não libera despacho de planos.

## Papéis e configuração

Em **Configurações → Contas e agentes**, use **Adicionar conta** para vincular um perfil ou entrar pelo cliente oficial. **Verificar** atualiza a leitura. Versões e higiene ficam em **Detalhes avançados**.
Na janela do Studio, **Quem faz o quê** carrega automaticamente. Escolha conta, modelo e esforço e salve. Confira o antes e o depois de todos os papéis alterados em uma única confirmação do Windows. Se recusar, as escolhas continuam na tela.

| Papel | Campo | Sem preferência salva |
| --- | --- | --- |
| Principal / chat | `chat` | Ollama local, sem modelo pré-selecionado |
| Coordenador | `coordinator` | Claude externo temporário se houver uma única conta habilitada dele ou uma padrão. Sem escolha ambígua |
| Executores e subagentes | `executors` | Lista das contas habilitadas, sujeita à admissão |

Uma seleção tem `agent`, `account_id`, `model` e `effort`. Modelo e esforço vazios indicam o padrão do cliente. Informar esforço exige modelo. Cada conta aparece no máximo uma vez na lista de executores. Use `null` para desmarcar chat ou coordenador e `[]` para retirar todos os executores. Alterar um papel preserva os outros, inclusive uma escolha temporariamente indisponível. Nenhum papel procura um fornecedor pago alternativo.

- **Codex** usa o catálogo verificado para aquela conta e aquele executável. O resumo antigo não comprova a ausência de créditos extras. Se a prova faltar ou vencer, use a verificação oficial de Contas e agentes em ambiente autorizado. A ausência de prova bloqueia a seleção. Não preencha saldos à mão.
- **Claude Code** permite escolher um apelido ou uma versão fixa nos três papéis. A presença no catálogo indica que o Studio reconhece o modelo. A disponibilidade depende da conta e do plano.
- **Ollama** usa `agent=ollama`, `account_id=local`, um nome listado e esforço vazio. Marque a consulta local ao carregar e salvar. A consulta explícita usa o diagnóstico de tags em loopback, sem inferência. A presença na lista não comprova execução gratuita. O adaptador atual só oferece chat.
- **Agy, Copilot e OpenCode** podem ser declarados como executores, com `agent` e `account_id` iguais a `agy`, `copilot` ou `opencode`, modelo e esforço vazios. Permanecem indisponíveis até homologação.

### Modelos do Claude Code

| Seleção | Valor enviado ao cliente |
| --- | --- |
| Padrão | O Studio omite o modelo e o esforço. |
| Apelido | `haiku`, `opus` ou `sonnet` acompanha a versão atual escolhida pelo cliente. |
| Versão fixa | `claude-opus-5-6`, `claude-sonnet-5-6`, `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` ou `claude-fable-5-2` solicita o ID exato. |

`coordination_profiles.CLAUDE` reúne os apelidos de `agent_brief.TIER_MODEL` e os IDs fixos. O contrato de contas v1 e os seletores usam esse catálogo. As preferências existentes mantêm o valor gravado, inclusive o texto vazio. O Studio valida `--effort` para o cliente Claude independentemente de `--model`. Aceita o padrão vazio ou `low`, `medium`, `high`, `xhigh`, `max` e `ultracode` para os dois tipos de seleção. O suporte de cada combinação no provedor permanece sem confirmação.

Nas opções de Claude, `aliases` identifica os apelidos e `observed_models` relaciona cada seleção aos IDs conhecidos com tokens de entrada, saída ou cache em `result.modelUsage` de execuções concluídas da mesma conta, perfil e identidade. **Uso observado nesta conta** descreve o histórico. Uma execução pode incluir vários modelos. O histórico não garante acesso hoje nem prevê qual versão um apelido usará na próxima vez.

Sem esse recibo, a interface indica **Não verificado nesta conta**. O terminal nativo atual registra a escolha e a confirmação de identidade, sem fornecer `modelUsage`. O Studio não consulta o provedor para descobrir versões, não reabre sessões e não transfere observações entre contas. Esses dados de exibição ficam fora das preferências gravadas, das janelas de franquia e do contrato v1 de exportação.

Quando há uma conta Claude com identidade, cada GET ou PUT bem-sucedido de papéis lê o índice uma vez sob a trava da raiz. A consulta reutiliza as entradas validadas apenas nessa operação. Cada pasta e arquivo passa pelas mesmas verificações da leitura individual. O tempo sob a trava ainda depende do número de projetos e do volume dos históricos.

Se um histórico estiver ilegível ou contiver um registro inválido, o Studio desconsidera o histórico inteiro daquele projeto e mantém as observações dos demais. Se o índice estiver indisponível, a resposta fica sem observações. Essas falhas de leitura opcional preservam o resultado da gravação e a revisão devolvida pelo PUT.

### HTTP e CLI

`GET /api/preferences/roles` e `PUT /api/preferences/roles` exigem servidor e cliente em `127.0.0.1`. Fora da janela autenticada, ambos exigem Bearer do proprietário. Na janela, o GET é direto e o PUT com mudanças retorna uma prévia `role_preferences`. Reenvie o mesmo corpo com o `consent_id` aprovado, de uso único. Em caso de 409, recarregue e confira uma nova prévia. O coordenador sozinho não recebe acesso administrativo. O cabeçalho opcional `X-Lia-Probe-Local: 1` confirma a consulta ao Ollama. A resposta contém `version`, `revision`, `configured`, `roles` e `options`. Cada entrada resolvida indica `selection`, `available` e `reason`. O PUT recebe a revisão do GET e apenas os papéis alterados. Respostas possíveis incluem 200, 400 para seleção inválida, 403 para autorização ou origem recusada e 409 para revisão desatualizada.

Exemplo de corpo com valores ilustrativos. Use o ID e o catálogo devolvidos pelo Studio.

```json
{
  "version": 1,
  "revision": "<revision do GET>",
  "roles": {
    "coordinator": {
      "agent": "claude",
      "account_id": "0123456789abcdef0123456789abcdef",
      "model": "sonnet",
      "effort": "medium"
    }
  }
}
```

Na raiz do checkout, com Python 3.11, defina `$studio` como a raiz absoluta local do armazenamento privado, onde está o registro. A CLI não presume a pasta pessoal padrão. O operador local pode consultar sem servidor. Para alterações diretas, feche o Studio e use a CLI fora de worker. Ela toma a trava exclusiva da raiz. Com o Studio aberto, use a rota autenticada. O exemplo apenas grava uma preferência.

```powershell
$estado = python -B -m app.lia.coord roles-get --studio $studio | ConvertFrom-Json
$alteracao = @{version=1; revision=$estado.revision; roles=@{coordinator=$null}}
$alteracao | ConvertTo-Json -Depth 8 -Compress | python -B -m app.lia.coord roles-put --studio $studio --apply
```

Use `--probe-local` em `roles-get` e `roles-put` para confirmar a consulta local. O corpo de atualização entra por stdin. Mantenha credenciais fora dos argumentos, JSON e logs.

## Contrato de leitura v1

`python -B -m app.lia.coord accounts-export --studio $studio` produz na saída padrão a mesma visão privada usada em processo pelo passe. Não requer Alethe. O consumidor relê o registro a cada passe e antes da partida de gates. Uma exportação guardada não substitui a leitura atual.

- `version` é o inteiro 1. `accounts` indexa IDs opacos do Studio. Cada entrada traz agente, referência opaca de perfil, habilitação, preferência padrão, condição de assinatura, modelos e esforços, observação e motivo de bloqueio. `preferences` guarda a versão e as escolhas explícitas.
- `sha256` cobre o objeto sem esse campo. A serialização canônica é `json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")`. A soma verifica integridade e divergências. A confiança vem do armazenamento local protegido e da leitura direta do registro. SHA-256 sem chave não autentica autoria.
- `observation` contém o instante original e as janelas `5h` e `week` em percentual restante e instante de renovação, ou fica vazia. O Studio recusa crédito adicional, identidade divergente, conta desabilitada, limite atingido, amostra futura, parcial, vencida ou renovada. O passe aplica ainda a validade da política, o uso posterior à amostra, a margem e o custo do Alethe, a ocupação e o recuo da fila.
- A exportação omite caminhos, nomes das contas, dados de autenticação, identidade, prompts e respostas brutas. Trate os IDs e metadados como privados. Não versione as saídas.

`coordination_profiles.json` e `agent_capabilities.json` usam o envelope global de Storage, `schema_version=2`, dados v1, validação, escrita atômica e backup. O segundo guarda somente os modelos e esforços Codex aprovados na verificação e o hash que vincula esse catálogo à conta, perfil, identidade, resumo e executável. Não contém saldos. Uma prova ausente ou divergente não autoriza a conta. A leitura sem preferências calcula padrões em memória. A gravação usa requisição do kernel, trava da raiz e revisão otimista. Não cria projeto ou lease de execução.

## Migração sob a trava da fila

Execute primeiro em uma cópia privada e descartável da fila inicializada. Defina `$fila`, `$politica`, `$gates` (allowlist) e `$env:ALETHE_QUEUE_PY` com caminhos absolutos. Aponte a última variável para o script da distribuição conferida. Use o mesmo armazenamento e usuário do Studio. O operador verifica as correspondências na prévia. Antes de aplicar, suspenda os gatilhos e cadastros concorrentes na janela autorizada e espere a drenagem. Tarefas em execução ou leases de gate ou plano impedem a adoção.

```powershell
$opcoes = @('--dir', $fila, '--policy', $politica, '--studio', $studio)
python -B -m app.lia.coord accounts-migrate @opcoes
if ($LASTEXITCODE -ne 0) { throw 'Prévia recusada' }
# Após revisão e autorização da coordenação
python -B -m app.lia.coord accounts-migrate @opcoes --apply
if ($LASTEXITCODE -ne 0) { throw 'Adoção incompleta. Mantenha a fila parada.' }
python -B -m app.lia.coord accounts-check @opcoes
if ($LASTEXITCODE -ne 0) { throw 'Mapa divergente. Mantenha a fila parada.' }
python -B -m app.lia.coord quota --dir $fila --policy $politica
python -B -m app.lia.coord plan --dir $fila --policy $politica --gate-allowlist $gates
```

A primeira vinculação compara cada caminho legado de P1–P4 com o caminho do perfil Codex calculado pelo Studio. Nomes de exibição e ordem do cadastro não participam. Rótulo estranho, duplicação ou correspondência ausente impedem a adoção. Se houver `reserve_home`, inclua a política desde a prévia. A reserva também precisa corresponder ao registro e fica fora do mapa P1–P4.

1. O migrador preserva os bytes originais em `accounts.pre-studio.json`, sem sobrescrever um backup anterior.
2. Gera `accounts.json` no formato do Alethe e `coord-accounts.json` com versão, raiz, referências rótulo → ID e hashes canônicos do vínculo e do mapa. Esses arquivos ficam na fila privada. Cada substituição é atômica. Uma interrupção entre arquivos exige conferência antes de retomar.
3. O passe recalcula o mapa a partir do contrato e compara conteúdo e SHA-256. Divergência é erro. `accounts-check` retorna os rótulos, `sha256` do mapa e `contract_sha256` da visão atual. Uma mudança de permissão afeta a elegibilidade mesmo se os caminhos permanecerem iguais. Após rotação legítima do perfil da mesma conta, use `accounts-derive @opcoes` em prévia, confira, repita com `--apply` e rode `accounts-check`. O arquivo anterior deve conferir com o hash registrado.
4. Após adoção, o passe ignora `coord-quota.json` e recusa `quota --apply` e `--telemetry`. Retire o coletor legado dessa operação. A compatibilidade E1 continua disponível para filas ainda sem adoção. A política privada só pode restringir o registro. Mantenha as autorizações por tarefa e perfil e os bloqueios.

### Consumo pelo Conductor

`plan` e `admit --dry-run` retornam `roles`, os dois hashes e `executors` por tarefa proposta. O Alethe fixado admite planos com perfis Codex. Somente a interseção entre esses perfis, o papel executor, as permissões e a franquia concorre. O passe reutiliza a admissão de recursos e `agent_budget`. Cada regra de tarefa pode incluir `budget` com os limites suportados pelo Studio e `estimated_prompt_tokens` inteiro não negativo. O padrão é uma chamada. Limites de tokens sem estimativa ou cobertura necessária bloqueiam a proposta. O passe não abre o plano para estimar texto.

O `digest` com itens inclui `coordinator` e a disponibilidade atual. A escolha não altera o cursor dos sinais. O chat principal fica no contrato de papéis. Os transportes atuais continuam exigindo as confirmações da conversa e do projeto. Preferências não iniciam chat, sessão ou execução. O executor deve revalidar o contrato do projeto, a identidade, a franquia e as permissões no lançamento real. Uma leitura externa não vê reservas em memória de outro processo.

A fila em memória de `agent_runtime` e suas cadeias não recebem missões novas por este fluxo. A convergência prevista em E6 usa `Queue.add` sob a mesma trava. O despacho de planos no passe continua pendente de E9. O `tick` original independente não aplica as validações do Studio. A troca de autoridade de agendamento exige homologação separada.

## Recuperação e rollback

- Preferências corrompidas com backup válido podem ser recuperadas pelo operador com `python -B -m app.lia.coord roles-recover --studio $studio --apply`. Storage preserva o original e recusa versões futuras. Para voltar aos padrões, com o Studio fechado, retire o arquivo de preferências e seu backup juntos para guarda privada. A versão anterior ignora os dois arquivos globais novos.
- Para reverter a adoção, mantenha a fila drenada e os gatilhos parados. Preserve os arquivos da tentativa. Confira o backup original, restaure seus bytes em `accounts.json` e retire da fila o vínculo e o backup de adoção. Confira rótulos e caminhos antes de reativar o fluxo anterior. Em caso de backup parcial, restaure a cópia privada conferida antes da operação. Não edite `queue.json`, históricos ou locks.
- Queda da migração entre gravar `accounts.json` (MAP) e `coord-accounts.json` (LINK): a fila fica com o mapa novo sem o vínculo correspondente. Mantenha a fila parada e não edite `queue.json`, históricos ou locks. `accounts-check @opcoes` recusa essa divergência. Repetir `--apply` não serve, porque o migrador não sobrescreve `accounts.pre-studio.json`. Recuperação: guarde uma cópia privada de `accounts.pre-studio.json`, restaure os bytes dele em `accounts.json`, retire `coord-accounts.json` (se existir) e o backup, e repita prévia e `--apply`. Confira com `accounts-check` antes de reativar os gatilhos.
- O retorno ao fluxo E1 requer leitura válida de franquia pelo processo anterior. Não reaproveite uma medição antiga como se fosse nova.

## Verificação isolada

Com Python 3.11, TEMP curto e `ALETHE_QUEUE_PY` na distribuição conferida, rode em série. As fixtures criam contas, executáveis vazios e fila sintética em diretório temporário. Os mutantes são aplicados em memória. Sem a distribuição, os testes de projeção são omitidos.

```powershell
python -B -m unittest tests.test_coord_roles tests.test_coord_roles_mutants
node tests/test_coord_roles.cjs
node tests/test_agent_accounts_ui.cjs
node tests/test_agent_account_selection.cjs
node tests/test_v2_ui.cjs
```
