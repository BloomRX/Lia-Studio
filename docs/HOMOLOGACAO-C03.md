# C03 — homologação supervisionada do Lia Studio e do Hub

## Cobertura automatizada

Execute `python verify_alpha.py --part N` na raiz, uma parte por chamada, em sequência, sem variáveis de opt-in do motor. A tabela indica o que cada teste verifica. A prova real continua pendente.

| Parte | Cobertura anterior em `tests/` |
| --- | --- |
| 7 | `test_process_cleanup.py` e `test_engine_process.py` verificam por handles o fim de descendentes após sucesso, erro, timeout e cancelamento. |
| 8 | `test_unreal_adapter.py` cobre build, relatórios de Automation, timeout sem aprovação e cancelamento. `test_worker_engine.py` cobre revogação antes do lançamento. `test_headless_recovery.py` cobre retomada do checkpoint e revalidação da autoridade. |
| 10 | `test_unreal_ui.cjs` cobre recusa antes do envio. `test_asset_requests.py` cobre proprietário, confirmações separadas, aquisição, consumo, recibo, repetição, divergências e tentativa de revogação em erro. |

**Novos casos na parte 10** — `test_asset_requests.py` usa a fixture `LiaPieSmoke` com supervisor falso. Recusa o cancelamento numérico, cancela com confirmação e repete após reabrir. Um relatório de falha com saída zero mantém o asset adquirido e a tarefa pendente. O Hub falso cobre revogação entre consulta e gravação, tamanho divergente e retomada após timeout com consumo já gravado. Um processo Python descartável verifica a limpeza do Job quando a escrita no stdin falha.

## Prova do proprietário no Windows

1. Use um terminal novo sem elevação, armazenamento exclusivo em `LIA_PROJECTS_DIR` e somente áreas descartáveis. Aponte para cópias de teste da UE 5.9, MSVC 14.44.35207 e Windows Kits 10 com SDK 10.0.22621.0. Reserve uma pasta temporária local vazia, curta e separada das três raízes. Não use jogos, agentes, instalações em uso ou serviços pagos.
2. Na raiz, execute só o ensaio abaixo. Ele cria a fixture mínima em área privada, usa AppContainer e cria uma revisão Git exclusivamente na fixture temporária. As confirmações automáticas pertencem ao teste.

```powershell
$env:LIA_TEST_UNREAL_CONTAINMENT_ROOT = Read-Host 'Raiz da cópia UE 5.9'
$env:LIA_TEST_UNREAL_MSVC_ROOT = Read-Host 'Pasta 14.44.35207'
$env:LIA_TEST_UNREAL_WINDOWS_KITS = Read-Host 'Raiz da cópia Windows Kits 10'
$env:LIA_TEST_UNREAL_TEMP = Read-Host 'Pasta temporária exclusiva'
$env:LIA_TEST_UNREAL_BUILD_CONTAINMENT = '1'
$env:LIA_TEST_UNREAL_EXPORT_ACTIONS = '1'
$env:LIA_TEST_UNREAL_REPLAY_ACTIONS = '1'
$env:LIA_TEST_UNREAL_AUTOMATION_CONTAINMENT = '1'
python -B -u tests/test_unreal_build_containment.py UnrealBuildContainmentTest.test_ubt_builds_project_dll_using_private_toolchain_in_appcontainer -v
```

3. Exija um teste executado sem salto, build vinculado à DLL e ao relatório, `LiaStudio.Fixture.PlayInEditor` com 1 sucesso e 0 falhas e histórico recuperável. Confira o fim dos processos da fixture por Job ou handle em cada desfecho, conforme [supervisão no Windows](SUPERVISAO-PROCESSOS-WINDOWS.md). Nunca encerre por nome.
4. Em outro terminal sem os opt-ins, defina novamente `LIA_PROJECTS_DIR` para a área de teste. Com `.venv` preparada e saída livre, `.\desktop\build_windows.ps1` gera `dist\LiaStudio\LiaStudio.exe`. Acrescente `-IncludeMaterializedSkills` apenas com materialização e recibo do Hub conferidos pelo lock.
5. Antes de abrir a prévia, configure o [Hub fixado, com home e cache exclusivos](LIA-FORGE-NA-PIPELINE.md#aquisição-e-consumo-pelo-plano). Para a prova independente de consumo, use um GLB CC0 local e outra fixture mínima descartável. [Crie o pedido pela API](LIA-FORGE-NA-PIPELINE.md#m3--pedido-de-glb-e-recibo-do-asset-bank). No Plano, recuse primeiro e confira que o pedido não avançou. Aprove a aquisição, valide e importe no Forge/UE. Aprove o consumo com o `unreal/report.json` original da importação. O `index.json` do PIE não serve para esse vínculo.
6. Reabra e confira um único recibo, SHA-256, bytes do original, hash do relatório, concessões encerradas e tarefa sem aprovação automática. Se faltar confirmação da revogação, aguarde os 120 s antes de repetir com nova aprovação. Registre apenas revisão, versões, IDs, hashes, resultado e limpeza. Sem prova ou com órfão, mantenha o aceite pendente.
