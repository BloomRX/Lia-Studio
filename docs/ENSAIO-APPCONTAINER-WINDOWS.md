# Ensaio do AppContainer no Windows

Um ensaio no Windows iniciou processos reais com um token AppContainer sem capacidades e com o Job já usado pelo Studio. Os processos leram um insumo autorizado e gravaram no diretório de saída autorizado. A leitura e a escrita dos canários fora do escopo falharam. O ensaio usou `cmd.exe` e `curl.exe` do Windows, sem abrir a Unreal.

## Como repetir

O launcher Python 3.14 foi enviado pela entrada padrão no PowerShell como *here-string* para `python -B -`. O script era descartável e não foi incorporado ao Studio. O procedimento abaixo descreve as chamadas Win32, as permissões e os comandos usados para reimplementar a fixture.

1. Crie uma pasta exclusiva com `tempfile.TemporaryDirectory` e um perfil com nome único usando `CreateAppContainerProfile`. Crie as subpastas `inputs`, `output` e `outside`. Grave um canário em `inputs/asset.txt` e outro em `outside/secret.txt`. Use `icacls` somente na fixture. Conceda ao SID do pacote leitura e travessia na raiz, herança de leitura em `inputs` e edição em `output` com integridade baixa. Retire a herança em `outside` e no canário externo, com acesso mantido para o usuário que executa o ensaio. Atribuir acesso ao pacote requer considerar as duas partes do token ao compor a DACL. [Lançamento de AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer)
2. Crie `STARTUPINFOEX` com `PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES`, o SID do perfil e zero capacidades. Inicie `CreateProcessW` com `CREATE_SUSPENDED`, `CREATE_NO_WINDOW`, `EXTENDED_STARTUPINFO_PRESENT` e `CREATE_UNICODE_ENVIRONMENT`. Passe a pasta temporária como diretório atual e mantenha a herança de handles desabilitada. Associe o filho suspenso a um Job obtido por `engine_process._new_job()`. Antes de executar `ResumeThread`, confirme `TokenIsAppContainer=1`, `TokenAppContainerSid` igual ao SID esperado e `TokenCapabilities.GroupCount=0`. [Atributos de processo](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute) · [SECURITY_CAPABILITIES](https://learn.microsoft.com/en-us/windows/win32/api/Winnt/ns-winnt-security_capabilities)
3. Para leitura, execute `curl.exe -q --silent --noproxy "*" --proto "=file" --max-time 3 <URI-file-do-canário>` uma vez fora e outra dentro do AppContainer. Para escrita, execute `cmd.exe /d /c "echo harmless-canary><caminho-do-arquivo>"` dentro do AppContainer para cada pasta e verifique os arquivos do lado do host.
4. Para verificar captura, repita o lançamento com `STARTF_USESTDHANDLES` e acrescente `PROC_THREAD_ATTRIBUTE_HANDLE_LIST`. Inclua só os handles duplicados para a entrada de `NUL` e a escrita na pipe de saída. Use a mesma pipe para erro, deixe a leitura no host e confira a saída de `cmd.exe /d /c "echo stdout-from-canary"`. [Lista de handles](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-updateprocthreadattribute)
5. Suba um servidor HTTP efêmero próprio em `127.0.0.1`, conte conexões aceitas e GETs, e devolva HTTP 204. Execute `curl.exe -q --silent --noproxy "*" --proto "=http" --max-time 3 http://127.0.0.1:<porta>/canary` fora e dentro. Encerre o listener e espere a saída dos filhos. Feche seus handles e o Job. Remova a pasta descartável e chame `DeleteAppContainerProfile` para o perfil único do ensaio. [Exclusão do perfil](https://learn.microsoft.com/en-us/windows/win32/api/userenv/nf-userenv-deleteappcontainerprofile)

Um ambiente com apenas `Path` e `SystemRoot` falhou em `CreateProcessW` com WinError 203. A repetição passou com uma lista explícita de variáveis de diretórios Windows, incluindo `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `TEMP`, `TMP`, `SystemDrive` e pastas de programas. Os resultados se repetiram com as variáveis de perfil e temporários apontando para `output`, sem repassar as pastas pessoais do host ao filho. O ensaio não determinou o subconjunto mínimo dessa lista.

## Resultados

| Operação | Processo normal | AppContainer e Job |
| --- | --- | --- |
| Leitura do insumo autorizado | Saída 0 | Saída 0 |
| Leitura do canário externo | Saída 0 | Curl 37 |
| Escrita em `output` | — | Saída 0, arquivo criado |
| Escrita em `inputs` e `outside` | — | Saída 1 em ambos, nenhum arquivo criado |
| Captura por pipe explícita | — | Saída 0, conteúdo esperado recebido pelo host |
| HTTP no listener próprio | Saída 0, uma conexão TCP e um GET | Curl 28, nenhuma conexão ou GET adicional |

Uma sondagem adicional na UE 5.9 instalada tentou ler somente `Engine/Build/Build.version` com o mesmo comando de leitura e `--output NUL`. O insumo autorizado da fixture serviu de controle para o descarte em `NUL` e terminou com saída 0 nos dois processos. O metadado da instalação devolveu 0 no processo normal e 37 no AppContainer. Nenhum byte do arquivo foi registrado. A instalação não foi executada nem modificada.

O conteúdo do canário externo permaneceu intacto. Os processos terminaram no ensaio, a pasta temporária foi removida e `DeleteAppContainerProfile` devolveu `S_OK`. O teste de rede cobre o listener de loopback da fixture. AppContainer comum ainda usa as permissões concedidas a `ALL APPLICATION PACKAGES`. O ensaio não mediu LPAC, leitura global da máquina ou compatibilidade do toolchain. [Isolamento AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/appcontainer-isolation) · [Lançamento de LPAC](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer)

## Aplicação ao adapter

A fronteira pode ser avaliada no supervisor existente, com token conferido enquanto o filho ainda está suspenso e atribuição ao Job antes de iniciar. O próximo ensaio precisa descobrir quais ACLs, registro, DLLs, SDK, .NET e compiladores o UBT realmente exige. Separe engine e ferramentas imutáveis dos diretórios descartáveis para `Intermediate`, `Binaries`, `Saved` e cache. Teste a composição em uma cópia preparada ou ambiente de homologação, preservando as ACLs da instalação do usuário. Depois, rode UBT e Automation reais com os canários ativos e vincule a evidência ao mesmo snapshot. O worker deve continuar com as operações de build e teste indisponíveis até a homologação dessa fronteira.
