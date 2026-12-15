"use strict";

// O índice contém só metadados. A seleção na URL é o único pedido de conteúdo.
window.LiaV2Library = (() => {
  let query = "";
  let origin = "";

  function node(tag, className, text) {
    const el = document.createElement(tag);
    el.className = className;
    if (text != null) el.textContent = text;
    return el;
  }

  function link(text, href, primary = false) {
    const el = node("a", "v2 v2-button" + (primary ? " v2-primary" : ""), text);
    el.href = href;
    return el;
  }

  function normalize(value) {
    return value.normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase("pt-BR");
  }

  function catalog(root, grid, skills, selected, current) {
    const search = LiaV2.filter("Buscar na biblioteca", query);
    search.control.placeholder = "Nome, descrição ou identificador";
    const bar = node("div", "v2-library-bar");
    const filters = node("div", "v2-library-filters");
    filters.setAttribute("role", "group");
    filters.setAttribute("aria-label", "Origem das Skills");
    const count = node("span", "v2-description");
    count.setAttribute("role", "status");
    const options = [["", "Todas"], ["user", "Minhas Skills"], ["hub", "Hub verificado"]];
    const buttons = options.map(([value, label]) => {
      const total = skills.filter(skill => !value || skill.origin === value).length;
      const button = LiaV2.button(label + " · " + total, {pressed: origin === value});
      button.addEventListener("click", () => {
        if (!current()) return;
        origin = value;
        filter();
      });
      filters.append(button);
      return button;
    });
    bar.append(search, filters, count);
    root.append(bar);
    const entries = skills.map(skill => {
      const local = skill.origin === "user";
      const entry = node("a", "v2 v2-card v2-skill");
      entry.href = "#/skills/" + encodeURIComponent(skill.id);
      if (skill.id === selected) entry.setAttribute("aria-current", "page");
      const row = node("div", "v2-skill-row");
      row.append(LiaV2.icon(local ? "idea" : "shield"),
        LiaV2.badge(local ? "Minha Skill" : "Hub verificado", local ? undefined : "success"));
      if (skillDrafts.has(skill.id)) row.append(LiaV2.badge("Rascunho", "warning"));
      entry.append(row, node("strong", "v2-title", skill.title),
        node("span", "v2-description", skill.description || skill.id),
        node("small", "", local ? "Editável" : "Somente leitura"));
      grid.append(entry);
      return {entry, source: skill.origin, text: normalize([skill.title, skill.description, skill.id].join(" "))};
    });
    const empty = LiaV2.state(skills.length ? "Nenhuma Skill corresponde à busca e à origem escolhida."
      : "Nenhuma Skill local ou verificada do Hub. Crie uma Skill para começar.");
    grid.append(empty);
    function filter() {
      const term = normalize(query.trim());
      let found = 0;
      for (const {entry, source, text} of entries) {
        entry.hidden = (origin !== "" && source !== origin) || !text.includes(term);
        if (!entry.hidden) found++;
      }
      buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(options[i][0] === origin)));
      count.textContent = found === 1 ? "1 resultado" : found + " resultados";
      empty.hidden = found !== 0;
    }
    search.control.addEventListener("input", () => {
      if (!current()) return;
      query = search.control.value;
      filter();
    });
    filter();
  }

  function editor(panel, item, current, status) {
    function field(label, tag, limit) {
      const row = node("label", "v2 v2-field", label);
      const input = node(tag, "v2 v2-control");
      input.maxLength = limit;
      row.append(input);
      panel.append(row);
      return input;
    }
    const title = item ? null : field("Nome da Skill", "input", 120);
    const content = field(item ? "Markdown da Skill, incluindo # Título" : "Instruções em Markdown", "textarea", 65536);
    content.value = item?.content || "";
    const edit = skillEditor(item, title, content, current);
    const actions = node("div", "v2-skill-row");
    const save = LiaV2.button(item ? "Salvar alterações" : "Salvar Skill", {primary: true, disabled: edit.conflict});
    const discard = LiaV2.button("Descartar rascunho");
    save.addEventListener("click", () => edit.save(save, status));
    discard.addEventListener("click", edit.discard);
    actions.append(save, discard);
    panel.append(node("small", "", "Até 64 KB em UTF-8. Rascunhos ficam nesta janela até recarregar ou fechar."), actions);
    if (edit.conflict) panel.append(LiaV2.state(
      "A Skill mudou desde o início da edição. Copie seu rascunho antes de descartá-lo para reabrir a versão salva.", "error"));
  }

  async function render(skills, selected, mode, current) {
    if (selected === "mine") origin = "user";
    const root = node("section", "v2 v2-library");
    const header = node("header", "v2-skill-row");
    const intro = node("div", "");
    intro.append(node("h1", "", "Biblioteca de Skills"),
      node("p", "", "Consulte e organize instruções reutilizáveis. Salvar não executa agentes."));
    const create = link(skillDrafts.has("new") ? "Retomar criação" : "Criar Skill", "#/skills/new", true);
    create.prepend(LiaV2.icon("add"));
    header.append(LiaV2.icon("library"), intro, create);
    root.append(header);
    const layout = node("div", "v2-library-layout");
    const grid = node("nav", "v2-library-grid");
    grid.setAttribute("aria-label", "Resultados da biblioteca");
    catalog(root, grid, skills, selected, current);
    root.append(layout);
    layout.append(grid);
    view.replaceChildren(root);
    if (!selected || selected === "mine") return;

    const panel = node("section", "v2 v2-card v2-skill-detail");
    panel.setAttribute("aria-label", "Detalhes da Skill");
    const top = node("div", "v2-skill-row");
    const close = link("Fechar", "#/skills");
    close.prepend(LiaV2.icon("close"));
    const heading = node("h2", "", selected === "new" ? "Criar Skill" : "Detalhes");
    top.append(heading, close);
    const status = node("div", "v2-description");
    status.setAttribute("role", "status");
    panel.append(top);
    layout.prepend(panel);
    if (selected === "new") {
      editor(panel, null, current, status);
    } else {
      const loading = LiaV2.state("Carregando Skill…");
      panel.append(loading);
      try {
        const meta = skills.find(skill => skill.id === selected);
        if (!meta) throw new Error("Skill ausente da biblioteca.");
        const item = await api("GET", "/api/skills/" + encodeURIComponent(selected));
        if (!current()) return;
        const local = item.origin === "user" && /^lia-user-[0-9a-f]{12}$/.test(item.id) &&
          /^[0-9a-f]{64}$/.test(item.revision);
        if (item.id !== selected || item.origin !== meta.origin || (!local && item.origin !== "hub") ||
            typeof item.content !== "string") throw new Error("Detalhes incompatíveis com a seleção.");
        loading.remove();
        heading.textContent = item.title;
        panel.append(LiaV2.badge(local ? "Minha Skill" : "Hub verificado · somente leitura"),
          node("small", "", item.id));
        if (item.description) panel.append(node("p", "", item.description));
        if (local && mode === "edit") {
          editor(panel, item, current, status);
        } else {
          const actions = node("div", "v2-skill-row");
          if (local) actions.append(link(skillDrafts.has(selected) ? "Retomar edição" : "Editar Skill",
            "#/skills/" + selected + "/edit", true));
          const copy = LiaV2.button("Duplicar para editar", {symbol: "add"});
          copy.addEventListener("click", () => writeSkill({
            current, key: item.id, body: {content: item.content}, button: copy, status, copy: true,
          }));
          actions.append(copy);
          panel.append(actions, node("pre", "", item.content));
        }
      } catch (error) {
        if (!current()) return;
        loading.remove();
        panel.append(LiaV2.state("Não foi possível abrir a Skill. " + error.message, "error"));
      }
    }
    panel.append(status);
  }

  return {render};
})();
