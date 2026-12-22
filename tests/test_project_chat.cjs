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
  prepend(...nodes) { this.children.unshift(...nodes); }
  add(option) { this.append(option); this.value ||= option.value; }
  get options() { return this.children; }
  get all() { return [this, ...this.children.flatMap(n => n.all)]; }
  replaceChildren(...nodes) { this.children = nodes; this.value = ""; }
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
  respond, code = source} = {}) {
  const calls = [];
  const root = new Node("div"), input = new Node("textarea"), send = new Node("button");
  const composer = input.parentElement = new Node("section");
  const scroll = Object.assign(new Node("div"), {scrollTop: 250, scrollHeight: 500, clientHeight: 250});
  const item = {id: "id", message: "Organize", principal: {...principal, name: "Oficina"}, executor, plan,
    state: "proposed", card: "c"};
  const window = {LiaV2Shell: {accountsHref: "#/config/v2/accounts"}};
  const prefs = {roles: empty ? {chat: {}, coordinator: {}, executors: []} :
    {chat: chosen, coordinator: chosen, executors: [{selection: executor, available: true}]},
    revision: "rev", configured: ["chat"], options: [{account_id: "a", reason: null}]};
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
  const api = async (method, url, data, headers) => {
    calls.push([method, url, data && JSON.parse(JSON.stringify(data)), headers]);
    if (url === "/api/setup") return setup;
    if (url === "/api/agent-accounts/moved/remove") {
      setup.accounts = setup.accounts.filter(item => item.id !== "moved");
      return {removed: true};
    }
    if (url === "/api/preferences/roles") return prefs;
    if (url === "/api/consents" && data.action === "cancel") return {state: "denied"};
    if (url === "/api/consents") return {id: data.action === "inspect_account" ? "inspect" : "native", state: "pending"};
    if (["/api/consents/native", "/api/consents/inspect"].includes(url))
      return consentResult || {state: denied === true || url === "/api/consents/" + denied ? "denied" : "approved"};
    if (url === "/api/setup/accounts/adopt") return data.consent_id === "native" ? {id: "a"} :
      {state: "preview", action: data.consent_id ? "adopt_account" : "inspect_account",
        subject_digest: data.consent_id ? "d" : "consulta"};
    if (url.endsWith("/diff")) return {diff: "+<script>"};
    if (url !== "/api/projects/p/conversation") throw Error(url);
    if (method === "GET") return {turns};
    if (respond) return respond(data, item);
    if (data.action === "message") return item;
    if (data.action === "authorize") return {...item, pending: {action: "development_scope", subject_digest: "d"}};
    if (data.action === "confirm") return {...item, state: "review", files: ["guia.md"], run_id: "run"};
    if (data.action === "adjust") return {...item, state: "discarded"};
    throw Error("ação inesperada");
  };
  const document = {createElement: tag => new Node(tag), getElementById: id => ({
    "project-conversation": root, "lia-chat-scroll": scroll, "lia-chat-send": send, "lia-chat-prompt": input})[id]};
  vm.runInNewContext(code, {window, api, confirm: () => true, crypto: {randomUUID: () => "abc"}, document,
    setTimeout: fn => setImmediate(fn), Option: class extends Node {
      constructor(label, value) { super("option"); this.value = value; this.textContent = label; }
    }, LiaV2: {button: text => Object.assign(new Node("button"), {textContent: text})}});
  await window.LiaConversation.mount("p", {draft: "Organize"});
  return {root, calls, input, send, mode: composer.all.find(n => n.tag === "select"), composer, window, document, scroll,
    find: label => root.all.find(n => n.tag === "button" && n.children.some(c => c.textContent === label)) ||
      root.all.find(n => n.textContent === label)};
}

test("Vínculo indisponível permite remover e repetir a descoberta sem consultar o CLI", async () => {
  const {find, calls, root} = await fixture({empty: true, moved: true});
  assert.ok(find("Pasta alterada."));
  assert.ok(find("Redirecionamento."));
  assert.ok(!root.all.some(n => n.tag === "button" && n.children.some(c => /Anterior|Perfil/.test(c.textContent))));
  await find("Remover vínculo e localizar novamente").click();
  assert.ok(!find("Pasta alterada."));
  assert.equal(calls.filter(c => c[1] === "/api/setup").length, 2);
  assert.deepEqual(calls.filter(c => c[0] === "POST").map(c => c[1]), ["/api/agent-accounts/moved/remove"]);
});

test("Perfis indisponíveis ficam sem cartão de uso no Chat e no Início", async () => {
  const {root, mode, window, calls} = await fixture({unavailable: true});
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
  const {input, send, mode, root, calls, find} = await fixture({empty: true, profile: "Perfil do Studio abc123"});
  assert.equal(input.value, "Organize");
  input.value = "Texto ainda não enviado";
  input.oninput();
  input.onkeydown({key: "Enter", ctrlKey: true, preventDefault() {}});
  assert.ok(!input.disabled && send.disabled && mode.hidden);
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
  assert.ok(panel.all.some(n => n.textContent === "Aguardando confirmação do Windows."));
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
    const {root, mode, calls} = await fixture({claude});
    const warning = () => root.all.some(node => node.textContent.includes("Claude por assinatura exige o terminal interativo"));
    assert.equal(warning(), false);
    await root.all.find(n => n.textContent === "Como usar Claude").parentElement.click();
    assert.ok(warning());
    assert.equal(mode.options.some(o => o.value === "task"), claude === "both");
    assert.ok(calls.every(c => c[0] === "GET"));
  }
});

test("A conta selecionada configura os papéis pela janela, sem trocar o provedor em silêncio", async () => {
  const {find, calls} = await fixture({claude: "both"});
  assert.ok(!calls.some(c => c[0] === "PUT"));
  await find("Conversar, planejar e executar tarefas").click();
  const updates = calls.filter(c => c[0] === "PUT");
  assert.equal(updates.length, 1);
  assert.deepEqual(updates[0], ["PUT", "/api/preferences/roles", {
    version: 1, revision: "rev", roles: {chat: principal, coordinator: principal, executors: [principal]}
  }, undefined]);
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

test("Plano em texto, clique duplo, diff e foco", async () => {
  const {find, send, calls, mode, root} = await fixture();
  mode.value = "task";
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
  const diff = root.all.find(n => n.ontoggle);
  diff.open = true;
  await diff.ontoggle();
  assert.ok(find("+<script>"));
});

test("Negação não inicia a tarefa e Ajustar devolve o rascunho", async () => {
  const {find, send, calls, input, composer, mode} = await fixture({denied: true});
  mode.value = "task";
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
  view.mode.value = "task";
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
    view.scroll.onscroll();
  }
  await new Promise(setImmediate);
  const heading = view.root.all.find(n => n.className === "chat-heading");
  const [title, action] = {proposed: ["Plano do Principal", "Autorizar e iniciar"],
    review: ["Aguardando aceite", "Aceitar entrega"], blocked: ["Bloqueada", "Tentar de novo"]}[state];
  assert.ok(heading.contains(view.find(title)) && heading.contains(view.find(action)));
  assert.equal(heading.scrolled?.block, manual ? undefined : "start");
  assert.ok(!view.find(title).focused);
  assert.equal(view.input.value, "continuo digitando");
  assert.equal(view.calls.filter(c => c[2]?.action === "refresh").length, 1);
}

test("Decisões assíncronas mostram título e botões uma vez e respeitam a rolagem manual", async () => {
  for (const state of ["proposed", "review", "blocked"]) {
    for (const manual of [true, false]) await checkTransition(source, state, manual);
  }
  for (const [from, to, manual] of [["&& following &&", "&& true &&", true],
    ["decision ? heading : card", "card", false]]) {
    assert.equal(source.split(from).length, 2);
    await assert.rejects(checkTransition(source.replace(from, to), "review", manual), {code: "ERR_ASSERTION"});
  }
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
  assert.deepEqual(view.calls.at(-1)[2], {id: "id", action: "retry", card: "b"});
  assert.ok(view.find("Autorizar e iniciar") && !view.find("Tentar de novo"));
  const blocked = await fixture({turns: [{...turn, state: "blocked"}], respond: (_, item) => ({...item, id: "new"})});
  await blocked.find("Tentar de novo").click();
  assert.deepEqual(blocked.calls.at(-1)[2], {id: "id", action: "retry", card: "a"});
  assert.ok(blocked.find("Autorizar e iniciar") && !blocked.find("Tentar de novo"));
  const done = {...turn, state: "completed", target_branch: "main", files: ["guia.md"], executor, plan};
  const apply = await fixture({turns: [done], respond: body => body.action === "apply"
    ? {...done, pending: {action: "apply_delivery", subject_digest: "sha"}}
    : {...done, card: "b", application: {state: "applied", branch: "main", commit: "abcd"}}});
  apply.document.activeElement = apply.input;
  assert.ok(apply.find("Branch de destino · main"));
  await apply.find("Aplicar ao projeto").click();
  assert.deepEqual(apply.calls.filter(c => c[0] === "POST").map(c => c[2]), [
    {action: "apply", id: "id", card: "a"}, {action: "apply_delivery", subject_digest: "sha"},
    {action: "confirm", id: "id", consent_id: "native", subject_digest: "sha"}]);
  assert.ok(!apply.find("Concluída").focused && !apply.find("Aplicar ao projeto") && apply.find("Commit abcd"));
});
