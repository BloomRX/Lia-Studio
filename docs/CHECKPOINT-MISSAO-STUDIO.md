# Checkpoint da missão do Lia Studio

**Candidata** `candidate/integrada-20261206`  
**Referência inicial** `e869f50`  
**Estado** Incremento integrado em 8 de dezembro de 2026. Missão em andamento.

## Missão

Consolidar o backend usado no Relatos para reduzir a administração manual e permitir que os workers implementem, compilem, corrijam, testem e produzam evidências. A entrega inclui concorrência adaptativa, recuperação de trabalho parcial, descoberta de recursos, conhecimento técnico seletivo e uma comparação do fluxo antes e depois. O trabalho usa orçamento financeiro adicional zero. A homologação usa fixtures e preserva o checkout, os processos e os perfis autenticados do Relatos.

## Frentes delegadas e integração

| Frente | Responsabilidade | Estado e evidência |
| --- | --- | --- |
| Recuperação | Validar trabalho parcial e reconciliar entregas legadas com o Git do projeto | Sete testes focados passaram, incluindo retomada com nova sessão, orçamento acumulado, ampliação de escopo autorizada e reconciliação com aprovação vinculada ao SHA. |
| Recursos | Reutilizar o Resource Catalog e materializar itens selecionados de ZIP, RAR e 7Z | Oito testes com arquivos compactados passaram. A consulta somente leitura à UE 5.9 instalada encontrou 33 templates, 9 feature packs, 5 seções de código, 2 de documentação e 31 descritores de plugins de animação. Classe, rig e licença de assets continuam sujeitos à verificação. |
| Conhecimento técnico | Recuperar seletivamente lições versionadas e evidências do R1 | Cinco testes do seletor passaram. Cinco referências Git do R1 foram conferidas. Em duas sessões controladas, a regressão de Enhanced Input observou 0 de 2 ações operantes sem a referência e 2 de 2 com a lição sobre `default_key_mappings`. |
| Concorrência e worker durante a execução | Integrar pressão de recursos e conflitos ao runtime e disponibilizar Unreal durante o turno | Fixture admitiu 1, 4 e 10 leituras durante um build, recusou a próxima sob pressão de memória injetada e retomou a admissão após recuperação. Seis testes cobriram status, recusa no supervisor atual, C4458, correção, reteste e integridade da evidência. |
| Processos Windows | Investigar a janela de fixture e a vida útil de Python, Node, Codex, Unreal, compiladores e serviços auxiliares | A única aba da fixture foi fechada após confirmar sua origem. A amostra posterior preservou todos os processos observados. `d625ae2` associa o processo suspenso ao Job na própria criação e supervisiona os auxiliares de Git, autenticação e o gate Node. As regressões confirmam a limpeza em caso de queda nessa etapa e a sobrevivência de outro Python. A lição está disponível para recuperação seletiva pelos agentes. [Registro para agentes](SUPERVISAO-PROCESSOS-WINDOWS.md) |
| Simplificação | Aplicar o escopo já autorizado à delegação e reduzir decisões manuais | Uma concessão cobriu duas Tasks independentes sem informar seu ID. A fixture registrou uma correção, dois builds, duas execuções de Automation e dois aceites técnicos. A tentativa fora do escopo foi recusada. O [guia headless](USO-HEADLESS.md) registra o comparativo. |
| Descoberta na delegação | Incluir referências antes de iniciar o worker | A prévia e o brief usam a mesma seleção de até quatro referências. A fixture identificou template, asset do projeto e plugin desabilitado sem cadastrar o editor. A análise do fluxo anterior e atual está no [comparativo operacional](COMPARATIVO-OPERACIONAL-STUDIO.md). |
| Política inicial | Combinar vínculo, contrato inicial e autoridade com a confirmação do proprietário | `--development-policy` aplica a política no serviço em execução, a partir da pasta e dos nomes de contas. Seis testes de integração e dez testes focados do CLI cobriram confirmação, revogação, proteção das rotas de leitura e legado, interrupção da gravação e preservação de contrato existente. |
| Continuidade da leitura | Manter sessões de leitura existentes depois da política inicial | A retomada preserva a conta e a sessão originais quando a política vigente autoriza ambas. Uma fixture HTTP confirmou a associação a uma concessão vigente e a recusa depois da revogação. |
| Sandbox da engine | Verificar uma fronteira do Windows que possa ser usada pelo supervisor atual | O launcher AppContainer está integrado ao Job do Studio. O UBT real produziu JSON verificável de um alvo Editor no AppContainer ordinário. O MSVC real reproduziu C4458 e gerou um objeto AMD64 após a correção, com leitura e escrita externas recusadas. Build de projeto pelo UBT e Automation continuam pendentes. [Registro do ensaio](ENSAIO-APPCONTAINER-WINDOWS.md) |
| Evidência do Editor | Vincular build, Automation e aceite à mesma revisão e aos binários elegíveis para carga | O adapter associa o SHA-256 do recibo UBT, das DLLs PE AMD64 e dos mapas de módulos ao snapshot. O mapa da instalação efetiva integra a prova. A Automation e o aceite revalidam os bytes, o escopo e a instalação. Passaram 25 testes do adapter e sete testes do ciclo do worker com fixtures. |

## Resultados e métricas disponíveis

- O checkout da candidata estava limpo e alinhado ao remoto em `e869f50` no início da missão. O checkout do Relatos tinha trabalho local em andamento e fica fora das alterações e testes.
- A verificação somente informativa da Alethe confirmou a versão 19 e a presença dos CLIs Codex e Claude. Ela não comprovou capacidade ou franquia das quatro contas de worker. A execução delegada desta rodada usa subagentes nativos e suas validações usam fixtures.
- **Unreal real em projeto descartável** UBT `3af06051d6f8` e PIE `0fe654fa7442` passaram na UE 5.9 instalada. A evidência do PIE tem SHA-256 `423cd0368d41f16184e78fd901c657a50261c18ffafcc4569656f9beb6ff3660`. A revisão de teste `b613b6553d75` foi recuperada após reabrir o armazenamento. O teste completo levou 201,550 segundos. A inferência do agente nessa verificação foi controlada pela fixture.
- **Codex CLI oficial** A versão 0.174.0 aceitou o registro das ferramentas em uma sessão de perfil vazio. A verificação oficial ocorreu sem `turn/start`. Compilar, corrigir e testar dentro do turno foi exercitado em transporte controlado, sem consumo de assinatura.
- **Telemetria** A recuperação em fixture registrou duas chamadas e 22 tokens reportados e bloqueou a terceira chamada. A amostra gráfica nativa identificou a RX 580 e nove motores. A folga global da VRAM permanece indisponível. A comparação de intervenções e retrabalho no fluxo completo ainda está em construção.
- **Processos Windows** Os 17 testes do supervisor passaram no Windows. A fixture de falha confirmou por Win32 que o processo headless não tem console. As regressões confirmaram limpeza após falha, timeout, cancelamento, fechamento de pipe e queda do supervisor antes da retomada do filho, além da captura de 409.600 bytes binários e da preservação de um processo simultâneo. O bootstrap do coordenador foi ensaiado em armazenamento descartável com prontidão, reutilização e encerramento normal. O subprocesso Node real teve o término do filho confirmado após falhar. O novo launcher do gate Electron foi exercitado até a validação de argumentos.
- **Descoberta real da Unreal** Uma consulta seletiva com descritor descartável encontrou quatro referências na instalação UE 5.9, incluindo `TP_ThirdPerson`, `ControlRig` e `Engine.Documentation`. A consulta leu metadados e não abriu o editor. Os 11 testes do inventário passaram com a leitura opt-in da instalação habilitada.
- **Build Unreal contido** A repetição de 8 de dezembro prepara cópias privadas com o UBA na área da fixture. O runner registra o progresso e o resultado em log local. A descoberta do teste opt-in e os cinco testes de cobertura da divisão do verificador passaram. [Ensaio e reprodução](ENSAIO-APPCONTAINER-WINDOWS.md)

## Impedimentos e limites de validação

- A franquia e a configuração de cobrança das quatro assinaturas de worker continuam sem comprovação. A delegação de implementação usa subagentes nativos. A homologação do turno de inferência usa fixtures.
- Uma rodada de delegação nativa retornou falta de créditos no workspace. Na rodada da política inicial, os subagentes nativos entregaram o comando e a revisão independente. As fixtures prosseguiram com orçamento adicional zero.
- As partes 7, 8, 9 e 10 de `python -B verify_alpha.py` passaram no Windows. A parte 8 passou após ajustes nas fixtures de supervisão, na seleção da política e na validação de retomadas. Os testes opt-in ficaram desativados nos gates. O UBT e o PIE acima foram executados em separado.
- A revisão independente manteve apenas o status Unreal disponível durante o turno no supervisor atual. UBT e Automation executam código do projeto com privilégios do usuário. As operações automáticas no turno continuam bloqueadas até haver contenção comprovada; os testes desse protocolo usam fixtures. As operações confiáveis já autorizadas pelo coordenador continuam disponíveis depois do turno.
- O AppContainer recusou a leitura de `Build.version` na instalação original e passou pelos testes com cópias privadas. O LPAC passou nos canários de arquivos e processos, mas falhou com o MSVC ao criar arquivos temporários e com o UBT ao acessar o registro de fusos. A vinculação dos binários ao build passou com fixtures. O UBT no AppContainer ordinário selecionou MSVC e SDK da cópia privada, compilou regras C# e terminou com código 6 após tentar acessar `C:\ProgramData` em `UBAExecutor.Init`, com `-NoUBA` presente. O ensaio não confirmou a DLL e o recibo finais. [AppContainer](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer)

## Próximas ações

1. Ensaiar o build e a Automation no AppContainer com AutoSDK e dependências privadas. Confirmar o alvo, a seleção dos insumos, o hash dos binários e a eficácia dos canários na mesma execução. Manter a Unreal em fixtures, com execução separada do consumo de assinatura.
2. Ampliar o comparativo com medidas de retrabalho, intervenções e telemetria reportada quando houver amostra comprovável.

O coordenador atualiza este arquivo a cada checkpoint publicado. O [guia headless](USO-HEADLESS.md) descreve as operações disponíveis na candidata.
