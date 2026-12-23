"use strict";

// O cadastro é compartilhado com a rota clássica. As demais abas apontam para os painéis existentes.
window.LiaV2Settings = (() => {
  const sections = [
    {
      key: "general", label: "Geral", symbol: "settings",
      description: "O tema muda na hora. Salve a escala ou restaure os padrões quando quiser.",
      cards: [
        ["Provedores de IA", "Escolha o modo de IA e configure a conexão com o provedor.", "Configurar provedores", "#/config"],
        ["Engines", "Consulte instalações locais e os plugins de cada projeto.", "Ver engines", "#/config/engines"],
      ],
    },
    {
      key: "accounts", label: "Contas e agentes", symbol: "accounts",
      description: "O inventário usa dados locais. Verifique a conta para atualizar a autenticação e os dados do plano.",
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

  const path = "/api/preferences";
  const defaults = {theme: "dark", scale: 100};
  const themes = {light: "Claro", dark: "Escuro", auto: "Automático"};
  const scales = [90, 100, 110, 125];
  const systemLight = window.matchMedia("(prefers-color-scheme: light)");
  // Apenas campos editados sobrepõem a leitura, mesmo se a aba for remontada.
  let saved, pending, error, notice, queuedTheme;
  const quickTheme = LiaV2.iconButton("palette", "Trocar tema");
  const quickLabel = node("span");
  quickTheme.classList.add("v2-quick-theme");
  quickTheme.append(quickLabel);
  quickTheme.addEventListener("click", () => changeTheme(document.body.dataset.v2Theme === "light" ? "dark" : "light"));
  let draft = {};
  const current = () => ({...(saved || defaults), ...draft});
  const same = (a, b) => a.theme === b.theme && a.scale === b.scale;
  const hasDrafts = () => saved ? !same(current(), saved) : Object.keys(draft).length > 0;

  function preview() {
    const data = document.body.dataset;
    if (document.getElementById("v2-sidebar").hidden) {
      delete data.v2Theme;
      delete data.v2Scale;
      return;
    }
    const {theme, scale} = current();
    data.v2Theme = theme === "auto" ? (systemLight.matches ? "light" : "dark") : theme;
    data.v2Scale = String(scale);
    quickLabel.textContent = data.v2Theme === "light" ? "Usar tema escuro" : "Usar tema claro";
    quickTheme.title = quickLabel.textContent;
    quickTheme.setAttribute("aria-label", quickLabel.textContent);
  }
  systemLight.addEventListener("change", preview);

  function sync() {
    preview();
    const get = id => document.getElementById("v2-pref-" + id);
    if (!get("scale")) return;
    const values = current();
    const dirty = hasDrafts();
    for (const theme of Object.keys(themes)) {
      get(theme).setAttribute("aria-pressed", String(values.theme === theme));
    }
    if (get("scale").value !== String(values.scale)) get("scale").value = String(values.scale);
    function updateAction(id, property, unavailable) {
      const action = get(id);
      // O navegador pode retirar o foco assim que disabled ou hidden mudar.
      if (unavailable && document.activeElement === action) get("scale").focus();
      action[property] = unavailable;
    }
    updateAction("save", "disabled", !!pending || !saved || !dirty);
    updateAction("discard", "disabled", !!pending || !dirty);
    for (const id of ["retry", "repair", "recover"]) updateAction(id, "hidden", !error);
    get("status").textContent = error || pending ||
      (dirty ? "Alterações não salvas." : notice || "Os padrões afetam somente a aba Geral.");
  }

  function changeTheme(theme) {
    draft.theme = theme;
    queuedTheme = theme;
    sync();
    flushTheme();
  }

  function flushTheme() {
    if (pending || !saved || !queuedTheme) return;
    const theme = queuedTheme;
    queuedTheme = undefined;
    if (theme !== saved.theme) return transfer("PUT", theme);
    delete draft.theme;
    sync();
  }

  async function transfer(method = "GET", themeOnly) {
    if (pending) return;
    const saving = method === "PUT";
    const recovery = method === "POST";
    // O endpoint recebe o par completo. Trocar o tema não confirma a escala em edição.
    const values = themeOnly ? {theme: themeOnly, scale: saved.scale} : saving ? current() : undefined;
    pending = saving ? "Salvando preferências…" : "Carregando preferências…";
    error = "";
    sync();
    try {
      const result = recovery ? await api(method, path + "/recover", {confirm: true}) :
        await api(method, path, values);
      if (!Object.keys(themes).includes(result?.theme) || !scales.includes(result.scale) ||
          (values && !same(values, result))) throw new Error();
      saved = result;
      notice = saving ? "Preferências salvas." : recovery ? "Preferências recuperadas." : "";
      // A edição continua disponível durante a gravação.
      if (same(current(), saved)) draft = {};
      else if (draft.theme === saved.theme) delete draft.theme;
    } catch {
      error = recovery ? "Recuperação indisponível. Verifique a integridade dos dados locais." :
        saving ? "Não foi possível salvar. Seu rascunho foi mantido." :
        "Não foi possível ler as preferências. Verifique os dados locais e tente novamente.";
    } finally {
      pending = "";
      sync();
      if (error && (themeOnly || queuedTheme)) toast(error);
      flushTheme();
    }
  }

  function appearance() {
    preview();
    if (!document.getElementById("v2-sidebar").hidden && !saved && !error) return transfer();
  }

  function preferences() {
    const box = node("div");
    box.className = "v2-preferences";
    function action(id, title, handler) {
      const button = LiaV2.button(title, {primary: id === "save"});
      button.id = "v2-pref-" + id;
      button.addEventListener("click", handler);
      return button;
    }
    function edit(changes) {
      notice = "";
      if (!changes.theme || changes.theme !== draft.theme) queuedTheme = undefined;
      draft = changes;
      sync();
    }
    const theme = LiaV2.card("Tema", "Automático acompanha o tema do sistema.");
    const choices = node("div");
    choices.className = "v2-theme-options";
    choices.setAttribute("role", "group");
    choices.setAttribute("aria-label", "Tema");
    for (const [key, label] of Object.entries(themes)) {
      choices.append(action(key, label, () => changeTheme(key)));
    }
    theme.append(choices);
    const size = LiaV2.card("Aparência", "Idioma da interface");
    size.classList.add("v2-appearance");
    const language = node("span", "Português (Brasil)");
    language.className = "v2-pref-language";
    size.append(language);
    const scale = LiaV2.select("Escala", scales.map(n => ({
      value: String(n), label: n === 100 ? "Normal (100%)" : n + "%",
    })), String(current().scale));
    scale.control.id = "v2-pref-scale";
    scale.control.addEventListener("change", () => edit({...draft, scale: Number(scale.control.value)}));
    size.append(scale);
    const bar = node("div");
    bar.className = "v2-pref-actions";
    const status = node("p");
    status.id = "v2-pref-status";
    status.setAttribute("role", "status");
    const repair = node("a", "Verificar integridade");
    repair.id = "v2-pref-repair";
    repair.href = "#/recovery";
    bar.append(status, repair, action("retry", "Reler preferências", () => transfer()),
      action("recover", "Recuperar Geral", () => {
        if (confirm("Restaurar o backup de Geral? Se não houver backup, serão usados os padrões. " +
            "O arquivo danificado será preservado.")) transfer("POST");
      }),
      action("reset", "Restaurar padrões", () => edit({...defaults})),
      action("discard", "Descartar", () => edit({})),
      action("save", "Salvar alterações", () => transfer("PUT")));
    box.append(theme, size, bar);
    return box;
  }

  function content(section) {
    const panel = node("section");
    panel.append(node("h2", section.label), node("p", section.description));
    if (section.key === "general") panel.append(preferences());
    if (section.key === "accounts") {
      const accounts = node("div");
      accounts.id = "v2-accounts";
      panel.append(accounts);
      return panel;
    }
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
    panel.append(grid);
    return panel;
  }

  function display() {
    const root = document.getElementById("v2-settings");
    if (!root) return;
    root.hidden = document.getElementById("v2-sidebar").hidden;
    sync();
    document.getElementById("classic-settings").hidden = !root.hidden;
    const accounts = document.getElementById("v2-accounts");
    if (!root.hidden && root.dataset.tab === "accounts" && !accounts.hasChildNodes()) {
      return renderAgentAccounts(accounts);
    }
  }

  function render(key, focus) {
    const initial = sections.find(section => section.key === key) || sections[0];
    beginRender();
    // A troca pela própria aba já atualizou o painel e o foco antes de hashchange.
    if (document.getElementById("v2-settings")?.dataset.tab === initial.key) {
      // navigate já capturou os campos. Desmonte apenas o conteúdo, preservando o foco nas abas.
      document.getElementById("v2-accounts").replaceChildren();
      return display();
    }
    setShellSpace("config", "Configurações");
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
    if (focus) view.focus();
    return display();
  }

  return {render, display, appearance, hasDrafts, quickTheme};
})();
