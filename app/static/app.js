"use strict";

/* ============================================================
   Lia Studio — SPA local (vanilla JS, sem build)
   ============================================================ */

const view = document.getElementById("view");
const toastEl = document.getElementById("toast");

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
// Códigos internos de saúde e de gate em palavras; os demais rótulos já vêm prontos.
const STATE_LABELS = { needs_review: "pede revisão", attention: "pede atenção", blocked: "bloqueado",
  healthy: "sem pendências", complete: "completo", ready: "pronto para aprovar" };
function stateLabel(value) { return STATE_LABELS[value] || value; }
function pill(label) {
  const cls = String(label).toLowerCase().replace(/[^a-z]/g, ".");
  return `<span class="pill ${esc(cls)}">${esc(stateLabel(label))}</span>`;
}
function toast(msg) {
  toastEl.textContent = msg;
  toastEl.hidden = false;
  clearTimeout(toastEl._t);
  toastEl._t = setTimeout(() => (toastEl.hidden = true), 2600);
}
let pendingSubmissions = 0;
async function api(method, path, body, headers = {}) {
  const submitting = method !== "GET";
  if (submitting) pendingSubmissions++;
  try {
    return await requestJson(method, path, body, headers);
  } finally {
    if (submitting) pendingSubmissions--;
  }
}
async function requestJson(method, path, body, headers) {
  const opts = { method, headers: { "Content-Type": "application/json", ...headers } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { /* no json */ }
  if (!res.ok) {
    const lifecycle = {
      diverged: "Estado divergente. Abra Dados locais e confira a Integridade.",
      recovery_required: "Gravações bloqueadas. Verifique o espaço e as permissões, reinicie o Studio e confira a Integridade em Dados locais antes de repetir a ação.",
      lifecycle_stale: "O estado mudou. Confira novamente a Integridade.",
    };
    const error = new Error(lifecycle[data?.code] || data?.error || `HTTP ${res.status}`);
    error.status = res.status;
    error.code = data?.blocker?.code || data?.code;
    if (res.status === 409) error.current = data?.current;
    throw error;
  }
  return data;
}

/* ----------------------- routing ----------------------- */
const routes = {
  home: renderHome,
  config: renderGlobalConfig,
  skills: renderSkills,
  recovery: renderRecovery,
  project: renderProject,
};

function setShellTitle(label) {
  const context = document.getElementById("shell-context");
  if (context) context.textContent = context.title = label;
  document.title = label + " · Lia Studio";
}
function setShellSpace(space, label, project) {
  if (document.body) document.body.dataset.space = space;
  setShellTitle(label);
  window.LiaV2Shell?.setSpace(space, project);
}
let renderVersion = 0;
function beginRender() {
  const version = ++renderVersion;
  const hash = location.hash;
  return () => version === renderVersion && location.hash === hash;
}

// Só o painel ativo pode capturar o rascunho, depois de restaurar seus campos.
// Cada montagem tem seu próprio estado para isolar respostas tardias.
let settingsDraft;
function trackSettingsDraft(capture) {
  const panel = {capture, restored: false};
  settingsDraft = panel;
  return panel;
}
function captureSettingsDraft(expectedCapture) {
  if (!settingsDraft?.restored) return;
  if (expectedCapture && settingsDraft.capture !== expectedCapture) return;
  settingsDraft.capture();
}

function projectChatLink(id) {
  return `#/project/${encodeURIComponent(id)}`;
}

function navigate(event) {
  mountedChat = null;
  hideNewProject();
  captureProjectDrafts();
  captureSettingsDraft();
  settingsDraft = null;
  window.LiaV2ProjectDialog?.dismiss();
  const hash = location.hash.replace(/^#\//, "");
  const parts = hash.split("/").filter(Boolean);
  if (parts[0] === "config" && parts[1] === "v2" && window.LiaV2Settings) {
    return window.LiaV2Settings.render(parts[2], !!event);
  }
  view.innerHTML = `<div class="loading" role="status">Carregando…</div>`;
  if (event) view.focus();
  if (parts.length === 0) return renderHome();
  const [first, ...rest] = parts;
  if (first === "home") return renderHome();
  if (first === "config") {
    setShellSpace("config", rest[0] === "accounts" ? "Contas e agentes" :
      rest[0] === "engines" ? "Engines" : "Provedores de IA");
    if (rest[0] === "accounts") return renderAgentAccounts();
    return rest[0] === "engines" ? renderEngineSettings(rest[1]) : renderGlobalConfig();
  }
  if (first === "skills") return renderSkills(rest[0], rest[1]);
  if (first === "recovery") { setShellSpace("recovery", "Dados locais"); return renderRecovery(); }
  if (first === "project" && rest[0]) {
    setShellSpace("project", "Workspace de projeto");
    return renderProject(rest[0], rest[1], rest[2], rest.slice(3));
  }
  return renderHome();
}
window.addEventListener("hashchange", navigate);

/* ----------------------- HOME ----------------------- */
const START_ROUTE_HELP = "A sugestão usa regras locais e não muda sua escolha.";
const PROJECT_TYPES = new Map([
  ["game", {name: "Projeto de jogo", symbol: "game"}],
  ["app", {name: "Aplicativo", symbol: "app"}],
  ["sdk", {name: "SDK / Ferramenta", symbol: "cube"}],
  ["research", {name: "Pesquisa e investigação", symbol: "search"}],
  ["art", {name: "Arte e design", symbol: "palette"}],
  ["other", {name: "Outro projeto", symbol: "library"}],
]);
function isGame(entry) { return (entry?.project_type ?? "game") === "game"; }
function projectType(entry) { return PROJECT_TYPES.get(entry?.project_type ?? "game"); }

// O diálogo pertence à aba e sobrevive às trocas de rota. A ideia do Início
// fica separada para que cancelar mantenha o texto e o cursor no fundo.
const creationDialog = document.getElementById("newproj");
let creationSession, creating = false, creationVersion = 0, suggestionVersion = 0;
let homeIdea = "";
const bootstrapDrafts = new Map();
let bootstrapProject;
function creationFields() {
  return {
    type: document.getElementById("np-type").value,
    name: document.getElementById("np-name").value,
    location: document.getElementById("np-loc").value,
    intent: document.getElementById("np-idea").value,
    route: document.querySelector('input[name="np-route"]:checked')?.value,
  };
}
function bootstrapFields() {
  const fields = document.querySelectorAll('#bootstrap-fields input, #bootstrap-fields textarea');
  return Array.from(fields, field => [field.id, field.value]);
}
function creationChanged(submitted) {
  const current = creationFields();
  return Object.keys(submitted).some(key => current[key] !== submitted[key]);
}
function captureProjectDrafts() {
  const input = document.getElementById("np-intent");
  if (input) rememberHomeIdea(input.value);
  if (bootstrapProject) {
    bootstrapDrafts.set(bootstrapProject, bootstrapFields());
    bootstrapProject = undefined;
  }
}
function rememberHomeIdea(value) {
  if (homeIdea === value) return;
  homeIdea = value;
  document.getElementById("np-idea").value = value;
  resetSuggestion();
}

async function renderHome({projectsOnly = false} = {}) {
  const current = beginRender();
  const list = projectsOnly && document.getElementById("classic-projects");
  if (!list) setShellSpace("home", "Início");
  let projects = [];
  try {
    projects = (await api("GET", "/api/projects"))?.projects;
    if (window.LiaConversation) await window.LiaConversation.available();
    if (!Array.isArray(projects) || projects.some(p => typeof p?.id !== "string" || !p.id ||
        typeof p.name !== "string" || !projectType(p))) {
      throw new Error("Índice de projetos inválido");
    }
  } catch (e) {
    if (!current()) return;
    if (list) return toast("Erro ao atualizar projetos: " + e.message);
    view.innerHTML = `<div class="home-error"><div class="banner danger" role="alert">Erro ao carregar projetos: ${esc(e.message)}. Os dados não foram recriados.</div>
      <button type="button" onclick="navigate(event)">Tentar novamente</button>
      <a class="btn ghost" href="#/recovery">Verificar integridade dos dados</a></div>`;
    window.LiaV2Shell?.homeReady(null);
    return;
  }

  if (!current()) return;
  const cards = projects.length
    ? `<div class="recent-list">${projects.map(p => projectCard(p)).join("")}</div>`
    : `<div class="empty">Ainda não há projetos aqui. Crie o primeiro para começar.</div>`;
  if (list) {
    list.innerHTML = cards;
    window.LiaV2Shell?.homeReady(projects);
    return;
  }
  view.innerHTML = `
    <div class="home-shell v2-scroll">
      <div id="v2-home" class="v2 v2-home" hidden></div>
      <div id="classic-start">
      <div class="hero"><span class="eyebrow">SEU PONTO DE PARTIDA · LIA STUDIO</span>
        <h1>Grandes mundos começam <em>com uma ideia.</em></h1>
        <p>Escolha onde quer trabalhar. Seus projetos ficam no seu computador; Skills vivem em uma biblioteca separada.</p>
        <span class="hero-mark" aria-hidden="true">✿</span>
      </div>
      <div class="launcher-grid" aria-label="Escolha uma área">
        <button id="classic-create" class="launch-tile primary" aria-haspopup="dialog" onclick="showNewProject(null, this)"><span class="tile-icon">+</span><span class="tile-kicker">COMEÇAR</span><strong>Criar projeto</strong><small>Do conceito ao primeiro plano</small><span class="tile-arrow">↗</span></button>
        <button class="launch-tile" onclick="document.getElementById('recent').scrollIntoView({behavior:'smooth'})"><span class="tile-icon">▣</span><span class="tile-kicker">CONTINUAR</span><strong>Abrir projeto</strong><small>Retome de onde parou</small><span class="tile-arrow">↗</span></button>
        <a class="launch-tile" href="#/skills"><span class="tile-icon">✧</span><span class="tile-kicker">REUTILIZAR</span><strong>Skills</strong><small>Explore, crie e edite instruções</small><span class="tile-arrow">↗</span></a>
        <a class="launch-tile" href="/static/animation.html"><span class="tile-icon">◷</span><span class="tile-kicker">MOVIMENTO</span><strong>Animações</strong><small>Edite trilhas, poses e expressões</small><span class="tile-arrow">↗</span></a>
      </div>
      </div>
      <textarea id="np-intent" hidden rows="3" maxlength="1000" placeholder="Ex.: quero organizar minhas notas por assunto"></textarea>
      <div id="classic-end">
      <section id="recent" class="home-recent"><div class="section-heading"><div><span class="eyebrow">SEUS MUNDOS</span><h2>Projetos recentes</h2></div><button class="ghost small" onclick="loadExample()">Carregar exemplo local</button></div>
        <div id="classic-projects">${cards}</div></section>
      <div class="home-note"><span class="lia-monogram">L</span><p><b>Um espaço para criar no seu ritmo.</b> O Studio organiza o trabalho; decisões criativas e aprovação continuam suas.</p><a href="#/skills/new">Criar Skill →</a></div>
      </div>
    </div>`;
  const input = document.getElementById("np-intent");
  if (input) input.value = homeIdea;
  window.LiaV2Shell?.homeReady(projects);
}

function projectCard(p) {
  return `<article class="project-tile">
    <div class="project-tile-symbol" aria-hidden="true">◇</div><div class="project-tile-info"><h3 data-project-name="${esc(p.id)}">${esc(p.name)}</h3>
    <p>${esc(projectType(p).name)} · ${esc(stageLabels(p)[p.stage] || "Preparação")} · ${esc(p.next_step || "Retomar projeto")}</p></div>
    <div class="project-tile-actions">${pill(p.status)}
      <a class="btn small" href="${projectChatLink(p.id)}">Abrir →</a>
      <button class="ghost small" onclick="archiveProject('${esc(p.id)}', ${Boolean(p.archived)}, this)">${p.archived ? "Reabrir" : "Arquivar"}</button>
      <button class="danger small" onclick="deleteProject('${esc(p.id)}')">Excluir</button></div>
  </article>`;
}
let suggestedName = "";
function suggestProjectName() {
  if (!window.LiaConversation?.desktop) return;
  const field = document.getElementById("np-name");
  if (field.value && field.value !== suggestedName) return;
  const idea = document.getElementById("np-idea").value.trim().split(/[\r\n.!?]/, 1)[0]
    .replace(/^(?:(?:quero|gostaria de|preciso de)\s+)?(?:criar|fazer|montar|desenvolver|crie|faça)\s+(?:um(?:a)?\s+)?/i, "")
    .replace(/[^\p{L}\p{N} _-]+/gu, " ").trim().split(/\s+/).slice(0, 8).join(" ").slice(0, 70).trim();
  suggestedName = creationSession?.reservedNames?.includes(idea.toLowerCase())
    ? "" : idea.charAt(0).toUpperCase() + idea.slice(1);
  field.value = suggestedName;
}
function showDestination() {
  const folder = creationSession?.folder;
  if (!folder) return;
  const name = document.getElementById("np-name").value.trim();
  document.getElementById("np-parent").textContent = folder + (name ? (folder.includes("\\") ? "\\" : "/") + name : "");
}
function resetSuggestion() {
  suggestionVersion++;
  document.getElementById("np-suggestion").textContent = START_ROUTE_HELP;
}
function creationError(message, field) {
  const error = document.getElementById("np-error");
  error.hidden = !message;
  error.textContent = message;
  if (field) field.focus();
  if (message) error.scrollIntoView({block: "nearest"});
}

if (creationDialog) {
  const type = document.getElementById("np-type");
  for (const [id, project] of PROJECT_TYPES) type.add(new Option(project.name, id));
  type.value = "game";
  const close = document.getElementById("np-close");
  const submit = document.getElementById("np-submit");
  function cancelCreation() {
    if (creationSession?.submitting) return;
    document.getElementById("np-idea").value = homeIdea;
    hideNewProject();
  }
  close.addEventListener("click", cancelCreation);
  document.getElementById("np-cancel").addEventListener("click", cancelCreation);
  document.getElementById("np-link").addEventListener("click", linkLocalProject);
  document.getElementById("np-choose")?.addEventListener("click", () => updateFolder(true));
  document.getElementById("np-default")?.addEventListener("click", () => updateFolder(false));
  document.getElementById("np-name").addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing || event.repeat) return;
    event.preventDefault();
    createProject();
  });
  document.getElementById("np-suggest").addEventListener("click", () => {
    suggestStartRoute();
    document.getElementById("np-suggestion").scrollIntoView({block: "nearest"});
  });
  submit.addEventListener("click", event => {
    if (event.detail > 1) return;
    createProject();
  });
  creationDialog.addEventListener("cancel", event => {
    event.preventDefault();
    cancelCreation();
  });
  creationDialog.addEventListener("keydown", event => {
    if (event.key !== "Tab") return;
    const edge = event.shiftKey ? close : submit;
    if (document.activeElement === edge || document.activeElement === creationDialog) {
      event.preventDefault();
      (event.shiftKey ? submit : close).focus();
    }
  });
  creationDialog.addEventListener("input", () => {
    creationVersion++;
    creationError("");
  });
  for (const radio of document.querySelectorAll('input[name="np-route"]')) {
    radio.addEventListener("change", () => {
      document.getElementById("np-route-error").hidden = true;
      submit.textContent = radio.value === "chat" ? "Criar e conversar" : "Criar e abrir";
    });
  }
  document.getElementById("np-idea").addEventListener("input", resetSuggestion);
  document.getElementById("np-idea").addEventListener("input", () => { suggestProjectName(); showDestination(); });
  document.getElementById("np-name").addEventListener("input", showDestination);
}

async function updateFolder(choose) {
  const session = creationSession;
  if (!session || session.loading || creating) return;
  const label = document.getElementById("np-parent");
  const change = document.getElementById("np-choose");
  const reset = document.getElementById("np-default");
  const submit = document.getElementById("np-submit");
  session.loading = true;
  submit.setAttribute("aria-disabled", "true");
  creationError("");
  try {
    const result = await api("POST", "/api/conversation/projects",
      {action: choose ? "choose_folder" : "default_folder"});
    if (session !== creationSession || result.cancelled) return;
    if (!result.folder || (choose && !result.folder_ref)) throw new Error("Confira a pasta escolhida.");
    session.folder = result.folder;
    session.ref = result.folder_ref;
    session.reservedNames = result.reserved_names;
    suggestProjectName();
    showDestination();
    const wasReset = document.activeElement === reset;
    reset.hidden = !session.ref;
    if (wasReset) change.focus();
  } catch (error) {
    if (session === creationSession) {
      if (!session.folder) label.textContent = "Escolha uma pasta.";
      creationError(error.message);
    }
  } finally {
    session.loading = false;
    if (session === creationSession) submit.setAttribute("aria-disabled", String(!session.folder));
  }
}

function showNewProject(type, opener = document.activeElement, options = false) {
  if (creationDialog.open || (creating && window.LiaConversation?.desktop)) return;
  creationSession = {opener};
  if (window.LiaConversation) {
    const native = window.LiaConversation.desktop;
    document.getElementById("np-folder").hidden = !native;
    document.getElementById("np-storage").hidden = native;
    document.getElementById("np-chat").hidden = !native;
    const routes = Array.from(document.querySelectorAll('input[name="np-route"]'));
    const chat = native && !routes.some(r => r.checked && r.value !== "chat");
    routes.find(r => r.value === "chat").checked = chat;
    document.getElementById("np-options").open = options || !chat;
    document.getElementById("np-submit").textContent = chat ? "Criar e conversar" : "Criar e abrir";
    if (native) {
      document.getElementById("np-parent").textContent = "Consultando a pasta…";
      document.getElementById("np-default").hidden = true;
      updateFolder(false);
    }
  }
  const input = document.getElementById("np-intent");
  if (input) rememberHomeIdea(input.value);
  suggestProjectName();
  if (type) document.getElementById("np-type").value = type;
  creationVersion++;
  resetSuggestion();
  creationError("");
  document.getElementById("np-route-error").hidden = true;
  creationDialog.dataset.gutter = String(window.innerWidth > document.documentElement.clientWidth);
  creationDialog.showModal();
  document.getElementById("np-body").scrollTop = 0;
  document.getElementById("np-name").focus({preventScroll: true});
}
function hideNewProject() {
  if (!creationDialog?.open) return;
  creationVersion++;
  suggestionVersion++;
  creationDialog.close();
  creationSession.opener?.focus({preventScroll: true});
  creationSession = null;
}

async function suggestStartRoute() {
  const input = document.getElementById("np-idea");
  const intent = input.value.trim();
  const status = document.getElementById("np-suggestion");
  if (!intent) {
    input.focus();
    status.textContent = "Descreva primeiro o que quer fazer.";
    return;
  }
  const version = ++suggestionVersion;
  const current = () => creationDialog.open && version === suggestionVersion && input.value.trim() === intent;
  status.textContent = "Consultando as regras locais…";
  try {
    const result = await api("POST", "/api/start-routes/recommend", { intent });
    // Nunca alterar a rota escolhida: o Dev pode selecionar outra enquanto a resposta chega.
    if (!current()) return;
    status.textContent = result.reason + (result.suggested
      ? ` Sugestão: ${result.suggested === "brief" ? "instruções para quem vai executar" : "preparação guiada"}. Se concordar, selecione essa opção no formulário.`
      : "");
  } catch (e) {
    if (current()) status.textContent = "Não foi possível sugerir como começar. " + e.message;
  }
}
async function linkLocalProject() {
  if (creating || !creationDialog.open) return;
  const input = document.getElementById("np-source");
  const path = input.value;
  if (!path.trim()) return creationError("Informe o caminho da origem local.", input);
  const session = creationSession;
  const hash = location.hash;
  const version = creationVersion;
  const current = () => creationSession === session && location.hash === hash &&
    creationVersion === version && input.value === path;
  const link = document.getElementById("np-link");
  creating = true;
  link.setAttribute("aria-disabled", "true");
  creationError("");
  try {
    const result = await api("POST", "/api/headless/projects", {path});
    if (!current()) return;
    if (!result?.project_id || typeof result.project_id !== "string") {
      return creationError("O Studio não confirmou o vínculo.");
    }
    hideNewProject();
    input.value = "";
    toast(result.archived ? "Projeto arquivado. Reabra-o para fazer alterações." :
      result.created ? "Projeto vinculado." : "Vínculo existente recuperado.");
    location.hash = projectChatLink(result.project_id);
  } catch (error) {
    if (current()) creationError(error.message, input);
  } finally {
    creating = false;
    link.setAttribute("aria-disabled", "false");
  }
}
async function createProject() {
  if (creating || !creationDialog.open) return;
  const session = creationSession;
  if (session.loading || (window.LiaConversation?.desktop && !session.folder)) return;
  const hash = location.hash;
  const version = creationVersion;
  const submitted = creationFields();
  const current = () => creationSession === session && location.hash === hash &&
    creationVersion === version && !creationChanged(submitted);
  const name = submitted.name.trim();
  const loc = submitted.location.trim();
  if (!name || [...name].length > 120) {
    return creationError("Informe um nome de até 120 caracteres.", document.getElementById("np-name"));
  }
  if (!PROJECT_TYPES.has(submitted.type)) {
    return creationError("Escolha o tipo de projeto.", document.getElementById("np-type"));
  }
  if (!["guided", "brief", "chat"].includes(submitted.route)) {
    document.getElementById("np-route-error").hidden = false;
    document.querySelector('input[name="np-route"]').focus();
    document.getElementById("np-route-error").scrollIntoView({block: "nearest"});
    return;
  }
  creationError("");
  creating = true;
  const submit = document.getElementById("np-submit");
  const cancel = ["np-close", "np-cancel"].map(id => document.getElementById(id));
  session.submitting = true;
  for (const button of cancel) button.disabled = true;
  submit.setAttribute("aria-disabled", "true");
  try {
    const p = window.LiaConversation?.desktop
      ? await window.LiaConversation.create(name, submitted.type, submitted.route, session.ref)
      : await api("POST", "/api/projects", {
      name, location: loc || undefined, start_route: submitted.route, project_type: submitted.type,
    });
    if (p?.cancelled) return submit.focus();
    if (creationSession !== session || location.hash !== hash) return;
    if (!p?.id || typeof p.id !== "string") throw new Error("O Studio não confirmou a criação.");
    if (!current()) {
      return creationError("Projeto criado. As alterações posteriores ficaram no rascunho.");
    }
    hideNewProject();
    toast("Projeto criado.");
    document.getElementById("np-type").value = "game";
    for (const key of ["np-name", "np-loc", "np-idea"]) document.getElementById(key).value = "";
    for (const radio of document.querySelectorAll('input[name="np-route"]')) radio.checked = false;
    homeIdea = "";
    const input = document.getElementById("np-intent");
    if (input) input.value = "";
    if (submitted.intent) projectChat(p.id).draft = submitted.intent;
    location.hash = projectChatLink(p.id);
  } catch (e) {
    if (current()) creationError("Erro ao criar projeto: " + e.message);
  } finally {
    creating = false;
    session.submitting = false;
    for (const button of cancel) button.disabled = false;
    submit.setAttribute("aria-disabled", "false");
  }
}
async function loadExample() {
  const input = document.getElementById("np-intent");
  const intent = input.value;
  const version = creationVersion;
  const hash = location.hash;
  try {
    const p = await api("POST", "/api/example", {});
    if (input !== document.getElementById("np-intent") || hash !== location.hash) return;
    if (version !== creationVersion || input.value !== intent || creationDialog.open) {
      return toast("Exemplo carregado. Seu rascunho foi mantido.");
    }
    toast("Exemplo carregado.");
    location.hash = projectChatLink(p.id);
  } catch (e) { toast("Erro: " + e.message); }
}
async function archiveProject(id, archived, button, fromChat = false) {
  const hash = location.hash;
  const action = archived ? "reopen" : "archive";
  if (button) button.disabled = true;
  try {
    await api("POST", `/api/projects/${id}/${action}`);
    toast(archived ? "Projeto reaberto." : "Projeto arquivado.");
    if (location.hash !== hash) return;
    if (fromChat) await renderProject(id, "chat");
    else await renderHome({projectsOnly: true});
  } catch (e) {
    toast("Não foi possível " + (archived ? "reabrir" : "arquivar") + " o projeto: " + e.message);
  } finally {
    if (button) button.disabled = false;
  }
}
async function deleteProject(id) {
  if (!confirm("Excluir este projeto e todos os seus documentos? Esta ação é destrutiva e não pode ser desfeita.")) return;
  const hash = location.hash;
  try {
    await api("DELETE", `/api/projects/${id}?confirm=true`);
    projectChats.delete(id);
    toast("Projeto excluído.");
    if (location.hash === hash) await renderHome({projectsOnly: true});
  }
  catch (e) { toast(e.message); }
}

/* ----------------------- SKILLS (workspace global, independente do projeto) ----------------------- */
// As duas interfaces compartilham o texto e a revisão de origem só neste documento.
const skillDrafts = new Map();
const skillWrites = new Map();

function skillEditor(item, title, content, current) {
  const key = item?.id || "new";
  const draft = skillDrafts.get(key);
  const revision = draft?.revision ?? item?.revision;
  if (draft) {
    if (title) title.value = draft.title;
    content.value = draft.content;
  }
  function remember() {
    if (!current()) return;
    const unchanged = item ? content.value === item.content && revision === item.revision : !title.value && !content.value;
    if (unchanged) {
      skillDrafts.delete(key);
    } else {
      skillDrafts.set(key, {title: title?.value, content: content.value, revision});
    }
  }
  title?.addEventListener("input", remember);
  content.addEventListener("input", remember);
  return {
    conflict: !!item && revision !== item.revision,
    discard() {
      if (!current() || skillWrites.has(key)) return;
      if (skillDrafts.has(key) && !confirm("Descartar as alterações não salvas desta Skill?")) return;
      skillDrafts.delete(key);
      location.hash = item ? "#/skills/" + key : "#/skills";
    },
    save(button, status) {
      if (item && (item.origin !== "user" || revision !== item.revision)) return;
      const name = title?.value.trim();
      if (!content.value.trim() || (!item && (!name || /[\r\n]/.test(name)))) {
        return toast("Informe o nome e as instruções da Skill.");
      }
      const body = item ? {content: content.value, revision} :
        {content: `# ${name}\n\n${content.value.trim()}\n`};
      return writeSkill({current, key, body, button, status, fields: [content, title].filter(Boolean)});
    },
  };
}

async function writeSkill({current, key, body, button, status, copy = false, fields = []}) {
  if (!current() || button?.disabled || skillWrites.has(key)) return;
  const update = !copy && key !== "new";
  const request = update ? api("PUT", "/api/skills/" + encodeURIComponent(key), body)
    : api("POST", "/api/skills", body);
  skillWrites.set(key, request);
  for (const field of fields) field.readOnly = true;
  button?.setAttribute("aria-disabled", "true");
  if (status) status.textContent = "Salvando…";
  try {
    const result = await request;
    if (update ? result?.id !== key : !/^lia-user-[0-9a-f]{12}$/.test(result?.id)) {
      throw new Error("O Studio não confirmou a Skill salva. Confira a biblioteca antes de tentar de novo.");
    }
    if (!copy) skillDrafts.delete(key);
    if (!current()) return;
    const href = "#/skills/" + (update ? key : result.id) + (copy ? "/edit" : "");
    const message = copy ? "Cópia editável criada. A original foi preservada." : "Skill salva na biblioteca do Studio.";
    if (status && document.activeElement !== button) {
      // O usuário já foi para outro controle. Deixe a navegação a seu critério.
      const link = document.createElement("a");
      link.href = href;
      link.textContent = copy ? "Editar cópia" : "Ver Skill salva";
      status.textContent = message + " ";
      status.append(link);
      button.disabled = true;
    } else {
      toast(message);
      location.hash = href;
    }
  } catch (error) {
    if (!current()) return;
    for (const field of fields) field.readOnly = false;
    button?.removeAttribute("aria-disabled");
    const message = "Não foi possível salvar. " + error.message;
    if (status) status.textContent = message;
    else toast(message);
  } finally {
    skillWrites.delete(key);
  }
}

async function renderSkills(selected, mode) {
  const current = beginRender();
  setShellSpace("skills", "Biblioteca de Skills");
  try {
    // Uma remontagem não deve oferecer outra gravação enquanto a anterior termina.
    if (skillWrites.has(selected)) await skillWrites.get(selected).catch(() => {});
    if (!current()) return;
    const { skills } = await api("GET", "/api/skills");
    if (!current()) return;
    if (window.LiaV2Library && !document.getElementById("v2-sidebar").hidden) {
      return await window.LiaV2Library.render(skills, selected, mode, current);
    }
    const userSkills = skills.filter(skill => skill.origin === "user");
    const creating = selected === "new";
    const onlyMine = selected === "mine";
    const active = creating ? null : onlyMine ? userSkills[0]?.id : (selected || skills[0]?.id);
    const item = active ? await api("GET", `/api/skills/${encodeURIComponent(active)}`) : null;
    if (!current()) return;
    const nav = (onlyMine ? userSkills : skills).map(skill => `<a data-skill-entry data-search="${esc((skill.title || "") + " " + (skill.description || ""))}" href="#/skills/${esc(skill.id)}" class="${skill.id===active ? "active" : ""}"><span>${esc(skill.title)}</span><small>${skill.origin === "user" ? "MINHA SKILL" : "DO HUB (LOCAL)"}</small></a>`).join("");
    let detail = "";
    if (creating) {
      detail = `<div class="workspace-heading"><span class="eyebrow">MINHA BIBLIOTECA</span><h1>Criar Skill</h1><p>Uma instrução reutilizável, independente de qualquer projeto. Salvar não executa Agent.</p></div>
        <div class="card skill-editor"><label for="skill-title">Nome da Skill</label><input id="skill-title" type="text" maxlength="120" placeholder="Ex.: Revisão de mecânicas" />
        <label for="skill-content">Instruções em Markdown</label><textarea id="skill-content" maxlength="64000" placeholder="Quando usar, entradas, passos, limites e resultado esperado..."></textarea>
        <div class="actions"><button onclick="createUserSkill(this)">Salvar Skill</button><button class="ghost" onclick="discardSkillDraft()">Descartar rascunho</button></div></div>`;
    } else if (item) {
      const editing = mode === "edit" && item.origin === "user";
      detail = `<div class="workspace-heading"><span class="eyebrow">${item.origin === "user" ? "MINHA SKILL" : "BIBLIOTECA DO HUB"}</span><h1>${esc(item.title)}</h1>
        <p>${esc(item.id)} · ${item.origin === "user" ? "salva neste Studio" : "materialização local do Hub · somente leitura; confirme a preparação e o lock"}</p>${item.description ? `<p>${esc(item.description)}</p>` : ""}</div>
        <div class="skill-actions">${item.origin === "user" ? `<a class="btn ${editing ? "ghost" : ""}" href="#/skills/${esc(item.id)}${editing ? "" : "/edit"}">${editing ? "Ver Skill" : "Editar Skill"}</a>` : ""}
          <button class="ghost" onclick="copySelectedSkill(this)">Duplicar para editar</button></div>
        ${editing ? `<div class="card skill-editor"><label for="skill-content">Markdown da Skill (inclua # Título; metadados podem vir antes)</label><textarea id="skill-content" maxlength="64000">${esc(item.content)}</textarea>
          <div class="actions"><button onclick="saveUserSkill(this)">Salvar alterações</button><button class="ghost" onclick="discardSkillDraft()">Descartar rascunho</button></div><p class="muted">Uma edição feita em outra janela exige revisão antes de substituir.</p></div>`
        : `<pre class="skill-content">${esc(item.content)}</pre>`}`;
    } else {
      detail = `<div class="empty">${onlyMine ? "Você ainda não criou Skills. Crie uma para começar." : "Nenhuma Skill do Hub preparada nesta máquina. A Etapa 0 documental funciona sem ela; prepare o bundle fixado apenas após revisão local."}</div>`;
    }
    view.innerHTML = `<div class="skills-shell">
      <header class="space-header"><div><a class="back-link" href="#/home">← Launcher</a><span class="eyebrow">CONHECIMENTO REUTILIZÁVEL</span><h1>Skills Workspace</h1><p>Skills especializam fluxos, mas não são obrigatórias para um Agent. Nenhum Agent é iniciado aqui.</p></div><a class="btn" href="#/skills/new">+ Criar Skill</a></header>
      <div class="skills-grid"><nav class="skills-nav" aria-label="Biblioteca de Skills">
        <a href="#/skills" class="${!creating && !onlyMine ? "active" : ""}">Biblioteca <span>${skills.length}</span></a>
        <a href="#/skills/mine" class="${onlyMine ? "active" : ""}">Minhas Skills <span>${userSkills.length}</span></a>
        <label for="skill-filter">Buscar na biblioteca</label><input id="skill-filter" type="text" oninput="filterSkillList()" placeholder="Filtrar por nome ou finalidade" />
        <div class="skill-list">${nav || "<p class='muted'>Nenhuma Skill materializada pelo Hub nesta máquina.</p>"}</div>
      </nav><section class="skills-detail">${detail}<p id="skill-status" role="status"></p></section>
      <aside class="skills-help"><span class="lia-monogram">L</span><span class="eyebrow">LIA · CONHECIMENTO</span><h3>Um método que você pode reutilizar.</h3>
        <p>Descreva quando usar, entradas necessárias, passos e como revisar o resultado. Uma Skill não conecta runtimes, tools ou MCP.</p>
        <a href="#/home">Voltar ao launcher →</a></aside></div></div>`;
    window.filterSkillList = () => {
      const term = document.getElementById("skill-filter").value.trim().toLocaleLowerCase();
      document.querySelectorAll("[data-skill-entry]").forEach(link => {
        link.hidden = !(link.dataset.search || link.textContent).toLocaleLowerCase().includes(term);
      });
    };
    const editor = creating || (mode === "edit" && item?.origin === "user")
      ? skillEditor(item, creating ? document.getElementById("skill-title") : null,
        document.getElementById("skill-content"), current) : null;
    const status = document.getElementById("skill-status");
    if (editor?.conflict) status.textContent = "A Skill mudou. Copie seu rascunho antes de descartá-lo para reabrir a versão salva.";
    window.createUserSkill = button => creating && editor.save(button, status);
    window.saveUserSkill = button => item && editor?.save(button, status);
    window.discardSkillDraft = () => editor?.discard();
    window.copySelectedSkill = button => item && writeSkill({
      current, key: item.id, body: {content: item.content}, button, status, copy: true,
    });
  } catch (e) { if (!current()) return; view.innerHTML = `<div class="banner danger">Erro ao carregar Skills: ${esc(e.message)}</div><a href="#/home">Voltar à Home</a>`; }
}

/* ----------------------- INTEGRIDADE DE DADOS ----------------------- */
async function renderRecovery() {
  const current = beginRender();
  try {
    const { issues, quarantine_count } = await api("GET", "/api/storage/health");
    if (!current()) return;
    const items = issues.length ? issues.map((issue, i) => `<div class="card">
      <h3>${esc(issue.name)} ${issue.project_id ? `(projeto ${esc(issue.project_id)})` : "(global)"}</h3>
      <p>${esc(issue.message)}</p>
      ${issue.code === "diverged" && issue.revision ? `
        <p>Estado no índice <b>${issue.target === "open" ? "ativo" : "arquivado"}</b>. O Studio salvará uma cópia do registro e da referência.</p>
        <label>Credencial do proprietário <input type="password" autocomplete="new-password" required /></label>
        <button class="accept-index-btn" data-i="${i}">Aceitar estado do índice</button>` : issue.code ? "" : `
      <p>Backup válido: <b>${issue.backup_available ? "disponível" : "não disponível"}</b>.</p>
      ${issue.backup_available ? `<button class="recover-btn" data-i="${i}">Restaurar backup</button>`
        : '<p class="muted">Não altere este arquivo pelo app; faça uma cópia e revise manualmente.</p>'}`}
    </div>`).join("") : '<div class="banner ok">Nenhum problema de integridade JSON/Markdown detectado.</div>';
    view.innerHTML = `<h1>Integridade dos dados</h1>
      <div class="banner warn">Para JSON, backups contêm a versão anterior e podem perder a última alteração; restauração exige confirmação. Markdown inválido, links simbólicos ou pasta ausente exigem revisão manual — não há restauração automática desses itens. Backups não substituem cópia externa.</div>
      ${quarantine_count ? `<p>Pastas em quarentena ou com exclusão pendente: ${esc(quarantine_count)}</p>` : ""}
      ${items}`;
    document.querySelectorAll("#view .accept-index-btn").forEach(button => {
      button.onclick = async () => {
        const issue = issues[Number(button.dataset.i)];
        const field = button.parentElement.querySelector('input[type="password"]');
        const headers = { Authorization: `Bearer ${field.value}` };
        field.value = "";
        if (!confirm(`Aceitar o estado ${issue.target === "open" ? "ativo" : "arquivado"} do índice para o projeto ${issue.project_id}?`)) return;
        button.disabled = true;
        try {
          await api("POST", "/api/storage/accept-index", {
            project_id: issue.project_id, revision: issue.revision, confirm: true,
          }, headers);
          if (current()) {
            toast("Estado do índice aceito. Backup e decisão registrados.");
            await renderRecovery();
          }
        } catch (e) {
          if (current()) toast("Recuperação falhou. " + e.message);
        } finally { button.disabled = false; }
      };
    });
    document.querySelectorAll("#view .recover-btn").forEach(button => {
      button.onclick = async () => {
        const issue = issues[Number(button.dataset.i)];
        if (!confirm(`Restaurar ${issue.name} a partir do backup? O arquivo danificado será preservado; alterações recentes podem ser perdidas.`)) return;
        try {
          await api("POST", "/api/storage/recover", {
            name: issue.name, project_id: issue.project_id, confirm: true,
          });
          if (!current()) return;
          toast("Backup restaurado. Revise os dados recuperados.");
          await renderRecovery();
        } catch (e) { if (current()) toast("Recuperação falhou: " + e.message); }
      };
    });
  } catch (e) { if (!current()) return; view.innerHTML = `<div class="banner danger">Não foi possível verificar dados: ${esc(e.message)}</div>`; }
}

/* ----------------------- PROJECT ----------------------- */
// Os IDs de estágio são do core; delivery é apresentado como Finalização só na UI.
const STAGE_LABELS = { preparation: "Preparação", mvp: "MVP jogável", production: "Produção", delivery: "Finalização" };
const STAGE_ORDER = Object.keys(STAGE_LABELS);
const GENERIC_STAGE_LABELS = {...STAGE_LABELS, mvp: "Primeira versão"};
function stageLabels(entry) { return isGame(entry) ? STAGE_LABELS : GENERIC_STAGE_LABELS; }

const SECTIONS = [
  ["overview", "Visão geral"],
  ["bootstrap", "Etapa 0"],
  ["decisions", "Decisões"],
  ["docs", "Documentos"],
  ["plan", "Plano"],
  ["gameplay-loop", "Loop do jogo"],
  ["handoff", "Handoff"],
  ["execute", "Execução"],
  ["agents", "Conversas e agentes"],
  ["conversa", "Conversa com agente"],
  ["godot", "Godot"],
  ["runs", "Histórico de execuções"],
  ["assets", "Assets"],
  ["qa", "QA / Playtest"],
  ["evidence", "Evidências"],
  ["release", "Release"],
  ["config", "Configuração"],
];

// As chaves dos painéis antigos guardam o inverso de details.open.
// Sem escolha explícita, a V2 mantém os dois painéis recolhidos.
const projectPanelOpen = new Map();
function wireProjectPanel(selector, key) {
  const panel = view.querySelector?.(selector);
  if (!panel) return;
  if (!projectPanelOpen.has(key)) {
    let open = false;
    try { open = localStorage.getItem(key) === "false"; }
    catch (_) { /* O armazenamento pode estar bloqueado. */ }
    projectPanelOpen.set(key, open);
  }
  panel.open = projectPanelOpen.get(key);
  panel.addEventListener("toggle", () => {
    // A restauração também pode enfileirar um toggle, inclusive após trocar de tela.
    if (!view.contains(panel) || panel.open === projectPanelOpen.get(key)) return;
    projectPanelOpen.set(key, panel.open);
    try { localStorage.setItem(key, String(!panel.open)); }
    catch (_) { /* A escolha continua válida nesta sessão. */ }
  });
}

async function projectAgentStatus(pid, includeRuns, current = () => true) {
  const base = `/api/projects/${encodeURIComponent(pid)}`;
  const config = await api("GET", `${base}/agent-runtime`).catch(() => null);
  if (typeof config?.enabled !== "boolean") return {status: "Não foi possível consultar o runtime de agente."};
  // Reaproveitar só os modelos declarados. Outra chamada ao runtime faria descoberta de CLIs.
  const agents = {enabled: config.enabled, models: Object.entries(config.agents || {})
    .map(([name, agent]) => [name, agent.model])};
  if (!config.enabled) return {agents, status: null};
  // A abertura genérica dispensa a consulta ao histórico de execuções.
  if (!includeRuns || !current()) return {agents, status: "Runtime de agente habilitado."};
  try {
    const {runs} = await api("GET", `${base}/agent-runs`);
    const count = runs.length;
    const active = runs.some(run => ["running", "cancellation_pending"].includes(run.status));
    return {agents, status: `${count} ${count === 1 ? "execução de agente" : "execuções de agente"}. ${active ? "Há execução ativa." : "Nenhuma execução ativa."}`};
  } catch (_) {
    return {agents, status: "Runtime de agente habilitado. Histórico de execuções indisponível."};
  }
}

async function renderProject(pid, section = "chat", visualStage, historySelection = []) {
  const current = beginRender();
  let data;
  try { data = await api("GET", `/api/projects/${pid}`); }
  catch (e) { if (!current()) return; view.innerHTML = `<div class="banner danger">Erro ao abrir projeto: ${esc(e.message)}</div><a class="btn" href="#/home">Voltar à Home</a> <a class="btn ghost" href="#/recovery">Verificar integridade</a>`; return; }
  if (!current()) return;
  const entry = data.entry;
  const gate = data.stage_gate;
  const game = isGame(entry);
  const labels = stageLabels(entry);
  const unified = window.LiaConversation && await window.LiaConversation.available();
  if (!current()) return;
  if (unified && section === "conversa") section = "chat";
  const areas = unified ? SECTIONS.filter(([name]) => name !== "conversa") : SECTIONS;
  const sections = game ? areas : areas
    .filter(([name]) => !["gameplay-loop", "godot"].includes(name))
    .map(([name, label]) => [name, name === "qa" ? "QA" : label]);
  const project = {...entry, id: pid, stage: gate.stage};
  setShellSpace("project", entry.name, project);
  // Salvar numa seção não descarta a fase visual que está no hash atual.
  const currentParts = location.hash.replace(/^#\//, "").split("/");
  if (!visualStage && currentParts[0] === "project" && currentParts[1] === pid && STAGE_ORDER.includes(currentParts[3])) {
    visualStage = currentParts[3];
  }
  const selectedStage = STAGE_ORDER.includes(visualStage) ? visualStage : gate.stage;
  const chat = section === "chat";
  if (!chat && section !== "stage" && !sections.some(([name]) => name === section)) section = "stage";
  const tools = `<details class="project-tools">
    <summary>Ferramentas do projeto${chat ? "" : " · " + esc(labels[selectedStage])}</summary>
    ${chat ? "" : renderStagePipeline(gate, pid, selectedStage, labels)}
    <div class="project-areas">
      ${chat ? `<a href="#/project/${esc(pid)}/stage/${selectedStage}">Fase atual</a>` : ""}
      ${sections.map(([name, label]) =>
      `<a href="#/project/${esc(pid)}/${name}/${selectedStage}"${section === name ? ' aria-current="page"' : ""}>${esc(label)}</a>`).join("")}
    </div>
  </details>`;
  // O Chat não monta o runtime nem restaura painéis de ferramentas abertos.
  if (chat) {
    view.innerHTML = `<header class="chat-bar">
      <h1 data-project-name="${esc(pid)}">${esc(entry.name)}</h1>
      <div id="lia-chat-open"></div><div id="v2-project-details"></div><div id="lia-chat-menu"></div>
    </header>
    <aside id="lia-chat-more" class="v2 chat-popover chat-menu" popover aria-label="Mais opções do projeto">
      <section class="chat-menu-group" aria-labelledby="lia-chat-group-accounts-title">
        <h2 class="chat-menu-heading" id="lia-chat-group-accounts-title">Conta e modelos</h2>
        <div id="lia-chat-options">${unified || entry.archived ? "" : localChatOptions()}</div>
      </section>
      <section class="chat-menu-group" aria-labelledby="lia-chat-group-project-title">
        <h2 class="chat-menu-heading" id="lia-chat-group-project-title">Projeto</h2>
        <div id="lia-chat-project-options"></div>
        ${tools}
      </section>
      <section class="chat-menu-group" aria-labelledby="lia-chat-group-conversation-title">
        <h2 class="chat-menu-heading" id="lia-chat-group-conversation-title">Conversa</h2>
        <div id="lia-chat-conversation-options"></div>
        <button class="v2 v2-button chat-menu-item" id="lia-chat-reload" type="button">Recarregar interface</button>
      </section>
    </aside>
    <div class="v2-scroll" id="lia-chat-scroll">
      <section class="chat-column" aria-label="Conversa do projeto">
        ${entry.archived ? `<p role="status">Projeto arquivado. Reabra o projeto para conversar.</p>
          <button type="button" id="reopen-project">Reabrir projeto</button>` : unified
            ? '<div id="project-conversation" class="v2"></div>' : chatMarkup()}
      </section>
    </div>
    ${entry.archived ? "" : `<section class="v2-composer" aria-label="Mensagem do projeto">${chatInput()}</section>`}`;
    if (window.LiaV2ProjectDialog) {
      const more = LiaV2.iconButton("more", "Mais");
      more.popoverTargetElement = document.getElementById("lia-chat-more");
      document.getElementById("lia-chat-menu").append(more);
      document.getElementById("lia-chat-reload").onclick = async () => {
        if (await LiaV2.confirm("Recarregar a interface?", "Recarregar", "Rascunhos não salvos serão perdidos.")) location.reload();
      };
      if (unified) {
        const open = LiaV2.iconButton("project", "Abrir pasta");
        open.onclick = async () => {
          try { await api("POST", "/api/conversation/projects", {action: "reveal", project_id: pid, folder: "source"}); }
          catch (error) { toast(error.message); }
        };
        document.getElementById("lia-chat-open").append(open);
      }
      const snapshot = {engine: data.engine, policy: data.runtime_policy, chat: true};
      document.getElementById("v2-project-details").append(window.LiaV2ProjectDialog.trigger(project, snapshot));
    }
    if (entry.archived) {
      const reopen = document.getElementById("reopen-project");
      reopen.addEventListener("click", () => archiveProject(pid, true, reopen, true));
    } else if (unified) {
      const state = projectChat(pid);
      mountedChat = {state};
      window.LiaConversation.mount(pid, state);
    } else wireChat(pid, true);
    return;
  }

  const compatibility = location.search === "?classic=1";
  // Só as ferramentas de agente descobrem CLIs. O painel consulta o histórico
  // sem alterar as execuções, inclusive no modo clássico.
  const deferAgents = !["agents", "conversa"].includes(section);
  const {status: agentStatus, agents} = deferAgents
    ? {status: null}
    : await projectAgentStatus(pid, section === "agents" && game, current);
  if (!current()) return;
  let content = "";
  if (section === "stage") content = renderStageContext(selectedStage, data);
  else if (section === "overview") content = await projectOverview(pid, data);
  else if (section === "bootstrap") content = await projectBootstrap(pid, data);
  else if (section === "docs") content = await projectDocs(pid, data);
  else if (section === "decisions") content = projectDecisions(pid, data);
  else if (section === "plan") content = await projectPlan(pid, data);
  else if (section === "gameplay-loop") content = await projectGameplayLoop(pid, data);
  else if (section === "handoff") content = await projectHandoff(pid, data);
  else if (section === "execute") content = projectExecute(pid, data, selectedStage);
  else if (section === "agents") content = `<h2>Conversas e agentes</h2>
    <div id="agent-panel"><p role="status">Carregando Agent Runtime…</p></div>`;
  else if (section === "conversa") content = `<h2>Conversa com agente</h2>
    <p>O envio inicia uma execução e pode criar um módulo e uma tarefa no plano.</p>
    <div id="conversation-panel"></div>`;
  else if (section === "godot") content = await projectGodot(pid, data, selectedStage);
  else if (section === "runs") content = await projectRunHistory(pid, data, selectedStage, historySelection);
  else if (section === "qa") {
    if (game) {
      try { data.slice_review = await api("GET", `/api/projects/${pid}/vertical-slice`); }
      catch (e) { data.slice_error = e.message; }
    }
    content = projectQa(pid, data);
  }
  else if (section === "assets") content = await projectAssets(pid, data);
  else if (section === "evidence") content = await projectEvidence(pid, data);
  else if (section === "release") content = await projectRelease(pid, data);
  else if (section === "config") content = await projectConfig(pid, data, selectedStage);

  if (!current()) return;
  const recent = data.recent_sessions || [];
  // Só o modo de compatibilidade mantém a conversa embutida nas ferramentas.
  const localChat = compatibility && !entry.archived &&
    !["conversa", "agents", "execute"].includes(section);
  const support = `<details class="project-support">
    <summary>Acompanhamento${localChat ? " e conversa local" : ""}</summary>
    <div class="panel-body">
      <p>Contexto: ${esc(labels[selectedStage])} · ${gate.blockers.length ? `${gate.blockers.length} pendência(s) no gate. Confira a Visão geral.` : "Nenhum bloqueio no gate atual. A decisão de avançar ainda é sua."}</p>
      <p>${agentStatus === null
        ? (recent.length ? `${recent.length} Session(s) recente(s). A simulação não valida o resultado.` : "Ainda não há Sessions neste projeto.")
        : agentStatus}</p>
      <p>Use as ferramentas do projeto para consultar o histórico, delegar tarefas e registrar verificações em QA.</p>
      ${localChat ? chatMarkup({inlineInput: true}) : ""}
    </div></details>`;
  view.innerHTML = `<div class="project-shell">
    <a class="quick-link" href="${projectChatLink(pid)}">Voltar ao Chat</a>
    <header class="project-heading">
      <div><span class="eyebrow">${esc(projectType(entry).name)} · ${esc(labels[gate.stage])}</span>
        <p>${pill(entry.status)} · ${esc(stateLabel(data.health))} · ${esc(entry.next_step || "Trabalhe na sua fase atual.")}</p></div>
      <div id="v2-project-details"></div>
    </header>
    ${tools}
    <section class="workspace-canvas" aria-label="${esc(sections.find(([name]) => name === section)?.[1] || labels[selectedStage])}">${content}</section>
    ${support}
  </div>`;
  wireProjectPanel(".project-tools", "lia-ui-left-collapsed");
  wireProjectPanel(".project-support", "lia-ui-right-collapsed");
  if (window.LiaV2ProjectDialog) {
    const snapshot = {agents, deferAgents, engine: data.engine, policy: data.runtime_policy};
    document.getElementById("v2-project-details").append(window.LiaV2ProjectDialog.trigger(project, snapshot));
  }
  if (section === "bootstrap" && document.getElementById("bootstrap-fields")) {
    bootstrapProject = pid;
    for (const [id, value] of bootstrapDrafts.get(pid) || []) {
      const field = document.getElementById(id);
      if (field) field.value = value;
    }
  }
  if (section === "docs") wireDocs(pid);
  if (section === "decisions") wireDecisions(pid, data);
  if (section === "plan") wirePlan(pid, data.modules);
  if (section === "gameplay-loop") wireGameplayLoop(pid, data);
  if (section === "handoff") wireHandoff(pid, data.modules, data.resume?.handoff, current);
  if (section === "execute") wireExecute(pid, data.modules);
  if (section === "agents" && window.mountAgentPanel) {
    window.mountAgentPanel(pid, [...historyTaskLabels(data.modules || [])], Boolean(entry.archived), selectedStage, game);
  }
  if (section === "conversa" && window.mountConversation) window.mountConversation(pid, Boolean(entry.archived));
  if (section === "godot") wireGodot(pid, selectedStage, current);
  if (section === "runs") wireRunHistory(pid, selectedStage, historySelection, current);
  if (section === "qa") wireQa(pid, data.slice_review);
  if (section === "assets") wireAssets(pid, data);
  if (section === "evidence") wireEvidence(pid);
  if (section === "release") wireRelease(pid, data.release);
  if (section === "config" && game) wireConfig(pid, data, selectedStage);
  if (localChat) wireChat(pid);
}

// Só em memória nesta aba. A discussão não usa o contrato de execução de /conversa.
const projectChats = new Map();
let mountedChat;
function projectChat(pid) {
  if (!projectChats.has(pid)) projectChats.set(pid, {draft: "", turns: [], busy: false});
  return projectChats.get(pid);
}

function chatInput() {
  return `<label for="lia-chat-prompt">Mensagem</label>
    <textarea id="lia-chat-prompt" aria-keyshortcuts="Alt+M" title="Mensagem (Alt+M) · Enter para enviar · Shift+Enter para uma nova linha" rows="1" aria-describedby="lia-chat-status" aria-description="Alt+M para ir à mensagem. Enter envia. Shift+Enter cria uma linha." autocomplete="off" placeholder="Escreva uma mensagem sem incluir segredos."></textarea>
    <button type="button" id="lia-chat-send" disabled>Enviar após confirmação</button>`;
}

function localChatOptions() {
  return `<p class="muted">A conversa e os rascunhos ficam nesta aba até fechar ou recarregar.</p>
    <details>
      <summary>Escolher modelo do serviço local</summary>
      <p>Apenas a mensagem atual é enviada. O modelo pode usar nuvem e gerar custos.</p>
      <button type="button" class="ghost small" id="lia-chat-probe">Buscar modelos disponíveis</button>
      <label for="lia-chat-model">Modelo</label>
      <select id="lia-chat-model"><option value="">Consulte a lista primeiro</option></select>
    </details>`;
}

function chatMarkup({inlineInput = false} = {}) {
  return `<div class="lia-chat">
    <div id="lia-chat-log" class="chat-answer" role="log" aria-label="Mensagens do projeto"></div>
    ${inlineInput ? localChatOptions() : ""}
    <p id="lia-chat-status" class="muted" role="status"></p>
    ${inlineInput ? chatInput() : ""}
  </div>`;
}

function wireChat(pid, focusMessage = false) {
  const probe = document.getElementById("lia-chat-probe");
  if (!probe) return;
  const state = projectChat(pid);
  const select = document.getElementById("lia-chat-model");
  const prompt = document.getElementById("lia-chat-prompt");
  const send = document.getElementById("lia-chat-send");
  const status = document.getElementById("lia-chat-status");
  const log = document.getElementById("lia-chat-log");
  const scroll = document.getElementById("lia-chat-scroll") || log;
  const limit = "Escreva uma mensagem de até 2.000 caracteres.";
  let probing = false, shown = 0;
  const offline = document.getElementById("lia-chat-more")
    ? "Conversa com contas indisponível aqui. Abra o Studio pela janela do aplicativo ou escolha um modelo local em Mais."
    : "Envio indisponível até você escolher um modelo local.";
  function controls() {
    const tooLong = [...state.draft].length > 2000;
    send.disabled = state.busy || !select.value || !state.draft.trim() || tooLong;
    if (tooLong) status.textContent = limit;
    else if (status.textContent === limit) status.textContent = "";
    select.disabled = state.busy;
    probe.disabled = state.busy || probing;
  }
  function refresh() {
    const follow = scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 1;
    let reply;
    if (prompt.value !== state.draft) prompt.value = state.draft;
    if (window.LiaConversation?.message) {
      while (shown < state.turns.length) {
        const turn = state.turns[shown++];
        const split = turn.indexOf("\n");
        const author = turn.slice(0, split);
        const block = window.LiaConversation.message(turn.slice(split + 1), author === "Você", shown === 1);
        if (author !== "Você") reply = block;
        log.append(Object.assign(document.createElement("strong"), {textContent: author}), block);
      }
    } else log.textContent = state.turns.join("\n\n");
    status.textContent = state.busy ? "Aguardando resposta…" :
      [state.notice, !select.value && offline].filter(Boolean).join(" ");
    if (follow && state.turns.length) {
      let target = scroll.scrollHeight - scroll.clientHeight;
      if (reply) {
        const offset = reply.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
        target = Math.min(target, scroll.scrollTop + Math.max(0, offset));
      }
      scroll.scrollTop = Math.max(0, target);
    }
    controls();
  }
  mountedChat = {state, refresh};
  if (focusMessage) prompt.focus({preventScroll: true});
  refresh();
  prompt.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat && !send.disabled) send.click();
  });
  prompt.addEventListener("input", () => {
    state.draft = prompt.value;
    controls();
  });
  select.addEventListener("change", () => {
    status.textContent = select.value ? "Modelo selecionado: " + select.value : offline;
    controls();
  });
  probe.addEventListener("click", async () => {
    if (state.busy || probe.disabled || mountedChat?.refresh !== refresh) return;
    probing = true;
    select.replaceChildren();
    select.add(new Option("Selecione um modelo", ""));
    controls();
    status.textContent = "Consultando o serviço local…";
    try {
      const result = await api("POST", "/api/providers/local-model/probe", {confirm: true});
      (result.models || []).forEach(model => select.add(new Option(model, model)));
      status.textContent = result.models?.length ? result.message : offline;
    } catch (e) { status.textContent = "Serviço local indisponível. " + e.message; }
    finally { probing = false; controls(); }
  });
  send.addEventListener("click", async () => {
    const model = select.value;
    const message = state.draft;
    if (state.busy || !model || !message.trim() || [...message].length > 2000 || mountedChat?.refresh !== refresh) return;
    if (!await LiaV2.confirm("Enviar ao modelo local?", "Enviar mensagem",
      `Enviar apenas esta mensagem ao modelo “${model}”? Pode usar nuvem e gerar custos. Nenhuma tarefa será executada.`)) return;
    if (state.busy || mountedChat?.refresh !== refresh || state.draft !== message || select.value !== model) return;
    state.busy = true;
    state.draft = "";
    prompt.focus({preventScroll: true});
    state.turns.push("Você\n" + message);
    refresh();
    try {
      const result = await api("POST", "/api/providers/local-model/chat", {model, prompt: message, confirm: true});
      state.turns.push(model + "\n" + result.answer);
      state.notice = result.warning;
    } catch (e) {
      state.notice = "Resposta indisponível. " + e.message;
      if (!state.draft) state.draft = message;
    } finally {
      state.busy = false;
      // A resposta pode chegar em outro projeto ou numa nova montagem do mesmo Chat.
      if (mountedChat?.state === state) mountedChat.refresh();
    }
  });
}

/* A fase selecionada é navegação de leitura; o estágio salvo só muda no gate. */
function renderStagePipeline(gate, pid, selected = gate.stage, labels = STAGE_LABELS) {
  const stageIndex = STAGE_ORDER.indexOf(gate.stage);
  const pipeline = STAGE_ORDER.map((stage, index) => {
    const cls = `stage-step ${index === stageIndex ? "current" : index < stageIndex ? "completed" : "future"} ${stage === selected ? "selected" : ""}`;
    const label = `<span class="stage-number">0${index+1}</span><span>${esc(labels[stage])}</span>${stage === gate.stage ? '<small>ETAPA ATUAL</small>' : ""}`;
    const attr = index === stageIndex ? 'aria-current="step"' : '';
    return pid ? `<a href="#/project/${esc(pid)}/stage/${stage}" class="${cls}" ${attr}>${label}</a>`
      : `<span class="${cls}" ${attr}>${label}</span>`;
  }).join("");
  return `<nav class="stage-pipeline" aria-label="Pipeline do projeto">${pipeline}</nav>`;
}

function genericStage(stage, labels) {
  const cards = {
    bootstrap: ["Etapa 0", "Defina o objetivo e prepare os documentos iniciais."],
    docs: ["Documentos", "Revise o brief, o escopo e as referências."],
    decisions: ["Decisões", "Separe escolhas confirmadas e questões em aberto."],
    plan: ["Plano", "Organize módulos, tarefas e critérios de aceite."],
    execute: ["Execução", "Revise a proposta antes de simular uma tarefa."],
    qa: ["QA", "Registre critérios e resultados das verificações."],
    evidence: ["Evidências", "Vincule arquivos e confira sua integridade."],
    release: ["Entrega", "Prepare notas e revise a lista de entrega."],
    handoff: ["Handoff", "Confira o histórico e os próximos passos."],
  };
  const [question, intro, areas] = {
    preparation: ["Qual é o objetivo do projeto?", "Defina o que pretende entregar e para quem.", ["bootstrap", "docs", "decisions", "plan"]],
    mvp: ["Como validar a primeira versão?", "Teste o primeiro recorte com critérios claros.", ["plan", "execute", "qa", "evidence"]],
    production: ["O que falta produzir?", "Acompanhe as tarefas e revise os resultados.", ["plan", "execute", "docs", "qa"]],
    delivery: ["Tudo pronto para entregar?", "Confira evidências e pendências antes de compartilhar.", ["qa", "evidence", "release", "handoff"]],
  }[stage];
  return {kicker: labels[stage], question, intro, cards: areas.map(area => cards[area])};
}

function renderStageContext(stage, data) {
  const game = isGame(data.entry);
  const labels = stageLabels(data.entry);
  const details = game ? {
    preparation: { kicker: "01 / PREPARAÇÃO", question: "O que vamos construir?",
      intro: "Comece pela ideia, esclareça decisões e transforme a visão em um plano. Nada é implementado sem sua direção.",
      cards: [["Etapa 0", "Definir a ideia e gerar Brief, GDD e Escopo."],
              ["Documentos", "Revise GDD, direção visual, sistemas e mecânicas nos documentos existentes."],
              ["Decisões", "Marque o que é confirmado, proposto ou ainda está em aberto."],
              ["Loop do jogo", "Escreva a sensação desejada e uma pergunta para prototipar, sem declarar gameplay validado."],
              ["Plano", "Organize módulos, tarefas, asset plan e produção sem executar código."]]},
    mvp: { kicker: "02 / MVP JOGÁVEL", question: "O núcleo funciona?",
      intro: "Valide mecânicas e core loop com protótipos, UI básica e assets provisórios antes de investir em polish.",
      cards: [["Mecânicas e tarefas", "Planeje o greybox e seus critérios de aceite."],
              ["Execução supervisionada", "Leia a proposta e simule a execução da tarefa."],
              ["QA / Playtest", "Relate testes e feedback manual, separados de validação automática."],
              ["Evidências", "Vincule arquivos existentes; integridade não prova gameplay."]]},
    production: { kicker: "03 / PRODUÇÃO", question: "Como evoluir sem perder o rumo?",
      intro: "Desenvolva sistemas e conteúdo em ciclos. Assets definitivos, game feel, UX e balance vêm depois do núcleo validado.",
      cards: [["Sistemas e assets", "Registre origem e integridade dos arquivos locais antes de integrar na engine."],
              ["Implementação", "Revise a prévia e simule a execução da tarefa."],
              ["Documentação", "Acompanhe revisões de GDD e escopo."],
              ["Playtest contínuo", "Documente decisões sobre o loop, depois registre QA com evidência separada."]]},
    delivery: { kicker: "04 / FINALIZAÇÃO", question: "O que precisa ser revisto antes de entregar?",
      intro: "Reúna QA, polish, performance e preparação de release. Build, execução e publicação ainda não são automáticas.",
      cards: [["QA final", "Registre verificações e playtest, sem alegar teste executado pelo Studio."],
              ["Evidências", "Confira a integridade dos arquivos registrados."],
              ["Release", "Créditos, checklist e notas: preparação documental, sem build."],
              ["Entrega / Handoff", "Revise histórico e próximos passos antes de compartilhar."]]},
  }[stage] : genericStage(stage, labels);
  const count = (data.modules || []).reduce((total, module) => total + (module.tasks || []).length, 0);
  const otherStage = stage !== data.stage_gate.stage;
  return `<div class="stage-landing"><span class="eyebrow">${details.kicker}</span><h1>${details.question}</h1><p class="stage-intro">${details.intro}</p>
    ${otherStage ? `<div class="banner info">Você está explorando ${esc(labels[stage])}. O estágio salvo continua <b>${esc(labels[data.stage_gate.stage])}</b>; selecionar a fase não aprova nem avança o projeto.</div>` : ""}
    <div class="phase-summary"><span><b>${(data.docs || []).length}</b> documentos</span><span><b>${count}</b> tarefas planejadas</span><span><b>${(data.qa || []).length}</b> registros QA</span></div>
    <dl class="phase-guide">${details.cards.map(([title, description]) =>
      `<div><dt>${esc(title)}</dt><dd>${esc(description)}</dd></div>`).join("")}</dl>
    <div class="iteration-strip"><span class="eyebrow">DESENVOLVIMENTO É UM CICLO</span><p>${game ? "Implementar → Build → Playtest" : "Planejar → Criar → Validar"} → Feedback → Ajustar ↺</p>
      <small>Consultar a fase não inicia execuções. QA e evidências manuais continuam disponíveis.</small></div>
  </div>`;
}

function projectOverview(pid, data) {
  const labels = stageLabels(data.entry);
  const r = data.resume || {};
  const loop = r.gameplay_loop || {};
  const gate = data.stage_gate;
  const blockers = gate.blockers.length
    ? `<ul class="clean">${gate.blockers.map(b => `<li>${esc(b.message)}</li>`).join("")}</ul>`
    : "";
  const approval = gate.status === "ready"
    ? `<label for="stage-note">Motivo da aprovação do Dev</label>
       <input id="stage-note" type="text" placeholder="Por que esta etapa pode avançar?" />
       <button onclick="advanceStage('${esc(pid)}','${esc(gate.next_stage)}'${isGame(data.entry) ? "" : ", false"})">Revisar e aprovar avanço para ${esc(labels[gate.next_stage] || gate.next_stage_label)}</button>`
    : gate.status === "complete" ? `<p class="muted">Última etapa. Publicação externa nunca é automática.</p>`
      : `<p class="muted">Gate bloqueado: resolva as pendências acima. Simulações não contam como implementação.</p>`;
  const history = gate.history.length
    ? `<h3>Decisões de avanço</h3><ul class="clean">${gate.history.map(h =>
        `<li>${esc(labels[h.from])} → ${esc(labels[h.to])}: ${esc(h.note)} <span class="muted">(${esc(h.at)})</span></li>`
      ).join("")}</ul>` : "";
  const conflicts = data.conflicts || [];
  const depRows = Object.entries(data.module_blockers||{}).flatMap(([id, items]) =>
    items.filter(b=>b.code === "DEPENDENCY_NOT_READY" || b.code === "DEPENDENCY_INVALID")
      .map(b=>`<li>${esc(id)}: ${esc(b.message)}</li>`));
  const dependencyBanner = depRows.length ? `<div class="banner warn"><b>Dependências de módulos:</b><ul class="clean">${depRows.join("")}</ul></div>` : "";
  const conflictBanner = conflicts.length
    ? `<div class="banner danger"><b>Conflito detectado:</b> há decisão confirmada em desacordo com suposição/em-aberto. O produto NÃO escolheu silenciosamente — revise na aba <a href="#/project/${esc(pid)}/decisions">Decisões</a>.</div>`
    : "";
  return `
    <h1>Visão geral</h1>
    <div class="card"><h2>Gate: ${esc(labels[gate.stage])} → ${esc(labels[gate.next_stage] || "fim")}</h2>
      <p>Estado: ${pill(gate.status)} · saúde: ${esc(stateLabel(data.health))}. O avanço precisa de aprovação explícita do Dev.</p>
      ${blockers}${approval}${history}</div>
    ${conflictBanner}${dependencyBanner}
    <div class="banner info"><b>Próximo passo:</b> ${esc(data.entry.next_step || "—")}</div>
    <div class="card"><h3>Resumo ativo</h3><p>${esc(r.summary || "—")}</p>
      <p class="muted">Atividade atual: ${esc(r.phase || "?")}</p>
      <p>Handoff: ${r.handoff && r.handoff.exists ? r.handoff.stale === true ? "desatualizado — revise antes de usar" : r.handoff.stale === false ? "gerado e sem mudanças detectadas nas fontes" : "manual; atualidade não verificada" : "não gerado"}. <a href="#/project/${esc(pid)}/handoff">Abrir Handoff</a></p>
      ${isGame(data.entry) ? `<p>Loop do jogo: ${loop.error ? esc(loop.error) : loop.hypothesis_present ? `hipótese registrada · ${esc(loop.observations_total)} relato(s) manual(is) · ${esc(loop.stale_reports)} desatualizado(s)` : "hipótese ainda não registrada"}. <a href="#/project/${esc(pid)}/gameplay-loop">Abrir hipótese e relatos</a>. Não é QA verificado.</p>` : ""}</div>
    <h2>Tarefas abertas (${ (r.open_tasks||[]).length })</h2>
    ${ (r.open_tasks||[]).length ? `<ul class="clean">${r.open_tasks.map(t=>`<li>${pill(t.status)} ${esc(t.name)}</li>`).join("")}</ul>` : `<div class="empty">Nenhuma tarefa aberta.</div>` }
    <h2>Decisões em aberto/suposição (${ (r.pending_decisions||[]).length })</h2>
    ${ (r.pending_decisions||[]).length ? `<ul class="clean">${r.pending_decisions.map(d=>`<li>${pill(d.label)} <b>${esc(d.topic)}</b>: ${esc(d.value)}</li>`).join("")}</ul>` : `<div class="empty">Nenhuma.</div>` }
    <h2>Journal (cauda)</h2>
    <pre class="card" style="white-space:pre-wrap">${esc(r.journal_tail || "vazio")}</pre>
  `;
}

async function advanceStage(pid, target, game = true) {
  const note = document.getElementById("stage-note").value.trim();
  if (!note) return toast("O motivo da aprovação é obrigatório.");
  if (!confirm(`Avançar para ${(game ? STAGE_LABELS : GENERIC_STAGE_LABELS)[target]}? Confirme apenas após revisar os documentos e critérios do gate.`)) return;
  try {
    await api("POST", `/api/projects/${pid}/stage`, { target, approved: true, note });
    toast("Etapa aprovada e registrada.");
    location.hash = `#/project/${pid}/overview/${target}`;
    await renderProject(pid, "overview", target);
  } catch (e) { toast("Gate bloqueado: " + e.message); }
}

/* ----- bootstrap ----- */
const bootstrapNotice = "Documentos gerados. As edições posteriores ficaram no rascunho desta sessão. Copie as alterações para Documentos.";
function projectBootstrap(pid, data) {
  const game = isGame(data.entry);
  const title = game ? "preparação do jogo" : "preparação do projeto";
  const briefMode = data.entry?.start_route === "brief";
  const hasBrief = data.docs.includes("PROJECT_BRIEF.md");
  if (hasBrief && !bootstrapDrafts.has(pid)) {
    return `<h1>Etapa 0 — ${title}</h1>
      <div class="banner ok">Etapa 0 já iniciada. Os documentos foram gerados (veja em <b>Documentos</b>). Você pode editá-los livremente.</div>
      ${briefMode ? `<div class="banner warn">O EXECUTION_BRIEF.md é um snapshot de revisão, não uma fonte paralela de decisões. Se os documentos mudaram, revise o brief antes de copiá-lo. Nenhum agente foi acionado.</div>` : ""}
      <div class="card"><h3>Próximo</h3><p>Vá para <b>Plano</b> para transformar os documentos aprovados em módulos/tarefas.</p>
      ${game ? `<a class="btn" href="#/project/${esc(pid)}/gameplay-loop">Formular hipótese do loop →</a>` : ""} <a class="btn ghost" href="#/project/${esc(pid)}/plan">Ir para Plano →</a>
      ${briefMode ? `<a class="btn ghost" href="#/project/${esc(pid)}/docs">Revisar brief de execução →</a>` : ""}</div>`;
  }
  return `<h1>Etapa 0 — ${briefMode ? "instruções para quem vai executar" : title}</h1>
    <div class="banner info">${briefMode ? "Rota breve: organize a ideia e a autonomia delegada em um texto revisável. Também criamos os documentos normais da Etapa 0; nenhum agente é acionado aqui." : "Conversa guiada. Não exigimos vocabulário técnico e não reduzimos sua ambição. Campos não preenchidos viram <b>[em aberto]</b>. Nenhum código é escrito aqui."}</div>
    <div class="card" id="bootstrap-fields">
      <label for="b-idea">Ideia em uma frase *</label><input id="b-idea" type="text" placeholder="${game ? "Ex.: um jogo calmo onde você cultiva ilhas flutuantes" : "Ex.: organizar um acervo de referências"}" />
      <label for="b-origin">Origem da ideia</label><input id="b-origin" type="text" placeholder="O que inspirou o projeto?" />
      <label for="b-exp">${game ? "Experiência pretendida (como o jogador deve se sentir)" : "Resultado esperado para o público"}</label><input id="b-exp" type="text" placeholder="${game ? "Ex.: paz, curiosidade" : "Ex.: encontrar referências rapidamente"}" />
      <div class="row">
        <div><label for="b-aud">Público</label><input id="b-aud" type="text" placeholder="${game ? "Ex.: casuais, 12+" : "Ex.: equipe de pesquisa"}" /></div>
        <div><label for="b-plat">Plataforma</label><input id="b-plat" type="text" placeholder="Ex.: PC (Windows)" /></div>
      </div>
      <label for="b-pillars">Pilares do projeto (um por linha)</label><textarea id="b-pillars" style="min-height:90px" placeholder="${game ? "Exploração calma\nMistérios leves" : "Organização\nAcessibilidade"}"></textarea>
      <label for="b-rest">Restrições conhecidas</label><input id="b-rest" type="text" placeholder="Ex.: time de 1 pessoa" />
      <label for="b-ref">Referências (opcional — uma por linha: nome | origem | uso)</label><textarea id="b-ref" style="min-height:70px" placeholder="Nome da referência | fonte | inspiração"></textarea>
      <label for="b-vs">${game ? "Vertical slice sugerida" : "Primeiro recorte sugerido"} (opcional)</label><input id="b-vs" type="text" placeholder="${game ? "Demo: uma ilha, colher, um mistério" : "Ex.: catálogo com busca por tema"}" />
      ${game ? `<label for="b-eng">Engine/perfil (opcional — núcleo é agnóstico)</label><input id="b-eng" type="text" placeholder="deixe em branco" />` : ""}
      ${briefMode ? `<hr /><h2>Contrato para quem vai executar depois</h2>
        <p class="muted">Informe apenas o que você decidiu. Linhas vazias não se tornam decisões delegadas.</p>
        <label for="b-delivery">Entrega pretendida *</label><input id="b-delivery" type="text" maxlength="200" placeholder="Ex.: protótipo para avaliação" />
        <label for="b-req">Requisitos obrigatórios (um por linha)</label><textarea id="b-req" class="short-text" placeholder="Ex.: funcionar sem conexão"></textarea>
        <label for="b-examples">Exemplos não obrigatórios (um por linha)</label><textarea id="b-examples" class="short-text" placeholder="Ex.: uma tela de boas-vindas"></textarea>
        <label for="b-delegated">Escolhas que você delega (um por linha)</label><textarea id="b-delegated" class="short-text" placeholder="Ex.: escolher o formato do relatório"></textarea>
        <p class="muted">Um campo em branco permanece pendente. O brief não autoriza instalação, gastos, cópia de imagens ou execução de agente.</p>` : ""}
      <div id="b-submit" class="row" style="margin-top:12px">${hasBrief ? bootstrapNotice : `<button onclick="runBootstrap('${esc(pid)}', '${briefMode ? "brief" : "guided"}')">${briefMode ? "Gerar documentos e brief revisável" : "Gerar documentos da Etapa 0"}</button>`}</div>
    </div>`;
}
const preparing = new Set();
async function runBootstrap(pid, route = "guided") {
  if (preparing.has(pid)) return;
  const hash = location.hash;
  const input = document.getElementById("b-idea");
  const refs = document.getElementById("b-ref").value.split("\n").map(l => {
    const p = l.split("|").map(s => s.trim());
    return p[0] ? { name: p[0], origin: p[1] || "", use: p[2] || "" } : null;
  }).filter(Boolean);
  const answers = {
    idea: document.getElementById("b-idea").value,
    origin: document.getElementById("b-origin").value,
    experience: document.getElementById("b-exp").value,
    audience: document.getElementById("b-aud").value,
    platform: document.getElementById("b-plat").value,
    pillars: document.getElementById("b-pillars").value.split("\n").map(s => s.trim()).filter(Boolean),
    restrictions: document.getElementById("b-rest").value,
    references: refs,
    vertical_slice: document.getElementById("b-vs").value,
    engine: document.getElementById("b-eng")?.value,
  };
  if (!answers.idea.trim()) return toast("Descreva a ideia em uma frase.");
  if (route === "brief") {
    const lines = id => document.getElementById(id).value.split("\n").map(s => s.trim()).filter(Boolean);
    answers.delivery = document.getElementById("b-delivery").value;
    answers.requirements = lines("b-req");
    answers.examples = lines("b-examples");
    answers.delegated = lines("b-delegated");
    if (!answers.delivery.trim()) return toast("Informe a entrega pretendida.");
  }
  // Comparar os valores brutos, inclusive linhas e espaços normalizados em answers.
  const submitted = bootstrapFields();
  preparing.add(pid);
  try {
    await api("POST", `/api/projects/${pid}/bootstrap`, { answers });
    const sameForm = input === document.getElementById("b-idea");
    const mounted = sameForm || bootstrapProject === pid;
    const current = mounted ? bootstrapFields() : bootstrapDrafts.get(pid);
    const changed = JSON.stringify(current) !== JSON.stringify(submitted);
    if (changed && current) bootstrapDrafts.set(pid, current);
    else bootstrapDrafts.delete(pid);
    if (!mounted) return;
    if (changed || !sameForm || hash !== location.hash) {
      const notice = changed ? bootstrapNotice : "Documentos gerados. Revise em Documentos.";
      document.getElementById("b-submit").textContent = notice;
      if (!changed) bootstrapProject = undefined;
      toast(notice);
      return;
    }
    bootstrapProject = undefined;
    toast("Documentos gerados.");
    location.hash = `#/project/${pid}/docs`;
  } catch (e) { toast("Erro: " + e.message); }
  finally { preparing.delete(pid); }
}

/* ----- decisions ----- */
function projectDecisions(pid, data) {
  const entries = data.decisions || [];
  const conflicts = data.conflicts || [];
  return `<h1>Decisões do projeto</h1>
    <div class="banner info">Registre o que foi decidido pelo Dev; “confirmado” não é inferido pelo Studio. O JSON é a fonte estruturada e DECISIONS.md é regenerado ao salvar aqui. Edições manuais desse Markdown podem ser substituídas: revise antes.</div>
    ${data.decisions_projection_modified ? `<div class="banner warn">DECISIONS.md difere do registro estruturado. Revise o documento antes de confirmar uma substituição aqui.</div>` : ""}
    ${conflicts.length ? `<div class="banner danger"><b>Conflitos a revisar:</b><ul class="clean">${conflicts.map(c =>
      `<li>${esc(c.topic)}: ${esc(c.confirmed.value)} (confirmado) × ${esc(c.conflicting.value)} (${esc(c.conflicting.label)})</li>`).join("")}</ul></div>` : ""}
    <div class="card"><h2>Registro (${entries.length})</h2>
      ${entries.length ? `<ul class="clean">${entries.map((d, i) => `<li>${i + 1}. ${pill(d.label)} <b>${esc(d.topic)}</b>: ${esc(d.value)} ${d.note ? `— ${esc(d.note)}` : ""}</li>`).join("")}</ul>` : "<p>Nenhuma decisão registrada.</p>"}</div>
    <div class="card"><h2>Adicionar ou revisar</h2>
      <label for="dec-select">Registro existente (ou nova decisão)</label>
      <select id="dec-select"><option value="">Nova decisão</option>${entries.map((d, i) =>
        `<option value="${i}">${i + 1}. ${esc(d.topic)} — ${esc(d.label)}</option>`).join("")}</select>
      <label for="dec-topic">Assunto *</label><input id="dec-topic" type="text" />
      <label for="dec-label">Rótulo — escolhido pelo Dev</label>
      <select id="dec-label">${["em aberto", "suposição", "proposto", "confirmado"].map(label =>
        `<option value="${label}">${label}</option>`).join("")}</select>
      <label for="dec-value">Valor</label><textarea id="dec-value"></textarea>
      <label for="dec-note">Nota / motivo da revisão</label><textarea id="dec-note"></textarea>
      <div class="row"><button onclick="saveDecision('${esc(pid)}')">Salvar decisão</button></div>
      <p class="muted">Se outra janela alterou o registro, recarregue antes de editar. A resolução de conflito é uma decisão humana.</p></div>`;
}
function wireDecisions(pid, data) {
  const entries = data.decisions || [];
  const byId = id => document.getElementById(id);
  byId("dec-select").onchange = () => {
    const index = byId("dec-select").value;
    const selected = index === "" ? null : entries[Number(index)];
    byId("dec-topic").value = selected?.topic || "";
    byId("dec-label").value = selected?.label || "em aberto";
    byId("dec-value").value = selected?.value || "";
    byId("dec-note").value = selected?.note || "";
  };
  window.saveDecision = async function () {
    const index = byId("dec-select").value;
    const topic = byId("dec-topic").value.trim();
    if (!topic) return toast("Informe o assunto da decisão.");
    const body = { topic, label: byId("dec-label").value,
      value: byId("dec-value").value, note: byId("dec-note").value,
      revision: data.decisions_revision };
    if (data.decisions_projection_modified) {
      if (!confirm("DECISIONS.md foi alterado fora deste registro. Você revisou o documento e autoriza substituir seu conteúdo pela projeção das decisões estruturadas?")) return;
      body.replace_projection = true;
    }
    try {
      await api(index === "" ? "POST" : "PUT",
        `/api/projects/${pid}/decisions${index === "" ? "" : "/" + index}`, body);
      toast("Decisão registrada. Revise o gate atualizado.");
      await renderProject(pid, "decisions");
    } catch (e) { toast("Não foi possível salvar: " + e.message); }
  };
}

/* ----- docs ----- */
const documentDrafts = new Map();
const selectedDocuments = new Map();
const docsPath = pid => `/api/projects/${pid}/docs/`;

function projectDocs(pid, data) {
  const docs = data.docs.length ? [...data.docs] :
    ["PROJECT_BRIEF.md", ...(isGame(data.entry) ? ["GDD.md"] : []), "SCOPE.md", "DECISIONS.md", "REFERENCIAS.md"];
  // Após a primeira gravação a API lista só arquivos existentes. Mantenha os demais rascunhos acessíveis.
  const prefix = docsPath(pid);
  for (const url of documentDrafts.keys()) {
    if (!url.startsWith(prefix)) continue;
    const name = decodeURIComponent(url.slice(prefix.length));
    if (!docs.includes(name)) docs.push(name);
  }
  return `<h1>Documentos do projeto</h1>
    <div class="row"><div><label for="doc-sel">Documento</label><select id="doc-sel">${docs.map(d =>
      `<option${d === selectedDocuments.get(pid) ? " selected" : ""}>${esc(d)}</option>`).join("")}</select></div></div>
    <label for="doc-content">Conteúdo (Markdown editável)</label>
    <textarea id="doc-content" aria-describedby="doc-status" disabled></textarea>
    <div class="row" style="margin-top:10px"><button id="doc-save" disabled>Salvar</button>
      <button id="doc-retry" class="ghost" hidden>Tentar carregar novamente</button>
      <span id="doc-status" role="status"></span></div>`;
}

function wireDocs(pid) {
  const sel = document.getElementById("doc-sel");
  const editor = document.getElementById("doc-content");
  const save = document.getElementById("doc-save");
  const retry = document.getElementById("doc-retry");
  const status = document.getElementById("doc-status");
  const path = () => docsPath(pid) + encodeURIComponent(sel.value);
  let loadVersion = 0;

  async function load() {
    selectedDocuments.set(pid, sel.value);
    const url = path();
    const version = ++loadVersion;
    retry.hidden = true;
    save.disabled = editor.disabled = true;
    editor.value = "";
    status.textContent = "Carregando documento…";
    try {
      const draft = documentDrafts.get(url);
      const content = draft ?? (await api("GET", url)).content;
      if (version !== loadVersion) return;
      editor.value = content ?? "";
      editor.disabled = false;
      save.disabled = draft === undefined;
      status.textContent = draft === undefined ? "Documento carregado." : "Rascunho não salvo.";
    } catch (e) {
      if (version !== loadVersion) return;
      status.textContent = "Não foi possível carregar o documento: " + e.message;
      retry.hidden = false;
    }
  }

  sel.onchange = retry.onclick = load;
  editor.oninput = () => {
    documentDrafts.set(path(), editor.value);
    save.disabled = false;
    status.textContent = "Rascunho não salvo.";
  };
  save.onclick = async () => {
    const url = path();
    const content = editor.value;
    sel.disabled = editor.disabled = save.disabled = true;
    status.textContent = "Salvando documento…";
    try {
      await api("PUT", url, { content });
      if (documentDrafts.get(url) === content) documentDrafts.delete(url);
      status.textContent = "Documento salvo.";
    } catch (e) {
      status.textContent = "Não foi possível salvar. O rascunho foi mantido: " + e.message;
      save.disabled = false;
    } finally {
      sel.disabled = editor.disabled = false;
    }
  };
  return load();
}

function projectPlan(pid, data) {
  const modules = data.modules || [];
  const modHtml = modules.length ? modules.map(m => moduleCard(m, modules, (data.module_blockers||{})[m.id]||[])).join("") :
    `<div class="empty">Nenhum módulo ainda. Crie o primeiro plano abaixo.</div>`;
  return `<h1>Plano — módulos e tarefas</h1>
    <div class="banner info">Converta os documentos aprovados em módulos/tarefas com critérios de aceite. Nada é implementado aqui.</div>
    ${modHtml}
    <div class="card"><h3>Novo módulo</h3>
      <label for="m-name">Nome</label><input id="m-name" type="text" />
      <label for="m-desc">Descrição</label><textarea id="m-desc" style="min-height:60px"></textarea>
      <label for="m-acc">Critérios de aceite (um por linha)</label><textarea id="m-acc" style="min-height:60px"></textarea>
      <label for="m-deps">Depende dos módulos (opcional; Ctrl/Cmd para vários)</label>
      <select id="m-deps" multiple size="${Math.max(2, Math.min(6, modules.length))}">${modules.map(x=>`<option value="${esc(x.id)}">${esc(x.name)} (${esc(x.id)})</option>`).join("")}</select>
      <div class="row" style="margin-top:10px"><button onclick="addModule('${esc(pid)}')">Adicionar módulo</button></div>
    </div>`;
}
function taskAssetRequest(moduleId, task) {
  const request = task.asset_request;
  if (!request) return "";
  const asset = `<p>${esc(request.ref)}<br>SHA-256 <code>${esc(request.expected_sha256)}</code></p>`;
  if (request.receipt) {
    return `<details class="task-editor"><summary>Asset com recibo</summary>${asset}</details>`;
  }
  const acquired = Boolean(request.acquisition);
  const action = acquired ? "consumption" : "acquire";
  const label = acquired ? "Registrar consumo no Hub" : "Adquirir pelo Forge";
  const approval = acquired ? "Aprovo o registro deste relatório Unreal para o asset acima."
    : request.ref.startsWith("free-game-assets:") ? "Aprovo a aquisição deste asset pelo provedor Free Game Assets."
    : "Aprovo a aquisição deste asset pelo Forge.";
  return `<details class="task-editor">
    <summary>${acquired ? "Asset adquirido" : "Pedido de asset"}</summary>
    ${asset}
    <form method="post" autocomplete="off" onsubmit="event.preventDefault(); approveTaskAsset(this)"
        data-module="${esc(moduleId)}" data-task="${esc(task.id)}" data-request="${esc(request.id)}" data-action="${action}">
      ${acquired ? `<label>Relatório Unreal (unreal/report.json)<input type="file" name="report" accept=".json" required /></label>` : ""}
      <label>Credencial do proprietário do Studio <input type="password" name="owner" autocomplete="new-password" required /></label>
      <label>Credencial do operador do Hub <input type="password" name="operator" autocomplete="new-password" required /></label>
      <label>Credencial do consumidor studio-m3 <input type="password" name="consumer" autocomplete="new-password" required /></label>
      <label><input type="checkbox" name="approval" required /> ${approval}</label>
      <button type="submit" class="small">${label}</button>
      <span role="status"></span>
    </form>
  </details>`;
}
function moduleCard(m, modules = [], blockers = []) {
  const deps = modules.filter(x => x.id !== m.id);
  const depProblems = blockers.filter(b => b.code === "DEPENDENCY_NOT_READY" || b.code === "DEPENDENCY_INVALID");
  const completable = (m.tasks||[]).length && (m.acceptance||[]).length &&
    m.tasks.every(t => t.status === "concluído" && t.validation_status === "passed" && t.review_status === "approved");
  const tasks = (m.tasks || []).map(t => {
    const edit = t.status === "concluído" ? "" : `
      <details class="task-editor">
        <summary>Editar tarefa</summary>
        <form onsubmit="event.preventDefault(); updateTask(this)" data-module="${esc(m.id)}" data-task="${esc(t.id)}">
          <label>Nome <input name="name" required value="${esc(t.name)}" /></label>
          <label>Objetivo <textarea name="objective">${esc(t.objective || "")}</textarea></label>
          <label>Arquivos relativos ao projeto (um por linha)
            <textarea name="files">${esc((t.files || []).join("\n"))}</textarea>
          </label>
          <label>Como verificar <textarea name="verify">${esc(t.verify || "")}</textarea></label>
          <button type="submit" class="small">Salvar tarefa</button>
          <span role="status"></span>
        </form>
      </details>`;
    return `<li>${pill(t.status)} <span data-task-description>${esc(t.name)} — ${esc(t.objective || "")}</span>
      <button class="ghost small" onclick="resetTask('${esc(m.id)}','${esc(t.id)}')">↺ pendente</button>${edit}${taskAssetRequest(m.id, t)}</li>`;
  }).join("") || "<li class='muted'>sem tarefas</li>";
  return `<div class="card"><h3>${esc(m.name)} ${pill(m.status)}</h3>
    <div class="muted">${esc(m.description||"")} · ID: ${esc(m.id)}</div>
    ${blockers.length ? `<div class="banner warn">${blockers.map(b=>esc(b.message)).join(" · ")}</div>` : ""}
    <label for="md-${esc(m.id)}">Dependências (Ctrl/Cmd para várias; identificadas por ID)</label>
    <select id="md-${esc(m.id)}" multiple size="${Math.max(2, Math.min(6, deps.length))}">${deps.map(x=>`<option value="${esc(x.id)}" ${(m.depends_on||[]).includes(x.id)?"selected":""}>${esc(x.name)} (${esc(x.id)})</option>`).join("")}</select>
    <button class="ghost small" onclick="setModuleDeps('${esc(m.id)}')">Salvar dependências</button>
    <div class="row" style="margin-top:8px">
      <select id="ms-${m.id}">${["pendente","em andamento","concluído","bloqueado","não verificado"].map(s=>`<option ${s===m.status?"selected":""} ${s==="concluído" && (!completable || depProblems.length) || s==="em andamento" && depProblems.length ? "disabled" : ""}>${s}</option>`).join("")}</select>
      <button class="small" onclick="setModuleStatus('${m.id}')">Status</button>
    </div>
    ${!completable ? '<p class="muted">“Concluído” exige tarefas executadas de verdade, validadas e revisadas.</p>' : ""}
    <h4 style="margin:10px 0 4px">Tarefas</h4><ul class="clean">${tasks}</ul>
    <div class="row">
      <input id="t-name-${m.id}" type="text" placeholder="nome da tarefa" />
      <input id="t-obj-${m.id}" type="text" placeholder="objetivo" />
      <button class="small" onclick="addTask('${m.id}')">+ tarefa</button>
    </div>
  </div>`;
}
async function wirePlan(pid, modules) {
  window.approveTaskAsset = async function (form) {
    const field = name => form.elements.namedItem(name);
    const button = form.querySelector("[type=submit]");
    if (button.disabled || !field("approval").checked) return;
    const status = form.querySelector("[role=status]");
    const data = { confirm: true, operator_token: field("operator").value, consumer_token: field("consumer").value };
    const headers = { Authorization: `Bearer ${field("owner").value}` };
    for (const name of ["owner", "operator", "consumer"]) field(name).value = "";
    field("approval").checked = false;
    button.disabled = true;
    status.textContent = "Aguardando o Hub…";
    try {
      const { module, task, request, action } = form.dataset;
      if (action === "consumption") {
        const file = field("report").files[0];
        if (!file || file.size > 256 * 1024) throw new Error("Selecione um relatório UTF-8 de até 256 KiB.");
        data.report_text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer());
      }
      const route = `/api/projects/${encodeURIComponent(pid)}/tasks/${encodeURIComponent(module)}/${encodeURIComponent(task)}/asset-request/${encodeURIComponent(request)}/${action}`;
      await api("POST", route, data, headers);
      toast(action === "acquire" ? "Asset adquirido." : "Consumo registrado e recibo anexado.");
      if (form.isConnected) renderProject(pid, "plan");
    } catch (e) {
      status.textContent = e.message;
    } finally {
      button.disabled = false;
    }
  };
  window.updateTask = async function (form) {
    const field = name => form.elements.namedItem(name).value.trim();
    const files = field("files").split("\n").map(line => line.trim()).filter(Boolean);
    const status = form.querySelector("[role=status]");
    const name = field("name");
    if (!name) {
      status.textContent = "Informe o nome da tarefa.";
      return;
    }
    if (files.some(file => /^[\\\\/]|:/.test(file) || file.split(/[\\\\/]/).includes(".."))) {
      status.textContent = "Informe caminhos relativos dentro do projeto.";
      return;
    }
    const button = form.querySelector("[type=submit]");
    button.disabled = true;
    status.textContent = "Salvando tarefa…";
    try {
      const saved = await api("PUT", `/api/projects/${pid}/modules/${encodeURIComponent(form.dataset.module)}/tasks/${encodeURIComponent(form.dataset.task)}`,
        { name, objective: field("objective"), files, verify: field("verify") });
      form.closest("li").querySelector("[data-task-description]").textContent = `${saved.name} — ${saved.objective || ""}`;
      status.textContent = "Tarefa salva.";
    } catch (e) {
      status.textContent = "Não foi possível salvar a tarefa: " + e.message;
    } finally {
      button.disabled = false;
    }
  };
  window.addModule = async function (pid) {
    const name = document.getElementById("m-name").value.trim();
    if (!name) return toast("Nome do módulo obrigatório.");
    const acc = document.getElementById("m-acc").value.split("\n").map(s=>s.trim()).filter(Boolean);
    try {
      await api("POST", `/api/projects/${pid}/modules`, { name, description: document.getElementById("m-desc").value, acceptance: acc,
        depends_on: Array.from(document.getElementById("m-deps").selectedOptions, o => o.value) });
    } catch(e) { return toast("Não foi possível criar o módulo: " + e.message); }
    toast("Módulo adicionado."); renderProject(pid, "plan");
  };
  window.addTask = async function (mid) {
    const name = document.getElementById(`t-name-${mid}`).value.trim();
    if (!name) return toast("Nome da tarefa obrigatório.");
    await api("POST", `/api/projects/${pid}/modules/${mid}/tasks`, { name, objective: document.getElementById(`t-obj-${mid}`).value });
    renderProject(pid, "plan");
  };
  window.setModuleDeps = async function (mid) {
    try {
      const depends_on = Array.from(document.getElementById(`md-${mid}`).selectedOptions, o => o.value);
      await api("PUT", `/api/projects/${pid}/modules/${mid}`, { depends_on });
      toast("Dependências salvas."); renderProject(pid, "plan");
    } catch(e) { toast("Não foi possível salvar dependências: " + e.message); }
  };
  window.setModuleStatus = async function (mid) {
    const st = document.getElementById(`ms-${mid}`).value;
    try {
      await api("PUT", `/api/projects/${pid}/modules/${mid}`, { status: st });
      renderProject(pid, "plan");
    } catch (e) { toast("Não foi possível alterar o módulo: " + e.message); }
  };
  window.resetTask = async function (mid, tid) {
    try {
      await api("PUT", `/api/projects/${pid}/modules/${mid}/tasks/${tid}`, { status: "pendente" });
      toast("Tarefa redefinida como pendente.");
      renderProject(pid, "plan");
    } catch (e) { toast("Não foi possível redefinir a tarefa: " + e.message); }
  };
}

/* ----- handoff (snapshot local, sem agente ou envio) ----- */
async function projectHandoff(pid, data) {
  let saved;
  try { saved = await api("GET", `/api/projects/${pid}/handoff`); }
  catch (e) { return `<h1>Handoff</h1><div class="banner danger">Erro ao ler HANDOFF.md: ${esc(e.message)}</div>`; }
  const tasks = (data.modules || []).flatMap(m => (m.tasks || []).map(t => ({m, t})));
  const options = tasks.map(({m, t}, i) => `<option value="${i}">${esc(m.name)} (${esc(m.id)}) → ${esc(t.name)} (${esc(t.id)})</option>`).join("");
  const state = saved.exists ? saved.stale === true ? "Desatualizado — fontes alteradas, refaça a prévia." :
    saved.stale === false ? "Sem mudanças detectadas nas fontes; revisão humana ainda necessária." :
    "Documento manual ou sem marcador; atualidade não verificável." : "Nenhum HANDOFF.md salvo.";
  return `<h1>Handoff de tarefa</h1>
    <div class="banner warn">Prévia local e revisão humana obrigatórias. O arquivo pode conter texto do projeto: confira e remova credenciais e dados pessoais antes de compartilhar. Não executa comandos nem envia dados. QA é registro manual; simulações não provam implementação.</div>
    <div class="card"><h3>Arquivo atual</h3><p>${esc(state)}</p>
      <pre class="skill-content">${esc(saved.content || "(nenhum arquivo)")}</pre></div>
    <div class="card"><h3>Gerar nova prévia</h3>
      <label for="handoff-task">Tarefa (ID estável)</label><select id="handoff-task" onchange="resetHandoffPreview()">${options || '<option value="">Nenhuma tarefa</option>'}</select>
      <div class="row" style="margin-top:10px"><button onclick="previewHandoff('${esc(pid)}')" ${tasks.length ? "" : "disabled"}>Ver prévia</button>
      <button id="handoff-save" onclick="saveHandoff('${esc(pid)}')" disabled>Confirmar e salvar HANDOFF.md</button></div>
      <p id="handoff-status" class="muted" aria-live="polite"></p>
      <pre id="handoff-preview" class="skill-content" style="display:none"></pre></div>`;
}
function wireHandoff(pid, modules, existing = {}, current = () => true) {
  const tasks = (modules || []).flatMap(m => (m.tasks || []).map(t => ({m, t})));
  let pending = null;
  let generation = 0;
  window.resetHandoffPreview = function () {
    generation++;
    pending = null;
    document.getElementById("handoff-save").disabled = true;
    document.getElementById("handoff-preview").style.display = "none";
  };
  window.previewHandoff = async function () {
    window.resetHandoffPreview();
    const requestGeneration = generation;
    const selected = tasks[Number(document.getElementById("handoff-task").value)];
    if (!selected) return toast("Escolha uma tarefa para o handoff.");
    try {
      const {m, t} = selected;
      const r = await api("POST", `/api/projects/${pid}/handoff/preview`, {module_id: m.id, task_id: t.id});
      if (!current() || requestGeneration !== generation) return;
      pending = {module_id: m.id, task_id: t.id, digest: r.digest};
      const pre = document.getElementById("handoff-preview");
      pre.textContent = r.content;
      pre.style.display = "block";
      document.getElementById("handoff-status").textContent = r.warning;
      document.getElementById("handoff-save").disabled = false;
    } catch (e) {
      if (current() && requestGeneration === generation) toast("Falha ao gerar prévia: " + e.message);
    }
  };
  window.saveHandoff = async function () {
    if (!pending) return toast("Revise a prévia antes de salvar.");
    const replace = Boolean(existing && existing.exists);
    if (!confirm(replace ? "Substituir HANDOFF.md atual pelo snapshot revisado? Verifique segredos e dados pessoais antes de compartilhar." :
      "Salvar este handoff revisado no projeto? Verifique segredos e dados pessoais antes de compartilhar.")) return;
    const request = {...pending, confirm: true, replace};
    window.resetHandoffPreview();
    const requestGeneration = generation;
    try {
      await api("POST", `/api/projects/${pid}/handoff`, request);
      if (!current() || generation !== requestGeneration) return;
      toast("HANDOFF.md salvo no projeto; não enviado a terceiros.");
      await renderProject(pid, "handoff");
    } catch (e) {
      if (current() && generation === requestGeneration) toast("Handoff não salvo: " + e.message + " Gere outra prévia.");
    }
  };
}



/* ----- Godot ----- */
function godotLink(pid, stage) {
  return `#/project/${encodeURIComponent(pid)}/godot/${stage}`;
}

function godotInspectionMessage(inspection) {
  const status = new Map([
    ["unconfigured", "Selecione um executável Godot e o descritor do projeto."],
    ["configured", "Configuração carregada. Consulte a versão para conferir o executável."],
    ["needs_selection", "Selecione um executável Godot para consultar a versão."],
    ["not_found", "Nenhum executável Godot foi encontrado."],
    ["invalid_project", "Confira o caminho do arquivo project.godot."],
    ["ready", "Versão do executável Godot detectada; projeto e compatibilidade não comprovados."],
  ]);
  return [inspection.message || status.get(inspection.status),
    inspection.version && `Versão ${inspection.version}`,
    inspection.project_name && `Projeto ${inspection.project_name}`
  ].filter(Boolean).join(" · ") || "Sem diagnóstico.";
}

async function projectGodot(pid, data, stage) {
  const heading = '<h1>Godot</h1>';
  let config, inspection;
  try {
    ({ config, inspection } = await api("GET", `/api/projects/${encodeURIComponent(pid)}/godot`));
  } catch (e) {
    return `${heading}<p role="alert" class="banner danger">Não foi possível carregar a configuração do Godot. ${esc(e.message)}</p>
      <button type="button" id="godot-retry" class="ghost">Tentar novamente</button>`;
  }
  config ||= {};
  inspection ||= {};
  const tasks = historyTaskLabels(data.modules);
  const configured = Boolean(config.executable && config.project_path && config.revision);
  const options = (inspection.candidates || []).map(candidate => {
    const path = typeof candidate === "string" ? candidate : candidate.path;
    return `<option value="${esc(path)}">${esc(path)}</option>`;
  }).join("");
  const archived = data.entry.archived;
  return `${heading}
    <p><a href="${esc(historyLink(pid, stage))}">Ver histórico de execuções</a></p>
    ${archived ? '<p class="banner info">Reabra o projeto para salvar a configuração ou iniciar o Godot.</p>' : ""}
    <section class="card godot-section">
      <h2>Executável e projeto</h2>
      <form id="godot-config" aria-describedby="godot-inspection" data-revision="${esc(config.revision)}">
        <fieldset>
          ${options ? `<label for="godot-pick">Executáveis encontrados</label>
            <select id="godot-pick"><option value="">Selecione um caminho ou digite abaixo</option>${options}</select>` : ""}
          <label for="godot-executable">Caminho absoluto do executável Godot</label>
          <input id="godot-executable" value="${esc(config.executable)}" required spellcheck="false" />
          <label for="godot-project-path">Caminho do arquivo project.godot</label>
          <input id="godot-project-path" value="${esc(config.project_path)}" required spellcheck="false" placeholder="game/project.godot" />
          <p class="muted">Use um caminho relativo ao projeto do Studio ou o caminho absoluto de um projeto local.</p>
          <div class="godot-actions">
            <button type="button" class="ghost" id="godot-inspect">Consultar versão</button>
            <button type="submit" id="godot-save"${archived ? " disabled" : ""}>Salvar configuração</button>
          </div>
        </fieldset>
      </form>
      <p id="godot-inspection" class="muted" role="status">${esc(godotInspectionMessage(inspection))}</p>
    </section>
    <section class="card godot-section">
      <h2>Abrir editor ou rodar jogo</h2>
      <p>O Godot usa as permissões desta conta do sistema. Prossiga só com executável e projeto confiáveis; versões antigas ou diferentes podem exigir migração, sem garantia de compatibilidade. Abrir o projeto pode alterá-lo. Faça backup antes. Finalize pelo Godot ou pelo histórico do Studio.</p>
      <fieldset id="godot-launch"${configured && !archived ? "" : " disabled"}>
        <label for="godot-task">Vincular a uma Task (opcional)</label>
        <select id="godot-task"><option value="">Sem Task</option>${[...tasks].map(([key, name]) =>
          `<option value="${esc(key)}">${esc(name)} · ${esc(key)}</option>`).join("")}</select>
        <div class="godot-actions">
          <button type="button" id="godot-editor" class="ghost">Abrir no editor</button>
          <button type="button" id="godot-run">Rodar jogo</button>
        </div>
      </fieldset>
      <p id="godot-launch-status" class="muted" role="status">${configured ? "" : "Salve o executável e o descritor para iniciar."}</p>
    </section>`;
}

function wireGodot(pid, stage, current) {
  const get = id => document.getElementById(id);
  const retry = get("godot-retry");
  if (retry) {
    retry.onclick = () => renderProject(pid, "godot", stage);
    return;
  }
  const form = get("godot-config");
  if (!form) return;
  const executable = get("godot-executable");
  const projectPath = get("godot-project-path");
  const configControls = form.querySelector("fieldset");
  const save = get("godot-save");
  const archived = save.disabled;
  const launch = get("godot-launch");
  const message = get("godot-inspection");
  const launchMessage = get("godot-launch-status");
  const base = `/api/projects/${encodeURIComponent(pid)}/godot`;
  const selection = () => ({executable: executable.value.trim(), project_path: projectPath.value.trim()});
  let saved = {...selection(), revision: form.dataset.revision};
  let busy = false;

  function updateLaunch() {
    const draft = selection();
    const same = draft.executable === saved.executable && draft.project_path === saved.project_path;
    launch.disabled = busy || archived || !same || !saved.executable || !saved.project_path || !saved.revision;
  }

  function onChange() {
    message.textContent = "Confira a versão ou salve a configuração.";
    launchMessage.textContent = "Salve a configuração antes de iniciar se os caminhos foram alterados.";
    updateLaunch();
  }
  executable.oninput = projectPath.oninput = onChange;
  const pick = get("godot-pick");
  if (pick) pick.onchange = () => {
    if (!pick.value) return;
    executable.value = pick.value;
    onChange();
  };

  async function withBusy(status, pending, action) {
    if (!current() || busy) return;
    busy = configControls.disabled = true;
    updateLaunch();
    status.textContent = pending;
    try { await action(); }
    catch (e) { if (current()) status.textContent = e.message; }
    finally {
      busy = configControls.disabled = false;
      updateLaunch();
    }
  }

  get("godot-inspect").onclick = () => {
    if (busy || !current() || !form.reportValidity()) return;
    const draft = selection();
    if (!confirm(`Consultar a versão do executável selecionado? ${draft.executable} será iniciado com --version usando as permissões desta conta.`)) return;
    return withBusy(message, "Consultando versão…", async () => {
      const inspection = await api("POST", `${base}/inspect`, draft);
      if (current()) message.textContent = godotInspectionMessage(inspection);
    });
  };
  form.onsubmit = event => {
    event.preventDefault();
    if (archived) return;
    return withBusy(message, "Salvando configuração…", async () => {
      const result = await api("PUT", base, selection());
      if (!current()) return;
      saved = result;
      executable.value = saved.executable;
      projectPath.value = saved.project_path;
      message.textContent = "Configuração salva.";
      launchMessage.textContent = "";
    });
  };

  function run(action, label) {
    if (launch.disabled || !current()) return;
    if (!confirm(`${label} com ${saved.executable}?\nProjeto: ${saved.project_path}\n\nO executável e o projeto podem executar código com as permissões desta conta. Versão detectada não garante compatibilidade; abrir pode migrar/alterar arquivos. Tenha backup. Prossiga apenas se confiar nos dois.`)) return;
    const task = get("godot-task").value;
    const [module_id, task_id] = task ? task.split("/") : ["", ""];
    return withBusy(launchMessage, "Solicitando início…", async () => {
      const result = await api("POST", `${base}/runs`, {action, module_id, task_id, revision:saved.revision, confirm:true});
      if (current()) location.hash = historyLink(pid, stage, "run", result.id);
    });
  }
  get("godot-editor").onclick = () => run("editor", "Abrir editor");
  get("godot-run").onclick = () => run("run", "Rodar jogo");
  updateLaunch();
}
/* ----- persistent execution history ----- */
const RUN_STATUS = new Map([
  ["running", "Em andamento"], ["completed", "Concluída"], ["failed", "Falhou"],
  ["cancelled", "Cancelada"], ["cancellation_pending", "Cancelamento solicitado"],
  ["interrupted", "Interrompida; desfecho desconhecido"],
]);
const RUN_VALIDATION = new Map([
  ["passed", "Verificação passou"], ["failed", "Verificação falhou"],
  ["not_run", "Sem resultado de validação"],
]);
const RUN_RESULT = new Map([
  ["syntax_ok", "Sintaxe válida"], ["syntax_error", "Erro de sintaxe"],
  ["timeout", "Tempo limite excedido"], ["process_error", "Falha do processo"],
  ["exit_zero", "Processo encerrado com código 0"], ["exit_nonzero", "Processo encerrado com erro"],
  ["start_error", "Falha ao iniciar o processo"], ["supervision_error", "Falha no acompanhamento do processo"],
  ["cancelled", "Cancelamento confirmado"],
  ["mcp_tags_read", "Gameplay Tags consultadas"],
]);
const RUN_INTEGRITY = new Map([
  ["intact", "Hash confere"], ["changed", "Arquivo alterado"], ["unavailable", "Arquivo indisponível"],
]);
const RUN_EVIDENCE_KIND = new Map([["file", "Arquivo"], ["log", "Log"], ["screenshot", "Captura de tela"]]);
const RUN_REVIEW_DECISION = new Map([
  ["needs_review", "Necessita revisão"], ["approved", "Aprovado na revisão humana"], ["rejected", "Rejeitado na revisão humana"],
]);

function historyLink(pid, stage, ...selection) {
  return `#/project/${encodeURIComponent(pid)}/runs/${stage}${selection.length ? "/" + selection.map(encodeURIComponent).join("/") : ""}`;
}

function runType(kind, action) {
  if (kind === "godot") return action === "editor" ? "Editor Godot" : "Execução no Godot";
  if (kind === "unity" || kind === "unreal") return `Editor ${kind === "unity" ? "Unity" : "Unreal"}`;
  if (kind === "unreal-playtest") return "Playtest do pacote Win64";
  if (kind === "unreal-mcp-tags") return "Gameplay Tags · Unreal MCP";
  if (kind === "unreal-mcp-plugins") return "Plugins habilitados no editor · Unreal MCP";
  return kind === "python-ast" ? "Análise sintática Python" : kind;
}

function historyTaskLabels(modules) {
  return new Map((modules || []).flatMap(module => (module.tasks || []).map(task =>
    [`${module.id}/${task.id}`, task.name])));
}

async function projectRunHistory(pid, data, stage, selection) {
  const heading = '<h1>Histórico de execuções</h1>';
  const base = `/api/projects/${encodeURIComponent(pid)}/runs`;
  const [mode, first, second] = selection;
  try {
    if (mode === "run" && first) {
      const detail = await api("GET", `${base}/${encodeURIComponent(first)}`);
      return heading + runDetails(pid, data, stage, detail);
    }
    const { runs } = await api("GET", base);
    const labels = historyTaskLabels(data.modules);
    const taskKey = mode === "task" && first && second ? `${first}/${second}` : "";
    for (const run of runs) {
      const key = `${run.module_id}/${run.task_id}`;
      if (run.task_id && !labels.has(key)) labels.set(key, `Task ${run.task_id}`);
    }
    if (taskKey && !labels.has(taskKey)) labels.set(taskKey, `Task ${second}`);
    const rows = runs.filter(run => !taskKey || `${run.module_id}/${run.task_id}` === taskKey);
    return `${heading}
      <p>As execuções reais aparecem aqui. As simulações continuam em <a href="#/project/${esc(pid)}/execute/${stage}">Execução</a>.</p>
      <label for="history-task">Filtrar por Task</label>
      <select id="history-task"><option value="">Todas as Tasks</option>${[...labels].map(([key, label]) =>
        `<option value="${esc(key)}"${key === taskKey ? " selected" : ""}>${esc(label)} (${esc(key)})</option>`).join("")}</select>
      ${rows.length ? `<ul class="clean history-list">${rows.map(run => `<li class="card">
        <strong>${esc(runType(run.kind, run.action))}</strong> ${pill(RUN_STATUS.get(run.status) || run.status)}
        <div>${esc(run.task_id ? labels.get(`${run.module_id}/${run.task_id}`) : "Sem Task")} · <code>${esc(run.id)}</code></div>
        <div class="muted">${esc(run.started_at)}${run.finished_at ? " → " + esc(run.finished_at) : ""}</div>
        <a href="${esc(historyLink(pid, stage, "run", run.id))}">Abrir detalhes <span class="muted">(${esc(run.id)})</span></a>
      </li>`).join("")}</ul>` : '<p class="empty">Nenhuma execução neste filtro.</p>'}`;
  } catch (e) {
    return `${heading}<div class="banner danger" role="alert">Não foi possível consultar o histórico. ${esc(e.message)}</div>
      <button id="history-retry" type="button" class="ghost">Tentar novamente</button>`;
  }
}

function runEvidenceList(evidence) {
  return evidence.length ? `<ul class="clean history-list">${evidence.map(item => `<li class="card">
    <strong>${esc(RUN_EVIDENCE_KIND.get(item.kind) || item.kind)}</strong> ${pill(RUN_INTEGRITY.get(item.integrity) || item.integrity)}
    <dl class="history-fields">
      <dt>Registro</dt><dd><code>${esc(item.id)}</code></dd>
      <dt>Arquivo</dt><dd><code>${esc(item.path)}</code></dd>
      <dt>Origem</dt><dd>${esc(item.origin === "python-ast-input" ? "Entrada lida pelo parser Python" :
        item.origin === "godot-descriptor" ? "Descritor usado para iniciar o Godot" :
        ["unity-descriptor", "unreal-descriptor"].includes(item.origin) ? "Descritor do editor selecionado" :
        item.origin === "unreal-playtest-log" ? "Log do playtest Unreal" :
        item.origin === "unreal-mcp-tags-report" ? "Relatório de leitura do Unreal MCP" :
        item.origin === "unreal-mcp-plugins-report" ? "Relatório de plugins habilitados no editor" :
        item.origin === "manual_local_file" ? "Arquivo local registrado manualmente" : item.origin)}</dd>
      <dt>SHA-256 registrado</dt><dd><code>${esc(item.sha256)}</code></dd>
      <dt>Tamanho registrado</dt><dd>${esc(item.bytes)} bytes</dd>
      <dt>Data do registro</dt><dd>${esc(item.recorded_at)}</dd>
    </dl>
  </li>`).join("")}</ul>` : '<p class="empty">Nenhuma evidência registrada.</p>';
}

function runReviewList(reviews) {
  return reviews.length ? `<ol class="clean history-list">${[...reviews].reverse().map(review => `<li class="card">
    ${pill(RUN_REVIEW_DECISION.get(review.decision) || review.decision)}
    <p>${esc(review.reviewer)} · ${esc(review.recorded_at)} · <code>${esc(review.id)}</code></p>
    <p class="history-note">${esc(review.comment)}</p>
    ${review.criterion ? `<p class="history-note"><strong>${esc(reviewCriterionLabel(review.criterion.id))}</strong> · ${esc(review.criterion.text)}</p>` : ""}
    ${review.supersedes ? `<p class="muted">Revisão anterior <code>${esc(review.supersedes)}</code></p>` : ""}
    ${review.evidence_ids?.length ? `<p class="muted">Evidências na revisão ${review.evidence_ids.map(id => `<code>${esc(id)}</code>`).join(", ")}</p>` : ""}
  </li>`).join("")}</ol>` : '<p class="empty">Nenhuma revisão humana registrada.</p>';
}

function reviewCriterionLabel(id) {
  return id === "task-verify" ? "Verificação da Task" : `Aceite do módulo ${id.slice("module-acceptance-".length)}`;
}

function reviewCriterionOptions(context) {
  return `<option value="">Revisão geral da execução</option>${(context?.criteria || []).map(item =>
    `<option value="${esc(item.id)}">${esc(reviewCriterionLabel(item.id))} · ${esc(item.text)}</option>`).join("")}`;
}

function runDetails(pid, data, stage, {run, evidence, reviews, review_context: reviewContext}) {
  const taskLabel = historyTaskLabels(data.modules).get(`${run.module_id}/${run.task_id}`) || run.task_id || "Sem Task";
  const allowWrite = Boolean(run.finished_at) && !data.entry.archived;
  const godot = run.kind === "godot";
  const editor = run.kind === "unity" || run.kind === "unreal";
  const unrealOperation = ["unreal-build", "unreal-test", "unreal-package", "unreal-playtest"].includes(run.kind);
  const packageRun = run.result?.package_prerequisite?.id;
  const buildRun = run.result?.build_prerequisite?.id;
  const agentRun = run.result?.agent_run_id;
  const source = run.result?.source_provenance || run.result?.package_prerequisite?.source_provenance;
  const tags = run.result?.tag_read;
  const plugins = run.result?.plugin_observation;
  const backLink = run.task_id ? historyLink(pid, stage, "task", run.module_id, run.task_id) :
    godot ? godotLink(pid, stage) : editor ? `#/project/${encodeURIComponent(pid)}/config/${stage}` : historyLink(pid, stage);
  const backText = run.task_id ? "Execuções desta Task" : godot ? "Godot" : editor ? "Configuração de editores" : "Histórico de execuções";
  return `<a href="${esc(backLink)}">← ${backText}</a>
    <section class="card history-list">
      <h2>${esc(runType(run.kind, run.action))}</h2>
      <dl class="history-fields">
        <dt>Execução</dt><dd><code>${esc(run.id)}</code></dd>
        <dt>Task</dt><dd>${esc(taskLabel)}${run.task_id ? ` · <code>${esc(run.task_id)}</code>` : ""}</dd>
        ${agentRun ? `<dt>Execução de agente</dt><dd><a href="#/project/${encodeURIComponent(pid)}/agents/${esc(stage)}">${esc(agentRun)}</a></dd>` : ""}
        ${buildRun ? `<dt>Build utilizado</dt><dd><a href="${esc(historyLink(pid, stage, "run", buildRun))}">${esc(buildRun)}</a></dd>` : ""}
        ${packageRun ? `<dt>Pacote de origem</dt><dd><a href="${esc(historyLink(pid, stage, "run", packageRun))}">${esc(packageRun)}</a></dd>` : ""}
        ${tags ? `<dt>Editor de origem</dt><dd><a href="${esc(historyLink(pid, stage, "run", tags.editor_run_id))}">${esc(tags.editor_run_id)}</a></dd>
          <dt>Gameplay Tags</dt><dd>${esc(tags.count)} · ${esc(tags.parent_tag || "Todos os grupos")}${tags.truncated ? " · lista limitada" : ""}</dd>` : ""}
        ${plugins ? `<dt>Editor de origem</dt><dd><a href="${esc(historyLink(pid, stage, "run", plugins.editor_run_id))}">${esc(plugins.editor_run_id)}</a></dd>
          <dt>Plugins habilitados nesta sessão</dt><dd>${esc(plugins.count)}</dd>
          <dt>Revisão do inventário</dt><dd><code>${esc(plugins.inventory_revision)}</code></dd>
          <dt>Comparação com a estimativa</dt><dd>${esc(plugins.comparison.observed_only.length)} só no editor ·
          ${esc(plugins.comparison.estimated_only.length)} só na estimativa · ${esc(plugins.comparison.indeterminate.length)} indeterminados</dd>` : ""}
        ${(godot || editor) && run.project_path ? `<dt>Descritor</dt><dd><code>${esc(run.project_path)}</code></dd>` : ""}
        ${editor ? `<dt>Formato/versão declarada no descritor</dt><dd>${esc(run.declared_version)}</dd>` : ""}
        <dt>Estado da execução</dt><dd>${pill(RUN_STATUS.get(run.status) || run.status)}</dd>
        <dt>Início</dt><dd>${esc(run.started_at)}</dd>
        <dt>Término</dt><dd>${esc(run.finished_at || "Sem término registrado")}</dd>
        <dt>Validação automática</dt><dd>${esc(RUN_VALIDATION.get(run.result?.validation_status) || "Sem resultado de validação")}</dd>
        <dt>Resultado registrado</dt><dd>${esc(RUN_RESULT.get(run.result?.code) || run.result?.code || "Sem resultado registrado")}</dd>
      </dl>
      ${source?.schema_version === 1 ? unrealSourceDetails(source, Boolean(packageRun)) : ""}
      ${tags?.tags?.length ? `<details><summary>Nomes das Gameplay Tags consultadas</summary><ul class="clean">${tags.tags.map(tag => `<li><code>${esc(tag)}</code></li>`).join("")}</ul></details>` : ""}
      ${godot || editor || unrealOperation ? godotRunControls(run) : ""}
      ${run.kind === "python-ast" ? '<p class="muted">O parser analisa a sintaxe do arquivo Python. O jogo não foi executado.</p>' : ""}
    </section>
    <h2>Evidências vinculadas</h2>
    <p>Os hashes permitem conferir se o arquivo atual corresponde ao registro da execução.</p>
    <div id="history-evidence-list">${runEvidenceList(evidence)}</div>
    ${allowWrite ? `<form class="card history-form" id="history-evidence">
      <h3>Vincular arquivo de evidência</h3>
      <fieldset>
        <label for="history-path">Caminho relativo dentro do projeto</label>
        <input id="history-path" name="path" maxlength="240" required placeholder="qa/saida.log" />
        <label for="history-kind">Tipo de evidência</label>
        <select id="history-kind" name="kind">${[...RUN_EVIDENCE_KIND].map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select>
        <button type="submit">Registrar evidência</button>
      </fieldset>
      <p role="status"></p>
    </form>` : ""}
    <h2>Revisão humana</h2>
    <p>A decisão se aplica a esta execução. Cada revisão fica no histórico. Esta revisão não aprova a Task nem avança o projeto.</p>
    <div id="history-review-list">${runReviewList(reviews)}</div>
    ${allowWrite ? `<form class="card history-form" id="history-review">
      <h3>Registrar revisão</h3>
      <fieldset>
        <label for="history-reviewer">Responsável (nome declarado)</label>
        <input id="history-reviewer" name="reviewer" maxlength="120" required />
        <label for="history-decision">Decisão</label>
        <select id="history-decision" name="decision">${[...RUN_REVIEW_DECISION].map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select>
        ${reviewContext ? `<label for="history-criterion">Critério avaliado</label>
        <select id="history-criterion" name="criterion" data-revision="${esc(reviewContext.revision)}">${reviewCriterionOptions(reviewContext)}</select>
        <p class="history-note" id="history-criterion-text" aria-live="polite" hidden></p>
        <button type="button" class="ghost" id="history-refresh-criteria">Atualizar critérios</button>` : ""}
        <label for="history-comment">Comentário</label>
        <textarea id="history-comment" name="comment" maxlength="4000" required></textarea>
        <button type="submit">Salvar revisão humana</button>
      </fieldset>
      <p role="status"></p>
    </form>` : ""}`;
}

function unrealSourceDetails(source, fromPackage) {
  const labels = new Map([
    ["pending", "Aguardando a leitura ao término"],
    ["matching_clean_checkpoints", "Mesmo commit e descritor nas duas leituras, sem mudanças apontadas pelo Git"],
    ["changed", "Git ou descritor mudou durante a execução"],
    ["unconfirmed", "A origem contém mudanças locais cuja versão não foi confirmada"],
    ["unavailable", "Comparação Git indisponível"],
  ]);
  const checkpoints = [["Início", source.start], ["Término", source.finish]].filter(([, item]) => item);
  return `<details class="history-list"${source.comparison === "changed" ? " open" : ""}>
    <summary>${fromPackage ? "Origem registrada no pacote" : "Origem da execução"}</summary>
    <p>${esc(labels.get(source.comparison) || "Comparação indisponível")}</p>
    ${source.engine_changelist ? `<p>Changelist da Unreal <code>${esc(source.engine_changelist)}</code></p>` : ""}
    ${checkpoints.map(([title, item]) => `<h3>${title}</h3><dl class="history-fields">
      <dt>Git</dt><dd>${item.git ? `<code>${esc(item.git.commit)}</code> · ${esc(item.git.branch || "HEAD destacado")}${item.git.dirty ? " · mudanças locais" : ""}` : "Indisponível"}</dd>
      <dt>SHA-256 do descritor</dt><dd><code>${esc(item.descriptor_sha256 || "Indisponível")}</code></dd>
    </dl>`).join("")}
    <p class="muted">Leituras no início e no término. Arquivos ignorados pelo Git e alterações transitórias podem ficar fora da comparação.</p>
  </details>`;
}


function godotRunControls(run) {
  const result = run.result;
  const active = run.status === "running" || run.status === "cancellation_pending";
  const output = result || (active ? run.live : null);
  return `<p class="muted">O histórico registra o processo ${esc(run.kind)}. Código de saída zero não confirma importação, gameplay, build, QA nem aprova a Task. Logs capturados podem ser parciais e são visíveis somente no Studio local.</p>
    ${active ? `<div class="godot-actions">
      <button type="button" class="ghost" id="godot-refresh-run">Atualizar estado e saída</button>
      <button type="button" class="danger" id="godot-stop-run" data-engine="${esc(run.kind)}">${run.status === "cancellation_pending" ? "Tentar encerrar novamente" : "Encerrar processo"}</button>
      </div><p id="godot-stop-status" role="status"></p>` : ""}
    ${output ? `<h3>${result ? "Saída registrada" : "Saída parcial"}</h3>
    <dl class="history-fields">
      ${result ? `<dt>Código de saída</dt><dd>${esc(result.exit_code ?? "Indisponível")}</dd>` : ""}
      <dt>Avisos na saída capturada</dt><dd>${esc(output.warnings ?? 0)}</dd>
      <dt>Erros na saída capturada</dt><dd>${esc(output.errors ?? 0)}</dd>
    </dl>
    ${output.truncated ? '<p class="banner warn">A saída excedeu o limite de captura e foi truncada.</p>' : ""}
    <details class="godot-output"><summary>Saída padrão</summary><pre>${esc(output.stdout || "Nenhuma saída registrada.")}</pre></details>
    <details class="godot-output"><summary>Saída de erros</summary><pre>${esc(output.stderr || "Nenhuma saída registrada.")}</pre></details>` : ""}`;
}

function wireGodotRunControls(pid, stage, selection, current) {
  const refresh = document.getElementById("godot-refresh-run");
  if (!refresh) return;
  refresh.onclick = () => renderProject(pid, "runs", stage, selection);
  const stop = document.getElementById("godot-stop-run");
  if (!stop) return;
  const status = document.getElementById("godot-stop-status");
  stop.onclick = async () => {
    if (stop.disabled || !current()) return;
    if (!confirm("Encerrar o processo da engine? Alterações não salvas no editor podem ser perdidas.")) return;
    const [, id] = selection;
    stop.disabled = refresh.disabled = true;
    status.textContent = "Solicitando encerramento…";
    try {
      const runId = encodeURIComponent(id);
      const endpoint = stop.dataset.engine === "godot" ? `godot/runs/${runId}/cancel` :
        stop.dataset.engine.startsWith("unreal-") ? `unreal/cancel/${runId}` : `editor-runs/cancel/${runId}`;
      await api("POST", `/api/projects/${encodeURIComponent(pid)}/${endpoint}`, {confirm:true});
      if (current()) await renderProject(pid, "runs", stage, selection);
    } catch (e) {
      if (current()) status.textContent = "Não foi possível solicitar o encerramento. " + e.message;
    } finally {
      stop.disabled = refresh.disabled = false;
    }
  };
}

function wireRunHistory(pid, stage, selection, current) {
  const retry = document.getElementById("history-retry");
  if (retry) retry.onclick = () => renderProject(pid, "runs", stage, selection);
  const filter = document.getElementById("history-task");
  if (filter) filter.onchange = () => {
    const task = filter.value ? ["task", ...filter.value.split("/")] : [];
    location.hash = historyLink(pid, stage, ...task);
  };
  const [mode, id] = selection;
  if (mode !== "run" || !id) return;
  wireGodotRunControls(pid, stage, selection, current);
  const base = `/api/projects/${encodeURIComponent(pid)}/runs/${encodeURIComponent(id)}`;
  const forms = [
    ["history-evidence", "evidence", ["path", "kind"], "Evidência registrada."],
    ["history-review", "reviews", ["reviewer", "decision", "comment"], "Revisão registrada."],
  ];
  let submitting = false;
  const criterion = document.getElementById("history-criterion");
  const criterionText = document.getElementById("history-criterion-text");
  const refreshCriteria = document.getElementById("history-refresh-criteria");
  const showCriterion = () => {
    criterionText.hidden = !criterion.value;
    criterionText.textContent = criterion.value ? criterion.selectedOptions[0].textContent : "";
  };
  if (criterion) {
    criterion.onchange = showCriterion;
    refreshCriteria.onclick = async () => {
      if (submitting || !current()) return;
      const status = criterion.form.querySelector("[role=status]");
      submitting = refreshCriteria.disabled = true;
      status.textContent = "Atualizando critérios…";
      try {
        const { review_context: context } = await api("GET", base);
        if (!current()) return;
        criterion.innerHTML = reviewCriterionOptions(context);
        criterion.dataset.revision = context?.revision || "";
        showCriterion();
        status.textContent = context ? "Critérios atualizados. Selecione o critério avaliado." : "Sem critérios disponíveis para esta execução.";
      } catch (e) {
        if (current()) status.textContent = "Não foi possível atualizar os critérios. " + e.message;
      } finally {
        submitting = refreshCriteria.disabled = false;
      }
    };
  }
  for (const [formId, endpoint, fields, message] of forms) {
    const form = document.getElementById(formId);
    if (!form) continue;
    form.onsubmit = async event => {
      event.preventDefault();
      const controls = form.querySelector("fieldset");
      if (submitting || !current()) return;
      const status = form.querySelector("[role=status]");
      const payload = Object.fromEntries(fields.map(field => [field, form.elements.namedItem(field).value.trim()]));
      if (fields.some(field => !payload[field])) {
        status.textContent = "Preencha todos os campos.";
        return;
      }
      if (endpoint === "reviews" && criterion?.value) {
        payload.criterion = {id: criterion.value, revision: criterion.dataset.revision};
      }
      submitting = controls.disabled = true;
      status.textContent = "Salvando…";
      try {
        await api("POST", `${base}/${endpoint}`, payload);
        if (!current()) return;
        form.reset();
        if (endpoint === "reviews" && criterion) showCriterion();
        status.textContent = message;
        try {
          const { evidence, reviews } = await api("GET", base);
          if (!current()) return;
          document.getElementById("history-evidence-list").innerHTML = runEvidenceList(evidence);
          document.getElementById("history-review-list").innerHTML = runReviewList(reviews);
        } catch (e) {
          status.textContent = message + " Reabra o histórico para atualizar a lista.";
        }
      } catch (e) {
        status.textContent = "Não foi possível registrar. " + e.message;
      } finally {
        submitting = controls.disabled = false;
      }
    };
  }
}

/* ----- execute ----- */
function projectExecute(pid, data, stage = "preparation") {
  const modules = data.modules || [];
  const policy = data.runtime_policy || {revision:"", project:{allow:[],deny:[]}, tasks:{},capabilities:{}};
  const caps = Object.entries(policy.capabilities || {});
  const tasks = [];
  modules.forEach(m => (m.tasks||[]).forEach(t => {
    previewedTasks.delete(previewKey(pid, m.id, t.id));
    tasks.push({ m, t, blockers: (data.module_blockers||{})[m.id]||[] });
  }));
  const html = tasks.length ? tasks.map(({m,t,blockers}) => `
    <div class="card"><h3>${pill(t.status)} ${esc(t.name)}</h3>
      <div class="muted">Módulo: ${esc(m.name)}</div>
      ${blockers.length ? `<div class="banner warn">Execução bloqueada: ${blockers.map(b=>esc(b.message)).join(" · ")}</div>` : ""}
      ${caps.length ? `<details><summary>Capacidades reais desta Task (negadas por padrão)</summary>
        <p class="muted">Conceder registra pedido/grant da Task e grant do projeto; outras Tasks continuam negadas. Negações vencem grants. Cada ação real ainda exige confirmação e verificações próprias; não há sandbox.</p>
        ${caps.map(([cap,label]) => {
          const settings = (policy.tasks || {})[t.id] || {request:[],allow:[],deny:[]};
          const denied = settings.deny.includes(cap) || policy.project.deny.includes(cap);
          const granted = settings.allow.includes(cap) && settings.request.includes(cap) && policy.project.allow.includes(cap);
          return `<div class="policy-cap"><b>${esc(label)}</b> · ${denied ? "NEGADA" : granted ? "concedida para esta Task" : "sem grant"}
            <div class="row"><button type="button" class="ghost small" data-policy-task="${esc(t.id)}" data-policy-module="${esc(m.id)}" data-policy-cap="${esc(cap)}" data-policy-action="${granted ? "remove_allow" : "allow"}" data-policy-revision="${esc(policy.revision)}">${granted ? "Revogar grant" : "Conceder"}</button>
            <button type="button" class="ghost small" data-policy-task="${esc(t.id)}" data-policy-module="${esc(m.id)}" data-policy-cap="${esc(cap)}" data-policy-action="${settings.deny.includes(cap) ? "remove_deny" : "deny"}" data-policy-revision="${esc(policy.revision)}">${settings.deny.includes(cap) ? "Remover negação da Task" : "Negar na Task"}</button></div></div>`;
        }).join("")}</details>` : ""}
      <div><b>Objetivo:</b> ${esc(t.objective||"—")}</div>
      <div><b>Verificar:</b> ${esc(t.verify||"—")}</div>
      <div class="row" style="margin-top:10px">
        <a class="btn small" href="${esc(historyLink(pid, stage, "task", m.id, t.id))}">Histórico da Task</a>
        <button onclick="previewTask('${esc(pid)}','${m.id}','${t.id}')">Ver proposta</button>
        <button id="approve-${esc(t.id)}" disabled onclick="execTask('${esc(pid)}','${m.id}','${t.id}')">Aprovar e simular</button>
      </div>
      ${(t.files || []).filter(f => typeof f === "string" && f.endsWith(".py")).map(f =>
        `<div class="row"><button type="button" class="ghost small" data-create-module="${esc(m.id)}" data-create-task="${esc(t.id)}" data-create-path="${esc(f)}">Criar arquivo inicial (se ausente): ${esc(f)}</button>
         <button type="button" class="ghost small" data-syntax-module="${esc(m.id)}" data-syntax-task="${esc(t.id)}" data-syntax-path="${esc(f)}">Verificar sintaxe: ${esc(f)}</button>
         <button type="button" class="ghost small" data-draft-module="${esc(m.id)}" data-draft-task="${esc(t.id)}" data-draft-path="${esc(f)}">Iniciar Job de rascunho: ${esc(f)}</button></div>`).join("")}
      <pre id="draft-${esc(t.id)}" class="card" style="white-space:pre-wrap;display:none;overflow:auto"></pre>
      <button id="cancel-draft-${esc(t.id)}" type="button" class="ghost small" data-cancel-draft-job="" hidden>Solicitar cancelamento do Job</button>
      <button id="review-draft-${esc(t.id)}" type="button" class="ghost small" disabled>Confirmar que revisei o diff</button>
      <button id="apply-${esc(t.id)}" type="button" class="ghost small" disabled>Aplicar proposta revisada</button>
      <pre id="exec-${t.id}" class="card" style="white-space:pre-wrap;margin-top:8px;display:none"></pre>
    </div>`).join("") : `<div class="empty">Nenhuma tarefa para executar. Crie tarefas no Plano.</div>`;
  const history = (data.recent_sessions || []).slice().reverse();
  const sessionsHtml = history.length ? `<ul class="clean">${history.map(s =>
    `<li><code>${esc(s.id)}</code> · tarefa ${esc(s.task_id)} · ${esc(s.finished_at)} ·
    ${esc(s.runtime_id)}: <b>SIMULADO</b> · validação não realizada · nenhuma evidência verificada.</li>`
  ).join("")}</ul>` : `<p class="muted">Nenhuma Session registrada nesta versão. Simulações anteriores não são reconstruídas automaticamente.</p>`;
  const validations = (data.recent_validations || []).slice().reverse();
  const validationHtml = validations.length ? `<ul class="clean">${validations.map(s =>
    `<li><code>${esc(s.id)}</code> · tarefa ${esc(s.task_id)} · ${esc(s.path)} · ${esc(s.display_state)} · ${esc(s.validation_status)} (somente sintaxe Python) · arquivo atual: ${esc(s.source_integrity)} ${s.matching_change_id ? `· hash coincide com alteração <code>${esc(s.matching_change_id)}</code> (sem prova de causalidade)` : ""} · jogo NÃO VERIFICADO ${s.display_state === "running" ? `<button type="button" class="ghost small" data-cancel-validation="${esc(s.id)}">Solicitar cancelamento</button>` : ""}</li>`
  ).join("")}</ul>` : `<p class="muted">Nenhuma análise sintática local registrada.</p>`;
  const jobs = (data.recent_draft_jobs || []).slice().reverse();
  const jobsHtml = jobs.length ? `<ul class="clean">${jobs.map(j =>
    `<li><code>${esc(j.id)}</code> · Task ${esc(j.task_id)} · ${esc(j.path)} · ${esc(j.display_state)} · jogo NÃO VERIFICADO ${j.display_state === "ready" ? `<button type="button" class="ghost small" data-open-draft-job="${esc(j.id)}" data-open-draft-task="${esc(j.task_id)}">Abrir diff</button>` : ""} ${j.display_state === "running" ? `<button type="button" class="ghost small" data-cancel-draft-job="${esc(j.id)}">Solicitar cancelamento</button>` : ""}</li>`).join("")}</ul>` : `<p class="muted">Nenhum Job de inferência registrado.</p>`;
  const changes = (data.recent_code_changes || []).slice().reverse();
  const changesHtml = changes.length ? `<ul class="clean">${changes.map(c =>
    `<li><code>${esc(c.id)}</code> · Task ${esc(c.task_id)} · ${esc(c.path)} · arquivo atual: ${esc(c.source_integrity)} ${c.skill_id ? `· Skill escolhida: ${esc(c.skill_id)}` : ""} · ${c.backup_path ? `backup: ${esc(c.backup_path)}` : "criação inicial (sem arquivo anterior para backup)"} · jogo NÃO VERIFICADO</li>`).join("")}</ul>` : `<p class="muted">Nenhuma edição assistida registrada.</p>`;
  return `<h1>Execução e validação local</h1>
    <div class="banner warn"><b>Simulador:</b> “Aprovar e simular” não escreve código. <b>Edição assistida:</b> modelo serviço local opcional propõe UM arquivo Python para revisão; somente confirmação aplica a mudança e salva backup. Isso NÃO executa o jogo ou aprova a Task. “Verificar sintaxe” inicia apenas um parser local.</div>
    ${caps.length ? `<div class="card"><details><summary>Negações gerais do projeto (operações reais)</summary>
      <p class="muted">Uma negação geral bloqueia todas as Tasks mesmo com grant. Remover negação não cria novos grants. Skills e texto de Task não têm autoridade.</p>
      ${caps.map(([cap,label]) => `<div class="policy-cap">${esc(label)} · ${policy.project.deny.includes(cap) ? "NEGADA no projeto" : "sem negação geral"}
        <button type="button" class="ghost small" data-project-policy-cap="${esc(cap)}" data-project-policy-action="${policy.project.deny.includes(cap) ? "remove_deny" : "deny"}" data-policy-revision="${esc(policy.revision)}">${policy.project.deny.includes(cap) ? "Remover negação geral" : "Negar no projeto"}</button></div>`).join("")}</details></div>` : ""}
    <div class="card"><h3>Modelo para rascunho de código (opcional)</h3><button type="button" id="draft-probe" class="ghost">Buscar modelos serviço local</button>
      <select id="draft-model"><option value="">Consulte modelos primeiro</option></select>
      <button type="button" id="draft-skill-probe" class="ghost">Listar Skills (somente metadados)</button>
      <select id="draft-skill"><option value="">Sem Skill (padrão)</option></select>
      <p class="muted">Skill opcional: conteúdo de até 2400 caracteres será lido somente ao pedir rascunho e enviado ao modelo após confirmação. Instruções de Skill não concedem acesso a Tools.</p>
      <p id="draft-status" class="muted" role="status">Objetivo e fonte do arquivo escolhido podem sair do PC conforme o modelo serviço local. Você confirma antes de cada pedido.</p></div>
    ${html}
    <div class="card"><h2>Jobs de modelo (inferência cancelável, sem executar código)</h2>${jobsHtml}</div>
    <div class="card"><h2>Sessions de edição assistida (arquivos não validados)</h2>${changesHtml}</div>
    <div class="card"><h2>Validações reais e limitadas (somente sintaxe)</h2>${validationHtml}</div>
    <div class="card"><h2>Sessions simuladas (somente leitura)</h2>${sessionsHtml}</div>`;
}
async function loadDraftJob(pid, jobId, tid, poll = false, tries = 0) {
  const r = await api("GET", `/api/projects/${pid}/draft-jobs/${jobId}`);
  const pre = document.getElementById(`draft-${tid || r.task_id}`);
  if (!pre) return r; // usuário saiu da aba; estado continua consultável no histórico
  const review = document.getElementById(`review-draft-${tid || r.task_id}`);
  const apply = document.getElementById(`apply-${tid || r.task_id}`);
  const cancel = document.getElementById(`cancel-draft-${tid || r.task_id}`);
  pre.style.display = "block";
  if (r.display_state === "ready" && r.diff && r.diff_sha256) {
    pre.textContent = r.diff;
    review.dataset.jobId = r.id; review.dataset.diffSha256 = r.diff_sha256;
    review.disabled = !!r.reviewed;
    if (r.reviewed) { apply.dataset.proposalId = r.id; apply.disabled = false; }
    cancel.hidden = true;
  } else if (r.display_state === "running" || r.display_state === "cancel_requested") {
    pre.textContent = `Job ${r.display_state}; aguarde, ou peça cancelamento. Nada foi escrito.`;
    cancel.dataset.cancelDraftJob = r.id;
    cancel.hidden = r.display_state !== "running";
    if (poll && tries < 100) setTimeout(() => loadDraftJob(pid, r.id, tid, true, tries + 1)
      .catch(e => toast("Consulta do Job indisponível: " + e.message)), 700);
  } else {
    pre.textContent = `Job ${r.display_state} (${r.result_code}). Sem diff aplicável; Task/jogo não verificados.`;
    review.disabled = true; apply.disabled = true; cancel.hidden = true;
  }
  return r;
}

async function wireExecute(pid) {
  document.querySelectorAll("[data-policy-task]").forEach(button => button.addEventListener("click", async () => {
    const {policyTask,policyModule,policyCap,policyAction,policyRevision} = button.dataset;
    if (!confirm(`${policyAction === "allow" ? "CONCEDER" : policyAction === "deny" ? "NEGAR" : "ALTERAR"} ${policyCap} nesta Task? Grants não liberam automaticamente ação, gasto ou jogo; modelo serviço local pode usar nuvem/custo.`)) return;
    button.disabled = true;
    try {
      await api("POST", `/api/projects/${pid}/tasks/${policyModule}/${policyTask}/runtime-policy`,
        {capability:policyCap,action:policyAction,revision:policyRevision,confirm:true});
      toast("Política atualizada. Releia os grants e negações antes de agir.");
      await renderProject(pid, "execute");
    } catch (e) { toast("Política não alterada: " + e.message); button.disabled = false; }
  }));
  document.querySelectorAll("[data-project-policy-cap]").forEach(button => button.addEventListener("click", async () => {
    const {projectPolicyCap,projectPolicyAction,policyRevision} = button.dataset;
    if (!confirm(`${projectPolicyAction === "deny" ? "NEGAR" : "REMOVER NEGAÇÃO"} ${projectPolicyCap} para todo o projeto? Negações prevalecem sobre todos os grants.`)) return;
    button.disabled = true;
    try {
      await api("POST", `/api/projects/${pid}/runtime-policy/project-deny`,
        {capability:projectPolicyCap,action:projectPolicyAction,revision:policyRevision,confirm:true});
      toast("Negações atualizadas; outras Tasks não recebem grant por isso.");
      await renderProject(pid, "execute");
    } catch (e) { toast("Política não alterada: " + e.message); button.disabled = false; }
  }));
  document.querySelectorAll("[data-create-task]").forEach(button => button.addEventListener("click", async () => {
    if (!confirm(`Criar arquivo Python inicial ${button.dataset.createPath} nesta Task? Não substitui arquivo existente, não executa código e não valida o jogo.`)) return;
    button.disabled = true;
    try {
      const result = await api("POST", `/api/projects/${pid}/tasks/${button.dataset.createModule}/${button.dataset.createTask}/create-python`,
        {path:button.dataset.createPath,confirm:true});
      toast(result.warning);
      await renderProject(pid, "execute");
    } catch (e) { toast("Criação não confirmada: " + e.message); button.disabled = false; }
  }));
  document.querySelectorAll("[data-cancel-validation]").forEach(button => button.addEventListener("click", async () => {
    if (!confirm("Solicitar parada do parser Python desta Session? O estado terminal só será confirmado após o processo encerrar.")) return;
    button.disabled = true;
    try {
      const result = await api("POST", `/api/projects/${pid}/validation-sessions/${button.dataset.cancelValidation}/cancel`, {confirm:true});
      toast(result.warning);
      await renderProject(pid, "execute");
    } catch (e) { toast("Não foi possível confirmar cancelamento: " + e.message); button.disabled = false; }
  }));
  document.querySelectorAll("[data-syntax-task]").forEach(button => button.addEventListener("click", async () => {
    if (!confirm("Validar apenas sintaxe Python deste arquivo local? Um processo Python será iniciado; código do jogo NÃO será executado e a Task não será aprovada.")) return;
    button.disabled = true;
    try {
      const r = await api("POST", `/api/projects/${pid}/validation-sessions`, {
        module_id: button.dataset.syntaxModule, task_id: button.dataset.syntaxTask,
        path: button.dataset.syntaxPath, confirm: true,
      });
      toast(`Sintaxe: ${r.validation_status}. Não é teste de jogo.`);
      await renderProject(pid, "execute");
    } catch (e) { toast("Validação indisponível: " + e.message); button.disabled = false; }
  }));
  const probe = document.getElementById("draft-probe");
  if (!probe) return;
  probe.addEventListener("click", async () => {
    probe.disabled = true;
    const model = document.getElementById("draft-model");
    model.replaceChildren(); model.add(new Option("Consulte modelos primeiro", ""));
    try {
      const result = await api("POST", "/api/providers/local-model/probe", {confirm: true});
      (result.models || []).forEach(name => model.add(new Option(name, name)));
      document.getElementById("draft-status").textContent = result.message;
    } catch (e) { document.getElementById("draft-status").textContent = "serviço local indisponível: " + e.message; }
    finally { probe.disabled = false; }
  });
  const skillProbe = document.getElementById("draft-skill-probe");
  if (skillProbe) skillProbe.addEventListener("click", async () => {
    skillProbe.disabled = true;
    const select = document.getElementById("draft-skill");
    select.replaceChildren(new Option("Sem Skill (padrão)", ""));
    try {
      const found = await api("GET", "/api/skills");
      (found.skills || []).forEach(item => select.add(new Option(`${item.title} · ${item.origin}`, item.id)));
      toast("Escolha opcional. Listagem não enviou conteúdo da Skill ao modelo.");
    } catch (e) { toast("Skills indisponíveis: " + e.message); }
    finally { skillProbe.disabled = false; }
  });
  document.querySelectorAll("[data-open-draft-job]").forEach(button => button.addEventListener("click", async () => {
    try { await loadDraftJob(pid, button.dataset.openDraftJob, button.dataset.openDraftTask, true); }
    catch (e) { toast("Job indisponível: " + e.message); }
  }));
  document.querySelectorAll("[data-cancel-draft-job]").forEach(button => button.addEventListener("click", async () => {
    const id = button.dataset.cancelDraftJob;
    if (!id || !confirm("Solicitar cancelamento do Job? A conexão local será interrompida quando possível; o modelo remoto pode continuar processando/cobrar. Aguarde estado terminal.")) return;
    button.disabled = true;
    try {
      const r = await api("POST", `/api/projects/${pid}/draft-jobs/${id}/cancel`, {confirm:true});
      toast(r.warning);
      button.hidden = true;
    } catch (e) { toast("Cancelamento incerto: " + e.message); button.disabled = false; }
  }));
  document.querySelectorAll("[id^='review-draft-']").forEach(button => button.addEventListener("click", async () => {
    const id = button.dataset.jobId;
    if (!id || !button.dataset.diffSha256 || !confirm("Li o diff integralmente. Registrar a revisão? Aplicar o arquivo exigirá outra confirmação e não aprovará o jogo.")) return;
    button.disabled = true;
    try {
      const r = await api("POST", `/api/projects/${pid}/draft-jobs/${id}/review`,
        {diff_sha256:button.dataset.diffSha256,confirm:true});
      const apply = document.getElementById(`apply-${button.id.slice("review-draft-".length)}`);
      apply.dataset.proposalId = r.proposal_id;
      apply.disabled = false;
      toast(r.warning);
    } catch (e) { toast("Revisão não confirmada: " + e.message); button.disabled = false; }
  }));
  document.querySelectorAll("[data-draft-task]").forEach(button => button.addEventListener("click", async () => {
    const model = document.getElementById("draft-model").value;
    if (!model) return toast("Selecione um modelo serviço local após consultar a lista.");
    const selectedSkill = document.getElementById("draft-skill")?.value || "";
    if (!confirm(`Enviar objetivo da Task, conteúdo deste arquivo${selectedSkill ? " e conteúdo da Skill escolhida" : ""} ao modelo? Ele pode operar na nuvem/cobrar conforme configuração. Skill não concede permissões. Nenhuma mudança será aplicada sem revisar o diff.`)) return;
    const tid = button.dataset.draftTask;
    const pre = document.getElementById(`draft-${tid}`);
    const apply = document.getElementById(`apply-${tid}`);
    const review = document.getElementById(`review-draft-${tid}`);
    const cancel = document.getElementById(`cancel-draft-${tid}`);
    apply.disabled = true; delete apply.dataset.proposalId;
    review.disabled = true; delete review.dataset.jobId; delete review.dataset.diffSha256;
    button.disabled = true;
    try {
      const r = await api("POST", `/api/projects/${pid}/tasks/${button.dataset.draftModule}/${tid}/draft-jobs`,
                          {path: button.dataset.draftPath, model, confirm_send: true,
                           ...(selectedSkill ? {skill_id:selectedSkill} : {})});
      pre.style.display = "block"; pre.textContent = "Job iniciado; aguardando resposta do modelo. Nenhum arquivo foi alterado.";
      cancel.dataset.cancelDraftJob = r.id;
      cancel.disabled = false; cancel.hidden = false;
      await loadDraftJob(pid, r.id, tid, true);
    } catch (e) { toast("Job indisponível: " + e.message); }
    finally { button.disabled = false; }
  }));
  document.querySelectorAll("[id^='apply-']").forEach(button => button.addEventListener("click", async () => {
    if (!button.dataset.proposalId || !confirm("Aplicar este diff no arquivo Python? O original será preservado em backup; a Task/jogo NÃO serão aprovados.")) return;
    const proposal_id = button.dataset.proposalId;
    button.disabled = true; delete button.dataset.proposalId;
    try {
      const result = await api("POST", `/api/projects/${pid}/code-changes/apply`, {proposal_id, confirm:true});
      toast("Arquivo alterado; backup: " + result.backup_path + ". Jogo não verificado.");
      await renderProject(pid, "execute");
    } catch (e) { toast("Aplicação incerta/bloqueada: " + e.message + " Inspecione arquivo e backup antes de repetir."); }
  }));
}
const previewedTasks = new Map();
function previewKey(pid, mid, tid) { return `${pid}:${mid}:${tid}`; }
async function previewTask(pid, mid, tid) {
  const key = previewKey(pid, mid, tid);
  previewedTasks.delete(key);
  const button = document.getElementById(`approve-${tid}`);
  button.disabled = true;
  try {
    const r = await api("POST", `/api/projects/${pid}/tasks/${mid}/${tid}/execute`, { approved: false });
    const pre = document.getElementById(`exec-${tid}`);
    pre.style.display = "block";
    pre.textContent = `${r.proposal}\n\n${r.blockers.length ? "Bloqueios: " + r.blockers.map(b=>b.message).join("; ") : "Aguardando aprovação explícita."}\n\n[${r.warning}]`;
    if (!r.blockers.length && r.preview_digest) {
      previewedTasks.set(key, r.preview_digest);
      button.disabled = false;
    }
  } catch (e) { toast("Não foi possível obter a proposta: " + e.message); }
}
async function execTask(pid, mid, tid) {
  const key = previewKey(pid, mid, tid);
  if (!previewedTasks.has(key)) return toast("Leia a proposta antes de aprovar.");
  if (!confirm("Aprova registrar uma execução SIMULADA desta tarefa? Nenhum código será escrito.")) return;
  const preview_digest = previewedTasks.get(key);
  previewedTasks.delete(key);
  document.getElementById(`approve-${tid}`).disabled = true;
  try {
    const r = await api("POST", `/api/projects/${pid}/tasks/${mid}/${tid}/execute`, { approved: true, preview_digest });
    const pre = document.getElementById(`exec-${tid}`);
    pre.style.display = "block";
    pre.textContent = `${r.proposal}\n\n${r.simulated_result}\n\n[${r.warning}]${r.session ? `\n\nSession ${r.session.id}: fluxo simulado encerrado; validação não realizada e nenhuma evidência verificada.` : ""}`;
    toast("Execução simulada registrada.");
  } catch (e) { toast("Erro: " + e.message + " Revise a proposta e tente novamente."); }
}

/* ----- qa / fatia vertical ----- */
function renderSliceReview(pid, report, error) {
  if (error) return `<div class="banner danger">Roteiro da fatia vertical indisponível: ${esc(error)}. Revise os dados em Integridade; QA manual continua acessível.</div>`;
  if (!report) return "";
  const labels = {
    not_planned: "A planejar", planned: "Planejado", reported_executed: "Execução relatada",
    dev_declared_approved: "Aprovado pelo Dev (relato)", reported_failed: "Falha relatada",
    incomplete_record: "Registro incompleto",
  };
  const tasks = report.tasks || [];
  const cards = tasks.map(task => `<details class="card"><summary><strong>${esc(task.module_name)} → ${esc(task.task_name)}</strong> · ${esc(task.task_id)}</summary>
    <p class="muted">Verificação planejada da tarefa: ${esc(task.task_verify || "não descrita")}. Confira GDD.md e SCOPE.md: rascunho não é decisão aprovada.</p>
    <div class="table-scroll"><table><tr><th>Verificação sugerida</th><th>QA manual mais recente</th><th>Arquivo vinculado</th><th>Ação</th></tr>${
      (task.checks || []).map(check => `<tr><td><strong>${esc(check.label)}</strong><br><small>${esc(check.criterion)}</small></td>
        <td>${pill(labels[check.status] || "Não verificado")}<br><small>${check.qa_id ? `QA ${esc(check.qa_id)} · ${esc(check.reports_count)} relato(s)` : "Sem QA por ID"}</small></td>
        <td>${(check.evidence || []).length ? check.evidence.map(item => `<small>${esc(item.id)}: ${esc(item.integrity)} (hash ≠ teste)</small>`).join("<br>") : "<small>Sem arquivo vinculado</small>"}</td>
        <td><button type="button" class="ghost small" data-slice-task="${esc(task.task_id)}" data-slice-check="${esc(check.id)}">Preparar QA</button></td></tr>`).join("")}</table></div>
    <p class="muted">Playtest e resultado do jogo: NÃO VERIFICADOS pelo Studio, mesmo se QA for aprovado manualmente.</p>
  </details>`).join("");
  return `<h2>Fatia vertical · roteiro por tarefa</h2><div class="banner info">Planeje e relate: início → loop → recompensa → retomada. Critérios opcionais podem ser marcados como não aplicáveis no texto de QA após revisão. Nenhum checkbox ou relato desbloqueia o gate. <a href="#/project/${esc(pid)}/gameplay-loop">Revisar hipótese e relatos do loop</a> (registro separado de QA).</div>
    ${cards || `<div class="empty">Crie uma tarefa no Plano antes de preparar a fatia vertical. <a href="#/project/${esc(pid)}/plan">Abrir Plano</a>.</div>`}`;
}
function projectQa(pid, data) {
  const qa = data.qa || [];
  const targets = (data.modules||[]).flatMap(m => [
    { ref: `module:${m.id}`, label: `Módulo: ${m.name} (${m.id})` },
    ...(m.tasks||[]).map(t => ({ref: `task:${t.id}`, label: `Tarefa: ${t.name} (${t.id})`}))
  ]);
  const rows = qa.length ? `<table><tr><th>ID</th><th>Alvo</th><th>Critério</th><th>Ferramenta</th><th>Comando</th><th>Data</th><th>Evidência (relato)</th><th>Resultado relatado</th></tr>${
    qa.map(q=>`<tr><td><code>${esc(q.id)}</code></td><td>${esc(q.target)} ${q.target_ref ? `<small>(${esc(q.target_ref)})</small>` : ""}</td><td>${esc(q.criteria)}</td><td>${esc(q.tool)}</td><td><code>${esc(q.command)}</code></td><td>${esc(q.date)}</td><td>${esc(q.evidence)}</td><td>${pill(q.result)}</td></tr>`).join("")}</table>` :
    `<div class="empty">Nenhuma verificação registrada.</div>`;
  return `<h1>${isGame(data.entry) ? "QA / Playtest" : "QA"}</h1>
    <div class="banner info"><strong>Registros manuais de QA.</strong> Registre resultados observados pelo Dev: executado, aprovado e falhou exigem critério, ferramenta e evidência. O Studio não executa nem confere o teste; não marque como aprovado sem revisar o resultado.</div>
    ${isGame(data.entry) ? renderSliceReview(pid, data.slice_review, data.slice_error) : ""}
    ${rows}
    <p><a href="#/project/${esc(pid)}/evidence">Ver arquivos de evidência locais</a> (hash de bytes não equivale a teste aprovado).</p>
    <div class="card"><h3>Nova verificação</h3>
      <label for="q-target">Alvo (descrição livre/critério)</label><input id="q-target" />
      <label for="q-target-ref">Vincular a módulo ou tarefa por ID estável (opcional)</label>
      <select id="q-target-ref"><option value="">Sem vínculo (critério livre)</option>${targets.map(x=>`<option value="${esc(x.ref)}">${esc(x.label)}</option>`).join("")}</select>
      <label for="q-crit">Critério</label><input id="q-crit" />
      <div class="row">
        <div><label for="q-tool">Ferramenta</label><input id="q-tool" placeholder="ex.: Unity Test, pytest" /></div>
        <div><label for="q-cmd">Comando</label><input id="q-cmd" placeholder="ex.: pytest -k slice" /></div>
      </div>
      <label for="q-ev">Evidência / saída</label><textarea id="q-ev" style="min-height:60px"></textarea>
      <label for="q-res">Resultado</label><select id="q-res">${["planejado","executado","aprovado_dev","falhou"].map(s=>`<option>${s}</option>`).join("")}</select>
      <div class="row" style="margin-top:10px"><button onclick="addQa('${esc(pid)}')">Registrar</button></div>
    </div>`;
}
async function wireQa(pid, review) {
  document.querySelectorAll("[data-slice-task]").forEach(button => button.addEventListener("click", () => {
    const task = (review?.tasks || []).find(t => t.task_id === button.dataset.sliceTask);
    const check = (task?.checks || []).find(c => c.id === button.dataset.sliceCheck);
    if (!task || !check) return toast("Critério indisponível; recarregue a seção.");
    document.getElementById("q-target").value = `slice:${check.id}`;
    document.getElementById("q-target-ref").value = `task:${task.task_id}`;
    document.getElementById("q-crit").value = check.criterion;
    document.getElementById("q-res").value = "planejado";
    document.getElementById("q-target").focus();
    toast("Formulário preparado; revise e registre manualmente. Nenhum teste foi executado.");
  }));
  window.addQa = async function (pid) {
    const result = document.getElementById("q-res").value;
    if (result === "aprovado_dev" && !confirm("Você revisou a evidência e aprova este resultado de QA? O Studio não executou o teste.")) return;
    try {
      await api("POST", `/api/projects/${pid}/qa`, {
        target: document.getElementById("q-target").value,
        target_ref: document.getElementById("q-target-ref").value,
        criteria: document.getElementById("q-crit").value,
        tool: document.getElementById("q-tool").value,
        command: document.getElementById("q-cmd").value,
        evidence: document.getElementById("q-ev").value,
        result,
      });
      renderProject(pid, "qa");
    } catch (e) { toast("Não foi possível registrar QA: " + e.message); }
  };
}

/* ----- loop do jogo: hipótese e relatos humanos, nunca execução verificada ----- */
const LOOP_FIELDS = [
  ["origin", "Por que esta ideia existe?", "O que inspirou o projeto, sem copiar referências"],
  ["experience", "O que o jogador deve sentir?", "Ex.: descoberta e alívio, não apenas 'diversão'"],
  ["core_action", "Que ação o jogador vai repetir?", "Agir → perceber resultado → decidir de novo"],
  ["challenge", "Que desafio aumenta com o aprendizado?", "Evite fácil demais ou injusto"],
  ["reward", "Qual feedback/recompensa faz sentido?", "Inclua risco e consequências, sem gratificação incessante"],
  ["pacing", "Como alternar tensão e descanso?", "Inclua momentos de respiro"],
  ["non_negotiable", "O que é inegociável?", "O núcleo que preserva sua intenção"],
  ["scope_tradeoffs", "O que pode mudar para caber no escopo?", "Arte, estrutura, escala ou sistemas"],
  ["references", "Referências comparáveis ao seu escopo", "Inspiração e solução estudada; referência não autoriza cópia"],
  ["prototype_question", "Qual pergunta um protótipo rápido responde?", "Descreva algo observável, sem tornar o protótipo produto final"],
  ["randomness_rule", "Se houver aleatoriedade: como evitar sequências injustas?", "Opcional: limites de repetição, proporção, sementes, testes"],
  ["ethical_boundary", "Como preservar escolha e bem-estar do jogador?", "Evite pressão/manipulação e padrões exploratórios"],
];
const LOOP_REPORT_FIELDS = ["prototype_ref", "method", "observed_actions", "observed_experience",
                            "friction", "risk_reward", "randomness", "note"];

async function projectGameplayLoop(pid, data) {
  let record;
  try { record = await api("GET", `/api/projects/${pid}/gameplay-loop`); }
  catch(e) { return `<h1>Loop do jogo</h1><div class="banner danger">Registro indisponível: ${esc(e.message)}. Revise a integridade antes de editar.</div>`; }
  data._gameplayLoop = record;
  const h = record.hypothesis || {};
  const fields = LOOP_FIELDS.map(([key, title, hint]) =>
    `<label for="loop-${key}">${esc(title)}</label><textarea id="loop-${key}" maxlength="1200" placeholder="${esc(hint)}">${esc(h[key] || "")}</textarea>`).join("");
  const observations = record.observations.length ? record.observations.map(o => `<div class="card">
    <h3>${esc(o.prototype_kind)} · ${esc(o.recorded_at)} ${o.stale ? pill("hipótese revisada depois do relato") : pill("relato da hipótese atual")}</h3>
    <p><b>Protótipo declarado:</b> ${esc(o.prototype_ref)}. <b>Método:</b> ${esc(o.method)}.</p>
    <p><b>Ações observadas:</b> ${esc(o.observed_actions)}</p>
    <p><b>Sensação relatada:</b> ${esc(o.observed_experience || "não informada")} · <b>Fricção:</b> ${esc(o.friction || "não informada")}</p>
    <p><b>Risco/recompensa:</b> ${esc(o.risk_reward || "não informado")} · <b>Aleatoriedade:</b> ${esc(o.randomness || "não informada")}</p>
    <p><b>Próxima decisão humana:</b> ${esc(o.decision)} · ${esc(o.note || "sem nota")}</p>
    <p class="muted">Relato manual, não auditado. Não prova execução, satisfação do jogador, QA ou gate.</p></div>`).join("") :
    `<div class="empty">Nenhum relato ainda. Registrar hipótese não equivale a testar o jogo.</div>`;
  return `<h1>Hipótese do loop de gameplay</h1>
    <div class="banner warn">Comece pela experiência pretendida, depois descreva a ação repetida e um teste simples. Referências inspiram; não copiam nem validam direitos. Fluxo, dopamina e dark patterns não são métricas clínicas nem metas de manipulação. Nada aqui executa protótipos, muda QA ou avança o estágio.</div>
    <div class="card"><h2>Pergunta → protótipo descartável → observação → revisão</h2>
      <p>Comece com a menor dúvida. Protótipo visual testa estética/layout; protótipo jogável testa interação. Não transforme automaticamente um rascunho em arquitetura final.</p>
      ${fields}
      <button type="button" id="loop-save">${record.hypothesis ? "Revisar hipótese" : "Registrar hipótese"}</button>
      <p id="loop-status" role="status" aria-live="polite" class="muted"></p>
    </div>
    <h2>Observações de protótipos (declarações humanas)</h2>${observations}
    <div class="card"><h3>Relatar um teste realizado fora do Studio</h3>
      <p>Não cole dados pessoais de participantes, prompts ou segredos. Descreva o método sem chamar uma impressão de evidência verificada. Uma hipótese revisada deixa os relatos anteriores desatualizados.</p>
      <label for="loop-prototype_kind">Tipo</label><select id="loop-prototype_kind"><option value="paper">Papel / conceito</option><option value="visual">Visual ou layout (não testa gameplay)</option><option value="gameplay">Interação jogável declarada</option><option value="other">Outro</option></select>
      ${LOOP_REPORT_FIELDS.map(key => `<label for="loop-report-${key}">${esc(({
        prototype_ref:"Qual protótipo? (descrição, não upload)",method:"Como você observou ou testou?",
        observed_actions:"O que o jogador realmente fez?",observed_experience:"O que relatou sentir?",
        friction:"Onde travou, cansou ou se confundiu?",risk_reward:"Risco, recompensa e descanso",
        randomness:"Sequências injustas ou sorte excessiva?",note:"O que mudar na próxima tentativa?"
      })[key])}</label><textarea id="loop-report-${key}" maxlength="1200"></textarea>`).join("")}
      <label for="loop-decision">Próxima decisão (não é aprovação)</label><select id="loop-decision"><option value="keep_testing">Testar mais</option><option value="iterate">Iterar</option><option value="discard">Descartar protótipo</option></select>
      <button type="button" id="loop-report-save" ${record.hypothesis ? "" : "disabled"}>Guardar relato manual</button>
      <p id="loop-report-status" role="status" aria-live="polite" class="muted"></p>
    </div>`;
}

function wireGameplayLoop(pid, data) {
  const get = key => document.getElementById(key);
  if (!get("loop-save")) return;
  const record = data._gameplayLoop;
  get("loop-save").addEventListener("click", async () => {
    const hypothesis = Object.fromEntries(LOOP_FIELDS.map(([key]) => [key, get(`loop-${key}`).value.trim()]));
    if (!["origin","experience","core_action","non_negotiable","prototype_question"].every(k => hypothesis[k])) {
      get("loop-status").textContent = "Preencha origem, sensação, ação, inegociável e pergunta do protótipo.";
      return;
    }
    if (!confirm("Guardar/revisar a hipótese? Relatos anteriores podem ficar desatualizados. Não aprova o jogo nem altera o GDD.")) return;
    get("loop-save").disabled = true;
    try {
      await api("PUT", `/api/projects/${pid}/gameplay-loop`,
        {hypothesis, expected_revision:record.hypothesis_revision, confirm:true});
      renderProject(pid, "gameplay-loop");
    } catch(e) { get("loop-status").textContent = "Hipótese não salva: " + e.message; }
    finally { get("loop-save").disabled = false; }
  });
  get("loop-report-save").addEventListener("click", async () => {
    const observation = Object.fromEntries(LOOP_REPORT_FIELDS.map(key => [key, get(`loop-report-${key}`).value.trim()]));
    observation.prototype_kind = get("loop-prototype_kind").value;
    observation.decision = get("loop-decision").value;
    if (!["prototype_ref","method","observed_actions"].every(k => observation[k])) {
      get("loop-report-status").textContent = "Descreva o protótipo, o método e as ações observadas.";
      return;
    }
    if (!confirm("Guardar apenas seu relato manual? O Studio NÃO verificou o protótipo ou gameplay e não avançará nenhum gate.")) return;
    get("loop-report-save").disabled = true;
    try {
      await api("POST", `/api/projects/${pid}/gameplay-loop/observations`,
        {observation, expected_revision:record.revision, confirm:true});
      renderProject(pid, "gameplay-loop");
    } catch(e) { get("loop-report-status").textContent = "Relato não salvo: " + e.message; }
    finally { get("loop-report-save").disabled = false; }
  });
}

/* ----- assets: catálogo local, sem upload, licença ou engine verificados ----- */
async function projectAssets(pid, data) {
  let records;
  try { records = (await api("GET", `/api/projects/${pid}/assets`)).assets; }
  catch(e) { return `<h1>Assets</h1><div class="banner danger">Catálogo indisponível: ${esc(e.message)}. Revise em Integridade; nada foi alterado.</div>`; }
  data._assets = records;
  const forgeTasks = (data.modules || []).flatMap(m => (m.tasks || []).map(t =>
    `<option value="${esc(m.id + ':' + t.id)}">${esc(m.name + ' → ' + t.name)}</option>`)).join('');
  const targets = (data.modules||[]).flatMap(m => [
    {ref:`module:${m.id}`, label:`Módulo ${m.name}`},
    ...(m.tasks||[]).map(t => ({ref:`task:${t.id}`, label:`Tarefa ${t.name}`})),
  ]);
  const rows = records.length ? `<div class="table-scroll"><table><thead><tr><th>Arquivo</th><th>Tipo / alvo</th><th>Origem / licença declaradas</th><th>Integridade</th><th>Revisar</th></tr></thead><tbody>${records.map((r,i)=>
    `<tr><td><code>${esc(r.path)}</code><br><small>${esc(r.bytes)} bytes · SHA-256 ${esc(r.sha256)}</small></td>
    <td>${esc(r.category)}<br><small>${esc(r.target_ref || "sem alvo")}</small></td>
    <td>${esc(r.source_kind)} · ${esc(r.source_ref || "origem não declarada")}<br><small>${esc(r.license_note || "licença pendente")}</small></td>
    <td>${esc(r.integrity)} · licença/engine NÃO verificadas</td>
    <td><button type="button" class="ghost small" data-asset-edit="${i}">Editar metadados</button></td></tr>`).join("")}</tbody></table></div>` : `<div class="empty">Nenhum asset catalogado. Informe o caminho de um arquivo de mídia já presente na pasta do projeto.</div>`;
  return `<h1>Assets do projeto</h1>
    <section class="card" id="resource-catalog" aria-label="Resource Catalog"></section>
    <div class="banner warn">Para registrar um arquivo local, informe seu caminho dentro do projeto (até 50 MB). Origem e licença são declaradas por você. O hash confere a integridade dos bytes.</div>
    ${rows}
    <div class="card"><h3 id="asset-form-title">Registrar arquivo local</h3>
      <label for="asset-path">Caminho relativo ao projeto</label><input id="asset-path" placeholder="arte/personagem.png" maxlength="512" />
      <div class="row"><div><label for="asset-type">Categoria declarada</label><select id="asset-type"><option value="image">Imagem</option><option value="audio">Áudio</option><option value="model_3d">Modelo 3D</option><option value="video">Vídeo</option><option value="other">Outro asset de mídia</option></select></div>
      <div><label for="asset-source">Origem declarada</label><select id="asset-source"><option value="unknown">Ainda não informada</option><option value="own">Criado por mim</option><option value="third_party">Terceiros</option></select></div></div>
      <label for="asset-source-ref">Referência da origem (obrigatória para terceiros)</label><input id="asset-source-ref" maxlength="300" placeholder="Autor, fonte ou contrato — sem dados privados" />
      <label for="asset-license">Licença / direitos declarados (não verificados)</label><input id="asset-license" maxlength="300" placeholder="Pendente de revisão" />
      <label for="asset-target">Vínculo opcional</label><select id="asset-target"><option value="">Sem vínculo</option>${targets.map(t=>`<option value="${esc(t.ref)}">${esc(t.label)}</option>`).join("")}</select>
      <label for="asset-note">Nota para a equipe</label><textarea id="asset-note" maxlength="600"></textarea>
      <div class="actions"><button type="button" id="asset-save">Registrar (sem importar)</button><button type="button" id="asset-cancel" class="ghost" hidden>Cancelar edição</button></div>
      <p id="asset-status" role="status" aria-live="polite" class="muted"></p>
    </div>
    <div class="card"><h3>Brief opcional para o Lia Forge</h3>
      <p class="muted">O Studio organiza a Task; o Forge produz assets se você decidir usá-lo. Esta prévia não abre o Forge, não envia dados, não cria Job e não cadastra arquivo. Revise o texto antes de copiar manualmente.</p>
      <label for="forge-task">Task vinculada</label><select id="forge-task"><option value="">Escolha uma Task</option>${forgeTasks}</select>
      <label for="forge-kind">Etapa de asset desejada (disponibilidade no Forge não verificada)</label>
      <select id="forge-kind"><option value="concept">Conceito visual</option><option value="model">Modelo 3D</option><option value="rig">Rig/animação</option><option value="spritesheet">Spritesheet</option></select>
      <label for="forge-request">Pedido curto para o asset (não inclua segredos ou memória pessoal)</label>
      <textarea id="forge-request" maxlength="400" placeholder="Ex.: personagem para protótipo, fundo transparente e revisão de silhueta"></textarea>
      <div class="actions"><button type="button" id="forge-brief-preview">Preparar prévia local</button></div>
      <p id="forge-brief-status" role="status" aria-live="polite" class="muted"></p>
      <pre id="forge-brief-text" class="skill-content" hidden></pre>
    </div>`;
}

function wireAssets(pid, data) {
  const get = id => document.getElementById(id);
  const resourceHost = get("resource-catalog");
  if (resourceHost) void mountResourceCatalog(pid, data, resourceHost);
  if (!get("asset-save")) return; // erro de leitura do catálogo: só mostrar banner, sem formulário
  const records = data._assets || [];
  // A renderização carrega os registros no próprio workspace, sem confiar no DOM.
  let selected = null;
  const reset = () => {
    selected = null;
    for (const id of ["asset-path","asset-source-ref","asset-license","asset-note"]) get(id).value = "";
    get("asset-path").disabled = false;
    get("asset-type").value = "image";
    get("asset-source").value = "unknown";
    get("asset-target").value = "";
    get("asset-form-title").textContent = "Registrar arquivo local";
    get("asset-save").textContent = "Registrar (sem importar)";
    get("asset-cancel").hidden = true;
  };
  document.querySelectorAll("[data-asset-edit]").forEach(button => button.addEventListener("click", () => {
    const record = records[Number(button.dataset.assetEdit)];
    if (!record) return;
    selected = record;
    get("asset-path").value = record.path;
    get("asset-path").disabled = true;
    get("asset-type").value = record.category;
    get("asset-source").value = record.source_kind;
    get("asset-source-ref").value = record.source_ref;
    get("asset-license").value = record.license_note;
    get("asset-target").value = record.target_ref;
    get("asset-note").value = record.note;
    get("asset-form-title").textContent = "Revisar metadados (não altera arquivo)";
    get("asset-save").textContent = "Salvar metadados";
    get("asset-cancel").hidden = false;
    get("asset-path").focus();
  }));
  get("asset-cancel").addEventListener("click", reset);
  get("asset-save").addEventListener("click", async () => {
    const body = {path:get("asset-path").value.trim(),category:get("asset-type").value,
      source_kind:get("asset-source").value,source_ref:get("asset-source-ref").value.trim(),
      license_note:get("asset-license").value.trim(),target_ref:get("asset-target").value,
      note:get("asset-note").value.trim()};
    if (!body.path) return (get("asset-status").textContent = "Informe o caminho do arquivo.");
    if (!confirm(selected ? "Salvar somente os metadados declarados? O arquivo não será alterado." : "Catalogar este arquivo existente? O Studio não valida direitos, engine ou QA.")) return;
    const button = get("asset-save");
    button.disabled = true;
    try {
      if (selected) {
        const {path, ...metadata} = body;
        await api("PUT", `/api/projects/${pid}/assets/${selected.id}`,
          {...metadata, expected_revision:selected.metadata_revision, confirm:true});
      } else await api("POST", `/api/projects/${pid}/assets`, body);
      renderProject(pid, "assets");
    } catch(e) { get("asset-status").textContent = "Não foi possível salvar: " + e.message; }
    finally { button.disabled = false; }
  });
  if (get("forge-brief-preview")) {
    const text = get("forge-brief-text");
    let previewVersion = 0;
    const clear = () => { previewVersion++; text.hidden = true; text.textContent = ""; get("forge-brief-status").textContent = ""; };
    for (const id of ["forge-task", "forge-kind", "forge-request"])
      get(id).addEventListener(id === "forge-request" ? "input" : "change", clear);
    get("forge-brief-preview").addEventListener("click", async () => {
      clear();
      const version = previewVersion;
      const [module_id, task_id] = get("forge-task").value.split(":");
      const request = get("forge-request").value.trim();
      if (!module_id || !task_id || !request)
        return (get("forge-brief-status").textContent = "Escolha uma Task e descreva o asset desejado.");
      const button = get("forge-brief-preview");
      button.disabled = true;
      try {
        const result = await api("POST", `/api/projects/${pid}/forge-brief/preview`,
          {module_id, task_id, asset_kind:get("forge-kind").value, request});
        if (version !== previewVersion) return; // não mostrar resposta de campos alterados durante a espera
        text.textContent = result.content; // texto da Task nunca vira HTML
        text.hidden = false;
        get("forge-brief-status").textContent = result.warning;
      } catch (e) { if (version === previewVersion) get("forge-brief-status").textContent = "Prévia indisponível: " + e.message; }
      finally { button.disabled = false; }
    });
  }
}

async function mountResourceCatalog(pid, data, host) {
  const base = `/api/projects/${encodeURIComponent(pid)}/assets/resource-catalog`;
  const targets = new Map((data.modules || []).flatMap(module => [
    [`module:${module.id}`, `Módulo ${module.name}`],
    ...(module.tasks || []).map(task => [`task:${task.id}`, `Task ${task.name}`]),
  ]));
  const archived = Boolean(data.entry?.archived);
  host.innerHTML = `<h2>Resource Catalog</h2><p role="status">Carregando referências…</p>`;
  let catalog;
  try { catalog = await api("GET", base); }
  catch (error) { host.querySelector("p").textContent = `Consulta indisponível. ${error.message}`; return; }
  if (!host.isConnected) return;
  host.innerHTML = `<h2>Resource Catalog</h2>
    <p class="muted">Vincule referências à Task ou ao módulo. Os arquivos e os direitos de uso devem ser conferidos antes da adoção.</p>
    <div id="resource-links"></div>
    ${catalog.configured ? `<form id="resource-search">
      <label for="resource-term">Pesquisar recursos locais</label><input id="resource-term" maxlength="120" required />
      <button type="submit">Pesquisar</button>
    </form>
    ${archived ? "" : `<label for="resource-target">Associar a</label><select id="resource-target"><option value="">Selecione Task ou módulo</option>${[...targets].map(([ref, label]) => `<option value="${esc(ref)}">${esc(label)}</option>`).join("")}</select>`}
    <div id="resource-results"></div><button type="button" class="ghost" id="resource-more" hidden>Mais resultados</button>` :
      `<p class="muted">Para pesquisar, configure <code>LIA_RESOURCE_CATALOG_DB</code> e reinicie o Studio.</p>`}
    <p role="status" class="muted" id="resource-status"></p>`;
  const control = name => host.querySelector(`#resource-${name}`);
  const status = control("status");
  const group = "<ul class=\"clean history-list\">";
  let items = [], next = null, text = "", busy = false;

  function renderLinks() {
    control("links").innerHTML = catalog.links.length ? group + catalog.links.map(link =>
      `<li><strong>${esc(link.resource.name)}</strong> · ${esc(targets.get(link.target_ref) || link.target_ref)}
       <div class="muted">${esc(link.resource.resource_id)} · ${esc(link.resource.license || "Licença pendente")}</div>
       ${archived ? "" : `<button type="button" class="ghost small" data-resource-unlink="${esc(link.id)}">Desvincular</button>`}</li>`).join("") + "</ul>" :
      `<p class="empty">Nenhuma referência vinculada.</p>`;
  }

  function renderItems() {
    const target = control("target")?.value;
    control("results").innerHTML = items.length ? group + items.map((item, index) =>
      `<li class="card"><strong>${esc(item.name)}</strong> · ${esc(item.category)}
       ${item.compatibility ? `<div>${esc(item.compatibility)}</div>` : ""}
       <div class="muted">Disponibilidade: ${esc(item.availability || "desconhecida")} · Aquisição: ${esc(item.acquisition || "desconhecida")}</div>
       <div class="muted">${esc(item.license || "Licença pendente")} · ${esc(item.rights_class || "Direitos a conferir")}</div>
       ${archived ? "" : `<button type="button" class="ghost small" data-resource-link="${index}"${target ? "" : " disabled"}>Vincular referência</button>`}</li>`).join("") + "</ul>" : "";
    control("more").hidden = next === null;
  }

  async function search(offset) {
    if (busy) return;
    busy = true;
    status.textContent = "Consultando…";
    try {
      const page = await api("POST", `${base}/search`, {text, offset});
      items = offset ? [...items, ...page.items] : page.items;
      next = page.next_offset;
      renderItems();
      status.textContent = items.length ? `${items.length} resultado(s) exibido(s).` : "Nenhum recurso encontrado.";
    } catch (error) { status.textContent = `Busca indisponível. ${error.message}`; }
    finally { busy = false; }
  }

  renderLinks();
  control("search")?.addEventListener("submit", event => {
    event.preventDefault();
    if (busy) return;
    text = control("term").value.trim();
    if (!text) return;
    items = [];
    next = null;
    renderItems();
    void search(0);
  });
  control("more")?.addEventListener("click", () => { if (next !== null) void search(next); });
  control("target")?.addEventListener("change", renderItems);
  host.addEventListener("click", async event => {
    if (archived || busy) return;
    const unlink = event.target.closest("[data-resource-unlink]");
    const link = event.target.closest("[data-resource-link]");
    if (!link && !unlink) return;
    try {
      busy = true;
      if (unlink) {
        if (!confirm("Desvincular esta referência do projeto?")) return;
        const id = unlink.dataset.resourceUnlink;
        await api("DELETE", `${base}/links/${encodeURIComponent(id)}`, {confirm: true});
        catalog.links = catalog.links.filter(item => item.id !== id);
        status.textContent = "Referência desvinculada.";
      } else {
        const item = items[Number(link.dataset.resourceLink)];
        const target = control("target").value;
        if (!item || !targets.has(target) || !confirm(`Vincular ${item.name} a ${targets.get(target)}?`)) return;
        const saved = await api("POST", `${base}/links`, {resource_id: item.resource_id,
          revision: item.revision, target_ref: target, confirm: true});
        catalog.links.push(saved);
        status.textContent = "Referência vinculada.";
      }
      renderLinks();
    } catch (error) { status.textContent = `Não foi possível salvar a referência. ${error.message}`; }
    finally { busy = false; }
  });
}

/* ----- evidence: arquivos locais, sem executar testes ----- */
async function projectEvidence(pid, data) {
  let records;
  try { records = (await api("GET", `/api/projects/${pid}/evidence`)).evidence || []; }
  catch(e) { return `<h1>Evidências</h1><div class="banner danger">Não foi possível ler evidências: ${esc(e.message)}</div>`; }
  const targets = (data.modules||[]).flatMap(m => [
    {ref: `module:${m.id}`, label: `Módulo ${m.name} (${m.id})`},
    ...(m.tasks||[]).map(t => ({ref: `task:${t.id}`, label: `Tarefa ${t.name} (${t.id})`})),
  ]);
  const checks = (data.qa||[]).filter(q => q.target_ref);
  const list = records.length ? `<table><tr><th>ID</th><th>Alvo</th><th>Arquivo relativo</th><th>Bytes</th><th>SHA-256</th><th>QA</th><th>Integridade atual</th></tr>${records.map(r=>
    `<tr><td><code>${esc(r.id)}</code></td><td>${esc(r.target_ref)}</td><td>${esc(r.path)}</td>
      <td>${esc(r.bytes)}</td><td><code>${esc(r.sha256)}</code></td><td>${esc(r.qa_id||"—")}</td>
      <td>${esc(r.integrity)} (não valida o resultado)</td></tr>`).join("")}</table>` :
    `<div class="empty">Nenhum arquivo registrado. Crie um arquivo dentro da pasta do projeto antes de vinculá-lo.</div>`;
  return `<h1>Arquivos de evidência</h1>
    <div class="banner warn">Registro manual de arquivos existentes na pasta do projeto no computador que executa o Studio (no preview remoto, é o servidor, não o seu navegador). O Studio calcula o hash dos bytes, mas não executa comandos, não verifica critérios e nunca muda tarefa ou QA automaticamente. Não envia o arquivo ao navegador nem a terceiros; revise seu conteúdo antes de exportar/compartilhar.</div>
    ${list}
    <div class="card"><h3>Registrar arquivo local</h3>
      <label for="ev-target">Alvo por ID</label><select id="ev-target">${targets.map(x=>`<option value="${esc(x.ref)}">${esc(x.label)}</option>`).join("")}</select>
      <label for="ev-qa">ID de verificação QA (opcional, deve ter o mesmo alvo)</label><select id="ev-qa"><option value="">Sem vínculo QA</option>${checks.map(q=>`<option value="${esc(q.id)}">${esc(q.id)} — ${esc(q.target_ref)} (${esc(q.result)})</option>`).join("")}</select>
      <label for="ev-path">Caminho relativo à pasta do projeto (ex.: logs/teste.txt; não aceita links simbólicos)</label><input id="ev-path" type="text" />
      <label for="ev-note">Nota de origem (não comprova aprovação)</label><input id="ev-note" type="text" />
      <p class="muted">Limite por arquivo: 50 MB. O arquivo permanece na pasta do projeto; não há upload nesta tela.</p>
      <button onclick="registerEvidence('${esc(pid)}')" ${targets.length ? "" : "disabled"}>Registrar hash do arquivo</button>
    </div>`;
}
function wireEvidence(pid) {
  window.registerEvidence = async function () {
    const path = document.getElementById("ev-path").value.trim();
    if (!path) return toast("Informe um arquivo relativo dentro do projeto.");
    try {
      await api("POST", `/api/projects/${pid}/evidence`, {
        target_ref: document.getElementById("ev-target").value,
        qa_id: document.getElementById("ev-qa").value, path,
        note: document.getElementById("ev-note").value,
      });
      toast("Hash registrado (não é validação de teste).");
      await renderProject(pid, "evidence");
    } catch(e) { toast("Não foi possível registrar evidência: " + e.message); }
  };
}

/* ----- release ----- */
function projectRelease(pid, data) {
  const rel = data.release || {};
  const oldClaim = rel.unverified_claim ? `<div class="banner danger">Há uma declaração anterior de build/verificação/publicação sem artefato verificado pelo Studio. Ela não comprova publicação: revise e reclassifique explicitamente antes de salvar.</div>` : "";
  const checklist = (rel.checklist||[]).map((c,i)=>`<label style="display:flex;gap:8px;align-items:center;color:var(--ink)"><input type="checkbox" data-i="${i}" ${c.done?"checked":""}/> ${esc(c.item)}</label>`).join("");
  return `<h1>Preparação de build / release</h1>
    <div class="banner warn">Nada é publicado, enviado ou comprado aqui. Marque itens somente se realizados pelo Dev: o Studio não verifica o checklist. O caminho básico não depende de serviço pago.</div>
    ${oldClaim}
    <div class="card"><h3>Checklist</h3>${checklist||"<div class='muted'>vazio</div>"}</div>
    <div class="card"><h3>Créditos e licenças</h3><textarea id="rel-cred">${esc(rel.credits||"")}</textarea></div>
    <div class="card"><h3>Notas de versão</h3><textarea id="rel-notes">${esc(rel.version_notes||"")}</textarea>
      <label for="rel-state">Estado documental (nenhum build verificado)</label><select id="rel-state">${rel.unverified_claim ? `<option value="" selected disabled>Reclassificar declaração anterior: ${esc(rel.state)}</option>` : ""}${["preparando","pronto_para_build"].map(s=>`<option ${!rel.unverified_claim && s===rel.state?"selected":""}>${s}</option>`).join("")}</select>
      <div class="row" style="margin-top:10px"><button onclick="saveRelease('${esc(pid)}')">Salvar</button></div>
    </div>
    <div class="banner info">Publicação pelo Studio: <b>não disponível</b>. ${rel.unverified_claim ? "Declaração antiga não verificada." : "Nenhum artefato de build registrado pelo Studio."}</div>`;
}
async function wireRelease(pid, rel) {
  window.saveRelease = async function (pid) {
    const state = document.getElementById("rel-state").value;
    if (!state) return toast("Escolha um estado documental antes de salvar.");
    if (rel.unverified_claim && !confirm("Retirar a declaração antiga de publicação/build verificado? O Studio não possui artefato que a comprove.")) return;
    const checks = [...document.querySelectorAll("#view input[type=checkbox]")].map(c => ({ item: rel.checklist[+c.dataset.i].item, done: c.checked }));
    try {
      await api("PUT", `/api/projects/${pid}/release`, {
        checklist: checks,
        credits: document.getElementById("rel-cred").value,
        version_notes: document.getElementById("rel-notes").value,
        state, published: false,
      });
      toast("Preparação salva (sem publicação).");
      renderProject(pid, "release");
    } catch (e) { toast("Não foi possível salvar release: " + e.message); }
  };
}

/* ----- config (project: engines + providers) ----- */
function projectConfig(pid, data, stage = "preparation") {
  const eng = data.engine || {};
  const prov = data.providers || {};
  const engOpts = (data.engine_catalog || []).map(item =>
    `<option value="${esc(item.id)}" ${eng.id===item.id?"selected":""}>${esc(item.name)} — ${item.verified ? "perfil genérico" : "não verificado"}</option>`).join("");
  return `<h1>Configuração do projeto</h1>
    ${isGame(data.entry) ? `<div class="card"><h3>Perfil de engine</h3>
      <p class="muted">O perfil organiza o projeto. Para configurar e iniciar o adaptador local, abra <a href="${esc(godotLink(pid, stage))}">Godot</a>.</p>
      <p><a href="#/config/engines/${encodeURIComponent(pid)}">Ver instalações e plugins em Engines</a></p>
      <select id="eng-sel">${engOpts}</select>
      <div class="row" style="margin-top:10px"><button onclick="setEngine('${esc(pid)}')">Salvar perfil</button></div>
      <div class="tag">Atual: ${esc(eng.name||"—")} · verificado: ${eng.verified? "sim":"não"}</div>
    </div>
    <div class="card"><h3>Diagnóstico Godot opcional (nenhum projeto será aberto)</h3>
      <button type="button" id="godot-scan" class="ghost">Procurar binário Godot na PATH</button>
      <select id="godot-candidate"><option value="">Consulte e confira o caminho antes de executar</option></select>
      <button type="button" id="godot-version" class="ghost" disabled>Consultar versão do binário selecionado</button>
      <p id="godot-result" class="muted" role="status">Sem diagnóstico. PATH pode conter executáveis não confiáveis; não é teste de engine/projeto/build.</p>
    </div>
    <div class="card"><h3>Inspeção estática do projeto de jogo</h3>
      <p class="muted">Somente arquivo relativo dentro deste projeto: project.godot, *.uproject ou ProjectSettings/ProjectVersion.txt (até 256 KiB). Não inicia engine, não testa importação, build, jogo ou QA; não muda estágio ou perfil.</p>
      <label for="engine-descriptor">Descritor existente no projeto</label>
      <input id="engine-descriptor" type="text" placeholder="game/project.godot ou game/MeuJogo.uproject" />
      <button type="button" id="engine-inspect" class="ghost">Conferir descritor local</button>
      <p id="engine-inspect-result" class="muted" role="status" aria-live="polite">Não inspecionado.</p>
    </div>
    <div class="card"><h3>Prévia de projeto externo (somente no Studio local)</h3>
      <p class="muted">Escolha um descritor existente por caminho absoluto. A leitura exige sua confirmação, não vincula o projeto e não inicia engine nem atualiza gates. Caminhos e conteúdo não entram no relatório Windows.</p>
      <label for="external-engine-kind">Engine do descritor</label>
      <select id="external-engine-kind"><option value="godot">Godot</option><option value="unreal">Unreal</option><option value="unity">Unity</option></select>
      <label for="external-engine-path">Caminho absoluto do descritor</label>
      <input id="external-engine-path" type="text" maxlength="4096" placeholder="Caminho local do project.godot, .uproject ou ProjectSettings/ProjectVersion.txt" />
      <button type="button" id="external-engine-inspect" class="ghost">Conferir prévia externa</button>
      <p id="external-engine-result" class="muted" role="status" aria-live="polite">Nenhum arquivo externo lido.</p>
    </div>
    <div class="card"><h3>Encontrar apps locais (opcional)</h3>
      <p class="muted">Busca passiva e limitada quando você clicar: PATH, pastas comuns, bibliotecas Steam e manifestos de engine do Epic Launcher. Também aceita até quatro pastas extras (uma por linha), inclusive instalações portáteis ou personalizadas. Não varre unidades inteiras, não inicia apps e não grava seus caminhos no relatório Windows. Candidatos não são garantia de autenticidade ou compatibilidade.</p>
      <label for="apps-extra-roots">Pastas extras ou executáveis conhecidos (opcional; até quatro linhas)</label>
      <textarea id="apps-extra-roots" rows="3" placeholder="Caminho absoluto da pasta personalizada, biblioteca Steam ou executável"></textarea>
      <button type="button" class="ghost" id="apps-discover">Procurar Godot, Unity, Unreal, Blender, Krita e apps criativos</button>
      <p id="apps-discover-status" class="muted" role="status" aria-live="polite">Busca ainda não realizada.</p>
      <ul id="apps-discover-results" class="clean"></ul>
    </div>
    <div class="card"><h3>Editor Unity / Unreal (Windows local, opt-in)</h3>
      <p class="muted">Abrir editor é uma ação executável separada da prévia. Escolha arquivos próprios e confiáveis, faça backup antes: o editor pode importar, migrar e executar scripts com suas permissões. O supervisor controla a árvore do processo, não isola arquivos ou rede. Não faz build, teste, gameplay ou QA.</p>
      ${["unity", "unreal"].map(kind => `<fieldset class="editor-config" data-engine="${kind}">
        <legend>${kind === "unity" ? "Unity" : "Unreal"}</legend>
        <label for="editor-exe-${kind}">Caminho absoluto do editor ${kind === "unity" ? "Unity.exe" : "UnrealEditor.exe ou UE4Editor.exe"}</label>
        <input id="editor-exe-${kind}" spellcheck="false" />
        <label for="editor-project-${kind}">Descritor absoluto ${kind === "unity" ? "ProjectSettings/ProjectVersion.txt" : "*.uproject"}</label>
        <input id="editor-project-${kind}" spellcheck="false" />
        <button id="editor-save-${kind}" class="ghost" type="button"${data.entry?.archived ? " disabled" : ""}>Conferir e salvar seleção</button>
        <label for="editor-task-${kind}">Task (opcional)</label>
        <select id="editor-task-${kind}"><option value="">Sem Task</option>${[...historyTaskLabels(data.modules || [])].map(([key, label]) =>
          `<option value="${esc(key)}">${esc(label)}</option>`).join("")}</select>
        <button id="editor-launch-${kind}" type="button" disabled>Abrir editor</button>
        <p id="editor-status-${kind}" class="muted" role="status" aria-live="polite">Sem seleção confirmada.</p>
      </fieldset>`).join("")}
    </div>
    <section class="card" id="unreal-workspace" aria-label="Build e Automation da Unreal"><p role="status">Carregando vínculo Unreal…</p></section>` : ""}
    <p><a href="#/project/${esc(pid)}/agents/${esc(stage)}">Abrir conversas, delegação e contrato de agentes</a></p>
    <div class="card"><h3>Provedores de IA (offline / simulado)</h3>
      <div class="banner warn">${esc(prov.message||"Sem conexão.")}</div>
      <p class="muted">Modo: <b>${esc(prov.mode||"offline")}</b> · conectado: <b>${prov.connected?"sim":"não"}</b> · simulado: <b>${prov.simulated?"sim":"não"}</b></p>
      <p>Veja e configure provedores em <a href="#/config">Configurações globais</a>.</p>
    </div>`;
}
async function wireConfig(pid, data, stage = "preparation") {
  const unrealHost = document.getElementById("unreal-workspace");
  const refreshUnreal = () => {
    if (unrealHost?.isConnected) {
      window.mountUnrealPanel?.(pid, [...historyTaskLabels(data.modules || [])], Boolean(data.entry?.archived), stage);
    }
  };
  refreshUnreal();
  const descriptor = document.getElementById("engine-descriptor");
  const inspect = document.getElementById("engine-inspect");
  const output = document.getElementById("engine-inspect-result");
  if (descriptor && inspect && output) {
    inspect.addEventListener("click", async () => {
      const path = descriptor.value.trim();
      if (!path) return toast("Informe o caminho relativo do descritor de jogo.");
      if (!confirm(`Ler apenas ${path} neste projeto? O arquivo não será alterado e nenhuma engine será executada.`)) return;
      inspect.disabled = true;
      try {
        const info = await api("POST", `/api/projects/${pid}/engine-inspection`, {path, confirm:true});
        output.textContent = `${info.engine} · versão/formato declarado ${info.declared_editor_version || info.descriptor_format_version} · ${info.bytes} bytes · SHA-256 ${info.sha256}. ${info.warning}`;
      } catch (e) { output.textContent = "Não foi possível inspecionar: " + e.message; }
      finally { inspect.disabled = false; }
    });
  }
  const externalButton = document.getElementById("external-engine-inspect");
  const externalPath = document.getElementById("external-engine-path");
  const externalKind = document.getElementById("external-engine-kind");
  const externalResult = document.getElementById("external-engine-result");
  if (externalButton && externalPath && externalKind && externalResult) {
    externalButton.addEventListener("click", async () => {
      const path = externalPath.value.trim();
      const engine = externalKind.value;
      if (!path) return toast("Informe o caminho absoluto do descritor externo.");
      if (!confirm(`Ler somente o descritor externo ${path} como ${engine}? Nenhuma engine será iniciada ou projeto vinculado.`)) return;
      externalButton.disabled = true;
      try {
        const info = await api("POST", `/api/projects/${pid}/engine-inspection/external`, {engine, path, confirm:true});
        externalResult.textContent = `${info.engine} · versão/formato declarado ${info.declared_editor_version || info.descriptor_format_version} · ${info.bytes} bytes · SHA-256 ${info.sha256}. ${info.warning}`;
      } catch (e) { externalResult.textContent = "Prévia externa indisponível: " + e.message; }
      finally { externalButton.disabled = false; }
    });
  }
  const discoverApps = document.getElementById("apps-discover");
  if (discoverApps) discoverApps.addEventListener("click", async () => {
    const lines = document.getElementById("apps-extra-roots").value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    const status = document.getElementById("apps-discover-status");
    const results = document.getElementById("apps-discover-results");
    if (lines.length > 4) { status.textContent = "Informe no máximo quatro caminhos extras."; return; }
    if (!confirm(`Procurar candidatos locais sem iniciar apps? Pastas extras: ${lines.length}. Somente caminhos encontrados aparecem nesta tela local; nenhum resultado será salvo automaticamente.`)) return;
    discoverApps.disabled = true;
    results.replaceChildren();
    status.textContent = "Procurando apenas nos locais selecionados…";
    try {
      const found = await api("POST", "/api/apps/discover", {confirm:true, roots:lines});
      status.textContent = `${found.candidates.length} candidato(s). ${found.limited ? "Limite de busca atingido; acrescente um caminho específico. " : ""}${found.warning}`;
      for (const item of found.candidates) {
        const li = document.createElement("li");
        const label = document.createElement("span");
        label.textContent = `${item.app} · ${item.source} · ${item.path}`;
        li.append(label);
        if (["unity", "unreal"].includes(item.app)) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "ghost small";
          button.textContent = "Usar este caminho no editor (sem executar)";
          button.onclick = () => {
            const input = document.getElementById(`editor-exe-${item.app}`);
            input.value = item.path;
            input.dispatchEvent(new Event("input")); // invalida seleção antiga
            document.getElementById(`editor-status-${item.app}`).textContent = "Revise também o descritor e salve a seleção antes de abrir.";
          };
          li.append(button);
        }
        results.append(li);
      }
    } catch (e) { status.textContent = "Busca indisponível: " + e.message; }
    finally { discoverApps.disabled = false; }
  });
  const editorKinds = ["unity", "unreal"];
  if (document.getElementById("editor-save-unity")) {
    const base = `/api/projects/${encodeURIComponent(pid)}/editor-runs`;
    let stored = {};
    try { stored = (await api("GET", base)).configurations || {}; }
    catch (e) { document.getElementById("editor-status-unity").textContent = "Editores indisponíveis: " + e.message; }
    for (const kind of editorKinds) {
      const get = name => document.getElementById(`editor-${name}-${kind}`);
      const exe = get("exe"), project = get("project"), task = get("task");
      const save = get("save"), launch = get("launch"), status = get("status");
      let revision = stored[kind]?.revision || "";
      let canOpen = kind !== "unreal" || stored[kind]?.disposable === true;
      const r0Status = "Vínculo salvo em R0. Para abrir a Unreal pelo Studio, selecione uma fixture descartável.";
      if (stored[kind]) {
        exe.value = stored[kind].executable;
        project.value = stored[kind].project_path;
        launch.disabled = !canOpen || Boolean(data.entry?.archived);
        status.textContent = canOpen ? "Seleção anterior carregada. Confira os caminhos antes de abrir." : r0Status;
      }
      const changed = () => { revision = ""; launch.disabled = true; status.textContent = "Seleção alterada. Confira e salve novamente."; };
      exe.addEventListener("input", changed); project.addEventListener("input", changed);
      save.addEventListener("click", async () => {
        const executable = exe.value.trim(), project_path = project.value.trim();
        if (!executable || !project_path) return toast("Selecione executável e descritor absolutos.");
        if (!confirm(`Ler o descritor e salvar seleção do editor ${kind}? Binário: ${executable}. Projeto: ${project_path}. Nenhum editor será iniciado agora.`)) return;
        save.disabled = launch.disabled = true;
        try {
          const updated = await api("PUT", `${base}/${kind}`, {executable, project_path, confirm:true});
          revision = updated.revision;
          canOpen = kind !== "unreal" || updated.disposable === true;
          launch.disabled = !canOpen;
          status.textContent = canOpen ? "Seleção salva. Editor e compatibilidade ainda não verificados." : r0Status;
          if (kind === "unreal") refreshUnreal();
        } catch (e) { status.textContent = "Não foi possível salvar: " + e.message; }
        finally { save.disabled = Boolean(data.entry?.archived); }
      });
      launch.addEventListener("click", async () => {
        if (!revision || launch.disabled) return;
        const executable = exe.value.trim(), project_path = project.value.trim();
        if (!confirm(`Abrir ${kind} com ${executable} e ${project_path}? Isto pode executar código e modificar/migrar o projeto com suas permissões. Faça backup; Job Object não é sandbox. Não comprova QA. Continuar?`)) return;
        launch.disabled = true;
        const [module_id, task_id] = task.value ? task.value.split("/") : ["", ""];
        try {
          const run = await api("POST", `${base}/${kind}/launch`, {revision, module_id, task_id, action:"editor", confirm:true});
          location.hash = historyLink(pid, "preparation", "run", run.id);
        } catch (e) { status.textContent = "Não foi possível abrir: " + e.message; }
        finally { launch.disabled = !canOpen || !revision || Boolean(data.entry?.archived); }
      });
    }
  }
  const scan = document.getElementById("godot-scan");
  const version = document.getElementById("godot-version");
  const select = document.getElementById("godot-candidate");
  const result = document.getElementById("godot-result");
  if (scan && version && select && result) {
    scan.addEventListener("click", async () => {
      if (!confirm("Procurar nomes fixos godot/godot4 na PATH? Esta etapa não executa binário nem abre projeto.")) return;
      scan.disabled = true; version.disabled = true;
      select.replaceChildren(new Option("Consulte e confira o caminho antes de executar", ""));
      try {
        const found = await api("POST", "/api/engines/godot/candidates", {confirm:true});
        (found.candidates || []).forEach(item => {
          const option = new Option(`${item.command} — ${item.path}`, item.command);
          option.dataset.path = item.path;
          select.add(option);
        });
        result.textContent = found.candidates.length ? "Selecione e confira o caminho antes de consultar --version. Não verifica jogo/build." : "Godot não localizado na PATH; nenhum download/instalação realizado.";
        version.disabled = !found.candidates.length;
      } catch (e) { result.textContent = "Diagnóstico indisponível: " + e.message; }
      finally { scan.disabled = false; }
    });
    version.addEventListener("click", async () => {
      const chosen = select.selectedOptions[0];
      if (!chosen || !chosen.value || !chosen.dataset.path) return toast("Selecione binário localizado na PATH.");
      if (!confirm(`Executar somente ${chosen.dataset.path} --version? Confira se confia nesse binário; não é sandbox nem valida o projeto.`)) return;
      version.disabled = true;
      try {
        const checked = await api("POST", "/api/engines/godot/version",
          {command:chosen.value,path:chosen.dataset.path,confirm:true});
        result.textContent = `Godot ${checked.version} detectado. ${checked.warning}`;
      } catch (e) { result.textContent = "Versão não comprovada: " + e.message; }
      finally { version.disabled = false; }
    });
  }
  window.setEngine = async function (pid) {
    const id = document.getElementById("eng-sel").value;
    if (!id) return toast("Nenhum perfil disponível; revise o catálogo.");
    try {
      await api("POST", `/api/projects/${pid}/engines`, { engine_id: id });
      toast("Perfil de engine salvo (adapter não conectado).");
      await renderProject(pid, "config");
    } catch (e) { toast("Não foi possível salvar o perfil: " + e.message); }
  };
}

/* ----- combos: declaração local + metadados opt-in, nunca executor ----- */
function comboDeclarationPanel(payload) {
  const items = payload.combos || [];
  const cards = items.map((c, i) => `<div class="card">
    <h3>${esc(c.gateway_alias)} · ${esc(c.mode)}</h3>
    <p>Declarado há ${esc(c.age_days)} dias (${esc(c.declared_at)}). Última comparação bem-sucedida: ${esc(c.last_success_at)}.</p>
    <p>Canário: <b>${c.canary_status === "stale" ? "DESATUALIZADO — revise a declaração" :
      c.canary_status === "unavailable" ? "NÃO FOI POSSÍVEL CONFERIR" :
      c.canary_status === "unchanged_canary" ? "SEM ALTERAÇÃO NO CANÁRIO (não prova composição ou custo)" :
      "NÃO CONFERIDO"}</b>${c.last_checked_at ? ` em ${esc(c.last_checked_at)}` : ""}.
      Revisão: <code>${esc(c.revision)}</code>.
      ${c.canary_status === "stale" && c.latest_probe_status === "unavailable" ? "Última consulta falhou; alerta de mudança anterior permanece." : ""}</p>
    <p>Membros declarados: ${c.members.map(m => esc(m.model) + " (" + esc(m.cost_class) + ")").join(", ")}.
      ${c.judge ? `Juiz adicional: ${esc(c.judge.model)} (${esc(c.judge.cost_class)}).` : ""}</p>
    <p>Estimativa declarada: ${c.declared_estimate_usd === null ? "indisponível (valor incompleto)" : esc(c.declared_estimate_usd) + " USD"}.
       Não é fatura nem teto; fusion soma membros e juiz.</p>
    ${c.last_unavailable_decision ? `<p>Última decisão de seguir sem conferência
      ${c.last_decision_from_previous_declaration ? "(DECLARAÇÃO ANTERIOR, não concede permissão atual)" : "(somente para a tentativa registrada)"}:
      ${esc(c.last_unavailable_decision.at)} para a tentativa ${esc(c.last_unavailable_decision.attempt_id)};
      última conferência bem-sucedida: ${esc(c.last_unavailable_decision.last_success_at)};
      custo potencial reconhecido: ${c.last_unavailable_decision.potential_cost_acknowledged ? "sim" : "não (somente classe local declarada)"}.</p>` : ""}
    ${c.clock_warning ? "<p>Relógio local anterior à declaração: revise a data.</p>" : ""}
    <div class="actions"><button type="button" class="ghost" onclick="editCombo(${i})">Revisar declaração</button>
      <button type="button" class="ghost" onclick="checkCombo(${i})">Conferir /v1/models (opt-in)</button></div>
  </div>`).join("");
  return `<div class="card"><h2>Combos do gateway — declarações locais</h2>
    <p><b>Composição declarada pelo Dev, NÃO verificada no gateway.</b> Nenhum combo pode executar Task nesta versão.
    A leitura desta tela não consulta /v1/models. Comparação igual não prova que os membros continuam iguais.</p>
    <p><b>Limites do canário:</b> trocar membros por outros de mesma capacidade e janela pode passar despercebido.
    A cota free_quota pode acabar ou passar a cobrar sem mudar capacidade ou janela. Canário verde não confirma custo zero.</p>
    <p>Se /v1/models estiver indisponível, a conferência ficará indisponível, não "igual".
    Uma futura tentativa de Agent exigirá pergunta específica ao Dev; não existe execução nem aprovação de tentativa nesta tela.
    Mudança detectada exige redeclaração. Nenhuma decisão aqui autoriza Agent Runtime.</p>
    ${cards || "<p>Nenhuma declaração local. Você pode registrar uma após conferir metadados do tier no gateway local.</p>"}
    <h3>Declarar ou revisar composição</h3>
    <p>Formato JSON restrito: gateway_alias (ID do tier), mode (fallback, round-robin ou fusion),
       members na ordem declarada com model, cost_class e estimate_usd (texto decimal ou null).
       Fusion exige judge com os mesmos três campos. Não inclua chaves, prompts nem dados pessoais.
       Configure antes o endereço HTTPS ou loopback confiável; a consulta opt-in envia a chave do cofre a esse serviço. Em preview remoto, o localhost é o servidor, não o seu PC.</p>
    <label for="combo-json">Declaração JSON (sem credenciais)</label>
    <textarea id="combo-json" spellcheck="false" placeholder='{"gateway_alias":"meu-tier","mode":"fallback","members":[{"model":"modelo-a","cost_class":"free_quota","estimate_usd":null}]}'></textarea>
    <button type="button" id="combo-save" onclick="saveCombo()">Prévia, confirmação e fotografia local</button>
    <div id="combo-result" role="status" aria-live="polite" class="muted"></div>
  </div>`;
}

function settingsNavigation(section) {
  const accounts = section === "accounts" ? "#/config/accounts" : window.LiaV2Shell?.accountsHref || "#/config/accounts";
  return `<nav class="settings-nav" aria-label="Configurações">
    <a href="#/config"${section === "providers" ? ' aria-current="page"' : ""}>Provedores de IA</a>
    <a href="${accounts}"${section === "accounts" ? ' aria-current="page"' : ""}>Contas e agentes</a>
    <a href="#/config/engines"${section === "engines" ? ' aria-current="page"' : ""}>Engines</a>
  </nav>`;
}

const enginePluginSources = {
  engine: "Instalação da engine", marketplace: "Pasta Marketplace da engine", project: "Projeto",
  additional: "Pasta adicional", missing: "Descritor ausente", ambiguous: "Origem ambígua",
};
const enginePluginStates = {
  enabled: "Habilitado", disabled: "Desabilitado", excluded: "Excluído para o alvo", missing: "Ausente",
  ambiguous: "Ambíguo", blocked: "Bloqueado", unknown: "Indeterminado",
};

function enginePluginState(value) {
  return Object.hasOwn(enginePluginStates, value) ? enginePluginStates[value] : enginePluginStates.unknown;
}

function enginePluginLabel(source) {
  return Object.hasOwn(enginePluginSources, source) ? enginePluginSources[source] : "Origem indeterminada";
}

function engineDependencyFilter(value) {
  return value === true ? "Aplicável" : value === false ? "Fora dos filtros" : "Indeterminado";
}

function enginePluginRow(plugin, selected, atSelectionLimit, canPlan) {
  const status = ([target, record]) => `<div><dt>${target}</dt><dd>
    <strong>${enginePluginState(record?.state)}</strong>${record?.reason ? ` · ${esc(record.reason)}` : ""}</dd></div>`;
  const dependencies = plugin.dependencies || [];
  return `<li class="engine-plugin">
    <h3>${esc(plugin.name || plugin.id)}</h3>
    <p class="muted"><code>${esc(plugin.id)}</code> · ${enginePluginLabel(plugin.source)}${plugin.version ? ` · ${esc(plugin.version)}` : ""}</p>
    <dl class="engine-targets">${[["Editor", plugin.editor], ["Shipping", plugin.shipping]].map(status).join("")}</dl>
    ${canPlan ? `<label class="engine-plugin-pick"><input type="checkbox" data-engine-plugin="${esc(plugin.id)}"${selected ? " checked" : atSelectionLimit ? " disabled" : ""}>
      Incluir ${esc(plugin.name || plugin.id)} na prévia</label>` : ""}
    ${plugin.descriptor || dependencies.length ? `<details>
      <summary>Descritor e dependências (${dependencies.length})</summary>
      ${plugin.descriptor ? `<p><code>${esc(plugin.descriptor)}</code></p>` : ""}
      ${dependencies.length ? `<ul>${dependencies.map(item => `<li><code>${esc(item.id)}</code> · ${item.optional ? "opcional" : "obrigatória"}
        · Editor: ${engineDependencyFilter(item.editor)} · Shipping: ${engineDependencyFilter(item.shipping)}</li>`).join("")}</ul>` : '<p class="muted">Sem dependências declaradas.</p>'}
    </details>` : ""}
  </li>`;
}

function enginePluginPlan(plan) {
  const headings = { ready: "Prévia disponível", blocked: "Prévia bloqueada", no_changes: "Nenhuma mudança necessária" };
  const changes = plan.changes || [], blockers = plan.blockers || [];
  const files = plan.affected_files || [], risks = plan.risks || [], dependencies = plan.dependencies || [];
  const heading = Object.hasOwn(headings, plan.status) ? headings[plan.status] : "Prévia indisponível";
  return `<div class="banner ${plan.status === "blocked" ? "warn" : "info"}">
    <h3>${heading}</h3>
    ${changes.length ? `<h4>Alterações propostas</h4><ul>${changes.map(change => `<li><code>${esc(change.id)}</code> · ${esc(change.reason)}</li>`).join("")}</ul>` : ""}
    ${blockers.length ? `<h4>Bloqueios</h4><ul>${blockers.map(item => `<li>${item.id ? `<code>${esc(item.id)}</code> · ` : ""}${esc(item.message)}</li>`).join("")}</ul>` : ""}
    ${files.length ? `<h4>Arquivos afetados</h4><ul>${files.map(file => `<li><code>${esc(file)}</code></li>`).join("")}</ul>` : ""}
    ${dependencies.length ? `<details><summary>Dependências transitivas (${dependencies.length})</summary>
      <ul>${dependencies.map(item => `<li><code>${esc(item.id)}</code> · ${item.optional ? "opcional" : "obrigatória"} · ${enginePluginState(item.state)}</li>`).join("")}</ul></details>` : ""}
    ${risks.length ? `<h4>Riscos</h4><ul>${risks.map(risk => `<li>${esc(risk)}</li>`).join("")}</ul>` : ""}
    ${plan.restart_required ? "<p>A aplicação exigiria reiniciar o editor.</p>" : ""}
    ${plan.apply_blockers?.length ? `<ul>${plan.apply_blockers.map(blocker => `<li>${esc(blocker)}</li>`).join("")}</ul>` : ""}
    <p>Prévia somente. Nenhum arquivo foi alterado.</p>
    ${plan.can_apply && plan.plan_revision ? '<button type="button" id="engines-apply-plan">Aplicar na fixture</button>' : ""}
  </div>`;
}

let engineDraft;
async function renderEngineSettings(initialProject) {
  const current = beginRender();
  view.innerHTML = `<div class="engines-view">
    <h1>Configurações — Engines</h1>
    ${settingsNavigation("engines")}
    <section class="card" aria-labelledby="engines-install-heading">
      <h2 id="engines-install-heading">Instalações locais</h2>
      <h3>Unreal</h3>
      <div id="engines-installs" role="status">Verificando instalações Unreal…</div>
      <div class="actions"><button id="engines-reload-installs" type="button" class="ghost">Atualizar instalações Unreal</button>
        <button id="engines-scan" type="button" class="ghost">Buscar executáveis das engines</button></div>
      <p id="engines-scan-status" class="muted" role="status">A busca identifica candidatos para Unreal, Godot e Unity.</p>
      <ul id="engines-candidates" class="clean"></ul>
    </section>
    <section class="card" aria-labelledby="engines-plugins-heading">
      <h2 id="engines-plugins-heading">Plugins Unreal por projeto</h2>
      <label for="engines-project">Projeto no Studio</label>
      <select id="engines-project" disabled><option value="">Carregando projetos…</option></select>
      <div class="actions"><button id="engines-reload-projects" type="button" class="ghost" hidden>Atualizar projetos</button></div>
      <div id="engines-project-links" class="actions"></div>
      <p id="engines-inventory-status" role="status" class="muted"></p>
      <div id="engines-inventory" hidden>
        <p class="muted">Editor e Shipping mostram estimativas pelos descritores. O estado carregado depende do editor e do build.</p>
        <div id="engines-issues"></div>
        <div id="engines-profile" class="engine-profile" hidden>
          <div><h3 id="engines-profile-name"></h3>
            <p id="engines-profile-plugins" class="muted"></p></div>
          <button id="engines-plan-profile" type="button">Prévia do perfil</button>
        </div>
        <div class="engine-inventory-toolbar">
          <div class="engine-search">
            <label for="engines-filter">Buscar plugins por nome, ID, origem ou dependência</label>
            <input id="engines-filter" type="text" inputmode="search" autocomplete="off" maxlength="160" />
          </div>
          <div id="engines-selected-plugins" class="actions" hidden>
            <button id="engines-plan-selection" type="button" class="ghost" disabled>Prévia da seleção</button>
            <span id="engines-selection-count" class="muted" role="status"></span>
          </div>
        </div>
        <div id="engines-plan-result" aria-live="polite"></div>
        <div class="engine-pager">
          <p id="engines-page-status" class="muted" role="status"></p>
          <div id="engines-pages" class="actions" role="group" aria-label="Paginação de plugins" hidden>
            <button id="engines-prev" type="button" class="ghost">Anterior</button>
            <button id="engines-next" type="button" class="ghost">Próxima</button>
          </div>
        </div>
        <ul id="engines-plugin-list"></ul>
      </div>
    </section>
  </div>`;
  const get = name => document.getElementById(`engines-${name}`);
  const project = get("project"), inventoryStatus = get("inventory-status"), inventoryPanel = get("inventory");
  const filter = get("filter"), list = get("plugin-list"), planResult = get("plan-result");
  const profilePlan = get("plan-profile"), selectionPlan = get("plan-selection");
  const previous = get("prev"), next = get("next");
  const selection = new Set();
  const pageSize = 12;
  const maxSelection = 20;
  let inventory, page = 0, inventoryVersion = 0, planVersion = 0, projectVersion = 0;
  let applyingPlan = false;
  const panel = trackSettingsDraft(() => {
    engineDraft = {project: project.value, filter: filter.value, plugins: [...selection],
      binding: inventory?.binding_revision, revision: inventory?.inventory_revision};
  });
  const inventoryEndpoint = pid => `/api/projects/${encodeURIComponent(pid)}/unreal/plugins`;

  async function loadInstalls() {
    const button = get("reload-installs"), output = get("installs");
    button.disabled = true;
    output.textContent = "Verificando instalações Unreal…";
    try {
      const { installs } = await api("GET", "/api/engines/unreal/installs");
      if (!current()) return;
      output.innerHTML = installs.length ? `<ul class="clean">${installs.map(item => `<li>
        <strong>${item.verified ? `Unreal ${esc(item.version)}` : "Instalação com verificação incompleta"}</strong>
        · <code>${esc(item.root)}</code>${item.problem ? ` · ${esc(item.problem)}` : ""}
      </li>`).join("")}</ul>` : '<p class="empty">Nenhuma instalação Unreal identificada.</p>';
    } catch (e) {
      if (current()) output.textContent = `Não foi possível verificar instalações Unreal. ${e.message}`;
    } finally { if (current()) button.disabled = false; }
  }

  get("scan").onclick = async () => {
    const button = get("scan"), output = get("scan-status"), candidates = get("candidates");
    button.disabled = true;
    output.textContent = "Buscando executáveis locais…";
    candidates.innerHTML = "";
    try {
      const result = await api("POST", "/api/apps/discover", { confirm: true, roots: [] });
      if (!current()) return;
      const engines = new Map([["godot", "Godot"], ["unity", "Unity"], ["unreal", "Unreal"]]);
      const found = result.candidates.filter(item => engines.has(item.app));
      candidates.innerHTML = found.map(item => `<li><strong>${engines.get(item.app)}</strong>
        · <code>${esc(item.path)}</code>${item.source ? ` · ${esc(item.source)}` : ""}</li>`).join("");
      output.textContent = found.length ? "Candidatos encontrados. As versões destes executáveis aguardam verificação."
        : result.warning || "Nenhum executável de engine encontrado nas pastas consultadas.";
    } catch (e) {
      if (current()) output.textContent = `Não foi possível buscar executáveis. ${e.message}`;
    } finally { if (current()) button.disabled = false; }
  };

  function hasPlanRevision() {
    return Boolean(inventory?.binding_revision && inventory?.inventory_revision);
  }

  function updatePlanControls(busy = false) {
    profilePlan.disabled = busy || applyingPlan || !hasPlanRevision() || !inventory?.profile?.id;
    selectionPlan.disabled = busy || applyingPlan || !hasPlanRevision() || !selection.size;
    if (applyingPlan) {
      for (const input of list.querySelectorAll("input[data-engine-plugin]")) input.disabled = true;
    }
    get("selection-count").textContent = `${selection.size} de até ${maxSelection} plugins selecionados`;
  }

  function clearPlan() {
    planVersion++;
    planResult.innerHTML = "";
    updatePlanControls();
  }

  function renderPage() {
    const query = filter.value.trim().toLowerCase();
    const plugins = inventory.plugins.filter(plugin => !query || [plugin.id, plugin.name, enginePluginLabel(plugin.source),
      ...(plugin.dependencies || []).map(item => item.id)].join(" ").toLowerCase().includes(query));
    const pages = Math.ceil(plugins.length / pageSize), start = page * pageSize;
    get("page-status").textContent = plugins.length === 1 ? "1 plugin" : plugins.length ? `${start + 1}–${Math.min(start + pageSize, plugins.length)} de ${plugins.length} plugins`
      : query ? "Nenhum plugin corresponde à busca." : "Nenhum plugin encontrado neste projeto.";
    list.innerHTML = plugins.slice(start, start + pageSize).map(plugin =>
      enginePluginRow(plugin, selection.has(plugin.id), selection.size === maxSelection, hasPlanRevision())).join("");
    get("pages").hidden = pages < 2;
    previous.disabled = page === 0;
    next.disabled = page + 1 >= pages;
  }

  async function loadInventory(restore = false) {
    if (applyingPlan) return;
    const version = ++inventoryVersion, pid = project.value;
    const stillCurrent = () => current() && version === inventoryVersion && pid === project.value;
    panel.restored = false;
    inventory = null;
    inventoryPanel.hidden = true;
    selection.clear();
    filter.value = "";
    page = 0;
    clearPlan();
    get("project-links").innerHTML = pid ? `<a href="${godotLink(pid, "preparation")}">Abrir Godot do projeto</a>
      <a href="#/project/${encodeURIComponent(pid)}/config/preparation">Configurar vínculos Unreal e Unity</a>
      <button id="engines-reload-inventory" type="button" class="ghost">Atualizar inventário</button>` : "";
    if (!pid) {
      inventoryStatus.textContent = "Selecione um projeto para consultar o inventário.";
      panel.restored = true;
      return;
    }
    const retry = get("reload-inventory");
    retry.disabled = true;
    retry.onclick = () => loadInventory();
    inventoryStatus.textContent = "Carregando inventário Unreal…";
    try {
      const data = await api("GET", inventoryEndpoint(pid));
      if (!stillCurrent()) return;
      if (data.status === "unlinked") {
        inventoryStatus.textContent = "Este projeto ainda não tem vínculo Unreal. Configure o vínculo para consultar os plugins.";
        panel.restored = true;
        return;
      }
      if (data.schema_version !== 1 || data.status !== "available" || !Array.isArray(data.plugins)) {
        throw new Error("Contrato do inventário indisponível.");
      }
      inventory = data;
      if (restore === true && engineDraft?.project === pid) {
        filter.value = engineDraft.filter;
        if (hasPlanRevision() && engineDraft.binding === data.binding_revision &&
            engineDraft.revision === data.inventory_revision) {
          const available = new Set(data.plugins.map(plugin => plugin.id));
          for (const id of engineDraft.plugins) if (available.has(id)) selection.add(id);
        }
      }
      const projectName = data.project?.name || "Projeto Unreal";
      const installation = data.installation?.verified ? `Unreal ${data.installation.version}` : "Instalação com verificação incompleta";
      const mode = data.project?.mode === "r0" ? "R0 · somente leitura" : data.project?.mode === "fixture" ? "Fixture descartável" : "";
      inventoryStatus.textContent = [projectName, installation, mode].filter(Boolean).join(" · ");
      const issues = data.issues || [];
      get("issues").innerHTML = issues.length ? `<details><summary>Avisos do inventário (${issues.length})</summary>
        <ul>${issues.map(issue => `<li>${issue.plugin ? `<code>${esc(issue.plugin)}</code> · ` : ""}${esc(issue.message)}</li>`).join("")}</ul></details>` : "";
      get("profile").hidden = !data.profile;
      get("profile-name").textContent = data.profile?.name || "";
      get("profile-plugins").textContent = (data.profile?.plugins || []).join(" · ");
      get("selected-plugins").hidden = !hasPlanRevision();
      updatePlanControls();
      renderPage();
      inventoryPanel.hidden = false;
      panel.restored = true;
    } catch (e) {
      if (!stillCurrent()) return;
      inventoryStatus.textContent = `Inventário indisponível. ${e.message}`;
      if (restore) retry.onclick = () => loadInventory(true);
    } finally { if (stillCurrent()) retry.disabled = false; }
  }

  async function loadProjects() {
    const version = ++projectVersion, reload = get("reload-projects");
    reload.disabled = true;
    inventoryStatus.textContent = "Carregando projetos…";
    try {
      const { projects } = await api("GET", "/api/projects");
      if (!current() || version !== projectVersion) return;
      const selected = projects.find(entry => initialProject
        ? encodeURIComponent(entry.id) === initialProject : entry.id === (project.value || engineDraft?.project));
      project.innerHTML = '<option value="">Selecione um projeto</option>' + projects.map(entry =>
        `<option value="${esc(entry.id)}">${esc(entry.name)}${entry.archived ? " · arquivado" : ""}</option>`).join("");
      project.disabled = !projects.length;
      project.value = selected?.id || "";
      reload.hidden = Boolean(projects.length);
      if (projects.length) await loadInventory(true);
      else inventoryStatus.textContent = "Nenhum projeto cadastrado no Studio.";
    } catch (e) {
      if (!current() || version !== projectVersion) return;
      inventoryStatus.textContent = `Não foi possível listar projetos. ${e.message}`;
      reload.hidden = false;
    } finally { if (current() && version === projectVersion) reload.disabled = false; }
  }

  async function previewPlugins(input) {
    if (!current() || !hasPlanRevision() || applyingPlan) return;
    const version = ++planVersion, pid = project.value;
    const { binding_revision, inventory_revision } = inventory;
    const stillCurrent = () => current() && version === planVersion && pid === project.value;
    updatePlanControls(true);
    planResult.textContent = "Preparando prévia…";
    try {
      const request = { binding_revision, inventory_revision, ...input };
      const result = await api("POST", `${inventoryEndpoint(pid)}/plan`, request);
      if (!stillCurrent()) return;
      planResult.innerHTML = enginePluginPlan(result);
      if (result.can_apply && result.plan_revision) get("apply-plan").onclick = () => applyPluginPlan(result, request, pid, stillCurrent);
    } catch (e) {
      if (stillCurrent()) planResult.textContent = `Não foi possível preparar a prévia. ${e.message}`;
    } finally { if (stillCurrent()) updatePlanControls(); }
  }

  async function applyPluginPlan(plan, request, pid, stillCurrent) {
    if (!stillCurrent() || applyingPlan || !plan.can_apply) return;
    const file = plan.affected_files.join(", ");
    const changes = plan.changes.map(item => item.id).join(", ");
    if (!confirm(["Aplicar a prévia à fixture?", "Projeto " + inventory.project.name, "Arquivo " + file,
      "Plugins para Editor " + changes, "Confirme que o editor está fechado. O Studio salvará uma cópia de recuperação."].join("\n"))) return;
    applyingPlan = true;
    get("apply-plan").disabled = true;
    project.disabled = get("reload-inventory").disabled = filter.disabled = previous.disabled = next.disabled = true;
    updatePlanControls(true);
    try {
      const result = await api("POST", `${inventoryEndpoint(pid)}/apply`, {...request, plan_revision: plan.plan_revision, confirm: true});
      if (!stillCurrent()) return;
      applyingPlan = false;
      await loadInventory();
      if (!current() || project.value !== pid) return;
      planResult.innerHTML = `<div class="banner info"><h3>Prévia aplicada na fixture</h3>
        <p><code>${esc(result.descriptor)}</code> foi atualizado. Abra o editor novamente para conferir os plugins.</p>
        <p>Cópia de recuperação no projeto do Studio <code>${esc(result.backup)}</code></p></div>`;
    } catch (e) {
      if (stillCurrent()) planResult.textContent = `Não foi possível aplicar a prévia. ${e.message} Atualize o inventário para revisar.`;
    } finally {
      applyingPlan = false;
      if (current()) {
        project.disabled = filter.disabled = false;
        get("reload-inventory").disabled = false;
        if (inventory) renderPage();
        updatePlanControls();
      }
    }
  }

  get("reload-installs").onclick = loadInstalls;
  get("reload-projects").onclick = loadProjects;
  project.onchange = () => loadInventory();
  filter.oninput = () => { page = 0; renderPage(); };
  previous.onclick = () => { if (!previous.disabled) { page--; renderPage(); if (previous.disabled) next.focus(); } };
  next.onclick = () => { if (!next.disabled) { page++; renderPage(); if (next.disabled) previous.focus(); } };
  list.onchange = event => {
    if (applyingPlan) return;
    const id = event.target.dataset.enginePlugin;
    if (!id) return;
    if (event.target.checked && selection.size < maxSelection) selection.add(id);
    else selection.delete(id);
    for (const input of list.querySelectorAll("input[data-engine-plugin]")) {
      input.disabled = !input.checked && selection.size === maxSelection;
    }
    clearPlan();
  };
  profilePlan.onclick = () => inventory?.profile?.id && previewPlugins({ profile: inventory.profile.id });
  selectionPlan.onclick = () => selection.size && previewPlugins({ plugin_ids: [...selection] });
  await Promise.all([loadInstalls(), loadProjects()]);
}

/* ----- global config ----- */
// Somente neste documento. Nunca copie o formulário inteiro ou a chave do cofre.
let comboDraft = "";
let modeDraft = null;
let savedMode;
let addressDraft = null;
let savedAddress = "";

function captureProviderDraft() {
  const field = document.getElementById("combo-json");
  const mode = document.getElementById("mode-sel");
  const address = document.getElementById("gateway-address");
  if (address) addressDraft = address.value === savedAddress ? null : address.value;
  if (field) comboDraft = field.value;
  if (mode) modeDraft = mode.value === savedMode ? null : mode.value;
}

function hasUnsavedChanges() {
  captureSettingsDraft(captureProviderDraft);
  for (const chat of projectChats.values()) if (chat.draft) return true;
  if (pendingSubmissions || skillDrafts.size || documentDrafts.size ||
      comboDraft || modeDraft || addressDraft !== null ||
      settingsDraft?.hasDrafts?.() || (typeof accountDraft !== "undefined" && accountDraft?.dirty) ||
      window.LiaV2ProjectDialog?.hasDrafts() || window.LiaV2Settings?.hasDrafts()) return true;

  if (document.getElementById("np-intent")?.value ?? homeIdea) return true;
  const draft = creationDialog && creationFields();
  if (draft && (draft.name || draft.location || draft.intent || (draft.route && draft.route !== "chat") ||
      draft.type !== PROJECT_TYPES.keys().next().value)) return true;
  const filled = fields => fields.some(([, value]) => value !== "");
  if (bootstrapProject && filled(bootstrapFields())) return true;
  for (const [id, fields] of bootstrapDrafts) {
    if (id !== bootstrapProject && filled(fields)) return true;
  }
  return false;
}

window.addEventListener("beforeunload", event => {
  if (hasUnsavedChanges()) event.preventDefault();
});

async function renderGlobalConfig() {
  const current = beginRender();
  let settings, catalog, comboDeclarations, gateway;
  try {
    settings = await api("GET", "/api/providers/settings");
    catalog = (await api("GET", "/api/providers")).catalog;
    comboDeclarations = await api("GET", "/api/combos/declarations");
    gateway = await api("GET", "/api/gateway/connection");
  } catch (e) {
    if (!current()) return;
    captureSettingsDraft(captureProviderDraft);
    settingsDraft = null;
    view.innerHTML = `${settingsNavigation("providers")}<div class="banner danger">Erro: ${esc(e.message)}</div><a class="btn" href="#/recovery">Verificar integridade dos dados</a>`;
    return;
  }
  if (!current()) return;
  // Uma atualização pode terminar enquanto o usuário continua editando.
  captureSettingsDraft(captureProviderDraft);
  const panel = trackSettingsDraft(captureProviderDraft);
  const cat = catalog.map(c => `<div class="card">
    <h3>${esc(c.name)} ${pill(c.kind)}</h3>
    <p class="muted">Status: ${esc(c.status)} · simulado: ${c.simulated?"sim":"não"}</p>
    <ul class="clean">
      <li><b>Requer:</b> ${esc(c.requires)}</li>
      <li><b>Custo:</b> ${esc(c.cost)}</li>
      <li><b>Dados:</b> ${esc(c.data_egress)}</li>
      <li><b>Fonte:</b> <span class="tag">${esc(c.source)}</span></li>
      <li>${esc(c.note)}</li>
    </ul></div>`).join("");
  view.innerHTML = `<h1>Configurações — provedores de IA</h1>
    ${settingsNavigation("providers")}
    <div class="banner warn">A execução de tarefas continua <b>simulada</b>. Chave somente no cofre do sistema operacional (se disponível), nunca no JSON. Consultas opt-in enviam a chave ao endereço escolhido apenas para obter metadados, sem inferência. Nenhum modelo está aprovado; custo e Tools não foram verificados.</div>
    <div class="card"><h3>Modo de IA</h3>
      <select id="mode-sel">${["offline","local","cloud","combined"].map(m=>`<option ${m===settings.mode?"selected":""}>${m}</option>`).join("")}</select>
      <p class="muted">offline (padrão, sem inferência) · local (serviço instalado, diagnóstico) · cloud (rota escolhida, guia) · combined (ambas, com cuidado de não duplicar dados).</p>
      <div class="row" style="margin-top:10px"><button onclick="saveMode()">Salvar modo</button></div>
    </div>
    <div class="card"><h3>Diagnóstico manual: serviço local neste computador</h3>
      <p>Consulta apenas a lista anunciada por <code>127.0.0.1:11434</code> no computador que executa o Studio. Em um preview remoto, não consulta o seu PC. Não envia documentos, não executa modelo e não ativa IA. Alguns modelos anunciados podem usar nuvem; a lista não comprova custo nem funcionamento.</p>
      <button id="local_model-probe-button" class="ghost" onclick="probeLocalModel()">Verificar serviço local (somente leitura)</button>
      <div id="local_model-probe-result" class="muted" role="status" aria-live="polite"></div>
    </div>
    <div class="card"><h3>Conexão de IA (metadados, não execução)</h3>
      <p>O endereço é salvo neste computador. Chave: ${gateway.has_key ? "presente no cofre" : "ausente"};
      cofre: ${gateway.vault_available ? "disponível" : "indisponível neste sistema"}.
      Apenas HTTPS ou HTTP em loopback. Em preview remoto, não use uma chave pessoal: o servidor não é o seu PC.
      Trocar endereço exige uma nova chave. Nenhuma consulta automática, fallback ou custo autorizado.</p>
      <label for="gateway-address">Endereço base</label>
      <input id="gateway-address" type="url" autocomplete="off" value="${esc(addressDraft ?? gateway.address ?? "")}" placeholder="https://servidor.example" />
      <label for="gateway-key">Chave (nunca exibida após salvar)</label>
      <input id="gateway-key" type="password" autocomplete="new-password" value="" />
      <div class="actions"><button type="button" onclick="saveGateway()">Salvar no cofre</button>
      <button type="button" class="ghost" onclick="loadGatewayModels()">Consultar /v1/models (opt-in)</button>
      <button type="button" class="ghost" onclick="revokeGateway()">Revogar conexão</button></div>
      <div id="gateway-result" role="status" aria-live="polite"></div>
    </div>
    ${comboDeclarationPanel(comboDeclarations)}
    <h2>Catálogo (não conectado)</h2>
    <div class="grid">${cat}</div>`;
  savedMode = settings.mode;
  savedAddress = gateway.address ?? "";
  const modeSelect = document.getElementById("mode-sel");
  const comboField = document.getElementById("combo-json");
  if (modeSelect) modeSelect.value = modeDraft ?? savedMode;
  if (comboField) comboField.value = comboDraft;
  panel.restored = true;
  window.saveGateway = async function () {
    const address = document.getElementById("gateway-address").value.trim();
    const keyField = document.getElementById("gateway-key");
    const output = document.getElementById("gateway-result");
    if (!address || !keyField.value) return (output.textContent = "Informe endereço e chave.");
    if (!confirm(`Salvar conexão com ${address}? O endereço ficará neste computador e a chave no cofre do Windows. Esta ação não executa modelo.`)) return;
    try {
      gateway = await api("PUT", "/api/gateway/connection", {address, key:keyField.value, confirm:true});
      savedAddress = gateway.address ?? address;
      if (addressDraft === address) addressDraft = null;
      keyField.value = "";
      output.textContent = "Conexão salva; nenhuma inferência ativada.";
    } catch (e) { output.textContent = e.message; }
    finally { keyField.value = ""; }
  };
  window.revokeGateway = async function () {
    const output = document.getElementById("gateway-result");
    if (!confirm("Revogar a conexão? A chave será excluída do cofre e o endereço apagado. Declarações locais não serão apagadas.")) return;
    try {
      gateway = await api("DELETE", "/api/gateway/connection", {confirm:true});
      savedAddress = "";
      addressDraft = null;
      if (!current()) return;
      document.getElementById("gateway-address").value = "";
      document.getElementById("gateway-key").value = "";
      output.textContent = "Conexão revogada. Nenhuma consulta disponível.";
    } catch (e) { output.textContent = e.message; }
  };
  window.loadGatewayModels = async function () {
    const output = document.getElementById("gateway-result");
    if (!gateway.address || !confirm(`Consultar ${gateway.address}/v1/models? O serviço escolhido receberá sua chave. Não executa modelo.`)) return;
    try {
      const result = await api("POST", "/api/gateway/models", {confirm:true});
      output.replaceChildren();
      const intro = document.createElement("p");
      intro.textContent = result.warning;
      output.append(intro);
      const list = document.createElement("ul");
      for (const m of result.models) {
        const item = document.createElement("li");
        item.textContent = `${m.id}: ${m.kind === "fallback_chain" ? "cadeia de fallback" : m.kind === "single_model" ? "modelo único declarado" : "tipo desconhecido"} — Tools não testadas, não aprovado`;
        list.append(item);
      }
      output.append(list);
    } catch (e) { output.textContent = e.message; }
  };
  window.editCombo = function (index) {
    const c = comboDeclarations.combos[index];
    if (!c) return;
    const data = {gateway_alias:c.gateway_alias, mode:c.mode, members:c.members};
    if (c.mode === "fusion") data.judge = c.judge;
    const field = document.getElementById("combo-json");
    field.value = JSON.stringify(data, null, 2);
    field.focus();
  };
  window.checkCombo = async function (index) {
    const c = comboDeclarations.combos[index];
    if (!c || !confirm(`Consultar metadados de ${c.gateway_alias} no endereço configurado? Confirme que o serviço é confiável: receberá sua chave do cofre. Não executa modelo.`)) return;
    try {
      const result = await api("POST", "/api/combos/check", {tier_id:c.gateway_alias, confirm:true});
      if (!current()) return;
      await renderGlobalConfig();
      const output = document.getElementById("combo-result");
      if (output) output.textContent = result.status === "stale" ?
        (result.latest_probe_status === "unavailable" ? "Consulta indisponível; alteração anterior continua desatualizada. Revise e declare novamente." :
          "Alteração detectada: revise e declare novamente.") :
        result.status === "unavailable" ? "Não foi possível conferir. Não trate o último resultado como atual." :
        "Canário sem alteração; composição, cota e custo continuam NÃO verificados.";
    } catch (e) {
      const output = document.getElementById("combo-result");
      if (output) output.textContent = "Não foi possível consultar o tier: " + e.message;
    }
  };
  window.saveCombo = async function () {
    const field = document.getElementById("combo-json");
    const output = document.getElementById("combo-result");
    const button = document.getElementById("combo-save");
    if (!field || !button || !output) return;
    button.disabled = true;
    try {
      const submitted = field.value;
      const declaration = JSON.parse(submitted);
      const summary = await api("POST", "/api/combos/preview", {declaration});
      const targets = summary.members.map(m => `${m.model} (${m.cost_class})`).join(", ");
      const judge = summary.judge ? `; juiz adicional: ${summary.judge.model} (${summary.judge.cost_class})` : "";
      const total = summary.declared_estimate_usd === null ? "INCOMPLETO" : summary.declared_estimate_usd + " USD";
      if (!confirm(`Declaração NÃO verificada de ${summary.gateway_alias} (${summary.mode}): ${targets}${judge}.\nEstimativa declarada: ${total}, NÃO é fatura/teto.\nConfirme que o serviço configurado é confiável: receberá sua chave do cofre para consulta de /v1/models. Gravar declaração?`)) return;
      const cost = summary.declared_potential_external_cost;
      if (cost && !confirm("free_quota pode acabar; membros/juiz podem cobrar. Reconhece o risco de custo POTENCIAL? Isso NÃO autoriza execução.")) return;
      const old = comboDeclarations.combos.find(c => c.gateway_alias === summary.gateway_alias);
      await api("POST", "/api/combos/declarations", {
        declaration, expected_revision:old ? old.canary_revision : null,
        confirm:true, allow_potential_cost:cost,
      });
      captureSettingsDraft(captureProviderDraft);
      if (comboDraft === submitted) {
        comboDraft = "";
        field.value = "";
      }
      if (!current()) return;
      await renderGlobalConfig();
      const updated = document.getElementById("combo-result");
      if (updated) updated.textContent = "Declaração salva com fotografia de metadados; Agent Runtime permanece desligado.";
    } catch (e) { output.textContent = "Declaração NÃO salva: " + e.message; }
    finally { button.disabled = false; }
  };
  window.probeLocalModel = async function () {
    const button = document.getElementById("local_model-probe-button");
    const result = document.getElementById("local_model-probe-result");
    button.disabled = true;
    result.textContent = "Consultando somente o serviço local…";
    try {
      const data = await api("POST", "/api/providers/local-model/probe", { confirm: true });
      if (data.status === "detected") {
        result.innerHTML = `<p>${esc(data.message)}</p>${data.models.length
          ? `<ul>${data.models.map(name => `<li>${esc(name)}</li>`).join("")}</ul>`
          : "<p>Nenhum modelo anunciado. Instale um modelo separadamente, se desejar.</p>"}`;
      } else {
        result.textContent = data.message;
      }
    } catch (e) { result.textContent = "Diagnóstico indisponível: " + e.message; }
    finally { button.disabled = false; }
  };
  window.saveMode = async function () {
    const mode = document.getElementById("mode-sel").value;
    try {
      await api("PUT", "/api/providers/settings", { mode });
      savedMode = mode;
      if (modeDraft === mode) modeDraft = null;
      toast("Preferência salva; nenhum provedor foi conectado.");
    } catch (e) { toast("Não foi possível salvar a preferência: " + e.message); }
  };
}

/* Comandos de janela: sem ponte privilegiada JS→Python, disponíveis só no webview. */
function showDesktopReload() {
  if (typeof window.pywebview === "undefined") return;
  const button = document.getElementById("desktop-reload");
  if (button) button.hidden = false;
}
function reloadDesktop() {
  if (confirm("Recarregar a interface? Rascunhos não salvos serão perdidos.")) location.reload();
}
window.addEventListener("pywebviewready", showDesktopReload);
showDesktopReload();

/* ----------------------- boot ----------------------- */
window.LiaV2Settings?.appearance?.();
navigate();
