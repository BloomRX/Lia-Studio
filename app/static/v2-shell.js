"use strict";

// O roteador continua dono de #view. O retorno técnico fica restrito a ?classic=1.
window.LiaV2Shell = (() => {
  const sidebar = document.getElementById("v2-sidebar");
  const switcher = document.getElementById("switch-shell");
  const compatibility = location.search === "?classic=1";
  sidebar.hidden = compatibility;
  document.body.classList.toggle("shell-v2", !compatibility);
  const compact = window.matchMedia("(max-width: 1100px)");
  const toggle = LiaV2.button("");
  const add = LiaV2.button("", {symbol: "add"});
  const heading = document.createElement("div");
  const title = document.createElement("strong");
  const list = document.createElement("div");
  const links = new Map();
  let space, active, projects, pending;
  let openForm = false;
  let home;

  function link(label, href, symbol) {
    const item = document.createElement("a");
    const text = document.createElement("span");
    text.textContent = label;
    item.href = href;
    item.title = label;
    item.setAttribute("aria-label", label);
    item.append(LiaV2.icon(symbol), text);
    return item;
  }

  function area(key, label, symbol, href = "#/" + key) {
    const item = link(label, href, symbol);
    links.set(key, item);
    return item;
  }

  toggle.setAttribute("aria-controls", sidebar.id);
  add.title = "Criar projeto";
  add.setAttribute("aria-label", add.title);
  heading.className = "v2-projects-heading";
  title.textContent = "Projetos";
  heading.append(title, add);
  list.className = "v2-projects";
  list.setAttribute("role", "group");
  list.setAttribute("aria-label", "Projetos");
  sidebar.append(toggle, area("home", "Início", "home"), heading, list,
    area("skills", "Biblioteca de Skills", "library"),
    link("Animações", "/static/animation.html", "animation"),
    area("recovery", "Dados locais", "data"),
    area("config", "Configurações", "settings", "#/config/v2/general"));

  function expand(expanded) {
    sidebar.dataset.expanded = String(expanded);
    toggle.title = expanded ? "Recolher navegação" : "Expandir navegação";
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.setAttribute("aria-label", toggle.title);
    toggle.replaceChildren(LiaV2.icon(expanded ? "back" : "next"));
  }
  expand(!compact.matches);
  compact.addEventListener("change", () => expand(!compact.matches));
  toggle.addEventListener("click", () => expand(sidebar.dataset.expanded !== "true"));
  sidebar.addEventListener("keydown", event => {
    if (event.key === "Escape" && sidebar.dataset.expanded === "true") {
      expand(false);
      toggle.focus();
    }
  });
  sidebar.addEventListener("focusout", event => {
    if (compact.matches && event.relatedTarget && !sidebar.contains(event.relatedTarget)) expand(false);
  });
  document.addEventListener("pointerdown", event => {
    if (!sidebar.hidden && compact.matches && sidebar.dataset.expanded === "true" &&
        !sidebar.contains(event.target)) expand(false);
  });

  function showForm(type) {
    showNewProject(type);
    document.getElementById("np-name").focus();
  }

  function homeNode(tag, className, text) {
    const el = document.createElement(tag);
    el.className = className;
    if (text) el.textContent = text;
    return el;
  }

  function categories() {
    const grid = homeNode("div", "v2-categories");
    for (const [type, {symbol, name}] of PROJECT_TYPES) {
      const item = LiaV2.button("", {symbol});
      const copy = homeNode("span", "v2-category-copy");
      copy.append(homeNode("strong", "", name), homeNode("small", "", "Escolher como começar"));
      item.append(copy, LiaV2.icon("next"));
      item.id = "v2-" + type;
      item.setAttribute("aria-controls", "newproj");
      item.addEventListener("click", () => showForm(type));
      grid.append(item);
    }
    return grid;
  }

  function projectTile(project, manage) {
    const {id, archived} = project;
    const tile = homeNode("article", "v2-project-tile");
    const open = document.createElement("a");
    open.href = `#/project/${encodeURIComponent(id)}/stage`;
    const copy = homeNode("span", "v2-project-copy");
    const type = projectType(project);
    open.append(LiaV2.icon(type.symbol), copy);
    tile.append(open);
    if (manage) {
      const archive = LiaV2.button(archived ? "Reabrir" : "Arquivar");
      const remove = LiaV2.button("Excluir");
      remove.classList.add("v2-delete-project");
      archive.addEventListener("click", () => archiveProject(id, archived, archive));
      remove.addEventListener("click", () => deleteProject(id));
      tile.append(archive, remove);
    }
    const trigger = window.LiaV2ProjectDialog.trigger(project);
    tile.append(trigger);
    function refresh(changed) {
      if (changed !== project) return;
      const {name, updated} = project;
      const date = new Date(updated);
      const info = archived ? "Arquivado" : updated && !Number.isNaN(date.getTime())
        ? "Atualizado em " + date.toLocaleDateString("pt-BR")
        : stageLabels(project)[project.stage] || project.status;
      copy.replaceChildren(homeNode("strong", "", name));
      if (info) copy.append(homeNode("small", "", info));
      open.title = name;
      open.setAttribute("aria-label", "Abrir " + name + ", " + type.name + (info ? ", " + info : ""));
      trigger.title = "Detalhes do projeto " + name;
      trigger.setAttribute("aria-label", trigger.title);
    }
    refresh(project);
    home.tiles.push(refresh);
    return tile;
  }

  function recentProjects(entries, section) {
    home.tiles = [];
    const bar = homeNode("div", "v2-recent-heading");
    const title = homeNode("h2", "", "Continuar de onde parou");
    title.prepend(LiaV2.icon("clock"));
    bar.append(title);
    section.replaceChildren(bar);
    // O índice já vem ordenado por atualização. Arquivados ficam em Ver todos.
    const recent = entries.filter(p => !p.archived).slice(0, 4);
    const grid = homeNode("div", "v2-recent-grid");
    if (recent.length) grid.append(...recent.map(p => projectTile(p, false)));
    else grid.append(LiaV2.state(entries.length
      ? "Todos os projetos estão arquivados. Abra a lista para reabrir um deles."
      : "Ainda não há projetos. Escolha uma categoria para começar ou carregue o exemplo local."));
    section.append(grid);
    if (entries.length) {
      const all = LiaV2.button("Ver todos (" + entries.length + ")");
      const full = homeNode("div", "v2-recent-grid v2-manage");
      full.id = "v2-all-projects";
      full.hidden = true;
      all.setAttribute("aria-controls", full.id);
      all.setAttribute("aria-expanded", "false");
      all.addEventListener("click", () => {
        if (!full.children.length) full.append(...entries.map(p => projectTile(p, true)));
        full.hidden = !full.hidden;
        grid.hidden = !full.hidden;
        all.setAttribute("aria-expanded", String(!full.hidden));
        all.textContent = full.hidden ? "Ver todos (" + entries.length + ")" : "Ver recentes";
      });
      bar.append(all);
      section.append(full);
    }
  }

  function buildHome(entries) {
    const root = document.getElementById("v2-home");
    const hero = homeNode("header", "v2-welcome");
    hero.append(LiaV2.icon("sakura"), homeNode("h1", "", "O que vamos criar hoje?"),
      homeNode("p", "", "Escolha uma categoria, retome um projeto ou descreva uma ideia para escolher uma rota."));
    const shortcuts = homeNode("div", "v2-home-links");
    const example = LiaV2.button("Carregar exemplo local", {symbol: "project"});
    example.addEventListener("click", loadExample);
    shortcuts.append(example, link("Criar Skill", "#/skills/new", "add"));
    const composer = homeComposer();
    home.recent = homeNode("section", "v2-recent");
    recentProjects(entries, home.recent);
    root.append(hero, categories(), home.recent, shortcuts, composer.box);
    return enabled => {
      root.hidden = !enabled;
      document.getElementById("classic-start").hidden = enabled;
      document.getElementById("classic-end").hidden = enabled;
      composer.display(enabled);
    };
  }

  function displayHome() {
    if (!home) return;
    if (!sidebar.hidden && !home.display) home.display = buildHome(home.entries);
    home.display?.(!sidebar.hidden);
  }

  function formClosed(type) {
    if (space !== "home" || sidebar.hidden) return false;
    document.getElementById("v2-" + type).focus();
    return true;
  }

  add.addEventListener("click", () => {
    if (space === "home") return showForm();
    openForm = true;
    location.hash = "#/home";
  });

  function update() {
    if (sidebar.hidden) return;
    for (const [key, item] of links) {
      if (key === space) item.setAttribute("aria-current", "page");
      else item.removeAttribute("aria-current");
    }
    add.disabled = space === "home" && !document.getElementById("newproj");
    const rows = [];
    for (const project of projects?.values() || (active ? [active] : [])) {
      const label = project.name + (project.archived ? " (arquivado)" : "");
      const item = link(label, `#/project/${encodeURIComponent(project.id)}/stage`, "project");
      item.dataset.projectId = project.id;
      if (project.id === active?.id) item.setAttribute("aria-current", "location");
      rows.push(item);
    }
    if (!projects || !rows.length) {
      const status = document.createElement("small");
      status.setAttribute("role", "status");
      status.textContent = projects === null ? "Lista indisponível" :
        projects ? "Nenhum projeto" : "Carregando projetos…";
      rows.push(status);
    }
    const focused = list.contains(document.activeElement) ? document.activeElement.href : null;
    list.replaceChildren(...rows);
    if (focused) (rows.find(item => item.href === focused) || toggle).focus();
  }

  function indexProjects(entries) {
    projects = Array.isArray(entries) ? new Map(entries.map(({id, name, archived}) =>
      [id, {id, name, archived}])) : null;
    // Uma criação ou renomeação pode ser mais recente que o índice da Home.
    if (active) projects?.set(active.id, active);
    update();
  }

  // Atualize os nomes sem remontar a tela, o disparador ou os editores abertos.
  function projectChanged(entry) {
    const row = projects?.get(entry.id);
    if (row) row.name = entry.name;
    if (active?.id === entry.id) {
      Object.assign(active, entry);
      setShellTitle(entry.name);
      const trigger = document.getElementById("v2-project-details")?.children[0];
      if (trigger) {
        trigger.title = "Detalhes do projeto " + entry.name;
        trigger.setAttribute("aria-label", trigger.title);
      }
    }
    const item = home?.entries.find(p => p.id === entry.id);
    if (item) {
      Object.assign(item, entry);
      home.tiles?.forEach(refresh => refresh(item));
    }
    for (const label of document.querySelectorAll("[data-project-name]")) {
      if (label.dataset.projectName === entry.id) label.textContent = entry.name;
    }
    for (const link of list.children) {
      if (link.dataset.projectId !== entry.id) continue;
      const label = entry.name + (entry.archived ? " (arquivado)" : "");
      link.children[1].textContent = link.title = label;
      link.setAttribute("aria-label", label);
    }
  }

  // Em links diretos, carregue apenas o índice. A Home já faz essa consulta.
  async function loadIndex() {
    if (sidebar.hidden || space === "home" || projects !== undefined || pending) return;
    const request = api("GET", "/api/projects");
    pending = request;
    const result = await request.catch(() => null);
    if (pending !== request) return;
    pending = undefined;
    indexProjects(result?.projects);
  }

  function setSpace(next, project) {
    space = next;
    home = undefined;
    active = project;
    if (space !== "home") openForm = false;
    if (active) projects?.set(active.id, active);
    update();
    loadIndex();
  }

  function homeReady(entries) {
    pending = undefined;
    if (home && entries) {
      home.entries = entries;
      if (home.recent) recentProjects(entries, home.recent);
      indexProjects(entries);
      return;
    }
    home = entries && {entries};
    if (home) {
      const status = document.getElementById("np-suggestion");
      document.getElementById("np-intent").addEventListener("input", () => {
        suggestionVersion++;
        status.textContent = START_ROUTE_HELP;
      });
    }
    displayHome();
    indexProjects(entries);
    if (openForm && entries && !sidebar.hidden) {
      showNewProject();
      if (document.activeElement === document.getElementById("view")) document.getElementById("np-name").focus();
    }
    openForm = false;
  }

  if (compatibility) switcher.addEventListener("click", () => {
    window.LiaV2ProjectDialog.dismiss();
    sidebar.hidden = !sidebar.hidden;
    document.body.classList.toggle("shell-v2", !sidebar.hidden);
    switcher.textContent = sidebar.hidden ? "Experimentar V2" : "Voltar à interface anterior";
    displayHome();
    if (space === "config") window.LiaV2Settings?.display();
    if (space === "skills") navigate();
    switcher.focus({preventScroll: true});
    update();
    loadIndex();
    window.LiaV2Settings?.appearance();
  });
  switcher.hidden = !compatibility;
  return {setSpace, homeReady, formClosed, projectChanged};
})();
