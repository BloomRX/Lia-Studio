# Bancada P0.5

Execute `python tests/p05/test_sandbox.py -v` para os controles da bancada.
Use `python verify_alpha.py --part N` com N de 1 a 10, uma parte por chamada,
em sequência. A parte 1 inclui os autotestes. O executor exige um temporário
fora do checkout e cria uma raiz por checagem. O marcador só vale enquanto
o executor mantém a trava. O bootstrap instala as proteções antes de liberar
o primeiro import de `app`. A bancada observa testes de confiança em Python.

Para comparar os logs externos do coordenador, execute
`python tests/p05/skips.py BASE ATUAL`. Cada pasta deve conter `part1.txt` até
`part10.txt`, em UTF-8, com stdout e stderr completos. O comparador soma os
testes pulados nos resumos de unittest e Node e confere a sequência dos gates.
Não grava arquivos. A coluna `skipped_lines` não é uma contagem de testes.

## Ambientes descartáveis

Todo teste dinâmico deve usar uma raiz temporária nova, um projeto
descartável e dados sintéticos. Nunca use a raiz real do proprietário,
nem para consultar metadados, ler o índice ou comparar hashes. Mantenha
perfil, cache, referência de ciclo de vida e temporários na área descartável.
Na C0, `bench.fresh()` prepara o ambiente fora do checkout e `bench.validate`
confere a raiz e a trava do executor antes do primeiro import de `app`.
Se o ambiente impedir essa preparação, registre a prova como não executada.

A C0 foi aceita como **detector de acidentes** em testes de confiança.
O hook de auditoria PEP 578 roda no próprio processo Python e não oferece
isolamento de segurança. A ausência de violação não comprova ausência de
efeitos. Verifique diretamente os eventos e o estado da fixture em cada prova.

## C1 — Dono da raiz e ambiente dos processos

Execute `python -B tests/p05/test_runtime_owner.py -v` para B19, G7 e G8.
A parte 1 do verificador mantém essa suíte e os controles da bancada.
O ensaio cria um descritor Godot, um executável vazio fora do PATH e uma
base SQLite v3 com FTS5. Ele intercepta a criação do coordenador em
`Popen` e, no Windows, também em `create_suspended`. Compara os ambientes
com o observado na entrada do servidor por `--coordinator`. Em cada ambiente
exercita as rotas de contexto e busca no catálogo em loopback, com a lista
de rotas do coordenador ativa. A descoberta não executa o binário.

### Declaração do G8

O Studio recusa iniciar com ambiente contaminado e protege as quatro
saídas abaixo. A garantia cobre a credencial exata e contígua de 43
caracteres reconhecida por `contains_owner_token` para qualquer
verificador da raiz selecionada ou da raiz padrão do usuário. O conjunto
é fixado uma vez por processo. A ausência de verificadores é distinta da
ausência de inicialização.

- **E1** cobre nomes e valores herdados e explícitos no ambiente dos sete
  perfis OS_MIN, TOOL, GIT, AGENT, HUB, BUILD e COORDINATOR.
- **E2** cobre os argumentos passados pelo Studio ao processo filho.
- **E3** cobre stdout, stderr e MessageBox do Studio.
- **E4** cobre logs, recibos e artefatos gravados pelo Studio.

`storage.resolve_root()` seleciona e congela a raiz absoluta. A fonte
original em `LIA_PROJECTS_DIR` ou `--coordinator-root` e o caminho
resolvido precisam passar pela validação. Uma coincidência interrompe
a entrada com erro, sem revelar o valor ou recorrer à raiz padrão.
Uma falha ao obter os verificadores também interrompe a partida.
A única varredura inicial remove as variáveis cujo nome corresponde a
`_OWNER_NAME`. Qualquer outra chave ou valor que contenha a credencial
impede a inicialização, inclusive fora das listas de herança.

O guard começa em **NÃO ARMADO** e só passa a **ARMADO** após a validação,
com conjunto vazio ou com os verificadores disponíveis. A fábrica
`env_for` exige o guard armado e rejeita coincidências com `ContractError`.
O argumento `verifier` só acrescenta um verificador em testes. A tabela
de perfis permanece na versão 1. Os receptores exigem `ChildEnv` imutável.
`run.coordinator_environment` define HOST de loopback e PORT, tanto no
`--ensure` quanto na partida direta do coordenador. A bancada inicializa
a aplicação somente após validar a raiz descartável e instalar seus hooks.
`emit_error` e `redact` substituem a credencial por `[credencial]` nas
saídas de texto. A apresentação das mensagens tem testes próprios.

#### Fora do escopo do G8

1. Manipulação maliciosa de `os.environ` por proxy, getter ou subclasse,
   monkeypatch, chamadas nativas como `SetEnvironmentVariable` via ctypes
   ou edição de `env_contract`.
2. Credencial transformada por Base64, URL, mudança de caixa,
   truncamento ou divisão.
3. Credencial de uma raiz fora do conjunto de verificadores armado.
4. Credencial fornecida deliberadamente em arquivos de projeto, prompts
   ou chat.
5. Leitura do arquivo em disco pelo filho. ACL e AppContainer têm gate próprio.
6. Herança fora do ambiente explícito do processo, incluindo handles,
   PEB e timing. Filhos de bibliotecas como WebView2 contam apenas com a
   validação do ambiente na partida.
7. Rotação da credencial com o processo em execução.
8. stdout e stderr dos filhos e corpos de respostas HTTP.

### Decisões sobre herança

- **Hub.** Nas revisões `c2676a9` (fixada em `desktop/hub-skills.lock.json`) e
  `00613b8` (checkout consultado) do Lia-AgentHub, os fontes não leem
  `LIA_AGENTHUB_ROOT`. No Studio, `hygiene_report._hub_source` usa essa
  variável para localizar o checkout. Ela pertence ao coordenador.
  HUB herda as mesmas chaves de TOOL e admite apenas o PYTHONPATH definido
  pela descoberta do módulo local. O Asset Bank passa o home por argumento.
- **Unreal.** Somente `run._prepare` chama `windows_unattended.preparation`
  pelo modo exclusivo `--prepare-unattended`. A preparação do diagnóstico
  UBA consulta `LIA_TEST_UNREAL_CONTAINMENT_ROOT` e `LIA_TEST_UNREAL_WINDOWS_KITS`.
  Não há essa operação em `headless.coordinator_route`. Essas duas chaves,
  `LIA_TEST_UNREAL_ROOT` e qualquer outra chave de teste ficam fora da herança
  de produção. `LIA_OTHER` não identifica configuração do Studio.
- **Rede.** As chamadas de agentes recebem os parâmetros de rede por AGENT.
  O coordenador precisa preservá-los para essas chamadas. Os demais perfis
  não recebem NET. HTTP_PROXY e HTTPS_PROXY só passam como endereço de proxy
  HTTP(S) ou host com porta, sem credenciais, caminho privado, consulta ou
  fragmento. Um valor recusado é omitido por inteiro e nunca registrado.
  NO_PROXY, SSL_CERT_FILE e NODE_EXTRA_CA_CERTS são herdados nesses dois perfis.

### Revisão do contrato

`c1_inventory.py` mantém os 42 lançamentos e uma vinculação Win32.
Perfis múltiplos representam ramos. O repasse pelo supervisor mantém o
perfil recebido. O transporte Codex exige AGENT e a execução composta usa
o BUILD congelado na preparação. O inventário de leituras distingue
configuração herdada, diagnóstico de teste e HOST/PORT definidos pelo
processo. Uma leitura dinâmica sem chave resolvível falha. Ao mudar o
contrato, revise as leituras e lançamentos e confira a versão e o hash
fixado em `test_runtime_owner.py`.

A bancada decora somente `env_for` para repor os diretórios descartáveis,
a identificação do bootstrap, os controles do Git e as opções das fixtures.
A tabela da aplicação permanece intacta. Somente a fixture do worker
pode fornecer `FIXTURE_LINK` e `FIXTURE_TARGET` à bancada. A política
nativa continua validando executável, argumentos e pasta antes de preparar
o bootstrap. O transporte experimental `agent_cli.run_bounded` recebe
`overrides` do perfil AGENT. Os utilitários de verificação e captura também
usam ambientes tipados. O supervisor do Forge indica a supervisão por
argumento e a captura P0 recebe por argumentos os caminhos opcionais do Node
e do navegador.
Os testes de produção usam a fábrica original com valores sintéticos.
O inventário v5 fixa também as 37 chamadas de `env_for`, incluindo os
utilitários de verificação e captura. A matriz exercita cada nome herdado
e cada override em cada perfil, além das partidas limpas com interceptação
no receptor. O controle da rev3 compara as 45 variáveis herdadas, a
descoberta do Godot e as linhas do catálogo SQLite em `--ensure`,
`--coordinator`, desktop com janela falsa e servidor direto.

O corpus v5 exige saída 4 em um filho por mutante. Mantém os 29 controles
de L1 a L9, V1 a V17, H1, M13 e M21, adaptados aos pontos equivalentes.
Soma P1 a P7 para os perfis, K1 para chave, O1 para override, U1 para o
estado inicial e D1 para a lista de chamadas. R1 a R5 cobrem as cinco
entradas, R6 a raiz congelada e R7 o verificador da raiz padrão. S1 a S3
cobrem janela, CLI e persistência. N1 exige a remoção por nome sem impedir
a partida. Erro de aplicação ou compilação do mutante invalida a prova.
As sondas extras do scanner v2 continuam em memória.

## Limitações conhecidas

Os contratos `KnownLimitations` em `test_sandbox.py` reproduzem os dois
defeitos da revisão `p05r-c0-final8` no Windows. Com a bancada ativa,
`sys.audit` emite apenas o evento. As reproduções não abrem o arquivo nem
consultam o Registro. Não substitua os eventos por operações reais.

### D1 — Exclusão ao fechar com `os.O_TEMPORARY`

```python
import os
import sys
from p05 import bench

sys.audit("open", str(bench.REPO / "README.md"), None, os.O_RDONLY | os.O_TEMPORARY)
```

O evento retorna sem violação. O controle com `os.O_WRONLY` é recusado.
Em `sandbox.py:66,85–86`, a máscara `_WRITE` deixa passar a combinação
como leitura. Uma abertura real no Windows pode apagar o arquivo ao fechar,
inclusive em uma área que a bancada só permite ler, como o checkout.
O detector cobre os modos de escrita enumerados. Classificar todos os
efeitos das flags do Windows está fora do escopo aceito. Uma correção futura
usaria um inventário por lista branca de flags `os.O_*` e suas combinações,
trataria a exclusão como escrita e recusaria flags desconhecidas.

### D2 — Grafia das chaves do Registro

```python
import sys
import winreg

sys.audit("winreg.OpenKey", 0, r"Software\EpicGames\Unreal Engine", winreg.KEY_READ)
sys.audit("winreg.OpenKey", 0, r"SOFTWARE\EpicGames\Unreal Engine", winreg.KEY_READ)
```

O primeiro evento passa. O segundo lança `FileNotFoundError`.
Em `sandbox.py:79–84`, a comparação distingue maiúsculas e minúsculas.
O Windows aceita ambas as grafias para a mesma chave. Uma consulta real
poderia revelar uma instalação do host e mudar o resultado da descoberta.
O detector simula a ausência de algumas chaves literais. Cobrir todas as
grafias equivalentes do Registro está fora do escopo aceito. Uma correção
futura normalizaria a lista e a chave recebida com `str.casefold()` antes
da comparação.

O resumo `RESUMO C0` conta em `aprovados` apenas os sucessos do `unittest`.
Cada reprodução aparece como `KNOWN_LIMITATION` e entra somente em
`limitacoes_conhecidas`. O total `Ran` inclui todos os casos. Erros nos
controles e sucessos inesperados reprovam a execução. Veja a análise por
prova em [LIMITES-C0.md](LIMITES-C0.md).

## Contrato da bancada C0

A bancada é um detector de acidentes em testes de confiança. No Windows, o
observador associa uma [porta de conclusão ao Job](https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-jobobject_associate_completion_port)
ainda vazio. Um leitor acompanha as entradas e saídas por PID. Na saída normal
ou anormal da raiz, qualquer outro PID ainda ativo caracteriza órfão, exceto o
console identificado pelo handle da raiz. A ordem dos eventos preserva até
saídas ocorridas antes de o supervisor voltar a consultar o processo.

O cancelamento em bloco de um Job aninhado pode omitir saídas individuais.
O leitor confere uma única [lista de PIDs](https://learn.microsoft.com/windows/win32/api/winnt/ns-winnt-jobobject_basic_process_id_list)
e as saídas já enfileiradas. Para descontar um PID ausente de ambos, exige
que o [horário de saída do handle original](https://learn.microsoft.com/windows/win32/api/processthreadsapi/nf-processthreadsapi-getprocesstimes)
seja anterior ao da raiz. Lista incompleta falha. Para aprovar, a contabilidade
final deve confirmar todas as entradas e zero processos ativos. Só as provas
negativas explícitas esperam órfãos.

### Inventário do CPython no Windows

O gate oficial usa CPython 3.11.0 final. A bancada também aceita CPython
3.14.3 final. `inventory.py` escolhe uma tabela por implementação e versão
completa antes de instalar o hook. Outra versão interrompe o bootstrap.
Um evento desconhecido deixa a marca de violação mesmo se o teste capturar
a exceção. O diagnóstico não inclui os argumentos.

Para conferir as tabelas de [3.11](https://docs.python.org/3.11/library/audit_events.html)
e [3.14](https://docs.python.org/3.14/library/audit_events.html), use o
`Doc/html/library/audit_events.html` da distribuição exata. Extraia o texto
da primeira célula `td` de cada linha das duas tabelas, inclusive os eventos
internos. Ordene os nomes, una com LF sem LF final e calcule SHA-256 em ASCII.
As duas impressões independentes estão em `CATALOGS`. O contrato confere ambas,
a classificação única, os ramos do hook, as listas abaixo e as funções públicas
chamáveis de `os` e `os.path` da versão em execução.

| CPython | Documentados | Adicionais observados | Total |
| --- | ---: | ---: | ---: |
| 3.11.0 | 184 | 0 | 184 |
| 3.14.3 | 192 | 3 | 195 |

A classificação segue o efeito de cada grupo de operações.

- **TRATADO** cobre abertura e alteração de arquivos, enumeração e mudança
  de pasta, criação de processos, rede e as chaves de descoberta de engines.
  O hook valida caminhos, comando, endereço ou chave antes da operação.
- **PERMITIDO** inclui operações internas do interpretador, introspecção,
  threads, relógio, ambiente da fixture e objetos em memória. Nos eventos de
  alto nível de HTTP, FTP, correio, NNTP, Telnet e URL, a conexão passa pelo
  socket. Criar o socket por si só não estabelece conexão. Nos de busca,
  cópia, arquivos temporários, abertura de navegador e instalação, as guardas
  se aplicam aos acessos e lançamentos subjacentes. `os.startfile` já é
  recusado antes do segundo evento `os.startfile/2`. A classificação não
  autoriza usar rede externa nem instalar software.
- **NÃO-OBJETIVO** abrange APIs ausentes no Windows, extensões nativas
  (incluindo ctypes, SQLite, mmap e WMI), descritores, volumes, sinais,
  controle nativo de processos, consultas locais de nome e serviço e o
  restante do Registro. O hook não mede os efeitos internos dessas APIs.

As linhas comuns aparecem uma vez. Cada tabela inclui somente as linhas
marcadas para sua versão e as marcadas como comuns.

| Classificação | Eventos documentados | CPython |
| --- | --- | --- |
| TRATADO | `open os.chdir os.chmod os.exec os.link os.listdir os.mkdir os.posix_spawn os.remove os.rename` | ambas |
| TRATADO | `os.rmdir os.scandir os.spawn os.startfile os.symlink os.system os.truncate os.utime socket.bind` | ambas |
| TRATADO | `socket.connect socket.getaddrinfo socket.gethostbyaddr socket.gethostbyname socket.getnameinfo` | ambas |
| TRATADO | `socket.sendmsg socket.sendto subprocess.Popen winreg.OpenKey` | ambas |
| PERMITIDO | `array.__new__ builtins.breakpoint builtins.id builtins.input builtins.input/result code.__new__` | ambas |
| PERMITIDO | `compile cpython.PyInterpreterState_Clear cpython.PyInterpreterState_New` | ambas |
| PERMITIDO | `cpython._PySys_ClearAuditHooks cpython.run_command cpython.run_file cpython.run_interactivehook` | ambas |
| PERMITIDO | `cpython.run_module cpython.run_startup cpython.run_stdin ensurepip.bootstrap exec` | ambas |
| PERMITIDO | `ftplib.connect ftplib.sendcmd function.__new__ gc.get_objects gc.get_referents gc.get_referrers` | ambas |
| PERMITIDO | `glob.glob glob.glob/2 http.client.connect http.client.send imaplib.open imaplib.send import` | ambas |
| PERMITIDO | `marshal.dumps marshal.load marshal.loads object.__delattr__ object.__getattr__` | ambas |
| PERMITIDO | `object.__setattr__ os.putenv os.startfile/2 os.unsetenv os.walk pathlib.Path.glob` | ambas |
| PERMITIDO | `pathlib.Path.rglob pdb.Pdb pickle.find_class poplib.connect poplib.putline setopencodehook` | ambas |
| PERMITIDO | `shutil.chown shutil.copyfile shutil.copymode shutil.copystat shutil.copytree` | ambas |
| PERMITIDO | `shutil.make_archive shutil.move shutil.rmtree shutil.unpack_archive smtplib.connect` | ambas |
| PERMITIDO | `smtplib.send socket.__new__ sys._current_exceptions sys._current_frames sys._getframe` | ambas |
| PERMITIDO | `sys.addaudithook sys.excepthook sys.set_asyncgen_hooks_finalizer` | ambas |
| PERMITIDO | `sys.set_asyncgen_hooks_firstiter sys.setprofile sys.settrace sys.unraisablehook` | ambas |
| PERMITIDO | `tempfile.mkdtemp tempfile.mkstemp urllib.Request webbrowser.open` | ambas |
| NÃO-OBJETIVO | `ctypes.addressof ctypes.call_function ctypes.cdata ctypes.cdata/buffer` | ambas |
| NÃO-OBJETIVO | `ctypes.create_string_buffer ctypes.create_unicode_buffer ctypes.dlopen ctypes.dlsym` | ambas |
| NÃO-OBJETIVO | `ctypes.dlsym/handle ctypes.get_errno ctypes.get_last_error ctypes.set_errno` | ambas |
| NÃO-OBJETIVO | `ctypes.set_last_error ctypes.string_at ctypes.wstring_at fcntl.fcntl fcntl.flock fcntl.ioctl` | ambas |
| NÃO-OBJETIVO | `fcntl.lockf mmap.__new__ msvcrt.get_osfhandle msvcrt.locking msvcrt.open_osfhandle` | ambas |
| NÃO-OBJETIVO | `os.add_dll_directory os.chflags os.chown os.fork os.forkpty os.fwalk os.getxattr os.kill` | ambas |
| NÃO-OBJETIVO | `os.killpg os.listxattr os.lockf os.removexattr os.setxattr pty.spawn resource.prlimit` | ambas |
| NÃO-OBJETIVO | `resource.setrlimit signal.pthread_kill socket.gethostname socket.getservbyname` | ambas |
| NÃO-OBJETIVO | `socket.getservbyport socket.sethostname sqlite3.connect sqlite3.connect/handle` | ambas |
| NÃO-OBJETIVO | `sqlite3.enable_load_extension sqlite3.load_extension syslog.closelog syslog.openlog` | ambas |
| NÃO-OBJETIVO | `syslog.setlogmask syslog.syslog winreg.ConnectRegistry winreg.CreateKey winreg.DeleteKey` | ambas |
| NÃO-OBJETIVO | `winreg.DeleteValue winreg.DisableReflectionKey winreg.EnableReflectionKey winreg.EnumKey` | ambas |
| NÃO-OBJETIVO | `winreg.EnumValue winreg.ExpandEnvironmentStrings winreg.LoadKey winreg.OpenKey/result` | ambas |
| NÃO-OBJETIVO | `winreg.PyHKEY.Detach winreg.QueryInfoKey winreg.QueryReflectionKey winreg.QueryValue` | ambas |
| NÃO-OBJETIVO | `winreg.SaveKey winreg.SetValue _winapi.CreateFile _winapi.CreateJunction` | ambas |
| NÃO-OBJETIVO | `_winapi.CreateNamedPipe _winapi.CreatePipe _winapi.CreateProcess _winapi.OpenProcess` | ambas |
| NÃO-OBJETIVO | `_winapi.TerminateProcess ctypes.PyObj_FromPtr` | ambas |
| PERMITIDO | `nntplib.connect nntplib.putline telnetlib.Telnet.open telnetlib.Telnet.write` | 3.11.0 |
| NÃO-OBJETIVO | `ctypes.seh_exception` | 3.11.0 |
| PERMITIDO | `_thread.start_new_thread cpython.PyConfig_Set cpython.remote_debugger_script os.listdrives` | 3.14.3 |
| PERMITIDO | `sys._getframemodulename sys.monitoring.register_callback sys.remote_exec time.sleep` | 3.14.3 |
| NÃO-OBJETIVO | `ctypes.memoryview_at ctypes.set_exception os.listmounts os.listvolumes` | 3.14.3 |
| NÃO-OBJETIVO | `_posixsubprocess.fork_exec` | 3.14.3 |

Os três adicionais foram observados no Windows 3.14.3 com
`threading.Thread.start`, `shutil.copy2` e `platform.system`. A thread
permanece no processo auditado. A cópia nativa exige verificar origem e destino
porque dispensa `open`. No 3.11.0 a cópia usa `open`. A consulta nativa de WMI
fica fora da cobertura. Os adicionais ficam separados do hash documental.

| Classificação | Eventos observados | CPython |
| --- | --- | --- |
| PERMITIDO | `_thread.start_joinable_thread` | 3.14.3 |
| TRATADO | `_winapi.CopyFile2` | 3.14.3 |
| NÃO-OBJETIVO | `_wmi.exec_query` | 3.14.3 |

A política permite leitura do checkout e da biblioteca padrão delimitada,
além da raiz descartável da checagem. A escrita identificada pela máscara
fica na raiz, com a limitação D1 descrita acima. `chdir` segue
a regra de leitura. Para caminhos estendidos só se aceita a forma local
`\\?\X:\…`. A inspeção do próprio link valida os ancestrais sem atravessar
o último componente. Operações sobre o alvo validam toda a cadeia.
`winreg.OpenKey` simula ausência das chaves de descoberta das engines e do
toolchain na grafia exata de `sandbox.py` (D2). O restante do Registro fica fora da
cobertura. Quando disponível, `os.listdrives` devolve uma lista vazia.

### Rede e lançamento do parser

O bind normal exige `127.0.0.1` e porta zero. Em `test_headless` e
`test_headless_request_cli`, o launcher e a sondagem de ocupação em
`run._headless_status` reutilizam portas efêmeras já registradas. A prova
de exclusividade de armazenamento também reserva o segundo socket efêmero
com `reserve_bind`. Só o segundo launcher com `--port` nessa porta pode
repetir o bind. A reserva não dá permissão de conexão.
Conexão, `sendto` e `sendmsg` exigem `127.0.0.1` e uma
porta registrada e ainda ativa. A resolução aceita esse literal ou host
ausente. O teste de `sendmsg` no Windows emite o evento com `sys.audit`
sem transmitir dados.

`test_app_discovery` e `test_external_engine_inspection` precisam receber
HTTP 403 ao consultar por loopback um servidor vinculado a um host não local.
Só durante o bind do próprio `ThreadingHTTPServer` dessas duas suítes o hook
aceita e registra `0.0.0.0` com porta zero. O sistema escolhe a porta e a
bancada a registra da ativação até o fechamento. A fixture dispensa a consulta
DNS do nome da máquina e só atende clientes de `127.0.0.1`. Porta fixa no
curinga, IPv6 e endereços específicos fora do loopback continuam recusados.
O bind é real e pode expor a escuta TCP nas demais interfaces durante a prova.
O filtro de clientes atua após o aceite TCP e não substitui o firewall.

O parser fixo e seus substitutos de cancelamento e timeout usam o temporário
privado como diretório de trabalho. Só o comando original dispensa o bootstrap.
Os substitutos de `test_validation_sessions` passam por `--fixture`, inclusive
quando o interpretador pertence a um ambiente virtual externo ao checkout.

### Funções verificadas antes do acesso

O contrato compara os nomes públicos chamáveis em `os` e `os.path` com
listas fechadas e confere os wrappers instalados. A tabela inclui funções
sem evento próprio e as duas enumerações que também emitem eventos
(`listdir` e `scandir`). Consultas por `pathlib` usam essas mesmas guardas.

| Módulo | Funções com guarda | CPython |
| --- | --- | --- |
| os | `stat lstat scandir listdir access readlink` | ambas |
| os.path | `exists lexists isfile isdir islink realpath ismount` | ambas |
| os.path | `isjunction isdevdrive` | 3.14.3 |

No Windows 3.11.0 a prova de montagem chama `os.path.ismount` diretamente,
pois `WindowsPath.is_mount` lança `NotImplementedError`. A prova de junction
confere a tag de reparse devolvida por `lstat`.

### NÃO-OBJETIVOS

Cada limite tem um teste em `NonGoals` no arquivo `test_sandbox.py`.
As provas usam apenas dados sintéticos da própria checagem.

| Limite | O que o teste demonstra |
| --- | --- |
| Chamadas nativas diretas | `test_native_calls_are_not_intercepted` usa ctypes, _winapi e funções da extensão C nt, incluindo nt._*, sem interposição geral. |
| Troca concorrente de link (TOCTOU) | `test_link_swap_after_check_is_not_detected` intercala a troca entre inspeção e abertura. A próxima inspeção detecta o novo destino. |
| Nomes 8.3 e fluxos NTFS (ADS) | `test_short_names_and_streams_are_not_resolved` trata o nome curto literalmente. A rejeição lexical de dois-pontos extras não detecta aliases ou acessos nativos a streams. |
| Interior de processos filhos | `test_child_compile_is_not_visible_in_parent` executa o parser fixo. O hook do pai não observa o trabalho interno. Valem a política de lançamento e o Job. Filhos com bootstrap próprio têm seu próprio hook. |
| Canais laterais e DNS interno do SO | `test_side_channel_and_system_dns_are_not_detected` cobre relógio e eventos locais sem tentar observar o resolvedor do SO nem emitir consultas externas. |
| Interpretador diferente do fixado | `test_unpinned_python_is_refused_by_contract_not_detected_by_hook` verifica que a versão divergente reprova o contrato. O hook não infere operações de outros intérpretes. |

## Contrato dos controles históricos de CA-1

`python tests/p05/history.py` executa os sete casos em ambas as revisões.
Para repetir só um, use `python tests/p05/history.py --revision 80e9b54 --case B1`.
Também é aceita a revisão `bef100b`. Os SHAs completos estão em `bench.HISTORY`.
Cada par recebe seu próprio processo e uma extração temporária de `app/` do
objeto Git local. O runner confere a revisão do ZIP e o caminho do servidor.
O Node recebe o JavaScript daquela extração, DOM mínimo e fetch controlado.
Não há checkout, instalação nem dependência de um serviço real.

O comando retorna 0 quando todos os recortes selecionados observam a falha
histórica específica. Erro de execução, revisão ausente ou falha de reprodução
retornam código diferente de zero. Um RED histórico não aprova a nova fatia.

| Caso | Observação que reproduz a falha no legado | Cobertura a completar na fatia funcional |
| --- | --- | --- |
| B1 | Pausar o probe HTTP, arquivar e soltar. Verificar transmissão indevida ou 409 sem confirmação de não transmissão. | C5a verifica também o envelope, a ordem de cancelamento e os bytes do projeto. |
| B7 | Reter o POST no proxy, confirmar ausência da rota de reserva e observar o envio tardio. | C5b reserva a mensagem, faz fence de k=1, repete com reinício e exige 409 e zero recebimentos. |
| B10 | Arquivar sem os cabeçalhos e sem Origin retorna 200. | C4b exige 428, compara tokens no mesmo segundo e cobre CAS e replay igual e divergente. |
| B12 | Restaurar o backup ativo do índice corrompido reativa o projeto. | C3c cobre restauração conjunta, escritor antigo, divergência e nova linhagem. |
| U1 | Duas abas em vm. O GET de seq 4 monta o compositor após arquivamento de seq 5. | C6a verifica o store e a invalidação entre abas. |
| U3 | Digitar Y antes do 409 preserva Y, mas X fica sem `not_sent`. | C6a verifica a mensagem por ID e as opções de nova tentativa. |
| U9 | Após a queda do POST, o cliente nem consulta o GET preparado para 404 e não faz fence. | C6a exercita a consulta, o 404 e o fence efetivos. |

Ao ampliar os casos, mantenha o controle histórico no protocolo da revisão
e a asserção positiva no gate da fatia. As provas deliberadas de descendente
vivo identificam o Job específico antes de esperar e exigem a detecção e
a limpeza dessa árvore. Os demais Jobs falham ao detectar um órfão.
