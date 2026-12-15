"use strict";

// A opção vale apenas para este documento. O roteador continua dono de #view.
window.LiaV2Shell = (() => {
  const sidebar = document.getElementById("v2-sidebar");
  const switcher = document.getElementById("switch-shell");
  const compact = window.matchMedia("(max-width: 1100px)");
  const toggle = LiaV2.button("");
  const add = LiaV2.button("", {symbol: "add"});
  const heading = document.createElement("div");
  const title = document.createElement("strong");
  const list = document.createElement("div");
  const links = new Map();
  let space, active, projects, pending;
  let openForm = false;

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

  function area(key, label, symbol) {
    const item = link(label, "#/" + key, symbol);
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
    area("config", "Configurações", "settings"));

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

  function showForm() {
    showNewProject();
    document.getElementById("np-name").focus();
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
    active = project;
    if (space !== "home") openForm = false;
    if (active) projects?.set(active.id, active);
    update();
    loadIndex();
  }

  function homeReady(entries) {
    pending = undefined;
    indexProjects(entries);
    if (openForm && entries && !sidebar.hidden) showForm();
    openForm = false;
  }

  switcher.addEventListener("click", () => {
    sidebar.hidden = !sidebar.hidden;
    document.body.classList.toggle("shell-v2", !sidebar.hidden);
    switcher.textContent = sidebar.hidden ? "Experimentar V2" : "Voltar à interface anterior";
    switcher.focus({preventScroll: true});
    update();
    loadIndex();
  });
  switcher.hidden = false;
  return {setSpace, homeReady};
})();
