# Lia Studio R15 — avaliação seletiva

As três telas do projeto Stitch `16024010420848713258` estão em **NEEDS_REVIEW**. A leitura consultou os IDs do handoff e o texto das telas correspondentes. O candidato implementado continua no R14.

| Referência candidata | Contratos que podem alimentar a UI | Condições para um próximo recorte |
| --- | --- | --- |
| Projetos, Game Design e jornada · `node_3511672844173741642` | Registro local, rotas `guided` e `brief`, GDD, sistemas descritos em documentos, hipóteses de loop, módulos, dependências e gates revisáveis. | Exibir estágios, tarefas e bloqueios reais. Rotas dedicadas TPS, FPS e multiplayer, edição de grafo de cenas, sincronização percentual e recuperação de snapshot do grafo precisam de contratos próprios. A ação de recuperação existente corresponde a arquivos com backup reconhecido pelo Storage. |
| Desenvolvimento, Jobs e agentes supervisionados · `node_5729395885780248703` | Histórico de processos Godot, validação sintática Python, revisões e Jobs de rascunho Python com cancelamento e consentimento de envio. Revisão do diff identificado por hash e aplicação explícita continuam passos distintos. | Mostrar resultado por tipo de operação. A UI de Session simulada deve continuar identificada. Fila genérica, sincronização de manifesto, validação de GDD/assets, escrita de GDScript e execução de Claude Code, Codex ou combos dependem de contratos e gates separados. |
| PCG, Forge, QA e engines · `node_6763087959724106917` | Brief Forge revisável, catálogo com origem e hash, inspeção da especificação Forge V1 e autoria de animação existente, execução Godot opt-in, histórico, evidências e QA manual. | A inspeção da especificação Forge V1 informa o formato observado. Sincronização, importação de cenas/GLB/VRM, mapeamento de ossos e fallback de materiais precisam de adaptação e prova próprias. PCG, NavMesh, métricas de gameplay, execução de bateria e exportação integrada permanecem propostas. |

## Fronteiras de integração

- **Studio** mantém planejamento, vínculos, histórico e as decisões sobre evidências. O código de saída da engine, revisão de um processo, QA humano e aceite ou publicação do projeto devem permanecer distintos.
- **Forge** produz assets. O Studio consome os contratos de brief ou inspeção disponíveis. Integração binária futura requer verificação de compatibilidade e autorização do usuário por operação.
- **Agent Hub** fornece descoberta e contratos de capacidades quando disponíveis. A presença no catálogo representa descoberta, com autorização e execução supervisionada em suas respectivas etapas. Jobs do Studio restringem-se ao tipo e às permissões atuais.
- **Engines externas** executam as operações suportadas pelo adaptador específico. O perfil de planejamento é independente do estado de instalação e da última execução. Godot local foi ensaiado no R14. Abertura de editores, importação e exportação são capacidades distintas e exigem evidência por engine.

Após o aceite visual, o primeiro recorte reutilizável é a jornada Projetos → GDD → dependências → execução e evidência. O restante depende dos contratos correspondentes. Os valores de exemplo das telas continuam dados do protótipo.
