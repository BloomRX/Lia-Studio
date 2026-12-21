# Verificação do ciclo de vida

Receita de reprodução local em Windows, 21/12/2026, Python 3.11.0 x64.
Base `a3c9d397c460e40bfd8bd96a156045db6d4dfb78`, branch
`studio/c3c-ciclo-vida`, com alterações locais sem commit. O SHA da base
isolado não identifica o conteúdo modificado. Confira também os arquivos
novos antes de revisar ou repetir os gates.

## Revisão independente e reprodução

Na criação de **200 projetos**, Python 3.11, duas rodadas alternadas, o
revisor mediu **19,97 s e 17,70 s** em `78de37e` e **7,91 s e 7,44 s** em
`a3c9d397`. A medição própria do Codex, **20,25 s → 7,26 s**, é uma rodada
separada sobre as mesmas versões. Não houve nova medição de desempenho
para as alterações locais de recuperação.

O conjunto `LifecycleRecovery` exercita falhas antes e depois da troca
atômica, repetição com o mesmo recibo, concorrência simulada, falha
persistente, reversão isolada do índice, máscaras e os contratos HTTP.
`test_recovery_mutants` compila uma substituição por vez em memória e
exige a falha de asserção indicada. Erro de execução, alvo ambíguo ou
teste pulado não contam como detecção.

| Efeito da revisão | Oráculo em `tests/p05/recovery.py` |
|---|---|
| M20, revisão malformada | `test_precondition` exige 428 e `precondition_required` |
| M22, credencial do proprietário | `test_export_owner` usa verificador sintético e exige 400 |
| M26, limite por arquivo | `test_export_total` recusa 3 + 3 MiB e permite 3 + 1 MiB |
| M28, revisão fora de loopback | `test_health_loopback` compara a mesma divergência nas duas condições |
| M10, backup interno | `test_backup_location` exige recusa antes de criar o diretório |
| M09, alteração durante o backup | `test_backup_race` exige recusa e preservação dos bytes alterados |
| M01, restauração com campos alterados | `test_previous_fields` exige zero projetos restaurados automaticamente |

As provas adicionais isolam geração, identidade, exclusão terminal,
quarentena, aliases, aninhamento, relógio, confirmação, recibo, vínculo da
revisão, troca de arquivo, autorização da CLI e revalidação do índice.
Em `test_legacy_trust`, sincronizar o hash da referência após marcar o
encerramento sujo permite testar essa guarda separadamente das demais.
O relatório não especifica as substituições de M03, M07, M11, M13–M19,
M21, M23, M29, M33 e M34. A correspondência exata desses IDs requer o
corpus do revisor. Os testes locais não atribuem equivalência por inferência.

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

## Suítes individuais da entrega anterior (`a3c9d397`)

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

## Mutantes remanescentes: fechamento (lacunas de oraculo)

Revisao dos mutantes sobreviventes da C3c-3 e da re-revisao do ciclo de vida.
Cada um foi aplicado por substituicao de texto em uma copia, antes (testes antigos: sobrevive) e depois (testes novos).

| Mutante | Teste novo | Resultado |
|---|---|---|
| `has_active(self, "x")` Godot e Unreal | `test_engine_precedence` (stub considera o pid) | morto |
| `("archive" "delete")` sem virgula | `test_unknown_action` ("archiv", "delet", "") | morto |
| M07 raiz movida sem comparar campos | `test_moved_root_fields_differ` | morto |
| M17 `internal` sempre verdadeiro | `test_moved_root_external_folder` | morto |
| M24 exportacao sem `quarantined` | `test_export_quarantined` | morto |
| M06 auto-aceite sem `facts.terminal` | `test_terminal_witness_in_backup` | equivalente |

M06 e equivalente: o auto-aceite exige registro confiavel (`registry is facts.registry`). Antes disso, `_reconcile` so recebe o
registro sem reescrita se `deleted == facts.terminal`, e a validacao exige `state == "deleted"` para todo PID terminal. Um PID
terminal tem entao base `deleted`, fora de `_PROJECTIONS`, e `pid not in facts.terminal` nunca decide sozinho. Em um cenario com
testemunha terminal so no `.bak`, o registro e reescrito como `deleted` antes do auto-aceite e o mutante tem o mesmo efeito. O teste
fica como regressao de comportamento.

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
