"use strict";

// As rotas antigas continuam responsáveis pelos formulários e diagnósticos.
window.LiaV2Settings = (() => {
  const sections = [
    {
      key: "general", label: "Geral", symbol: "settings",
      description: "Interface e comportamento do Studio.",
      cards: [
        ["Idioma", "A interface está em português do Brasil."],
        ["Aparência", "A V2 usa o tema escuro. A troca de tema e o ajuste de escala ainda não estão disponíveis."],
        ["Provedores de IA", "Escolha o modo de IA e configure a conexão com o provedor.", "Configurar provedores", "#/config"],
        ["Engines", "Consulte instalações locais e os plugins de cada projeto.", "Ver engines", "#/config/engines"],
      ],
    },
    {
      key: "accounts", label: "Contas e agentes", symbol: "accounts",
      description: "Gerencie as contas e os agentes usados nos projetos.",
      cards: [
        ["Contas e agentes locais", "Ao abrir o cadastro, o Studio pode verificar versões de executáveis e consultar o relatório de supervisão.", "Abrir cadastro", "#/config/accounts"],
        ["Provedores de IA", "Consulte o catálogo e configure a conexão de IA.", "Configurar provedores", "#/config"],
      ],
    },
    {
      key: "execution", label: "Execução", symbol: "animation",
      description: "Paralelismo e uso de recursos.",
      cards: [
        ["Tarefas simultâneas", "O limite global de tarefas ainda não pode ser ajustado aqui."],
        ["Recursos do sistema", "As medições de CPU e memória não estão disponíveis nesta tela."],
      ],
    },
    {
      key: "permissions", label: "Permissões", symbol: "shield",
      description: "Autonomia dos agentes e regras de acesso.",
      cards: [
        ["Autonomia global", "Ainda não há um controle de autonomia para todos os projetos."],
        ["Permissões por projeto", "No Início, abra os detalhes de um projeto e escolha Permissões para consultar as regras.", "Ver projetos", "#/home"],
      ],
    },
    {
      key: "storage", label: "Armazenamento", symbol: "data",
      description: "Integridade e recuperação dos dados locais.",
      cards: [
        ["Dados locais", "Confira problemas de integridade e as opções de restauração de backup.", "Verificar integridade e recuperação", "#/recovery"],
        ["Uso do armazenamento", "A medição de espaço por categoria e a limpeza de arquivos ainda não estão disponíveis."],
      ],
    },
  ];

  function node(tag, text) {
    const el = document.createElement(tag);
    if (text) el.textContent = text;
    return el;
  }

  function content(section) {
    const panel = node("section");
    const grid = node("div");
    grid.className = "v2-settings-grid";
    for (const [title, description, action, href] of section.cards) {
      const card = LiaV2.card(title, description);
      if (href) {
        const link = node("a", action);
        link.className = "v2 v2-button";
        link.href = href;
        link.append(LiaV2.icon("next"));
        card.append(link);
      }
      grid.append(card);
    }
    panel.append(node("h2", section.label), node("p", section.description), grid);
    return panel;
  }

  function display() {
    const root = document.getElementById("v2-settings");
    if (!root) return;
    root.hidden = document.getElementById("v2-sidebar").hidden;
    document.getElementById("classic-settings").hidden = !root.hidden;
  }

  function render(key, focus) {
    const initial = sections.find(section => section.key === key) || sections[0];
    // A troca pela própria aba já atualizou o painel e o foco antes de hashchange.
    if (document.getElementById("v2-settings")?.dataset.tab === initial.key) return;
    beginRender();
    setShellSpace("config", "Preferências globais");
    view.innerHTML = `<div id="classic-settings">
      <h1>Configurações</h1>
      <p>Escolha “Experimentar V2” para abrir a aba <strong id="classic-settings-tab"></strong>.</p>
      ${settingsNavigation()}
      <a href="#/recovery">Integridade e recuperação dos dados</a>
    </div><div class="v2 v2-settings" id="v2-settings" hidden></div>`;
    const root = document.getElementById("v2-settings");
    const header = node("header");
    const intro = node("div");
    intro.append(node("h1", "Configurações"), node("p", "Ajustes globais do Lia Studio para todos os projetos."));
    header.append(LiaV2.icon("settings"), intro, LiaV2.icon("sakura"));
    const tabs = LiaV2.tabs("Configurações globais", sections.map(section => ({
      label: section.label, symbol: section.symbol, content: content(section),
      onActivate() {
        const previous = root.dataset.tab;
        root.dataset.tab = section.key;
        document.getElementById("classic-settings-tab").textContent = section.label;
        if (previous && previous !== section.key) location.hash = "#/config/v2/" + section.key;
      },
    })), sections.indexOf(initial));
    root.append(header, tabs);
    root.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return;
      root.querySelector('[role="tab"][aria-selected="true"]').focus();
    });
    display();
    if (focus) view.focus();
  }

  return {render, display};
})();
