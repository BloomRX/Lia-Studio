# C0 e as provas de C1, C3a e C2

**Conclusão da leitura de código e do desenho** — D1 e D2 não invalidam
as provas listadas abaixo. Nenhuma requer abrir arquivos com `O_TEMPORARY`,
consultar o Registro do Windows ou usar chaves dele como entrada ou critério
de sucesso. Essa conclusão vale para as fixtures descartáveis descritas aqui.
A aprovação de cada fatia ainda exige executar suas provas.

## Escopo da análise

- C0 em `studio/p05r-c0` (`3293247`), todos os módulos Python de `tests/p05/`.
  A [reprodução de D1 e D2](README.md#limitações-conhecidas) usa eventos
  sintéticos. `sandbox.py:66,79–86` classifica a abertura pela máscara de
  escrita e compara quatro nomes literais de chave. `metadata.Paths.check`
  permite ler o checkout. No checkpoint, nenhum módulo da bancada usa
  `O_TEMPORARY`. As ocorrências de `winreg` estão na classificação de
  eventos (`inventory.py`) e no hook (`sandbox.py`). Os dois contratos
  acrescentados em `test_sandbox.py` apenas emitem eventos com `sys.audit`.
- C2 em `studio/p05r-c2` (`500fe48`), `tests/p05/test_locks.py` e os caminhos
  de aplicação chamados pelas provas de travas.
- `ARQ-P0.5-OPUS-v4.md`, §§5.12, 5.13, 7, 8 e 10, com a ordem de recuperação
  da §5.6. B19, B11u, B12u, B12v e B20b são especificações nas revisões
  examinadas. B20a e B20 têm código na C2.

Para toda execução dinâmica, use uma raiz temporária nova e um projeto
descartável. Jamais use a raiz real do proprietário. Em C0, `bench.fresh`
redireciona `LIA_PROJECTS_DIR`, perfis, `LOCALAPPDATA`, Hub e temporários.
`bootstrap.py` impede o import antecipado de `app`. `sandbox.py` valida a raiz,
instala o hook PEP 578 em processo e ativa `lockdep`. `fakes.Hooks` ordena
eventos, pausa threads e permite encerrar um filho em um ponto de queda.
As provas devem observar os efeitos da operação na fixture independentemente
de qualquer alerta da bancada.

## C1 · Dono da raiz

A §5.12 e CA-10 exigem exclusividade e ordem de encerramento.
`app/lia/local_server.py:163–206,229–242` abre `.lia-server` com `O_RDWR`
e, na criação, `O_CREAT`. No Windows, `msvcrt.locking` trava o primeiro byte.
A liberação decorre do desbloqueio ou do término do processo.

| Prova (§10.1) | O que observar | Dependência de D1 ou D2 |
| --- | --- | --- |
| B19(a) | Com o primeiro dono ativo, a segunda tentativa de adquirir a mesma trava deve ser recusada. | Nenhuma. Basta a trava na raiz temporária. |
| B19(b) | Fechar a WebView falsa com uma requisição lenta. Exigir `attach < request_end < join < claim_release`, `global_inflight == 0` antes da liberação e nenhuma escrita posterior. | Nenhuma. Medir a ordem e as escritas na fixture. `desktop.run_window` recebe a WebView diretamente. A consulta `webview2_available` pertence a `desktop.main` e fica fora da prova. |
| B19(c) | Recusar a preparação sem gravar com dono ativo, projeto arquivado, `diverged` ou pendência não resolvida. Reconciliar a pendência antes da decisão. | Nenhuma. A decisão usa a trava e o estado do projeto. Interceptar a preparação na fixture para verificar a recusa antes da descoberta de instalações (`run.py:383–405`, `windows_unattended.py:201–218`). |
| B19(d) | Importar `app.server` sem configurar e conferir que nenhum diretório foi criado. | Nenhuma. Comparar a árvore temporária antes e depois. A inicialização imediata em `app/server.py:54` é o ponto a substituir na C1. |
| B19(e) | Esgotar o prazo de 15 s. Verificar `unclean_shutdown`, saída 3, ausência de liberação explícita e de escrita posterior. | Nenhuma. O supervisor observa o filho, seu código de saída e o estado persistido. A trava termina com o processo. |

M13 e M21 (§10.3) alteram a sequência de B19(b). A falta de `attach` e
a escrita após `claim_release` são observáveis pela própria fixture.

## C3a · Registro e referência

O registro da §5.6 é `lia_lifecycle.json` na raiz do Studio. A referência
também é JSON e fica no `LOCALAPPDATA` descartável. O padrão atual de
`app/lia/storage.py:513–542,749–763` usa `mkstemp`, escrita, `fsync`,
fechamento, `os.replace` e limpeza explícita. A criação exclusiva prevista
usa `os.rename`. O temporário precisa sobreviver ao fechamento para a
renomeação e para a prova de recuperação.

| Prova (§10.1) | O que observar | Dependência de D1 ou D2 |
| --- | --- | --- |
| B11u | Simular queda em P1 (pendente), P2 (índice), P3 (confirmação), P4 (referência) e na renomeação exclusiva. Recuperar o estado anterior ou posterior inteiro e remover o órfão anterior ao claim. | Nenhuma. Conferir os arquivos e a limpeza explícita depois da reabertura. |
| B12u | Restaurar registro e `.bak` juntos ou manter `seq` com hash diferente. Em ambos, a referência vence e inicia nova linhagem. Recriar referência ausente e atualizar referência velha. | Nenhuma. Comparar conteúdo, `seq`, hash e linhagem dos JSON. M9 se revela pela linhagem inalterada. |
| B12v | Corromper o registro e fornecer `.bak` com `seq` diferente da referência. Todos os projetos devem ficar `diverged`. | Nenhuma. O resultado depende dos bytes e das sequências da fixture. |

## C2 · Travas

A §5.13 distingue a inversão entre L1 (`storage.stage_lock`) e
`agent_accounts._LOCK` da cadeia do callback de cancelamento. CA-2 e
a §10.1 incluem B20 dinâmico além de B20a e B20b listados na §7.

| Prova | O que observar em `test_locks.py` e no desenho | Dependência de D1 ou D2 |
| --- | --- | --- |
| B20a (estática) | `storage_writers`, `audit` e `test_b20a_*` (linhas 55–291) leem fontes e verificam a ordem L1 antes de `_LOCK` nos caminhos até `_save` e a escrita estruturada. | Nenhuma. A análise trabalha com AST em memória. Os falsos negativos de B20a apontados no checkpoint continuam pendentes. |
| B20 (dinâmica) | `run_b20`, `exercise` e `race` (376–557) põem `development_policy` e os escritores em barreiras. Cobrem criação, atualização, identidade, logout, remoção e login. Exigem gravação, progresso em menos de 5 s por disputa e estado final correto. | Nenhuma. O descritor `project.godot`, o Git local e os dados são descartáveis. `engine_actions` está vazio e a abertura de console é interceptada. `agent_accounts._save` usa o armazenamento JSON. |
| B20b (desenho) | Segurar L1, acionar `is_cancelled` no tick de um waiter falso e soltar L1. Exigir progresso, registro de `_wait_lock → refresh_lock → L1` e nenhuma espera da transição sob L1. | Nenhuma. `lockdep.ObservedLock.acquire` registra em memória as travas mantidas pela thread. O tick não precisa executar a engine ou descobrir instalações. |

Em B20, `headless.py:612–616` adquire L1 antes de `policy_accounts`
(`agent_accounts.py:901–904`). A prévia lê o descritor com `open("rb")`
em `engine_inspection.inspect_external`. `project_source.repository` chama
`unreal_adapter._git` para localizar o repositório, sem passar pela descoberta
de instalações. A prova auxiliar `test_login_rotation_after_logout` usa
armazenamento e execuções simulados (`test_locks.py:298–339`).
Nenhum desses caminhos requer D1 ou D2.

M12 inverte a ordem. `create_deadlock`
(`test_locks.py:365–373`) exige a barreira, o watchdog de 30 s e as duas
pilhas bloqueadas. Uma falha de preparação não comprova a inversão.

Para B20b, a cadeia passa por `engine_process.py:428–449`,
`windows_appcontainer.py:398–407` e `headless.py:967–975,742–744`.
`test_locks.py:29–33` descreve a observação ainda a fazer. O autoteste
`test_injected_clock_and_lock_observation` de C0 cobre apenas a aresta
L1 → `agent_accounts._LOCK`.

**Limite da integração** — `run_b20` cria `b20-<uuid>` sob o checkout
e chama o filho diretamente. Essa raiz é descartável, mas o contrato de C0
exige raiz fora do checkout (`bench.py:97–129`) e filho via `bench.BOOT`
(`launch.py:74–81`). A validação sob C0 precisa compatibilizar a fixture
da C2 com essas condições. Isso independe de D1 e D2.
