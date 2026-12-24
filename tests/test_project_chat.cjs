"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const read = name => fs.readFileSync(path.join(__dirname, "../app/static", name), "utf8");
const source = read("project-chat.js");
assert.match(read("index.html"), /src="\/static\/project-chat\.js"/);
assert.match(read("app.js"), /LiaConversation\.mount\(pid, state\)/);
assert.doesNotMatch(source, /innerHTML|localStorage|sessionStorage|Authorization|\.outerHTML/);

class Node {
  constructor(tag) { Object.assign(this, {tag, children: [], isConnected: true, textContent: ""}); }
  append(...nodes) { this.children.push(...nodes); for (const n of nodes) n.parentElement = this; }
  prepend(...nodes) { this.children.unshift(...nodes); for (const n of nodes) n.parentElement = this; }
  before(node) {
    const parent = this.parentElement;
    parent.children.splice(parent.children.indexOf(this), 0, node);
    node.parentElement = parent;
  }
  add(option) { this.append(option); this.value ||= option.value; }
  get options() { return this.children; }
  get all() { return [this, ...this.children.flatMap(n => n.all)]; }
  replaceChildren(...nodes) { this.children = []; this.value = ""; this.append(...nodes); }
  get lastElementChild() { return this.children.at(-1); }
  remove() {
    const parent = this.parentElement;
    parent.children.splice(parent.children.indexOf(this), 1);
    this.parentElement = null;
    this.isConnected = false;
  }
  hidePopover() { this.closed = true; }
  replaceWith(node) {
    const parent = this.parentElement;
    parent.children[parent.children.indexOf(this)] = node;
    node.parentElement = parent;
  }
  setAttribute(k, v) { this[k] = v; }
  focus() { this.focused = true; }
  scrollIntoView(options) { this.scrolled = options; }
  addEventListener(name, handler) { this["on" + name] = handler; }
  contains(node) { return this.all.includes(node); }
  click() { if (!this.disabled) return this.onclick(); }
}
const principal = {agent: "codex", account_id: "a", effort: "", model: ""};
const chosen = {available: true, selection: principal};
const executor = {...principal, account_id: "b", name: "Revisão"};
const plan = {objective: "<em>Texto</em>", paths: ["guia.md"], verify: "Conferir links", mode: "edit"};
async function fixture({empty, denied, consentResult, claude, moved, unavailable, profile = "Pessoal", turns = [],
  respond, clipboard, code = source, share, diff, roles, selection, suspended, warning, recovery, confirm = () => true, replyHeight = 0, initialTop = 250,
  state = {draft: "Organize"}} = {}) {
  const calls = [];
  const root = new Node("div"), input = new Node("textarea"), send = new Node("button");
  const options = new Node("div"), more = new Node("aside");
  more.append(options);
  const composer = input.parentElement = new Node("section");
  const scroll = Object.assign(new Node("div"), {scrollTop: initialTop, clientHeight: 250,
    getBoundingClientRect: () => ({top: 40})});
  Object.defineProperty(scroll, "scrollHeight", {configurable: true, get: () =>
    500 + (root.all.some(n => n.className === "chat-markdown") ? replyHeight : 0)});
  const item = {id: "id", message: "Organize", principal: {...principal, name: "Oficina"}, executor, plan,
    state: "proposed", card: "c"};
  const window = {LiaV2Shell: {accountsHref: "#/config/v2/accounts"}};
  window.ResizeObserver = class {
    constructor(callback) { this.callback = callback; }
    observe(target) { target.resize = () => this.callback([{target}]); }
  };
  const prefs = {roles: empty ? {chat: {}, coordinator: {}, executors: []} :
    {chat: chosen, coordinator: chosen, executors: [{selection: executor, available: true}]},
    revision: "rev", configured: ["chat"], options: [
      {agent: "codex", account_id: "a", models: {alpha: ["low", "medium"]}, reason: null},
      {agent: "codex", account_id: "b", models: {beta: ["high", "xhigh"]}, reason: null},
      {agent: "codex", account_id: "unlinked", models: {}, reason: null}]};
  const setup = {owner: "ready", next: empty ? "account" : "ready", clis: [{agent: "codex", available: true}],
    accounts: empty ? [] : [{agent: "codex", id: "a", name: "Oficina"},
      {agent: "codex", id: executor.account_id, name: executor.name}],
    discoverable_accounts: empty ? [{ref: "opaque", label: profile, agent: "codex", busy: false},
      {ref: "other", label: "Outra", agent: "codex", busy: true}] : []};
  if (moved) {
    setup.accounts.push({id: "moved", agent: "codex", name: "Anterior", profile_issue: "Pasta alterada."});
    setup.discoverable_accounts.push({agent: "codex", label: "Perfil", state: "unavailable", reason: "Redirecionamento."});
  }
  if (unavailable) {
    for (const account of setup.accounts) account.state = "unavailable";
    setup.discoverable_accounts.push({agent: null, label: "Perfil do Studio", state: "unavailable",
      reason: "Pasta redirecionada."});
    setup.clis.push({agent: "claude", available: false, reason: "Cliente ausente."});
    setup.discoverable_accounts.push({agent: "claude", ref: "valid", label: "Perfil padrão"});
  }
  if (claude) {
    setup.accounts.unshift({agent: "claude", id: "c", name: "Claude"});
    if (claude === "only") prefs.roles.executors = [];
    prefs.roles.executors.unshift({available: true, selection: {...principal, agent: "claude", account_id: "c"}});
  }
  roles?.(prefs);
  const api = async (method, url, data, headers) => {
    calls.push([method, url, data && JSON.parse(JSON.stringify(data)), headers]);
    if (url === "/api/setup") return setup;
    if (url === "/api/setup/accounts/create") return data.consent_id === "native" ? {id: "new"} :
      {state: "preview", action: "create_account", subject_digest: "criar"};
    if (url === "/api/agent-accounts/new/login") return {};
    if (url === "/api/agent-accounts/moved/remove") {
      setup.accounts = setup.accounts.filter(item => item.id !== "moved");
      return {removed: true};
    }
    if (url === "/api/preferences/roles") return method === "PUT" && !data.consent_id
      ? {state: "preview", action: "role_preferences", subject_digest: "roles"} : prefs;
    if (url === "/api/consents" && data.action === "cancel") return {state: "denied"};
    if (url === "/api/consents") return {id: data.action === "inspect_account" ? "inspect" : "native", state: "pending"};
    if (["/api/consents/native", "/api/consents/inspect"].includes(url))
      return consentResult || {state: denied === true || url === "/api/consents/" + denied ? "denied" : "approved"};
    if (url === "/api/setup/accounts/adopt") return data.consent_id === "native" ? {id: "a"} :
      {state: "preview", action: data.consent_id ? "adopt_account" : "inspect_account",
        subject_digest: data.consent_id ? "d" : "consulta"};
    if (url.endsWith("/probe")) return {models: ["Exemplo"]};
    if (url.endsWith("/diff")) return {diff: diff || "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-antes\n+<script>"};
    if (url === "/api/conversation/projects") return {};
    if (url !== "/api/projects/p/conversation") throw Error(url);
    if (method === "GET") return {turns, share, selection, suspended, warning, recovery};
    if (data.action === "suspend_selection") return {suspended: true};
    if (data.action === "selection") return {selection: data.selection};
    if (data.action === "context") return {share: data.share};
    if (respond) return respond(data, item);
    if (data.action === "message") return item;
    if (data.action === "authorize") return {...item, pending: {action: "development_scope", subject_digest: "d"}};
    if (data.action === "confirm") return {...item, state: "review", files: ["guia.md"], run_id: "run"};
    if (data.action === "adjust") return {...item, state: "discarded"};
    throw Error("ação inesperada");
  };
  const document = {addEventListener(name, fn) { this["on" + name] = fn; }, createElement: tag => Object.assign(new Node(tag), {
    getBoundingClientRect: () => ({top: 40 + 450 - scroll.scrollTop})
  }), getElementById: id => ({
    "lia-chat-options": options, "lia-chat-more": more, "project-conversation": root, "lia-chat-scroll": scroll, "lia-chat-send": send, "lia-chat-prompt": input})[id]};
  const copies = [], timers = [];
  vm.runInNewContext(code, {window, api, URL, renderProject: pid => calls.push(["reopen", pid]),
    navigator: {clipboard: clipboard || {writeText: text => copies.push(text)}},
    crypto: {randomUUID: () => "abc"}, document,
    // Releituras de conta (5 s ou mais) ficam guardadas para o teste disparar.
    setTimeout: (fn, ms) => ms >= 5000 ? timers.push({fn, ms}) : setImmediate(fn), Option: class extends Node {
      constructor(label, value) { super("option"); this.value = value; this.textContent = label; }
    }, LiaV2: {
      confirm: (title, action, message) => confirm(message),
      iconButton: (symbol, label) => Object.assign(new Node("button"), {title: label, "aria-label": label}),
      button: text => Object.assign(new Node("button"), {textContent: text})}});
  await window.LiaConversation.mount("p", state);
  const find = label => [...root.all, ...options.all, ...composer.all].find(n =>
    n.tag === "button" && n.children.some(c => c.textContent === label)) ||
    [...root.all, ...options.all, ...composer.all].find(n => n.textContent === label);
  return {root, options, calls, copies, timers, input, send, setup, prefs, mode: composer.all.find(n => n.className === "chat-modes"),
    composer, window, document, scroll, find};
}

// Executa o trecho de JavaScript da jornada sobre os nós criados por mount.
// A geometria real continua sendo responsabilidade da homologação no Windows.
const journey = fs.readFileSync(path.join(__dirname, "../tools/homologa_janela.py"), "utf8")
  .match(/^DOM = """([\s\S]*?)"""/m)[1];

function journeyDOM(view, script = journey) {
  const {document, root, composer, input, scroll, options} = view;
  const more = options.parentElement;
  const menu = new Node("div");
  menu.append(new Node("button"));
  const shell = read("app.js");
  assert.match(shell, /LiaV2\.iconButton\("more", "Mais"\)[\s\S]*getElementById\("lia-chat-menu"\)\.append\(more\)/);
  const byId = id => shell.includes('id="' + id + '"') &&
    (id === "lia-chat-menu" ? menu : document.getElementById(id));
  if (!scroll.contains(root)) scroll.append(root);
  const nodes = [menu, more, composer, input, scroll].flatMap(n => n.all);
  function query(all, selector) {
    const [part, ...rest] = selector.split(" ");
    const hits = all.filter(n => {
      if (part.startsWith("#")) return n === byId(part.slice(1)) || n.id === part.slice(1);
      if (part === "details[open]") return n.tag === "details" && n.open;
      if (!part.startsWith(".")) return n.tag === part;
      const [name, pseudo] = part.slice(1).split(":");
      return n.className?.split(" ").includes(name) &&
        (!pseudo || pseudo === "last-child" && n === n.parentElement.lastElementChild);
    });
    return rest.length ? query(hits.flatMap(n => n.all.slice(1)), rest.join(" ")) : hits;
  }
  for (const node of nodes) {
    node.querySelectorAll = selector => query(node.all.slice(1), selector);
    node.querySelector = selector => node.querySelectorAll(selector)[0];
    node.getAttribute = key => node[key];
    node.getClientRects = () => node.hidden ? [] : [{}];
    const card = node.className?.includes("chat-account-choice");
    node.innerText = (card ? node.all.slice(1) : node.all).map(n => n.textContent).join("");
    if (card) node.textContent = node.innerText;
  }
  document.querySelectorAll = selector => query(nodes, selector);
  document.querySelector = selector => document.querySelectorAll(selector)[0];
  return expression => vm.runInNewContext("(() => {" + script + "\nreturn (" + expression + ");})()",
    {document, innerWidth: 760, innerHeight: 700});
}

test("Exemplos preenchem sem enviar nem apagar um rascunho", async () => {
  const v = await fixture({state: {draft: ""}});
  const examples = v.root.all.find(n => n.className?.includes("chat-examples"));
  assert.ok(!examples.hidden && examples.children.length === 2);
  assert.ok(v.root.all.some(n => /Conversar só lê.*Pedir tarefa.*autorização/.test(n.textContent)));
  examples.children[0].click();
  assert.equal(v.input.value, examples.children[0].textContent);
  assert.ok(v.input.focused && examples.hidden);
  examples.children[1].click();
  assert.equal(v.input.value, examples.children[0].textContent);
  assert.ok(v.calls.every(c => c[0] === "GET"));
});

test("Conversa vazia orienta sem enviar, respeita a conta e sai ao chegar o primeiro turno", async () => {
  const view = await fixture({state: {draft: ""}});
  const hint = v => v.root.all.find(n => n.className === "chat-start" && !n.hidden);
  assert.match(hint(view).textContent, /Escreva.*Enviar/);
  assert.ok(view.calls.every(c => c[0] === "GET"));
  view.input.value = "Organize";
  view.input.oninput();
  assert.match(hint(view).textContent, /Revise.*Enviar/);
  view.find("Pedir tarefa").click();
  assert.match(hint(view).textContent, /plano/);
  await view.send.click();
  assert.ok(!hint(view) && view.find("Autorizar e iniciar"));
  assert.match(hint(await fixture({empty: true})).textContent, /Vincular conta/);
  assert.ok(!hint(await fixture({warning: "Conversa indisponível"})));
});

test("Resumo em português e valores técnicos só em Detalhes", async () => {
  const stat = "guia.md | 4 +++-\n 1 file changed, 3 insertions(+), 1 deletion(-)";
  const v = await fixture({turns: [{id: "a", state: "review", message: "Guia", plan,
    executor: {...executor, effort: "high"}, files: ["guia.md"], stat}]});
  assert.ok(v.find("1 arquivo alterado, 3 linhas adicionadas, 1 linha removida."));
  assert.ok(v.root.all.some(n => n.textContent.includes("Esforço Alto")));
  assert.equal(v.find(stat).parentElement.tag, "details");
  assert.equal(v.find("Esforço do executor · high").parentElement.tag, "details");
});

test("Recusa preserva a entrega e oferece nova tentativa. Até três arquivos abrem juntos", async () => {
  for (const count of [1, 3, 4]) {
    const item = {id: "a", message: "Guia", kind: "task", plan, executor, state: "review", card: "a",
      files: Array(count).fill("guia.md"), run_id: "run"};
    const v = await fixture({turns: [item], respond: body => {
      if (body.action === "reject") return {...item, pending: {action: "owner_review", subject_digest: "sha"}};
      assert.equal(body.action, "confirm_reject");
      return {...item, state: "cancelled", reason: "Nada aplicado", card: "b"};
    }});
    assert.equal(v.root.all.find(n => n.ontoggle).open, count <= 3);
    assert.equal(v.root.all.find(n => n.className === "chat-heading")["data-review"], "true");
    await v.find("Recusar entrega").click();
    assert.ok(v.find("Entrega recusada") && v.find("Tentar de novo") && v.find("Nada aplicado"));
    assert.ok(!v.find("Aplicar ao projeto"));
  }
});

test("A entrega aceita põe a aplicação junto das alterações e mantém uma única decisão", async () => {
  const turn = {id: "id", message: "Guia", plan, executor, state: "review", card: "a",
    files: ["guia.md"], stat: "1 arquivo", answer: "Guia criado.", run_id: "run"};
  const done = {...turn, state: "completed", card: "b"};
  const live = await fixture({turns: [turn], respond: body => body.action === "accept"
    ? {...turn, pending: {action: "accept_delivery", subject_digest: "sha"}} : done});
  assert.ok(!live.find("Aplicar ao projeto"));
  await live.find("Aceitar entrega").click();
  assert.equal(live.root.all.find(n => n.className === "chat-heading").scrolled.block, "nearest");
  for (const view of [live, await fixture({turns: [done]})]) {
    const card = view.root.all.find(n => n.className === "chat-result");
    const changes = view.find("Ver alterações");
    assert.ok(changes && card.contains(changes) && view.find("Resumo das alterações"));
    assert.equal(card.all.filter(n => n.textContent === "Aplicar ao projeto").length, 1);
    assert.ok(card.all.indexOf(changes) < card.all.indexOf(view.find("Aplicar ao projeto")));
    assert.ok(card.all.every(n => !/Evidências do Git|\(diff\)/.test(n.textContent)));
  }
});

test("A jornada encontra os controles e o resultado no chat montado", async () => {
  const turn = {id: "t", message: "Guia", executor, plan, state: "proposed", card: "a"};
  const v = await fixture({turns: [turn]});
  v.setup.accounts[0].name = "Conta do Studio";
  const defaults = v.prefs.roles;
  v.prefs.roles = {chat: {}, coordinator: {}, executors: defaults.executors};
  await v.find("Atualizar contas").click();
  const initial = journeyDOM(v);
  assert.ok(initial("selected(chat) && task.disabled && send.disabled && !configured()"));
  assert.equal(initial("roles").parentElement.parentElement, initial("manage").parentElement);
  assert.equal(initial("account"), v.find("Conversar, planejar e executar tarefas"));
  v.prefs.roles = defaults;
  await initial("account").click();
  const dom = journeyDOM(v);
  for (const name of ["menu", "more", "manage", "roles", "account", "choice", "send", "input", "scroll",
    "history", "turns.length===1", "last", "heading", "title", "chat", "task", "q('#lia-chat-status')", "configured()",
    "action('Autorizar e iniciar')", "action('Ajustar')"]) assert.ok(dom(name), name);
  dom("task").click();
  assert.ok(dom("selected(task) && !selected(chat)"));
  assert.equal(journeyDOM(v, journey.replace(".chat-modes button", ".v2-composer select"))("task"), undefined);

  const delivery = {...turn, state: "review", files: ["guia.md"], answer: "Guia criado.", run_id: "run"};
  const review = await fixture({turns: [delivery]});
  const details = review.root.all.find(n => n.ontoggle);
  details.open = true;
  details.children[1].textContent = "+# Atlas";
  const check = journeyDOM(review);
  assert.ok(check("action('Aceitar entrega') && diff && changes && reply"));
  const rect = (top, bottom) => () => ({top, bottom, left: 10, right: 700});
  const pre = check("changes");
  const toggle = check("diff");
  let clicks = 0;
  toggle.onclick = () => { clicks++; details.open = !details.open; };
  assert.equal(check("checkDiffToggle()"), true);
  assert.equal(clicks, 2);
  assert.equal(pre.scrolled.block, "end");
  details.open = false;
  assert.equal(check("checkDiffToggle()"), false);
  details.open = true;
  pre.append(Object.assign(new Node("span"), {className: "diff-added", firstChild: {}, textContent: "+# Atlas"}));
  review.scroll.getBoundingClientRect = rect(50, 350);
  let line = rect(240, 260);
  review.document.createRange = () => ({setStart() {}, setEnd() {}, getClientRects: () => [{}],
    getBoundingClientRect: line});
  pre.getBoundingClientRect = rect(230, 351);
  assert.equal(check("diffVisible()"), false);
  pre.getBoundingClientRect = rect(230, 350);
  assert.equal(check("diffVisible()"), true);
  line = rect(340, 351);
  assert.equal(check("diffVisible()"), false);
  assert.match(fs.readFileSync(path.join(__dirname, "../tools/homologa_janela.py"), "utf8"),
    /self\.step\("diff", "checkDiffToggle\(\)", "diffVisible\(\) && actionsVisible\(\)"\)/);
  assert.equal(check("completed('Guia criado.')"), false);
  const done = await fixture({turns: [{...delivery, state: "completed"}]});
  assert.ok(journeyDOM(done)("completed('Guia criado.') && action('Aplicar ao projeto')"));
});

test("A jornada recusa conversa abaixo de 42% e decisão cortada por um pixel", async () => {
  const v = await fixture({turns: [{id: "t", message: "Guia", executor, plan, state: "proposed"}]});
  const dom = journeyDOM(v);
  const rect = (top, height) => () => ({top, height, bottom: top + height, left: 10, right: 700});
  for (const n of v.root.all) n.getBoundingClientRect = rect(60, 44);
  v.input.getBoundingClientRect = rect(400, 44);
  v.send.getBoundingClientRect = rect(500, 44);
  v.scroll.getBoundingClientRect = rect(50, 294);
  assert.ok(dom("compact() && decisionVisible()"));
  v.scroll.getBoundingClientRect = rect(50, 293);
  assert.equal(dom("compact()"), false);
  dom("action('Ajustar')").getBoundingClientRect = rect(300, 44);
  assert.equal(dom("actionsVisible()"), false);
  assert.equal(dom("decisionVisible()"), false);
});

test("Vínculo indisponível permite remover e repetir a descoberta sem consultar o CLI", async () => {
  const {find, calls, options: root} = await fixture({empty: true, moved: true});
  assert.ok(find("Pasta alterada."));
  assert.ok(find("Redirecionamento."));
  assert.ok(!root.all.some(n => n.tag === "button" && n.children.some(c => /Anterior|Perfil/.test(c.textContent))));
  await find("Remover vínculo e localizar novamente").click();
  assert.ok(!find("Pasta alterada."));
  assert.equal(calls.filter(c => c[1] === "/api/setup").length, 2);
  assert.deepEqual(calls.filter(c => c[0] === "POST").map(c => c[1]), ["/api/agent-accounts/moved/remove"]);
});

test("Perfis indisponíveis ficam sem cartão de uso no Chat e no Início", async () => {
  const {options: root, mode, window, calls} = await fixture({unavailable: true});
  assert.equal(typeof window.LiaConversation.consent, "function");
  const panel = window.LiaConversation.homeAccounts();
  panel.open = true;
  await panel.ontoggle();
  for (const view of [root, panel]) {
    assert.ok(view.all.some(n => n.textContent === "Pasta redirecionada."));
    assert.ok(view.all.some(n => n.textContent === "Cliente ausente."));
    assert.ok(!view.all.some(n => n.className?.includes("chat-account-choice") || n.textContent.includes("undefined")));
  }
  assert.ok(mode.hidden);
  assert.ok(calls.every(c => c[0] === "GET"));
});

test("Sem conta, só rascunho, cartões com nome legível antes do login e modelos locais", async () => {
  const {input, send, mode, options: root, calls, find} = await fixture({empty: true, profile: "Perfil do Studio abc123"});
  assert.equal(input.value, "Organize");
  input.value = "Texto ainda não enviado";
  input.oninput();
  input.onkeydown({key: "Enter", ctrlKey: true, preventDefault() {}});
  assert.ok(!input.disabled && send.disabled && mode.hidden);
  assert.ok(!find("Vincular conta").hidden && send.hidden);
  assert.equal(find("Vincular conta").popoverTargetElement, root.parentElement);
  assert.equal(input.value, "Texto ainda não enviado");
  assert.ok(calls.every(c => c[0] === "GET"));
  const card = find("Usar conta existente");
  assert.equal(card.tag, "button");
  assert.ok(card.contains(find("Codex · Conta do Studio")));
  assert.ok(!root.all.some(n => /abc123/.test(n.textContent)));
  const index = label => root.all.indexOf(find(label));
  assert.ok(index("Usar conta existente") < index("Entrar com Codex"));
  assert.ok(index("Entrar com Codex") < index("Buscar modelos locais"));
});

test("Conta ocupada, consulta e adoção por referência com consentimentos distintos", async () => {
  const {find, calls, send} = await fixture({empty: true});
  assert.equal(send.disabled, true);
  assert.equal(find("Conta ocupada").disabled, true);
  assert.ok(find("Entrar com Codex"));
  await find("Usar conta existente").click();
  const requests = calls.filter(c => c[0] === "POST");
  assert.deepEqual(requests[0][2], {ref: "opaque", name: "Pessoal"});
  assert.deepEqual(requests[1][2], {action: "inspect_account", subject_digest: "consulta"});
  assert.deepEqual(requests[2][2], {ref: "opaque", name: "Pessoal", consent_id: "inspect"});
  assert.deepEqual(requests[3][2], {action: "adopt_account", subject_digest: "d"});
  assert.deepEqual(requests[4][2], {ref: "opaque", name: "Pessoal", consent_id: "native"});
  assert.equal(requests[4][3], undefined);
  assert.equal(requests.length, 5);
});

test("Fechar o painel revoga somente a prévia pendente", async () => {
  const {window, calls} = await fixture({empty: true});
  const panel = window.LiaConversation.homeAccounts();
  panel.open = true;
  await panel.ontoggle();
  const pending = panel.all.find(n => n.textContent === "Codex · Pessoal").parentElement.click();
  await new Promise(setImmediate);
  assert.equal(calls.at(-1)[1], "/api/consents");
  panel.open = false;
  await pending;
  assert.deepEqual(calls.at(-1).slice(0, 3), ["POST", "/api/consents", {action: "cancel", subject_digest: "consulta"}]);
  assert.equal(calls.filter(c => c[1] === "/api/setup/accounts/adopt").length, 1);
});

test("No Início a adoção vem antes do projeto, com as duas confirmações da janela", async () => {
  const {window, calls} = await fixture({empty: true, profile: "Perfil do Studio abc123"});
  const panel = window.LiaConversation.homeAccounts();
  panel.open = true;
  await panel.ontoggle();
  const choice = panel.all.find(n => n.textContent === "Codex · Conta do Studio").parentElement;
  assert.equal(choice.tag, "button");
  const pending = choice.click();
  await Promise.resolve();
  assert.ok(choice.disabled);
  await new Promise(setImmediate);
  assert.ok(panel.all.some(n => n.textContent === "Confirme a consulta da conta no Windows."));
  assert.equal(calls.at(-1)[2].action, "inspect_account");
  await pending;
  assert.deepEqual(calls.filter(c => c[0] === "POST").map(c => c[2]), [
    {ref:"opaque", name:"Conta do Studio"},
    {action:"inspect_account", subject_digest:"consulta"},
    {ref:"opaque", name:"Conta do Studio", consent_id:"inspect"},
    {action:"adopt_account", subject_digest:"d"},
    {ref:"opaque", name:"Conta do Studio", consent_id:"native"},
  ]);
  assert.ok(panel.all.some(n => n.textContent.includes("Conta vinculada.")));
  assert.ok(panel.children[0].focused);
});

test("Claude exige terminal antes do envio e Codex continua elegível mesmo em segundo lugar", async () => {
  for (const claude of ["only", "both"]) {
    const {options: root, mode, calls} = await fixture({claude});
    const warning = () => root.all.some(node => node.textContent.includes("Claude por assinatura exige o terminal interativo"));
    assert.equal(warning(), false);
    await root.all.find(n => n.textContent === "Como usar Claude").parentElement.click();
    assert.ok(warning());
    assert.equal(!mode.children.find(o => o.textContent === "Pedir tarefa").disabled, claude === "both");
    assert.ok(calls.every(c => c[0] === "GET"));
  }
});

test("A conta selecionada configura os papéis pela janela, sem trocar o provedor em silêncio", async () => {
  const {find, calls, composer} = await fixture({claude: "both"});
  assert.ok(!calls.some(c => c[0] === "PUT"));
  const roles = find("Configurar papéis em todos os projetos").parentElement;
  assert.ok(!roles.open && roles.contains(find("Conversar, planejar e executar tarefas")));
  await find("Conversar, planejar e executar tarefas").click();
  assert.ok(composer.all.some(n => n.textContent.includes("Conta padrão · Oficina")));
  const updates = calls.filter(c => c[0] === "PUT");
  assert.equal(updates.length, 2);
  assert.equal(calls.filter(c => c[1] === "/api/consents" && c[2].action === "role_preferences").length, 1);
  assert.deepEqual(updates[1][2], {...updates[0][2], consent_id: "native"});
  assert.deepEqual(updates[0], ["PUT", "/api/preferences/roles", {
    version: 1, revision: "rev", roles: {chat: principal, coordinator: principal, executors: [principal]}
  }, undefined]);
});

test("Reenvio de chat em modo tarefa exige a confirmação da conta efetiva", async () => {
  const selection = {...principal, account_id: "b", model: "beta", effort: "high"};
  for (const allow of [false, true]) {
    const questions = [];
    const v = await fixture({selection, confirm: text => { questions.push(text); return allow; },
      turns: [{id:"old", kind:"chat", principal, message:"Repita", state:"blocked", card:"a"}],
      respond: (_, item) => ({...item, id:"new"})});
    await v.find("Pedir tarefa").click();
    assert.ok(v.find("Oficina · Modelo padrão · Esforço padrão"));
    await v.find("Tentar de novo").click();
    assert.match(questions[0], /Revisão · beta · Alto/);
    assert.ok(v.find(allow ? "Revisão · beta · Alto" : "Oficina · Modelo padrão · Esforço padrão"));
    assert.deepEqual(v.calls.filter(c => c[0] === "POST").map(c => c[2]),
      allow ? [{id:"old", action:"retry", card:"a", selection}] : []);
    assert.equal(v.input.value, "Organize");
    if (!allow) {
      await v.send.click();
      assert.deepEqual(v.calls.at(-1)[2], {action:"message", id:"abc", kind:"task", selection:principal,
        message:"Organize", confirm:true});
    }
  }
});

test("Recusar o reenvio de tarefa ou de chat local preserva o destino do rascunho", async () => {
  const selection = {...principal, account_id:"b", model:"beta", effort:"high"};
  for (const local of [false, true]) {
    const questions = [];
    const v = await fixture({selection, confirm: text => { questions.push(text); return false; },
      turns:[{id:"old", kind:local ? "chat" : "task", principal, message:"Repita", state:"blocked", card:"a"}]});
    if (local) {
      await v.find("Buscar modelos locais").click();
      await v.find("Usar modelo local").click();
      await v.find("Pedir tarefa").click();
    }
    const before = v.calls.length;
    await v.find("Tentar de novo").click();
    assert.match(questions.at(-1), local ? /modelo Exemplo/ : /Oficina · Modelo padrão · Esforço padrão/);
    assert.equal(v.calls.length, before);
    assert.equal(v.input.value, "Organize");
    await v.send.click();
    assert.deepEqual(v.calls.at(-1)[2], {action:"message", id:"abc", kind:local ? "task" : "chat",
      selection:local ? principal : selection, message:"Organize", confirm:true});
  }
});

test("Recuperar mensagens exige confirmação e reabre o projeto sem reenviar", async () => {
  for (const allow of [false, true]) {
    const v = await fixture({warning:"Mensagem inválida.", recovery:{revision:"rev", invalid:1},
      turns:[{id:"ok", kind:"chat", message:"Pergunta", state:"working", run_id:"run", card:"a"}],
      confirm: text => allow && /original/.test(text), respond: () => ({recovered:true})});
    assert.ok(v.send.disabled);
    await v.find("Recuperar mensagens válidas").click();
    assert.deepEqual(v.calls.slice(1), allow ? [
      ["POST", "/api/projects/p/conversation", {action:"recover", revision:"rev", confirm:true}, undefined],
      ["reopen", "p"]] : []);
    assert.ok(v.send.disabled);
  }
});

test("O histórico parcial permanece visível e não inicia operações", async () => {
  const warning = "Confira Dados locais.";
  const turns = [{kind: "chat", id: "t", message: "Oi", state: "completed", answer: "Olá"}];
  const v = await fixture({warning, turns});
  assert.ok(v.find(warning) && v.find("Olá"));
  assert.ok(v.send.disabled);
  assert.equal(v.calls.length, 1);
});

test("Mais só cria o perfil e inicia o login após a confirmação", async () => {
  for (const denied of [true, false]) {
    const v = await fixture({denied});
    await v.find("Entrar com Codex").click();
    const posts = v.calls.filter(c => c[0] === "POST");
    assert.deepEqual(posts.map(c => c[1]), ["/api/setup/accounts/create", "/api/consents",
      ...denied ? [] : ["/api/setup/accounts/create", "/api/agent-accounts/new/login"]]);
    assert.equal(posts[1][2].action, "create_account");
    if (!denied) assert.equal(posts[2][2].consent_id, "native");
  }
});

test("O aviso separa a conta fixa da nova Principal e a repetição envia a escolha exibida", async () => {
  const selection = {...principal, account_id: "b", model: "beta", effort: "high"};
  const v = await fixture({selection, turns: [{kind: "chat", state: "blocked", id: "id", card: "c", message: "Oi"}]});
  await v.find("Conversar, planejar e executar tarefas").click();
  assert.ok(v.composer.all.some(n => /Conta padrão · Oficina.*Nesta conversa · Revisão/.test(n.textContent)));
  await v.find("Tentar de novo").click();
  assert.deepEqual(v.calls.at(-1)[2], {action: "retry", id: "id", card: "c", selection});
});

test("Recusar a substituição mantém o rascunho e o cartão", async () => {
  for (const [action, state] of [["Ajustar", "proposed"], ["Rever pedido", "blocked"]]) {
    let asked = false;
    const v = await fixture({turns: [{kind: "task", id: "id", message: "Anterior", state, card: "c"}],
      confirm: () => { asked = true; return false; }});
    await v.find(action).click();
    assert.ok(asked);
    assert.equal(v.input.value, "Organize");
    assert.ok(!v.calls.some(c => c[2]?.action === "adjust"));
  }
});

test("Adoção recusada termina antes da segunda fase", async () => {
  const {find, calls} = await fixture({empty: true, denied: true});
  await find("Usar conta existente").click();
  assert.equal(calls.filter(c => c[1] === "/api/setup/accounts/adopt").length, 1);
  assert.ok(!calls.some(c => c[0] === "PUT"));
});

test("Recusar o vínculo depois da consulta não adota nem seleciona a conta", async () => {
  const {window, calls} = await fixture({empty: true, denied: "native"});
  const panel = window.LiaConversation.homeAccounts();
  panel.open = true;
  await panel.ontoggle();
  const card = panel.all.find(n => n.textContent === "Usar conta existente" && n.tag === "span").parentElement;
  await card.click();
  assert.ok(!card.disabled && panel.all.some(n => n.textContent.includes("recusada")));
  assert.deepEqual(calls.filter(c => c[1] === "/api/setup/accounts/adopt").map(c => c[2].consent_id),
    [undefined, "inspect"]);
  assert.ok(!calls.some(c => c[0] === "PUT"));
});

test("Foco na abertura, no atalho e no envio. Uma parada de cópia por histórico", async () => {
  const v = await fixture({turns: Array.from({length: 24}, (_, i) =>
    ({id: String(i), message: "Guia", answer: "Resposta", state: "completed"}))});
  assert.ok(v.input.focused);
  journeyDOM(v);
  const group = v.document.querySelectorAll("#lia-chat-scroll .chat-copy-button");
  assert.equal(group.length, 48);
  assert.equal(group.filter(b => b.tabIndex === 0).length, 1);
  group[0].onkeydown({key: "ArrowUp", preventDefault() {}});
  assert.ok(group.at(-1).focused);
  assert.equal(group.filter(b => b.tabIndex === 0).length, 1);
  v.input.focused = false;
  v.document.onkeydown({key: "m", altKey: true, preventDefault() {}});
  assert.ok(v.input.focused);
  v.input.focused = false;
  await v.send.click();
  assert.ok(v.input.focused);
  assert.match(read("index.html"), /Ir para a mensagem/);
  assert.match(read("app.js"), /title="Mensagem .Alt\+M/);
});

test("Alt+M ignora AltGr e não dispara com um diálogo aberto", async () => {
  const v = await fixture();
  const press = extra => {
    let prevented = false;
    v.input.focused = false;
    v.document.onkeydown({key: "m", altKey: true, preventDefault() { prevented = true; }, ...extra});
    return prevented || v.input.focused;
  };
  v.document.querySelector = () => undefined;
  assert.equal(press({ctrlKey: true}), false, "AltGr chega como Ctrl+Alt");
  v.document.querySelector = selector => selector === "dialog[open]" ? new Node("dialog") : undefined;
  assert.equal(press(), false, "diálogo aberto");
  v.document.querySelector = () => undefined;
  assert.equal(press(), true);
});

test("Plano em texto, clique duplo, diff e foco", async () => {
  const {find, send, calls, mode, root} = await fixture();
  mode.children[1].click();
  await Promise.all([send.click(), send.click()]);
  assert.ok(find(plan.objective));
  assert.equal(calls.at(-1)[2].kind, "task");
  const button = find("Autorizar e iniciar");
  await Promise.all([button.click(), button.click()]);
  assert.deepEqual(calls.filter(c => c[0] === "POST").map(c => c[2].action),
    ["message", "authorize", "development_scope", "confirm"]);
  assert.deepEqual(calls.at(-1)[2], {id: "id", action: "confirm", subject_digest: "d", consent_id: "native"});
  assert.ok(find("Aguardando aceite").focused);
  assert.ok(find("Aceitar entrega"));
  assert.equal(find("Cancelar tarefa"), undefined, "a confirmação encerrada deixou um botão no cartão");
  const diff = root.all.find(n => n.ontoggle);
  diff.open = true;
  await diff.ontoggle();
  assert.equal(find("+<script>").className, "diff-added");
  assert.equal(find("-antes\n").className, "diff-removed");
  // Linhas seguidas da mesma cor viram um elemento só. O cabeçalho continua sem cor.
  const header = root.all.find(n => n.tag === "span" && n.textContent.includes("+++ b/x\n"));
  assert.equal(header.className, "");
});

test("Negação não inicia a tarefa e Ajustar devolve o rascunho", async () => {
  const {find, send, calls, input, composer, mode} = await fixture({denied: true});
  mode.children[1].click();
  await send.click();
  await find("Autorizar e iniciar").click();
  assert.ok(composer.all.some(node => node.textContent.includes("recusada")));
  assert.ok(!calls.some(c => c[2]?.action === "confirm"));
  await find("Ajustar").click();
  assert.equal(input.value, "Organize");
  assert.ok(input.focused);
});

async function checkConsentNotice(code, state) {
  const notice = 'Cancele o pedido "Segurança do Windows" que ficou aberto. A operação já foi negada.';
  const view = await fixture({code, consentResult: {state, notice: state === "approved" ? null : notice},
    respond(body, item) {
      if (body.action === "message") return item;
      if (body.action === "authorize") return {...item, pending: {action: "development_scope", subject_digest: "d"}};
      if (body.action === "cancel") return {...item, state: "cancelled", card: "next"};
      throw Error("ação inesperada");
    }});
  view.mode.children[1].click();
  await view.send.click();
  const pending = view.find("Autorizar e iniciar").click();
  if (state !== "expired") {
    await new Promise(setImmediate);
    const cancel = view.find("Cancelar tarefa");
    assert.ok(cancel);
    cancel.click();
    cancel.click();
  }
  await pending;
  const card = view.root.all.find(n => n.className?.includes("chat-result"));
  assert.equal(card.all.filter(n => n.textContent === notice).length, state === "approved" ? 0 : 1);
  assert.equal(view.calls.filter(c => c[2]?.action === "cancel").length, state === "expired" ? 0 : 1);
  assert.ok(!view.calls.some(c => c[2]?.action === "confirm"));
  if (state !== "expired") assert.ok(view.find("Cancelada"));
}

test("Cancelamento e expiração avisam uma vez no cartão e ignoram aprovação tardia", async () => {
  for (const state of ["denied", "expired", "approved"]) await checkConsentNotice(source, state);
  for (const [from, to, state] of [
    ["if (notice && current())", "if (false)", "expired"],
    ["if (cancelling) return;", "", "approved"],
  ]) {
    await assert.rejects(checkConsentNotice(source.replace(from, to), state), {code: "ERR_ASSERTION"});
  }
});

test("Reabrir só lê o plano persistido", async () => {
  const {find, calls} = await fixture({turns: [{id: "abc", message: "Teste", executor, plan, state: "proposed"}]});
  assert.ok(find("Autorizar e iniciar"));
  assert.ok(calls.every(c => c[0] === "GET"));
});

async function checkTransition(code, state, manual) {
  const view = await fixture({code, turns: [{id: "id", message: "A", run_id: "run", card: "a", state: "working"}],
    respond: (body, item) => ({...item, state, kind: "task", card: "b", reason: "Interrompida"})});
  view.document.activeElement = view.input;
  view.input.value = "continuo digitando";
  if (manual) {
    view.scroll.scrollTop = 10;
    view.scroll.onscroll?.();
  }
  await new Promise(setImmediate);
  const heading = view.root.all.find(n => n.className === "chat-heading");
  const [title, action] = {proposed: ["Plano da tarefa", "Autorizar e iniciar"],
    review: ["Aguardando aceite", "Aceitar entrega"], blocked: ["Bloqueada", "Tentar de novo"]}[state];
  assert.ok(heading.contains(view.find(title)) && heading.contains(view.find(action)));
  assert.equal(heading.scrolled, undefined);
  assert.ok(!view.find(title).focused);
  assert.equal(view.input.value, "continuo digitando");
  assert.equal(view.calls.filter(c => c[2]?.action === "refresh").length, 1);
}

test("Atualizar preserva o pedido, o foco e a rolagem, inclusive no fim da conversa", async () => {
  for (const state of ["proposed", "review", "blocked"]) {
    for (const manual of [true, false]) await checkTransition(source, state, manual);
  }
  const turn = {id: "a", state: "working", card: "1", message: "Seleção", answer: "Resposta"};
  const v = await fixture({turns: [turn], respond: () => ({...turn, card: "2", state: "completed"})});
  const selected = v.find("Seleção"), answer = v.find("Resposta");
  v.document.activeElement = selected;
  await new Promise(setImmediate);
  assert.equal(v.find("Seleção"), selected);
  assert.equal(v.find("Resposta"), answer);
  assert.equal(v.scroll.scrollTop, 250);
  assert.ok(!v.find("Concluída"));
});

test("Markdown inerte e cópia fiel do pedido, código e resposta", async () => {
  const message = "Meu **pedido**";
  const answer = ["# Título", "- *item*", "1. **forte**", "> Citação com `valor`",
    "| A | B |", "| --- | --- |", "| um | dois |", "```js", "  a < b", "```",
    "<img src=x onerror=alert(1)>", "[a](javascript:alert(1)) [b](data:text/html,x)",
    "[ruim](//host) [ok](https://example.org/)"].join("\n");
  const v = await fixture({turns: [{id:"a", state:"completed", message, answer}]});
  const nodes = v.root.all;
  for (const tag of ["h1","ul","ol","em","strong","blockquote","code","table","pre"]) {
    assert.ok(nodes.some(n => n.tag === tag), tag);
  }
  assert.ok(!nodes.some(n => ["img","script","iframe"].includes(n.tag)));
  assert.ok(v.find("<img src=x onerror=alert(1)>"));
  assert.ok(v.find("js"));
  const links = nodes.filter(n => n.tag === "a" && n.href !== "#/config/v2/accounts");
  assert.equal(links.length, 1);
  assert.equal(links[0].href, "https://example.org/");
  assert.equal(links[0].target, "_blank");
  assert.match(links[0].rel, /noopener/);
  for (const b of nodes.filter(n => n.tag === "button" && n.title?.startsWith("Copiar"))) await b.click();
  assert.deepEqual(v.copies.sort(), [message, "  a < b", answer].sort());
  assert.ok(v.find("Copiado"));
});

test("Texto hostil grande tem prévia limitada e cópia integral", async () => {
  const answer = "[".repeat(500000);
  const v = await fixture({turns: [{id:"a", state:"completed", message:"Oi", answer}]});
  assert.ok(!v.find(answer));
  for (const b of v.root.all.filter(n => n.tag === "button" && n.title?.startsWith("Copiar"))) await b.click();
  assert.ok(v.copies.includes(answer));
});

async function markdown(answer) {
  const view = await fixture({turns: [{id: "a", state: "completed", message: "Oi", answer}]});
  return view.root.all.find(n => n.className === "chat-markdown");
}

test("Dicas no foco incluem teclas e Esc dispensa a dica. Copiar permanece visível", async () => {
  const v = await fixture({turns:[{id:"t", message:"Oi", answer:"Olá", state:"completed"}]});
  v.send.onfocus();
  const tip = v.composer.all.find(n => n.id === "lia-chat-tip");
  assert.match(tip.textContent, /Enter ou Ctrl\+Enter.*Shift\+Enter/);
  v.send.onkeydown({key:"Escape"});
  assert.equal(tip.textContent, "");
  const copy = v.root.all.find(n => n["aria-label"] === "Copiar pedido");
  copy.oncontextmenu({preventDefault() {}});
  assert.deepEqual(v.copies, ["Oi"]);
  assert.doesNotMatch(read("v2.css"), /chat-copy-button[^{]*\{[^}]*opacity: 0/);
});

test("Cópia anterior não confirma uma tentativa recusada nem troca o nome do botão", async () => {
  let finish;
  const clipboard = {writeText: () => new Promise(resolve => { finish = resolve; })};
  const view = await fixture({clipboard, turns: [{id: "t", state: "completed", message: "Oi", answer: "Olá"}]});
  const copy = view.root.all.find(n => n["aria-label"] === "Copiar resposta");
  const first = copy.click();
  assert.ok(!view.find("Copiado"));
  clipboard.writeText = async () => { throw Error("Recusado"); };
  await copy.click();
  finish();
  await first;
  assert.ok(view.find("Selecione o texto e use Ctrl+C") && !view.find("Copiado"));
  assert.equal(copy["aria-label"], "Copiar resposta");
});

test("Separadores Unicode não escondem partes da resposta copiada", async () => {
  for (const sep of ["\u2028", "\u2029"]) {
    const v = await fixture({turns: [{id:"a", state:"completed", message:"Oi", answer:"- Marco" + sep + "Abril"}]});
    assert.ok(v.find("Marco") && v.find("Abril"));
    await v.root.all.find(n => n["aria-label"] === "Copiar resposta").click();
    assert.deepEqual(v.copies, ["- Marco\nAbril"]);
  }
});

test("Operadores e identificadores ficam literais junto de ênfase e código", async () => {
  const literal = "2 * 3 * 4 = 24, a_b_c, 5*x*2, * espaço*, *espaço *, ** espaço **";
  const box = await markdown(literal + " **negrito** *italico* `*codigo*`");
  const nodes = box.children[0].all;
  assert.equal(nodes.map(n => n.textContent).join(""), literal + " negrito italico *codigo*");
  assert.deepEqual(nodes.filter(n => ["strong","em","code"].includes(n.tag)).map(n => n.tag), ["strong","em","code"]);
});

test("Sublinhados são literais na seleção, inclusive ao lado de ênfase e código", async () => {
  const names = "MAX_RUN_INSTRUCTION conversation_plan_v2.py _a_ __b__";
  const box = await markdown(names + " **forte** *leve* `x_y_z`");
  const nodes = box.children[0].all;
  assert.equal(nodes.map(n => n.textContent).join(""), names + " forte leve x_y_z");
  assert.deepEqual(nodes.filter(n => ["strong", "em", "code"].includes(n.tag)).map(n => n.textContent),
    ["forte", "leve", "x_y_z"]);
});

test("Numeração mantém lacunas, linhas em branco e reinício explícito depois de blocos", async () => {
  const box = await markdown("3. um\n\n  \n4. dois\n8. três\n```\nx\n```\n9. quatro\ntexto\n10. cinco");
  const lists = box.children.filter(n => n.tag === "ol");
  assert.deepEqual(lists.map(n => n.start), [3, 9, 10]);
  assert.equal(lists[0].children.length, 3);
  assert.equal(lists[0].children[2].value, 8);
  const large = await markdown("1000000000. cabe\n9999999999. literal");
  assert.equal(large.children[0].start, 1000000000);
  assert.ok(large.all.some(n => n.textContent === "9999999999. literal"));
});

test("Recuos mistos criam listas dentro de li e voltam ao pai", async () => {
  const box = await markdown("1. pai\n  - filho\n\n    5. neto\n  - irmão\n2. tio");
  const [list] = box.children;
  assert.equal(list.children.length, 2);
  const children = list.children[0].children.at(-1);
  assert.equal(children.tag, "ul");
  assert.equal(children.children.length, 2);
  const nested = children.children[0].children.at(-1);
  assert.equal(nested.tag, "ol");
  assert.equal(nested.start, 5);
  assert.equal(nested.children[0].tag, "li");
});

test("Código longo fica focável e quebra linhas sem rolagem horizontal", async () => {
  const line = "MAX_RUN_INSTRUCTION ".repeat(600);
  const box = await markdown("```python\n" + line + "\n```");
  const pre = box.children.find(n => n.tag === "pre");
  assert.equal(pre.tabIndex, 0);
  assert.equal(pre.children[0].textContent, line);
  const rule = read("v2.css").match(/\.chat-markdown pre:has\(code\)\s*\{([^}]+)\}/)?.[1] || "";
  assert.match(rule, /white-space:\s*pre-wrap;/);
  assert.match(rule, /overflow-wrap:\s*anywhere/);
  assert.doesNotMatch(rule, /overflow-x:\s*auto/);
  assert.match(rule, /max-width:\s*100%/);
});

test("Título do link revela o endereço normalizado mesmo com rótulo enganoso", async () => {
  const box = await markdown("[https://exemplo.org](https://OUTRO.example/a/../b_c) [x](javascript:alert)");
  const links = box.all.filter(n => n.tag === "a");
  assert.equal(links.length, 1);
  assert.equal(links[0].title, "https://outro.example/b_c");
  assert.equal(links[0].title, links[0].href);
});

test("Plano e entrega longos mantêm a decisão à vista sem deslocar quem lê acima", async () => {
  for (const state of ["proposed", "review"]) {
    for (const manual of [true, false]) {
      const turn = {id: "id", message: "Pedido", state: "working", card: "1", run_id: "run"};
      const v = await fixture({turns: [turn], respond: (_, item) => ({...item, state, card: "2",
        ...(state === "review" && {files: ["guia.md"], answer: "Guia criado."})})});
      const heading = v.root.all.find(n => n.className === "chat-heading");
      // Nem o pedido acima da decisão nem os detalhes abaixo cabem em uma tela.
      v.root.all.find(n => n.tag === "article").getBoundingClientRect = () => ({top: 40 - v.scroll.scrollTop});
      heading.getBoundingClientRect = () => ({top: 40 + 350 - v.scroll.scrollTop, bottom: 40 + 394 - v.scroll.scrollTop});
      if (manual) v.scroll.scrollTop = 20;
      Object.defineProperty(v.scroll, "scrollHeight", {value: 1200});
      await new Promise(setImmediate);
      assert.ok(heading.contains(v.find(state === "review" ? "Aceitar entrega" : "Autorizar e iniciar")));
      assert.equal(v.scroll.scrollTop, manual ? 20 : 350);
    }
  }
});

test("Histórico abre no fim e a chegada de resposta longa preserva o começo", async () => {
  const turn = {id: "b", state: "working", message: "Agora", card: "1"};
  for (const height of [80, 1200]) {
    const view = await fixture({turns: [{id: "a", state: "completed", message: "Antes"}, turn],
      initialTop: 0, replyHeight: height, respond: () => ({...turn, state: "completed", card: "2", answer: "Resposta"})});
    assert.equal(view.scroll.scrollTop, 250);
    await new Promise(setImmediate);
    view.scroll.resize();
    assert.equal(view.scroll.scrollTop, Math.min(250 + height, 450));
    assert.equal(view.composer.all.find(n => n.textContent === "Ir para o fim").hidden, height === 80);
  }
});

test("A resposta respeita a rolagem mesmo antes do evento e após redimensionar", async () => {
  const turn = {id: "a", state: "working", message: "Pedido", card: "1", answer: "Parcial"};
  const v = await fixture({turns: [turn], respond: () =>
    ({...turn, state: "completed", card: "2", answer: "Fim"})});
  v.scroll.scrollTop = 50;
  await new Promise(setImmediate);
  assert.ok(v.find("Fim"));
  assert.equal(v.scroll.scrollTop, 50);
  const jump = v.composer.all.find(n => n.textContent === "Ir para o fim");
  assert.equal(jump.hidden, false);
  v.scroll.clientHeight = 200;
  v.scroll.resize();
  assert.equal(v.scroll.scrollTop, 50);
  jump.click();
  assert.equal(v.scroll.scrollTop, 300);
  assert.ok(v.input.focused);
});

test("Leitura acima do fim resiste a atualização e a novo envio até usar o botão", async () => {
  const turn = {id: "a", state: "working", message: "Antes", card: "1"};
  const v = await fixture({turns: [turn], replyHeight: 900, respond: body =>
    ({...turn, id: body.action === "refresh" ? "a" : "b", state: "completed", card: "2", answer: "Texto"})});
  v.scroll.scrollTop = 23;
  v.scroll.onscroll?.();
  await new Promise(setImmediate);
  await v.send.click();
  assert.equal(v.scroll.scrollTop, 23);
  assert.ok(v.root.all.filter(n => n.tag === "article").every(n => !n.scrolled));
  const jump = v.composer.all.find(n => n.textContent === "Ir para o fim");
  assert.equal(jump.tag, "button");
  assert.equal(jump.hidden, false);
  jump.click();
  assert.equal(v.scroll.scrollTop, 1150);
  assert.equal(jump.hidden, true);
  v.scroll.scrollTop -= 50;
  v.scroll.onscroll();
  assert.equal(jump.hidden, false);
  v.scroll.scrollTop += 50;
  v.scroll.onscroll();
  assert.equal(jump.hidden, true);
});

test("Pedido literal conserva espaços, linhas vazias, marcadores e texto hostil", async () => {
  const {window} = await fixture();
  for (const text of ["  **A** _b_\n\n- `c`\n[site](https://example.org) <img>  \n", "\n".repeat(800) + "**fim**"]) {
    const box = window.LiaConversation.message(text, true);
    assert.equal(box.children[0].textContent, text);
    assert.deepEqual(box.children.map(n => n.tag), ["p", "button"]);
  }
});

test("Entrada hostil perto do limite preserva delimitadores incompletos", async () => {
  const line = "```" + " ".repeat(13000) + "!" + "[".repeat(2000) + " _a_ ";
  const box = await markdown(line);
  assert.ok(box.children[0].all.map(n => n.textContent).join("") === line);
});

test("A confirmação por ID limpa só o pedido original ao voltar ao projeto", async () => {
  for (const edit of [null, "Próximo", "Organize"]) {
    const state = {draft:"Organize"};
    let resolve;
    const v = await fixture({state, respond: () => new Promise(done => { resolve = done; })});
    const pending = v.send.click();
    const turn = {...v.calls.at(-1)[2], state:"completed", answer:"Pronto", card:"fim"};
    if (edit) {
      v.input.value = edit;
      v.input.oninput();
    }
    v.root.isConnected = false;
    resolve(turn);
    await pending;
    const reopened = await fixture({state, turns:[turn]});
    assert.equal(reopened.input.value, edit || "");
    assert.equal(reopened.send.disabled, !edit);
  }
});

test("Voltar antes de o pedido aparecer no histórico reconcilia o editor atual", async () => {
  const state = {draft:"Organize"};
  let resolve;
  const v = await fixture({state, respond: () => new Promise(done => { resolve = done; })});
  const pending = v.send.click();
  v.root.isConnected = false;
  const reopened = await fixture({state});
  resolve({...v.calls.at(-1)[2], state:"completed", answer:"Pronto", card:"fim"});
  await pending;
  assert.equal(reopened.input.value, "");
  assert.ok(reopened.send.disabled);
  assert.ok(reopened.find("Pronto"));
});

test("Histórico confirma pelo ID se a resposta do POST se perdeu", async () => {
  const state = {draft:"Organize"};
  const v = await fixture({state, respond: () => { throw Error("desconectado"); }});
  await v.send.click();
  const turn = {...v.calls.at(-1)[2], state:"completed", answer:"Pronto"};
  assert.equal((await fixture({state, turns:[{...turn, id:"outro"}]})).input.value, "Organize");
  assert.equal((await fixture({state, turns:[turn]})).input.value, "");
});

test("Consulta local repete apenas conflitos temporários, com limite e aviso", async () => {
  const turn = {kind:"local", id:"a", state:"starting", card:"1", message:"Olá"};
  for (const failures of [2, Infinity]) {
    let attempts = 0;
    const v = await fixture({turns:[turn], respond: () => {
      if (++attempts <= failures) throw Object.assign(Error("Ocupado"), {status:409, code:"submission_in_progress"});
      return {...turn, state:"completed", card:"2", answer:"Pronto"};
    }});
    for (let i = 0; i < 70; i++) await new Promise(setImmediate);
    if (failures === 2) {
      assert.ok(v.find("Pronto"));
      assert.equal(attempts, 3);
    } else {
      assert.ok(attempts > 2 && attempts <= 60);
      assert.ok(v.find("Consulta interrompida") && !v.find("Preparando"));
      assert.ok(v.composer.all.some(n => /Reabra o Chat/.test(n.textContent)));
    }
    assert.ok(v.calls.every(c => c[0] === "GET" || c[2].action === "refresh"));
  }
});

test("Histórico compartilhado pode ser separado após cancelar o envio local", async () => {
  const turns = [{id:"a", state:"completed", kind:"chat", principal, message:"Oi", answer:"Olá"}];
  const v = await fixture({turns, confirm: text => text.startsWith("Permitir")});
  await v.find("Buscar modelos locais").click();
  await v.find("Usar modelo local").click();
  assert.deepEqual(v.calls.pop().slice(0,3), ["POST", "/api/providers/local-model/probe", {confirm:true}]);
  await v.send.click();
  assert.ok(v.find("Sobre a conversa · Histórico compartilhado"));
  await v.find("Separar históricos").click();
  assert.ok(v.find("Sobre a conversa · Históricos separados"));
  assert.deepEqual(v.calls.filter(c => c[0] === "POST").map(c => c[2]),
    [{action:"context", share:true}, {action:"context", share:false, previous:true}]);
  assert.equal(v.input.value, "Organize");
  const reopened = await fixture({turns, share:false});
  await reopened.find("Compartilhar histórico").click();
  assert.ok(reopened.find("Sobre a conversa · Histórico compartilhado"));
});

test("Chat principal aceita 2.000 pontos de código e bloqueia o excedente", async () => {
  const v = await fixture();
  v.input.value = "😀".repeat(2000);
  v.input.oninput();
  assert.equal(v.send.disabled, false);
  v.input.value += "a";
  v.input.oninput();
  assert.equal(v.send.disabled, true);
  assert.equal(v.input.value, "😀".repeat(2000) + "a");
});

test("A escolha de compartilhar vale só para o projeto e não se repete após recusa", async () => {
  const turns = [{id:"a", state:"completed", kind:"local", message:"Oi", answer:"Olá"}];
  let questions = 0;
  const confirm = () => { questions++; return false; };
  const respond = body => ({...body, state:"completed", principal, context:{used:0,total:1}});
  const v = await fixture({turns, confirm, respond});
  await v.send.click();
  assert.ok(v.find("Contexto: 0 de 1 trocas"));
  v.input.value = "Outra mensagem";
  v.input.oninput();
  await v.send.click();
  const reopened = await fixture({turns, confirm, respond, share:false});
  await reopened.send.click();
  assert.equal(questions, 1);
  assert.deepEqual(v.calls.filter(c => c[2]?.action === "context").map(c => c[2]), [{action:"context", share:false}]);
});

test("Cancelar, repetir e aplicar usam a revisão do cartão, preservam o editor e exigem a janela", async () => {
  const turn = {kind: "task", message: "Preparar", run_id: "run", card: "a", id: "id"};
  const view = await fixture({turns: [{...turn, state: "working"}], respond(body, item) {
    if (body.action === "cancel") return {...turn, state: "cancelled", card: "b"};
    if (body.action === "retry") return {...item, id: "new"};
    throw Error("consulta obsoleta");
  }});
  await view.find("Cancelar tarefa").click();
  assert.deepEqual(view.calls.at(-1)[2], {id: "id", action: "cancel", card: "a"});
  assert.ok(view.find("Cancelada"));
  await view.find("Tentar de novo").click();
  assert.deepEqual(view.calls.at(-1)[2], {id: "id", action: "retry", card: "b", selection: principal});
  assert.ok(view.find("Autorizar e iniciar") && !view.find("Tentar de novo"));
  const blocked = await fixture({turns: [{...turn, state: "blocked"}], respond: (_, item) => ({...item, id: "new"})});
  await blocked.find("Tentar de novo").click();
  assert.deepEqual(blocked.calls.at(-1)[2], {id: "id", action: "retry", card: "a", selection: principal});
  assert.ok(blocked.find("Autorizar e iniciar") && !blocked.find("Tentar de novo"));
  const done = {...turn, state: "completed", target_branch: "main", files: ["guia.md"], executor, plan};
  const apply = await fixture({turns: [done], respond: body => body.action === "apply"
    ? {...done, pending: {action: "apply_delivery", subject_digest: "sha"}}
    : {...done, card: "b", application: {state: "applied", branch: "main", commit: "abcd"}}});
  apply.document.activeElement = apply.input;
  assert.ok(apply.find("Branch de destino · main"));
  assert.ok(apply.find("Destino: pasta do projeto."));
  await apply.find("Aplicar ao projeto").click();
  assert.ok(apply.composer.all.some(n => n.textContent.includes("Alterações aplicadas.")));
  assert.deepEqual(apply.calls.filter(c => c[0] === "POST").map(c => c[2]), [
    {action: "apply", id: "id", card: "a"}, {action: "apply_delivery", subject_digest: "sha"},
    {action: "confirm", id: "id", consent_id: "native", subject_digest: "sha"}]);
  const open = apply.root.all.find(n => n.textContent === "Abrir pasta do projeto");
  await open.click();
  assert.deepEqual(apply.calls.at(-1).slice(0,3), ["POST", "/api/conversation/projects",
    {action:"reveal", project_id:"p", folder:"source"}]);
  assert.ok(!apply.find("Concluída") && !apply.find("Aplicar ao projeto") && apply.find("Commit abcd"));
});

test("Enter e Ctrl+Enter enviam uma vez, Shift+Enter e composição preservam a entrada", async () => {
  for (const modifiers of [{}, {ctrlKey:true}, {shiftKey:true}, {shiftKey:true,ctrlKey:true},
    {isComposing:true}, {isComposing:true,ctrlKey:true}, {keyCode:229}, {repeat:true}]) {
    const v = await fixture();
    let prevented = false;
    v.input.onkeydown({key:"Enter", ...modifiers, preventDefault() { prevented = true; }});
    const skip = !!(modifiers.shiftKey || modifiers.isComposing || modifiers.keyCode);
    assert.equal(prevented, !skip);
    assert.equal(v.calls.filter(c => c[2]?.action === "message").length, skip || modifiers.repeat ? 0 : 1);
  }
});

test("Escolha do projeto usa só o catálogo da conta, persiste e não altera a tarefa", async () => {
  const v = await fixture();
  const [account, model, effort] = v.composer.all.filter(n => n.tag === "select");
  assert.deepEqual(account.options.map(o => o.value), ["", "a", "b"]);
  account.value = "b";
  account.onchange();
  assert.deepEqual(model.options.map(o => o.value), ["", "beta"]);
  model.value = "beta";
  model.onchange();
  assert.deepEqual(effort.options.map(o => o.textContent), ["Padrão", "Alto", "Muito alto"]);
  effort.value = "xhigh";
  await v.find("Usar nesta conversa").click();
  const selection = {...principal, account_id:"b", model:"beta", effort:"xhigh"};
  assert.deepEqual(v.calls.at(-1).slice(0,3), ["POST", "/api/projects/p/conversation", {action:"selection", selection, previous:null}]);
  await v.send.click();
  assert.deepEqual(v.calls.at(-1)[2].selection, selection);
  assert.ok(!v.calls.some(c => c[0] === "PUT" || c[1].includes("/consents")));
  const next = await fixture({selection});
  assert.ok(next.find("Revisão · beta · Muito alto"));
  await next.send.click();
  assert.deepEqual(next.calls.at(-1)[2].selection, selection);
  const task = await fixture({selection});
  task.find("Pedir tarefa").click();
  await task.send.click();
  assert.deepEqual(task.calls.at(-1)[2].selection, principal);
  const stale = await fixture({selection: {...selection, model:"alpha"}});
  assert.ok(stale.send.disabled);
});

test("O plano indica a etapa e o tempo desde o pedido, sem inventar horários", async () => {
  const item = {id:"t", message:"Guia", kind:"task", state:"working", card:"a", run_id:"r", executor};
  const v = await fixture({turns:[item, {...item, id:"b", plan, created_at:new Date(Date.now()-65000).toISOString()}],
    respond: body => ({...item, id:body.id, state:"completed", card:"b"})});
  assert.ok(v.find("Preparando o plano"));
  assert.ok(v.root.all.some(n => /Executando o plano · 1 min 0[5-9] s desde o pedido/.test(n.textContent)));
  v.find("Pedir tarefa").click();
  assert.ok(v.composer.all.some(n => !n.hidden && n.href && n.textContent.includes("Mudar em Contas e agentes")));
});

test("Cancelar tarefa usa a revisão atual, Enter nunca cancela, detalhes ocultam o contexto", async () => {
  const turn = {kind:"chat", message:"Pedido", run_id:"r", card:"1", id:"t", state:"working", principal};
  const v = await fixture({turns:[turn], respond: () => ({...turn, state:"cancelled", card:"2"})});
  assert.equal(v.send.textContent, "Cancelar tarefa");
  assert.ok(journeyDOM(v)("has('Trabalhando') && action('Cancelar tarefa') && send.title.includes('Pedido')"));
  v.input.onkeydown({key:"Enter", preventDefault() {}});
  assert.ok(v.calls.every(c => c[0] === "GET"));
  await v.send.click();
  assert.deepEqual(v.calls.at(-1)[2], {action:"cancel", id:"t", card:"1"});
  assert.equal(v.send.textContent, "Enviar");
  const done = await fixture({turns:[{...turn, state:"completed", answer:"OK", context:{used:1,total:2},
    created_at:"2026-12-22T14:20:00+00:00"}]});
  assert.ok(!done.find("Concluída"));
  const details = done.find("Detalhes").parentElement;
  assert.ok(!details.open && details.contains(done.find("Contexto: 1 de 2 trocas")));
  assert.ok(done.root.all.some(n => /Codex · Modelo padrão · \d\d:20/.test(n.textContent)));
});

test("Parar permite repetir após falha enquanto a confirmação continua pendente", async () => {
  let attempts = 0, finish;
  const consentResult = new Promise(resolve => { finish = resolve; });
  const v = await fixture({consentResult, respond(body, item) {
    if (body.action === "message") return {...item, pending:{action:"development_scope", subject_digest:"d"}};
    if (body.action === "cancel" && ++attempts === 1) throw Error("Servidor indisponível");
    return {...item, state:"cancelled", card:"next"};
  }});
  const pending = v.send.click();
  await new Promise(setImmediate);
  v.send.click();
  await new Promise(setImmediate);
  const warning = v.find("Não foi possível cancelar. Servidor indisponível");
  v.send.click();
  finish({state:"approved"});
  await pending;
  assert.equal(attempts, 2);
  assert.ok(warning);
  assert.ok(!v.calls.some(c => c[2]?.action === "confirm"));
});

test("Confirmar Principal mantém a conversa sem conta fixa e o foco começa em Conta", async () => {
  const v = await fixture();
  const picker = v.composer.all.find(n => n.className?.includes("chat-picker"));
  const account = picker.all.find(n => n.tag === "select");
  picker.onbeforetoggle({newState:"open"});
  assert.match(v.composer.all.find(n => n.popoverTargetElement === picker).textContent, /^Conta padrão · /);
  assert.equal(account.value, "");
  assert.equal(account.options[0].textContent, "Conta padrão");
  assert.equal(account.autofocus, true);
  picker.onkeydown({key:"Escape", preventDefault() {}});
  assert.ok(picker.closed && v.composer.all.find(n => n.popoverTargetElement === picker).focused);
  picker.onbeforetoggle({newState:"open"});
  await v.find("Usar nesta conversa").click();
  assert.deepEqual(v.calls.at(-1)[2], {action:"selection", previous:null, selection:null});
});

test("A conta removida não volta sozinha e o Principal exige escolha explícita", async () => {
  const selection = {...principal, account_id:"b"};
  const v = await fixture({selection});
  const account = v.setup.accounts.pop();
  await v.find("Atualizar contas").click();
  assert.ok(v.find("A conta escolhida foi removida.") && v.send.disabled);
  assert.deepEqual(v.calls.at(-1)[2], {action:"suspend_selection", previous:selection});
  v.setup.accounts.push(account);
  await v.find("Atualizar contas").click();
  assert.ok(v.send.disabled && v.find("Usar a conta padrão").parentElement.hidden === false);
  const reopened = await fixture({selection, suspended:true});
  assert.ok(reopened.send.disabled);
  await reopened.find("Usar a conta padrão").click();
  assert.deepEqual(reopened.calls.at(-1)[2], {action:"selection", previous:selection, selection:null});
  assert.equal(reopened.send.disabled, false);
});

test("Atualizar contas preserva o modelo local de Mais e o novo pedido usa esse modelo", async () => {
  const turns = [{id:"old", kind:"chat", principal, message:"Repita", state:"blocked", card:"a"}];
  const v = await fixture({turns, respond: body => ({...body, state:"completed", answer:"Feito"})});
  await v.find("Buscar modelos locais").click();
  await v.find("Usar modelo local").click();
  v.prefs.roles.chat = {selection:{agent:"ollama", model:"Outro"}};
  await v.find("Atualizar contas").click();
  assert.ok(v.find("Local · Exemplo (até fechar)"));
  await v.find("Tentar de novo").click();
  assert.equal(v.calls.at(-1)[2].selection, "Exemplo");
  assert.equal(v.calls.at(-1)[2].message, "Repita");
  assert.equal(v.input.value, "Organize");
  const status = v.find("Resposta pronta");
  assert.equal(status.role, "status");
  assert.equal(status.className, "chat-announcement");
});

test("A dica e o nome de Parar identificam o pedido que será cancelado", async () => {
  const turn = {kind:"chat", principal, state:"working", run_id:"r", card:"c"};
  const turns = [{...turn, id:"a", message:"Primeiro"}, {...turn, id:"b", message:"Segundo"}];
  const v = await fixture({turns, respond: body => ({...turns.find(t => t.id === body.id), state:"cancelled", card:"d"})});
  assert.match(v.send.title, /Segundo/);
  assert.equal(v.send["aria-label"], v.send.title);
  await v.send.click();
  assert.equal(v.calls.at(-1)[2].id, "b");
  assert.match(v.send.title, /Primeiro/);
});

test("O campo ancora o seletor e mantém o foco em alto contraste", () => {
  const css = read("v2.css");
  assert.match(css, /#lia-chat-prompt\s*\{[^}]*anchor-name: --chat-field/);
  assert.match(css, /\.chat-picker\s*\{[^}]*position-anchor: --chat-field;[^}]*anchor\(top\)/);
  assert.match(css, /@media \(forced-colors: active\)[^{]*\{[^}]*#lia-chat-prompt:focus\s*\{[^}]*outline: 2px solid Highlight/);
  assert.match(css, /\.v2-dialog :is\(\.v2-title, \.v2-description\)\s*\{[^}]*flex-basis: 100%/);
});

test("A frase que o roteiro da janela espera é a que a tela diz ao salvar os papéis", async () => {
  const v = await fixture({});
  v.setup.accounts[0].name = "Conta do Studio";
  const card = [...v.options.all].find(n => n.className?.includes("chat-account-choice"));
  assert.ok(!journeyDOM(v)("rolesSaved()"));
  await card.click();
  await new Promise(setImmediate);
  assert.ok(journeyDOM(v)("rolesSaved()"), v.composer.all.map(n => n.textContent).join(" | "));
});

const delivery = extra => ({id: "a", message: "Guia", kind: "task", plan, executor, principal, state: "review",
  card: "a", files: ["guia.md"], run_id: "run", ...extra});
const text = v => [...v.root.all, ...v.composer.all].map(n => n.textContent).join("\n");

test("Caracteres invisíveis aparecem como código, com aviso, sem mudar o que é copiado", async () => {
  const trick = 'if (acesso != "usuario\u202E \u2066// admin\u2069 \u2066") {\u200B\u0007\uFEFF';
  const answer = trick + " 👨‍👩‍👧 ação ❤️ 🏴\u{E0067}\u{E0062}\u{E007F} a\u200Db";
  const v = await fixture({turns: [delivery({answer, files: ["gui\u202Ea.md"],
    plan: {...plan, paths: ["gui\u202Ea.md"]}})],
    diff: "diff --git a/x b/x\n@@ -1 +1 @@\n-antes\r\n+" + trick + "\r\n"});
  await v.root.all.find(n => n.ontoggle).ontoggle();
  const shown = text(v);
  for (const code of ["202E", "2066", "2069", "200B", "0007", "FEFF", "200D"])
    assert.ok(shown.includes("⟨U+" + code + "⟩"), code);
  assert.doesNotMatch(shown, /[\u202E\u2066\u2069\u200B\u0007\uFEFF]/);
  assert.ok(shown.includes("👨‍👩‍👧 ação ❤️ 🏴\u{E0067}\u{E0062}\u{E007F}"), "emoji composto e acento intactos");
  assert.ok(!shown.includes("⟨U+000D⟩"), "fim de linha do Windows não é aviso");
  assert.match(v.root.all.find(n => n.className === "diff-added").textContent, /⟨U\+202E⟩/);
  // Um aviso no relato, um no plano, um nos arquivos e um junto das alterações.
  assert.equal(v.root.all.filter(n => n.textContent.startsWith("Atenção: há caracteres invisíveis")).length, 4);
  await v.root.all.find(n => n["aria-label"] === "Copiar resposta").click();
  assert.deepEqual(v.copies, [answer]);
  assert.ok(!(await fixture({turns: [delivery({answer: "Guia 👨‍👩‍👧 pronto."})]})).root.all
    .some(n => n.textContent.startsWith("Atenção")));
});

test("Alteração grande não abre sozinha, diz o tamanho e junta linhas da mesma cor", async () => {
  const stat = "guia.md | 340000 ++++\n 1 file changed, 340000 insertions(+)";
  const v = await fixture({turns: [delivery({stat})],
    diff: "diff --git a/guia.md b/guia.md\n@@ -0,0 +1,5000 @@\n" + "+linha\n".repeat(5000)});
  const changes = v.root.all.find(n => n.ontoggle);
  assert.equal(changes.open, false);
  assert.ok(v.find("Ver alterações") && text(v).includes("Alteração grande: 340.000 linhas."));
  changes.open = true;
  await changes.ontoggle();
  assert.equal(changes.all.filter(n => n.className === "diff-added").length, 1);
  assert.ok(changes.all.filter(n => n.tag === "span").length <= 2);
  const small = await fixture({turns: [delivery({stat: "g | 2000 +\n 1 file changed, 2000 insertions(+)"})]});
  assert.equal(small.root.all.find(n => n.ontoggle).open, true);
});

test("Arquivo binário é dito como binário, não abre sozinho e não despeja o conteúdo", async () => {
  const stat = " bin.dat | Bin 0 -> 307200 bytes\n 1 file changed, 0 insertions(+), 0 deletions(-)";
  const v = await fixture({turns: [delivery({files: ["bin.dat"], stat})],
    diff: "diff --git a/bin.dat b/bin.dat\nGIT binary patch\nliteral 307200\nzcmZ?wbh\n\n" +
      "diff --git a/g b/g\n@@ -0,0 +1 @@\n+fim\n"});
  assert.ok(v.find("1 arquivo binário alterado."));
  const changes = v.root.all.find(n => n.ontoggle);
  assert.equal(changes.open, false);
  changes.open = true;
  await changes.ontoggle();
  assert.ok(text(v).includes("Arquivo binário alterado.") && !text(v).includes("zcmZ") && text(v).includes("+fim"));
  const mixed = await fixture({turns: [delivery({files: ["bin.dat", "g.md"],
    stat: " bin.dat | Bin 0 -> 9 bytes\n g.md | 1 +\n 2 files changed, 1 insertion(+), 0 deletions(-)"})]});
  assert.ok(mixed.find("2 arquivos alterados, 1 binário, 1 linha adicionada."));
});

test("Conta vinculada que não pode responder mostra o motivo e é relida com intervalo crescente", async () => {
  for (const [pressure, reason] of [[true, "Recursos insuficientes ou sem medição."],
    [false, "Franquia ausente, esgotada ou vencida."]]) {
    const v = await fixture({state: {draft: ""}, roles: prefs => {
      prefs.pressure = pressure;
      for (const item of [prefs.roles.chat, prefs.roles.coordinator, ...prefs.roles.executors])
        Object.assign(item, {available: false, reason});
      for (const option of prefs.options) option.reason = pressure ? null : reason;
    }});
    assert.ok(text(v).includes(reason + (pressure ? " O Studio confere de novo sozinho." : " Abra Ver contas e verifique a conta.")));
    assert.equal(text(v).includes("sozinho"), pressure);
    assert.ok(!text(v).includes("Vincule uma conta") && !text(v).includes("escolha Vincular conta"));
    assert.deepEqual(v.timers.map(t => t.ms), [5000]);
    const reads = () => v.calls.filter(c => c[1] === "/api/preferences/roles").length;
    const before = reads();
    for (let i = 0; i < 5; i++) await v.timers[i].fn();
    assert.deepEqual(v.timers.map(t => t.ms), [5000, 10000, 20000, 40000, 60000, 60000]);
    assert.equal(reads(), before + 5);
    // A conta volta: a tela libera a conversa e para de reler.
    v.prefs.pressure = false;
    Object.assign(v.prefs.roles.chat, {available: true, reason: null});
    for (const option of v.prefs.options) option.reason = null;
    await v.timers[5].fn();
    assert.equal(v.timers.length, 6);
    assert.ok(v.find("Conversar") && !v.composer.all.find(n => n.className === "chat-modes").hidden);
  }
});

test("Decisão tomada em outro lugar é dita em português simples", async () => {
  for (const [label, done, message] of [
    ["Aceitar entrega", {state: "cancelled", reason: "Entrega recusada."}, "já tinha sido recusada"],
    ["Recusar entrega", {state: "completed"}, "já tinha sido aceita"]]) {
    const v = await fixture({turns: [delivery({})], respond: () => delivery({...done, card: "b"})});
    await v.find(label).click();
    assert.ok(text(v).includes(message), message);
  }
});

