# Cliente de referência do Lia Conductor

O Studio pode consumir a mesma instalação que os outros aplicativos, pela CLI/JSON v1. O módulo
`app.lia.coord.conductor_client` é opcional e mantém o Studio independente no boot. A interface anterior
de coordenação permanece disponível para filas provisionadas pelo Studio.

Use `discover` para identificar versão, fila e launcher. Com o catálogo confiável do Agent Hub local,
`provision CATALOGO` verifica o vínculo entre índice, lock e pacote. Depois reaproveita a instalação
compatível ou prepara a versão fixada por hash. A ativação e a instalação do agendamento são operações
do launcher compartilhado. O cliente reutiliza uma fila legada quando os hashes conferem
com os aceitos pelo Studio. Se a verificação falhar, ele sinaliza adoção pendente. Nenhum
código do catálogo é executado.

O agente pode executar trabalho diretamente no Studio. Quando a missão autoriza delegação, o mesmo
launcher registra a autorização, acompanha etapas e devolve recibos. Revisão e integração continuam sob
as permissões do projeto. O Agent Hub fornece metadados e referências seletivas.

```powershell
python -m app.lia.coord.conductor_client --launcher $launcher discover
python -m app.lia.coord.conductor_client --launcher $launcher provision $catalogo
python -m app.lia.coord.conductor_client --launcher $launcher track $missao --after $cursor
```

Use o [contrato comum](https://github.com/BloomRX/Lia-Conductor/blob/main/CLI.md) para configuração
incremental, autorização, ativação e rollback. Não grave diretamente em queue.json.
