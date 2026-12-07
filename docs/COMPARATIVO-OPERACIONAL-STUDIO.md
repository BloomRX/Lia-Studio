# Comparativo operacional do Lia Studio

O comparativo usa a candidata inicial `e869f50`, o incremento `f8c05c4` e os testes da candidata atual. Os cenários usam armazenamento e repositórios descartáveis. As contagens de HTTP abaixo excluem consultas de acompanhamento, que variam com a duração da execução.

| Etapa | Na candidata inicial | Na candidata atual | Evidência |
| --- | --- | --- | --- |
| Configuração inicial com contas já conectadas | Vínculo do projeto, gravação manual do contrato e concessão do escopo. O proprietário precisava identificar executável, modo de cobrança e teto de espera. | Um comando por pasta e nomes de contas. O terminal faz três verificações de status do serviço e duas chamadas à política, uma prévia e uma confirmação. | A fixture executou o CLI contra um coordenador descartável já em execução. Uma falha entre gravações manteve o runtime desligado e a retomada reaproveitou a concessão. |
| Autoridade para duas entregas | Uma concessão do proprietário e o ID dela em cada pedido | Uma concessão do proprietário e zero IDs preenchidos com política inequívoca. Seleção explícita se houver mais de uma combinação elegível. | As duas Tasks da fixture resolveram a mesma concessão. O pedido fora do escopo foi recusado. |
| Concorrência | Uma edição por padrão, duas com opção do proprietário | A admissão usa estado do host, dependências e conflitos. A preferência de serialização continua disponível. | Uma fixture admitiu 1, 4 e 10 leituras com build ativo, recusou outra sob pressão e voltou a admitir após recuperar a folga. |
| Descoberta | Inventário separado do brief. O coordenador tinha de levantar referências de recursos antes de repassar o pedido. | A delegação seleciona até quatro referências, compartilhadas com a prévia por consulta. A instalação associada pode fornecer metadados sem cadastro manual do editor. | A fixture encontrou template, asset registrado e plugin desabilitado. Uma consulta sem relação não abriu inventário. |
| Recuperar uma entrega parcial | Intervenção no Git ou dependência de uma sessão ainda retomável. A validação recusava o estado falho. | Uma retomada autorizada reutiliza os arquivos e pode iniciar sessão nova. Resultado parcial e validação são registrados separadamente. | A fixture registrou duas chamadas e 22 tokens reportados. A terceira chamada foi recusada por orçamento. |
| Reconhecer entrega legada integrada por fora | Registros sem `write_paths` ficavam sem caminho de reconciliação. | Uma aprovação individual identifica o SHA. O Studio verifica a integração e conserva o histórico original. | A fixture cobriu SHA divergente, reexecução sem duplicação e preservação dos aceites anteriores. |

## Chamadas, revisão e retrabalho

- Com contrato prévio, duas entregas independentes na fixture usaram uma concessão inicial, dois pedidos de delegação, um pedido de correção, dois builds, duas execuções de Automation e dois aceites técnicos. A preparação de módulos e Tasks é interna. O proprietário ainda decide publicação e alterações fora do escopo autorizado. [Guia headless](USO-HEADLESS.md)
- No cenário controlado de C4458, um turno realizou duas compilações, incluindo a falha inicial, e uma Automation no snapshot corrigido. A primeira falha gerou um diagnóstico usado na correção. Na candidata em produção o coordenador ainda inicia os builds e a Automation depois do turno. O comparativo de chamadas dentro do turno é uma observação de fixture.
- Em duas sessões controladas de Enhanced Input, o verificador reconheceu 0 de 2 ações sem recuperar a referência e 2 de 2 com a referência. A fixture mede efeito da recuperação no verificador. Ainda faltam melhoria de reincidência e retrabalho agregados em uma amostra de desenvolvimento real.
- O ensaio da Unreal instalada em projeto descartável levou 201,550 segundos para o cenário UBT e PIE. A ausência de medição antes da mudança impede calcular economia de tempo. Tempo de inferência, variação de franquia e cobrança efetiva ficam sem valor quando a fonte não informa. [Evidências e identificadores](CHECKPOINT-MISSAO-STUDIO.md)

## Decisões que continuam no fluxo

- **Proteções essenciais** Vínculo do projeto, identidade da conta, autorização revogável de escrita, orçamento adicional zero e revisão de ações sensíveis. O fluxo mantém verificação de arquivos, sessão, proveniência e evidências.
- **Decisões automatizáveis** Seleção de uma concessão inequívoca, criação de Tasks, verificação de dependências, admissão, consulta de referências e comparação Git de uma integração observada. O coordenador trata exceções dentro da política vigente.
- **Preferências avançadas** Serialização explícita, conta ou esforço selecionado e teto operacional de espera. Projetos com preferência gravada continuam respeitando a configuração.
- **Redundâncias removidas** Digitar o ID da concessão em toda edição, configurar concorrência para tarefas independentes e copiar o inventário ao brief. No primeiro uso, o proprietário informa nomes de contas e caminhos. O Studio deriva executável, contrato e revisão vigente antes da confirmação.
