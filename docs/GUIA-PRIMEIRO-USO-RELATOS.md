# Guia de primeiro uso — Lia Studio com o Relatos

Estado: **prévia executável**, não release. Relatos permanece em **R0**: o Studio só lê/inspeciona; nada abaixo modifica `J:\BloomStudios\Relatos` nem avança a R1 sem autorização do Dev.

## Abrir
Abra `dist/previews/3f62925/LiaStudio/LiaStudio.exe` no checkout local e mantenha os arquivos da pasta juntos. A prévia usa WebView2 e tem um lote local de 16 Skills verificadas ao lado do executável. Para outras builds, o Hub materializa as Skills em `.agents/skills` com `desktop/prepare_hub_skills.ps1`. O Studio salva dados em `%USERPROFILE%\LiaStudioProjects` ou na pasta definida por `LIA_PROJECTS_DIR`. [Homologação e prévias locais](UNREAL-ADAPTER-CHECKPOINT-2026-12-06.md)

## Caminho recomendado
1. **Criar projeto** "Relatos" (Home → Criar projeto). Documentação existente do jogo (`PROJECT_INDEX.md`, `docs\`, `decisions\`, `handoff\`) fica **no repositório do Relatos**; importe para o Studio apenas o que o Dev escolher, por cópia manual — não há importação automática. NÃO EXECUTADO: recuperação automática de documentação.
2. **Organizar Tasks** (Plano → módulos e Tasks com objetivo, arquivos, verificação).
3. **Vincular o Unreal** (Configuração → editores): `Relatos.uproject` e `UnrealEditor.exe` de `F:\UE_5.9`. Com o Relatos, a aba **Unreal** serve para **inspeção estática**; build, Automation, pacote, abertura do editor, MCP e agentes em `edit` exigem **fixture descartável** (`.lia-disposable`) e, para agentes, o workspace precisa estar em `read_roots`/`edit_roots`.
4. **Experimentar capacidades em fixture**: copie o projeto para uma pasta descartável (decisão e ação do Dev), marque `.lia-disposable`, habilite lá os plugins `ModelContextProtocol`/`AllToolsets`, abra o editor **pelo Studio** (aba Unreal) e use "Consultar MCP" (descoberta; `ListTags` por Task).
5. **Delegar** (aba Agentes): habilite o contrato (assinatura existente; API paga é recusada), escolha Task, use "Sugerir Skills", faixa T0–T2, modo leitura primeiro; edição só em fixture; revise o **diff** antes de aceitar (aceite = commit na branch, sem merge).
6. **Compilar/Testar** pelo adapter Unreal; o veredito é do adapter, não do agente. **Evidências** ficam no histórico de execuções; **retomada**: reabrir o Studio recupera execuções, cadeias (`interrompida` → retomar) e vínculos.

## Conferir plugins de um projeto

Abra **Configurações → Engines**, selecione o projeto vinculado e procure o plugin por nome ou ID. Compare as estimativas de Editor e Shipping e expanda as dependências. **Prévia do perfil** consulta o conjunto de plugins de IA. **Prévia da seleção** calcula o impacto dos plugins que você marcar. As duas prévias preservam o descritor e podem ser consultadas com o Relatos em R0.

Uma prévia elegível em fixture exibe **Aplicar na fixture**. Feche o editor antes de confirmar. O Studio informa o arquivo atualizado e o caminho da cópia de recuperação. Reabra a fixture e use **Observar plugins habilitados** no painel Unreal para conferir a sessão. [Aplicação e recuperação em fixtures](ENGINE-ADAPTER-ARCHITECTURE.md#aplicação-e-recuperação-em-fixtures)

## Gerar um pacote de distribuição

Vincule uma fixture de distribuição separada. Revise as dependências e desabilite nela os plugins de IA usados apenas na autoria. Abra **Unreal**, selecione a Task, o target Game e a configuração **Shipping**, e confirme **Gerar pacote Win64**. Depois, abra o resultado e escolha **Abrir pacote para playtest**. Shipping pode executar sem gerar log. Registre as evidências disponíveis e a revisão humana no histórico da Task. [Empacotamento e teste em fixture](UNREAL-ADAPTER-CHECKPOINT-2026-12-06.md#shipping-com-o-perfil-de-ia)

Nos detalhes do histórico, expanda **Origem da execução** para ver o commit Git, o changelist e o hash do descritor no início e no término. Em um playtest, **Origem registrada no pacote** aponta para as informações do build arquivado, mesmo depois que a branch avança.

## Para habilitar o Unreal MCP no próprio Relatos (ação do Dev, fora do Studio)
No `Relatos.uproject`, os plugins `ModelContextProtocol`, `AllToolsets` (e `AIAssistant`) estão `Enabled: false`; `.mcp.json`/`.codex/config.toml` já apontam para `http://127.0.0.1:8000/mcp`. O Studio **não** altera isso. Lembre: o servidor é experimental e **sem autenticação**.

## Limites
Allowlists, worktrees, Job Objects e `read_roots` **não são sandbox**; `read_roots` é autorização de workspace, não isolamento de leitura (Codex lê fora do workspace). Agentes reais só com assinatura existente; uso extra da conta **não confirmado como desativado**, então nenhum teste com LLM real foi feito nesta rodada (NÃO EXECUTADO). Sem instalador, assinatura ou VM limpa.
