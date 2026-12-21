# Verificação do ciclo de vida

Receita de reprodução local em Windows, 21/12/2026, Python 3.11.0 x64.
Base `78de37e776d3aae00cbf19df56a9fdf062bcf310`, branch
`studio/c3c-ciclo-vida`, com alterações locais sem commit. O SHA da base
isolado não identifica o conteúdo modificado. Confira também os arquivos
novos antes de revisar ou repetir os gates.

Para comparar o conteúdo local antes de adicionar arquivos ao índice Git,
calcule o SHA-256 do conjunto de caminhos modificados e novos em ordem
lexicográfica, cada um seguido de NUL e do SHA-256 binário de seus bytes.
O resultado depende das terminações de linha do checkout.

```powershell
$paths = @(git ls-files -mo --exclude-standard)
python -I -B -c "import hashlib,sys,pathlib; print(hashlib.sha256(b''.join(p.encode()+b'\0'+hashlib.sha256(pathlib.Path(p).read_bytes()).digest() for p in sorted(set(sys.argv[1:])))).hexdigest())" @paths
```

## Preparação

Use um terminal PowerShell com Python 3.11 e TEMP externo ao repositório.
O lançador C0 cria raízes e perfis descartáveis por verificação. Os dois
scripts manuais configuram as próprias raízes temporárias. Use o caminho
físico do Node já instalado para que a bancada e o lançador comparem
o mesmo executável mesmo em instalações com alias.

```powershell
$env:GEMINI_API_KEY = $null
$env:GOOGLE_API_KEY = $null
$env:PYTHONUTF8 = '1'
$env:Path = (python -I -B -c "from pathlib import Path; import shutil; print(Path(shutil.which('node')).resolve().parent)") + ';' + $env:Path
git rev-parse HEAD
git status --short --branch
git diff --check
python -I -B -X utf8 tests/p05/compat_versions.py -v
python -I -B -X utf8 tests/p05/test_kernel.py LifecycleRecovery -v
python -I -B -X utf8 tests/p05/test_kernel.py -v
```

O teste manual de compatibilidade lê apenas dois módulos históricos com
`git cat-file blob` da revisão local indicada na [matriz](CICLO-DE-VIDA-RECUPERACAO.md).
Não usa checkout da versão antiga nem pede acesso remoto. Para comparar
desempenho use a mesma máquina e uma cópia limpa preexistente da base
como argumento do primeiro comando. Os tempos e razões estão na matriz.

```powershell
python -I -B tests/p05/perf_200.py "<checkout da base>"
python -I -B tests/p05/perf_200.py
python -I -B tests/p05/perf_200.py --profile
```

## Suítes individuais

O comando abaixo reproduz uma suíte por vez na bancada do repositório.
Substitua `core-all` pela chave da tabela. As contagens são por execução,
incluem skips e não somam repetições ou o subconjunto LifecycleRecovery.

```powershell
python -I -B -X utf8 -c "import sys; sys.path.insert(0,'.'); import verify_alpha as v; sys.exit(0 if v.run_check('core-all') else 1)"
```

| Chave ou prova manual | Resultado observado |
|---|---|
| `compat_versions.py` | 4 OK |
| `c3b_kernel` | 169 OK, incluindo LifecycleRecovery |
| `LifecycleRecovery` | 14 OK, incluindo 13 mutantes detectados por asserção |
| `c3a_registry` | 53 OK |
| `c3a_crashes` | 6 quedas e retomadas OK |
| `c3a_mutants` | 26/26 detectados |
| `runtime_owner` | 34 OK |
| `locks` | 20 OK de 21 na primeira rodada. B20 excedeu 180 s no processo de trabalho e passou isolado na repetição, com o mesmo limite |
| `sandbox` | 66, com 64 aprovados e 2 falhas esperadas já conhecidas da C0 |
| `core-all` | 120, com 12 skips |
| `forge_brief` | 5 OK |
| `draft_jobs` | 9, com 1 skip |
| `assets` | 10 OK |
| `development_policy_cli` | 19 OK |
| `parts` | 8 OK |
| `ui` e `v2_ui` | 1 e 70 OK no Node, sem navegador |

Os testes da CLI usam autenticação sintética e simulam a entrada no terminal.
As provas HTTP usam um servidor temporário em loopback. A matriz exercita
as rotinas de armazenamento históricas, sem iniciar o executável antigo.
As rodadas individuais acompanham o desenvolvimento e não equivalem a uma
rodada única sobre o futuro commit de integração.

Repetição isolada da prova B20 pelo mesmo supervisor, incluindo os controles
de ambiente. A suíte completa de travas não foi repetida em conjunto.

```powershell
python -I -B -X utf8 -c "import sys; sys.path.insert(0,'.'); import verify_alpha as v; sys.exit(0 if v.check('B20',[sys.executable,'tests/p05/test_locks.py','BarrierTests.test_b20_policy_and_accounts','-v']) else 1)"
```

## Coordenação

Após identificar a árvore exata da integração, execute cada linha em uma
chamada separada, em ordem e sem paralelismo. Os gates completos,
WebView2, capturas, empacotamento e engines reais não foram executados
nesta unidade. Não há avaliação de release.

```powershell
python verify_alpha.py --part 1
python verify_alpha.py --part 2
python verify_alpha.py --part 3
python verify_alpha.py --part 4
python verify_alpha.py --part 5
python verify_alpha.py --part 6
python verify_alpha.py --part 7
python verify_alpha.py --part 8
python verify_alpha.py --part 9
python verify_alpha.py --part 10
```
