"""Revisable technical references for briefs and handoffs, kept in Git."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    repository: str
    revision: str
    path: str
    section: str


@dataclass(frozen=True)
class Lesson:
    id: str
    revision: int
    scope: str
    evidence: str
    signals: tuple[str, ...]
    problem: str
    cause: str
    remedy: str
    regression: str
    environment: str
    sources: tuple[Source, ...]
    engine: str | None = None
    engine_version: str | None = None
    project: str | None = None
    active: bool = True


def relatos(revision, path, section):
    return Source("BloomRX/Relatos", revision, path, section)


_LAB = "31924815a6c94b599baf538f892a4e0db8521ae5"
_ANIMATION = "bd2c8533d88b4d25cdf34084fcb689017e78d4bf"
_REVIEW = "2cbee73b46b387f196078743628c827155b961fd"
_CORE = "f64728ef7ffc30c007719be03f8e594ff40200a7"
_PILOT = "1373e752214402764715dc92fd9b960bedf11857"
_ENV = "Relatos R1, Windows 11, UE 5.9.0 CL 60738873 conforme os relatórios do projeto."

LESSONS = (
    Lesson(
        id="ue59-enhanced-input-default-keys", revision=1, scope="engine", evidence="reported_runtime",
        signals=("enhanced input", "default_key_mappings", "input mapping context", "ia_pause", "teclado não move"),
        problem="Os callbacks do Enhanced Input funcionavam, mas as teclas físicas não acionavam o mapeamento do Lab.",
        cause="O script preenchia a lista legada `mappings`; a UE 5.9 usou `default_key_mappings` no asset observado.",
        remedy="Ao gerar o Input Mapping Context na UE 5.9, preencha `default_key_mappings` e confirme a carga do asset.",
        regression="Rode PauseInput e confirme W/Esc por teclado na janela autorizada do cliente; input injetado sozinho não prova os mappings físicos.",
        environment=_ENV, engine="unreal", engine_version="5.9",
        sources=(relatos(_LAB, "docs/R1-CHARACTER-LAB-REPORT.md", "Matriz R1: input real e PauseInput"),),
    ),
    Lesson(
        id="ue-verify-plugin-activation", revision=1, scope="engine", evidence="reviewed_source",
        signals=("dependência de plugin", "plugin desabilitado", "plugin desativado", "chaosclothasset", "dataflow"),
        problem="O inventário do piloto apontou ChaosClothAsset/Dataflow disponível em uma instalação com plugin desativado.",
        cause="Binários ou descritores presentes na instalação não demonstram que o projeto ativa o plugin e suas dependências.",
        remedy="Consulte o inventário de plugins para editor e runtime e confira o `.uproject` antes de escolher API ou dependência de build.",
        regression="Em fixture autorizada, verifique carga/build com as dependências requeridas; registre o estado do plugin e o resultado real.",
        environment=_ENV, engine="unreal",
        sources=(relatos(_PILOT, "docs/R1-CHARACTER-STUDIO-PILOT.md", "Inventário e candidato ChaosClothAsset/Dataflow"),),
    ),
    Lesson(
        id="ue59-animgraph-python-authoring", revision=1, scope="engine", evidence="reported_runtime",
        signals=("animgraph python", "commandlet", "find_output_pin", "editor_state_machine_graph", "autoria de grafo"),
        problem="O Python da UE 5.9 não expôs parte da autoria de estados, pinos e reconstrução de nós do AnimGraph do Relatos.",
        cause="Na API usada, faltaram ação de paleta e `find_output_pin`; a matriz de pinos opcionais chegou como cópia ao Python.",
        remedy="Confirme as APIs no ambiente autorizado. No editor, o Relatos usou um helper C++ Editor-only para criar estados e reconstruir pinos.",
        regression="Compile o grafo, confirme os nós/pinos e valide AnimBaseline em cliente. O relatório do editor não homologa o mesmo fluxo em commandlet.",
        environment=_ENV, engine="unreal", engine_version="5.9",
        sources=(relatos(_ANIMATION, "docs/R1-ANIM-BASELINE.md", "Integração da rodada f9e7a150cfc6"),),
    ),
    Lesson(
        id="ue59-animgraph-pose-space", revision=1, scope="engine", evidence="reported_runtime",
        signals=("espaço de pose", "pose space", "localtocomponentspace", "componenttolocalspace", "stride warping", "footik"),
        problem="O AnimBP precisava conectar nós que recebem ou produzem poses em espaços diferentes.",
        cause="No grafo observado, warping e Modify Bone usavam espaço de componente e Rotate Root Bone e FootIK usavam espaço local.",
        remedy="Confirme o espaço de cada pino; coloque LocalToComponentSpace antes do bloco de controles e ComponentToLocalSpace ao retornar.",
        regression="Compile o grafo, verifique as transições de espaço e confira a pose na execução com os perfis representativos.",
        environment=_ENV, engine="unreal", engine_version="5.9",
        sources=(relatos(_ANIMATION, "docs/R1-ANIM-BASELINE.md", "Integração: espaços de pose e resultados"),),
    ),
    Lesson(
        id="ue59-distance-matching-curve", revision=1, scope="engine", evidence="reported_runtime",
        signals=("distance matching", "distancecurvemodifier", "r1_distance_fallback", "curva de distância", "root motion is disabled"),
        problem="O modifier de distância falhou com root motion desativado e clipes sem trajetória útil não produziram curva crescente.",
        cause="As cópias de trabalho `_DM` não tinham root motion ativo antes de aplicar DistanceCurveModifier.",
        remedy="Habilite root motion nas cópias antes do modifier, preserve o clipe-fonte e use o fallback temporal quando a curva não for utilizável.",
        regression="Confirme extensão da curva em cm, chaves e progressão. Valide Start/Stop via evaluator no AnimBaseline do cliente.",
        environment=_ENV, engine="unreal", engine_version="5.9",
        sources=(relatos(_ANIMATION, "docs/R1-ANIM-BASELINE.md", "Correções e resultados da rodada f9e7a150cfc6"),),
    ),
    Lesson(
        id="relatos-traversal-assertions", revision=1, scope="project", evidence="reviewed_source",
        signals=("relatos.r1.traversal", "lowceilingcrouched", "falso positivo de travessia", "teto baixo", "crouch traversal"),
        problem="Traversal podia aprovar ausência de avanço ou vetor zero, e o pedido de levantar ocorria fora do trecho com teto baixo.",
        cause="A posição final era usada sem confirmar posse, avanço, tick do CMC e meia-altura da cápsula.",
        remedy="Confirme posse e avanço, peça levantar embaixo do teto, confira postura e cápsula após o tick e teste retorno em pé após a saída.",
        regression="Rode Traversal em cada perfil. Confira que o teste falha se o pawn desaparece, não se move ou levanta sob o teto.",
        environment=_ENV, project="bloomrx/relatos",
        sources=(relatos(_REVIEW, "docs/R1-REVIEW-CORE.md", "Traversal pode passar sem exercer o bloqueio de levantar"),
                 relatos(_CORE, "docs/R1-CORE-FIXES.md", "Resultados de Edge e LowCeilingCrouched")),
    ),
    Lesson(
        id="relatos-cpp-shadowing-c4458", revision=1, scope="project", evidence="unconfirmed",
        signals=("c4458", "variável ocultando membro", "shadowing acharacter"),
        problem="A missão relata uma falha C4458 por sombreamento de membro herdado de ACharacter.",
        cause="O identificador exato e o diagnóstico do compilador ainda precisam de confirmação no log original.",
        remedy="Confirme o símbolo indicado no diagnóstico e renomeie a variável local com escopo estreito.",
        regression="Repita UBT para o mesmo target. Exija build completo e ausência do diagnóstico C4458 para o símbolo afetado.",
        environment=_ENV, project="bloomrx/relatos",
        sources=(relatos(_CORE, "docs/R1-CORE-FIXES.md", "Histórico de correções de compilação sem diagnóstico C4458"),),
    ),
    Lesson(
        id="relatos-capture-game-viewport", revision=1, scope="project", evidence="reported_runtime",
        signals=("mannequinshots", "captura visual", "captura de janela", "screenshot", "highresshot"),
        problem="Uma imagem ausente, de vista antiga ou do desktop inteiro não valida a perspectiva ou pose do personagem.",
        cause="A captura precisa corresponder ao cliente, perfil e câmera da operação autorizada; presença de AnimInstance é insuficiente.",
        remedy="Restrinja a captura à viewport da engine ou à área do cliente autorizado e associe arquivo, build, perfil e vista ao ensaio.",
        regression="Confirme que a captura nova foi produzida na vista esperada. Mantenha separados o resultado técnico e o aceite visual.",
        environment=_ENV, project="bloomrx/relatos",
        sources=(relatos(_LAB, "docs/R1-CHARACTER-LAB-REPORT.md", "Matriz R1: imagens de 1P na área do cliente"),
                 relatos(_REVIEW, "docs/R1-REVIEW-CORE.md", "MannequinShots pode aprovar capturas ausentes ou de ângulo errado")),
    ),
    Lesson(
        id="lia-preserve-partial-worktree", revision=1, scope="ecosystem", evidence="reported_runtime",
        signals=("recuperar execução interrompida", "recuperar diff", "reconciliar entrega", "execução failed", "patch manual"),
        problem="Uma entrega útil ficou em um run `failed`; o coordenador precisou reaplicar o patch antes dos gates da Unreal.",
        cause="O estado do worker bloqueou `/unreal`, embora o diff estivesse disponível para inspeção.",
        remedy="Preserve o primeiro run, a sessão e o diff. Verifique o conteúdo integrado e use o fluxo de recuperação autorizado antes de tentar reaplicar.",
        regression="Separe a falha original do build e Automation posteriores; confirme igualdade dos arquivos antes de declarar reconciliação.",
        environment=_ENV,
        sources=(relatos(_ANIMATION, "docs/R1-ANIM-BASELINE.md", "Integração do run 86a006025345"),),
    ),
    Lesson(
        id="lia-windows-headless-process-lifetime", revision=2, scope="ecosystem", evidence="reported_runtime",
        signals=("terminal órfão", "0x800700e8", "console headless", "fixture de terminal", "descendentes windows",
                 "processo suspenso órfão", "job object", "órfão silencioso"),
        problem="Uma fixture deixou uma aba de erro no Windows Terminal. A auditoria também encontrou risco de filho suspenso órfão.",
        cause="CREATE_NEW_CONSOLE acionou o host delegado. Criar o processo antes de atribuir o Job abre uma lacuna se o supervisor cair.",
        remedy="Use pipes e associe o Job na chamada de criação. Intercepte flags interativas em fixtures e confirme o vínculo antes de encerrar processos.",
        regression="Use handles para confirmar a limpeza após timeout, cancelamento, erro e morte do supervisor logo após a criação.",
        environment="Windows 11 e Python 3.14, com Windows Terminal como host de console.",
        sources=(Source("BloomRX/Lia-Studio", "d625ae2f83def40008a7a58b02df35f5ad63f56d",
                        "docs/SUPERVISAO-PROCESSOS-WINDOWS.md", "Auditoria de processos silenciosos"),),
    ),
    Lesson(
        id="ue59-uba-appcontainer-standard-pipes", revision=1, scope="engine", evidence="reported_runtime",
        signals=("failed to create standard pipes", "uba 9018", "9018 no appcontainer"),
        problem="Uma ação de recursos da UE 5.9 retornou 9018 no build em AppContainer, mesmo com -NoUBA.",
        cause="O UBA local continua agendando as ações. As chamadas para criar os pipes padrão falharam com erro Win32 5.",
        remedy="Compare rc.exe direto e UBA local na mesma fixture com SDK privado. Mantenha a contenção e registre qual processo retornou 9018.",
        regression="Confira os bytes do recurso nos controles e o diagnóstico dos pipes. A prova de um build completo exige DLL, recibo e Automation.",
        environment="Windows 11, AppContainer ordinário sem capacidades, UbaCli 5.9.0 e Windows SDK 10.0.22621.0.",
        engine="unreal", engine_version="5.9",
        sources=(Source("BloomRX/Lia-Studio", "d9b231edcc0731f1087bd63acea89e3e0bf44e3c",
                        "docs/ENSAIO-APPCONTAINER-WINDOWS.md", "Probe comparativo do rc.exe e do UbaCli"),),
    ),
    Lesson(
        id="lia-windows-firewall-private-copies", revision=1, scope="ecosystem", evidence="reported_runtime",
        signals=("evento 2011 do firewall", "windows_firewall_preparation_required", "firewall para ubacli"),
        problem="O Windows tentou notificar o proprietário sobre listeners de executáveis usados nas fixtures.",
        cause="Cada cópia em um caminho novo tem outra identidade para as regras de aplicativo. Os eventos do Editor indicaram TCP 1985.",
        remedy="Atribua o evento ao executável e à porta, prefira loopback e confira o ActiveStore. Para ferramentas locais "
               "que realmente exigem regra, prepare o caminho específico em lote no terminal do proprietário.",
        regression="Confirme a recusa na sessão comum, o comportamento diante de política conflitante e a limpeza dos recursos de inspeção.",
        environment="Windows 11, cópias privadas do Editor Unreal 5.9 e UBA. Para outra ferramenta, confira seus listeners.",
        sources=(Source("BloomRX/Lia-Studio", "8cfe90254f9c158a170517e3430d5b0c727e63f8",
                        "docs/SUPERVISAO-PROCESSOS-WINDOWS.md", "Execução não assistida em 9 de dezembro"),),
    ),
    Lesson(
        id="lia-appcontainer-private-temp", revision=1, scope="ecosystem", evidence="reported_runtime",
        signals=("d8050 no appcontainer", "ac temp lnk", "temp redirecionado pelo appcontainer"),
        problem="O MSVC retornou D8050 e o linker encontrou LNK1104 ao abrir um temporário do AppContainer.",
        cause="A fixture redirecionou LOCALAPPDATA e a pasta de TEMP sob o perfil descartável ainda não existia.",
        remedy="Confira o TEMP observado no filho. Prepare a pasta redirecionada dentro da área gravável da fixture antes de lançar as ferramentas.",
        regression="Confirme escrita no TEMP redirecionado e geração de objetos com /Z7 e /Zi no MSVC instalado.",
        environment="Windows 11, AppContainer ordinário e MSVC 14.44.35207 em cópia privada.",
        sources=(Source("BloomRX/Lia-Studio", "b9025ddae7c0e96420441f98d9224b75f381f231",
                        "docs/ENSAIO-APPCONTAINER-WINDOWS.md", "TEMP redirecionado, D8050 e LNK1104"),),
    ),
    Lesson(
        id="ue59-meshutilities-embree-delay-load", revision=1, scope="engine", evidence="reported_runtime",
        signals=("unrealeditor-meshutilities", "meshutilities embree", "embree4.dll"),
        problem="O Editor da fixture interrompeu a Automation com 0xc06d007e em MeshUtilities após carregar o módulo do projeto.",
        cause="A inspeção do binário identificou Embree como dependência de carga diferida e TBB como importação do Embree.",
        remedy="Confira o contexto de crash e as dependências diferidas. Para uma cópia privada da UE 5.9, inclua as DLLs da instalação correspondente.",
        regression="Execute o mesmo teste de PIE com a DLL qualificada, verifique o relatório fresco e compare os hashes antes e depois.",
        environment="UE 5.9 Win64, BuildId 60738873, AppContainer ordinário e Editor com NullRHI.",
        engine="unreal", engine_version="5.9",
        sources=(Source("BloomRX/Lia-Studio", "947a41e36a111db45f8cf3e27306f1302f4480dd",
                        "docs/ENSAIO-APPCONTAINER-WINDOWS.md", "Crash de MeshUtilities e reteste com Embree"),),
    ),
    Lesson(
        id="ue59-ubt-appcontainer-trace-path", revision=1, scope="engine", evidence="reported_runtime",
        signals=("ubt sem build.log no appcontainer", "caminho temporário do ubt excede o limite win32",
                 "caminho longo de trace.uba"),
        problem="O UBT consumia CPU antes de criar Build.log em um snapshot de worker.",
        cause="Na fixture Win64, o caminho do perfil redirecionado de 203 caracteres reproduziu o travamento. "
              "Com 125 caracteres o UBT abriu o log nas duas variantes de caminho da DLL.",
        remedy="Confira o caminho completo de Trace.uba no perfil AppContainer. Use o snapshot e o home compactos do adapter.",
        regression="Rode o teste nativo de home compacto e confira o trace e o manifesto de módulos do UBT.",
        environment="UE 5.9.0 Win64, BuildId 60738873, AppContainer ordinário e UBT da instalação local.",
        engine="unreal", engine_version="5.9",
        sources=(Source("BloomRX/Lia-Studio", "514a87426bfd52fe45fe826465450a81219498b0",
                        "docs/ENSAIO-APPCONTAINER-WINDOWS.md", "Caminhos do perfil e regressão WriteMetadata"),),
    ),
    Lesson(
        id="ue59-mcp-editor-startup", revision=1, scope="engine", evidence="reported_runtime",
        signals=("unreal editor is running a slow task", "unreal_editor_dialog_required"),
        problem="O listener MCP abriu durante a inicialização e a primeira declaração de Gameplay Tag foi recusada.",
        cause="A UE 5.9 ainda executava uma tarefa lenta e informou que a chamada não chegou a alterar dados.",
        remedy="Use o diagnóstico do adapter. A confirmação de tarefa lenta permite aguardar e conferir a autorização de novo. "
               "Um diálogo modal exige resolver a intervenção antes de retomar o checkpoint.",
        regression="Confira uma chamada recusada sem alteração seguida de sucesso, uma recusa por diálogo e o cancelamento durante a espera.",
        environment="Unreal 5.9.0 CL 60738873, Windows 11 e plugin oficial ModelContextProtocol.",
        engine="unreal", engine_version="5.9",
        sources=(Source("BloomRX/Lia-Studio", "05dc87f60e336846806ce81cb90db1d2e8ad73cb",
                        "docs/CHECKPOINT-MISSAO-STUDIO.md", "Execução não assistida e Unreal em 9 de dezembro"),),
    ),
)
