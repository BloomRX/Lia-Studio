# Checkpoint da missão do Lia Studio

**Candidata** `candidate/integrada-20261206`  
**Referência inicial** `e869f50`  
**Estado** Em implementação em 7 de dezembro de 2026

## Missão

Consolidar o backend usado no Relatos para reduzir a administração manual e permitir que os workers implementem, compilem, corrijam, testem e produzam evidências. A entrega inclui concorrência adaptativa, recuperação de trabalho parcial, descoberta de recursos, conhecimento técnico seletivo e uma comparação do fluxo antes e depois. O trabalho usa orçamento financeiro adicional zero. A homologação usa fixtures e preserva o checkout, os processos e os perfis autenticados do Relatos.

## Frentes delegadas e integração

| Frente | Responsabilidade | Estado e evidência |
| --- | --- | --- |
| Recuperação | Validar trabalho parcial e reconciliar entregas legadas com o Git do projeto | Implementação em revisão. A primeira execução de `python tests/test_headless_recovery.py -v` passou três cenários com worktrees descartáveis e adapter controlado. A auditoria de integração permanece em aberto. |
| Recursos | Reutilizar o Resource Catalog e materializar itens selecionados de ZIP, RAR e 7Z | Implementação em teste. Os registros do catálogo já distinguem aquisição declarada e evidência de licença. A materialização usa armazenamento administrativo separado do checkout do jogo. |
| Conhecimento técnico | Recuperar seletivamente lições versionadas e evidências do R1 | O seletor e a preparação do brief estão em integração. As referências precisam de conferência e a prova de prevenção de reincidência ainda está em aberto. |
| Concorrência e worker durante a execução | Integrar pressão de recursos e conflitos ao runtime, depois conectar operações Unreal ao turno ativo | CPU, memória disponível e reservas de início estão em implementação. A admissão adaptativa, os cenários de 1, 4 e 10 agentes e o ciclo de correção durante um turno ainda precisam de homologação. |

## Resultados e métricas disponíveis

- O checkout da candidata estava limpo e alinhado ao remoto em `e869f50` no início da missão. O checkout do Relatos tinha trabalho local em andamento e fica fora das alterações e testes.
- A verificação somente informativa da Alethe confirmou a versão 19 e a presença dos CLIs Codex e Claude. Ela não comprovou capacidade ou franquia das quatro contas de worker. A execução delegada desta rodada usa subagentes nativos e suas validações usam fixtures.
- A instalação Unreal foi localizada. Uma leitura do host registrou cerca de 2 GiB de memória disponível, uma amostra pontual. O build real aguarda folga verificada e será executado separadamente das operações pesadas.
- Ainda não há medição comparável de tokens, retrabalho, intervenções humanas ou economia do novo fluxo. As próximas provas devem registrar os dados disponíveis sem estimar o que o provedor não informa.

## Próximas ações

1. Integrar e validar os incrementos de recursos, recuperação e conhecimento. Publicar os commits com os comandos de teste e a distinção entre execução controlada e real.
2. Homologar concorrência de 1, 4 e 10 workers em fixtures com sinais reproduzíveis, incluindo sobrecarga, conflitos, dependências e leitura durante build.
3. Usar o adapter Unreal para entregar ao worker, durante a execução, resultados de compilação e testes e permitir uma correção antes do encerramento. Validar também o checkpoint recuperável.
4. Executar a homologação real em projeto descartável quando houver recursos e reunir o relatório comparativo de configurações, chamadas, intervenções e retrabalho.

O coordenador atualiza este arquivo a cada checkpoint publicado. O [guia headless](USO-HEADLESS.md) descreve as operações disponíveis na candidata.
