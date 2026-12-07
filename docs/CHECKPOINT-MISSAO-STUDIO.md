# Checkpoint da missão do Lia Studio

**Candidata** `candidate/integrada-20261206`  
**Referência inicial** `e869f50`  
**Estado** Integração e revisão em 7 de dezembro de 2026

## Missão

Consolidar o backend usado no Relatos para reduzir a administração manual e permitir que os workers implementem, compilem, corrijam, testem e produzam evidências. A entrega inclui concorrência adaptativa, recuperação de trabalho parcial, descoberta de recursos, conhecimento técnico seletivo e uma comparação do fluxo antes e depois. O trabalho usa orçamento financeiro adicional zero. A homologação usa fixtures e preserva o checkout, os processos e os perfis autenticados do Relatos.

## Frentes delegadas e integração

| Frente | Responsabilidade | Estado e evidência |
| --- | --- | --- |
| Recuperação | Validar trabalho parcial e reconciliar entregas legadas com o Git do projeto | Sete testes focados passaram, incluindo retomada com nova sessão, orçamento acumulado, ampliação de escopo autorizada e reconciliação com aprovação vinculada ao SHA. |
| Recursos | Reutilizar o Resource Catalog e materializar itens selecionados de ZIP, RAR e 7Z | Oito testes com arquivos compactados passaram. O catálogo distingue aquisição declarada de licença documentada. A preparação usa armazenamento administrativo separado. A descoberta de templates e componentes oficiais da Unreal segue delegada. |
| Conhecimento técnico | Recuperar seletivamente lições versionadas e evidências do R1 | Cinco testes do seletor passaram. Cinco referências Git foram conferidas. O teste comparativo de reincidência em sessão nova segue delegado. |
| Concorrência e worker durante a execução | Integrar pressão de recursos e conflitos ao runtime e disponibilizar Unreal durante o turno | Fixture controlada admitiu 1, 4 e 10 leituras durante um build, recusou a próxima sob pressão de memória injetada e retomou a admissão após recuperação. Duas fixtures do worker passaram, incluindo erro C4458, correção, reteste e recusa de evidência de uma versão anterior. |
| Processos Windows | Investigar a janela de fixture e a vida útil de Python, Node, Codex, Unreal, compiladores e serviços auxiliares | Origem da janela comprovada pelo comando visível. A janela com a única aba da fixture foi fechada. Os serviços e hosts sem prova de abandono foram preservados. Supervisão e regressões em integração. [Registro para agentes](SUPERVISAO-PROCESSOS-WINDOWS.md) |

## Resultados e métricas disponíveis

- O checkout da candidata estava limpo e alinhado ao remoto em `e869f50` no início da missão. O checkout do Relatos tinha trabalho local em andamento e fica fora das alterações e testes.
- A verificação somente informativa da Alethe confirmou a versão 19 e a presença dos CLIs Codex e Claude. Ela não comprovou capacidade ou franquia das quatro contas de worker. A execução delegada desta rodada usa subagentes nativos e suas validações usam fixtures.
- **Unreal real em projeto descartável** UBT `3af06051d6f8` e PIE `0fe654fa7442` passaram na UE 5.9 instalada. A evidência do PIE tem SHA-256 `423cd0368d41f16184e78fd901c657a50261c18ffafcc4569656f9beb6ff3660`. A revisão de teste `b613b6553d75` foi recuperada após reabrir o armazenamento. O teste completo levou 201,550 segundos. A inferência do agente nessa verificação foi controlada pela fixture.
- **Codex CLI oficial** A versão 0.174.0 aceitou o registro das ferramentas em uma sessão de perfil vazio. A verificação oficial ocorreu sem `turn/start`. Compilar, corrigir e testar dentro do turno foi exercitado em transporte controlado, sem consumo de assinatura.
- **Telemetria** A recuperação em fixture registrou duas chamadas e 22 tokens reportados e bloqueou a terceira chamada. A amostra gráfica nativa identificou a RX 580 e nove motores. A folga global da VRAM permanece indisponível. A comparação de intervenções e retrabalho no fluxo completo ainda está em construção.
- **Processos Windows** As regressões focadas confirmaram limpeza após falha, timeout, cancelamento, falha ao criar a thread supervisora, fechamento de pipe e queda do supervisor. A parte 7 do gate passou usando o novo executor headless.

## Impedimentos e limites de validação

- A franquia e a configuração de cobrança das quatro assinaturas de worker continuam sem comprovação. A delegação de implementação usa subagentes nativos. A homologação do turno de inferência usa fixtures.
- O gate `python -B verify_alpha.py --part 8` passou na reexecução. Os testes opt-in que pedem componentes externos ficaram desativados nesse gate. O UBT e o PIE acima foram executados em separado. A primeira execução encontrou falhas de recuperação enquanto o código ainda estava sendo alterado.
- A revisão independente encontrou pendências na fronteira de execução da Unreal, na autorização durante retomadas e no vínculo entre binários e snapshots. O código de execução durante o turno ainda está em revisão e os resultados acima referem-se a fixtures.

## Próximas ações

1. Corrigir e retestar os achados de segurança, retomada e integridade. Publicar o código integrado em incrementos validados.
2. Integrar descoberta de templates, código-fonte e documentação da instalação para consultas seletivas antes de delegar.
3. Reduzir as etapas do primeiro uso e medir o fluxo comparável de duas entregas, incluindo chamadas do coordenador, intervenções humanas e retrabalho.
4. Demonstrar prevenção de um erro conhecido com uma nova sessão controlada e executar o gate final com as regressões adicionadas.

O coordenador atualiza este arquivo a cada checkpoint publicado. O [guia headless](USO-HEADLESS.md) descreve as operações disponíveis na candidata.
