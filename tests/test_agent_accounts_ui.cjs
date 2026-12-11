"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/agent-accounts.js"), "utf8");
const providers = [
  {id: "codex", provider: "openai", label: "Codex", available: true,
    cli: {version: "0.164.0", path: "C:/CLI <antigo>/codex.exe", minimum_version: "0.166.0", outdated: true}},
  {id: "claude", provider: "anthropic", label: "Claude Code", available: true,
    cli: {version: "2.1.325", path: "C:/CLI/claude.exe"}},
  {id: "future", provider: "Futuro", label: "Agente futuro", available: false},
];
const profiles = [
  {id: "one", agent: "codex", name: "Principal <dev>", enabled: true, default: true, subscription_only: false,
    state: "connected", activity: "session_in_use", plan: "Pro", models: [{id: "test-model", label: "Modelo <controlado>"}],
    limits: [{label: "Codex", used_percent: 0, window_minutes: 60, resets_at: 1_800_000_000}], sessions: 0},
  {id: "two", agent: "codex", name: "Codex QA", enabled: false, default: false, subscription_only: false,
    state: "disconnected", plan: null, models: null, limits: null, sessions: null, catalog_stale: true},
  {id: "three", agent: "claude", name: "Claude Design", enabled: true, default: true, subscription_only: true,
    state: "expired", plan: "Max", models: [], limits: [], sessions: 3},
];

function fixture(serve, accounts = profiles, agents = providers) {
  const calls = [];
  const confirmations = [];
  let confirmed = true;
  let current = true;
  function element(overrides = {}) {
    return {disabled: false, hidden: false, textContent: "", focus() { this.focused = true; }, ...overrides};
  }
  function form(fields, overrides = {}) {
    const fieldset = element();
    const progress = element();
    return element({fields, fieldset, progress, elements: {namedItem: key => fields[key]},
      querySelector: selector => selector === "fieldset" ? fieldset : progress, ...overrides});
  }
  function makeEditor(profile) {
    return form({name: {value: profile.name}, enabled: {checked: profile.enabled}, default: {checked: profile.default},
      subscription_only: {checked: profile.subscription_only}}, {dataset: {accountId: profile.id}});
  }
  const addForm = form({name: {value: ""}, agent: element({value: "codex", options: []})}, {
    reset() { this.fields.name.value = ""; }, querySelector(selector) { return selector === "fieldset" ? this.fieldset : null; },
  });
  const status = element();
  const retry = element({hidden: true});
  const list = {editors: [], querySelectorAll() { return this.editors; },
    set innerHTML(value) { this.html = value; this.editors = accounts.map(makeEditor); }};
  const controls = {
    "account-add": addForm, "account-list": list, "account-list-status": status,
    "account-list-retry": retry, "account-add-submit": element(), "account-add-name": element(),
  };
  function button(action, editor) {
    const id = `account-${action}-${editor.dataset.accountId}`;
    controls[id] = element({id, dataset: {accountAction: action},
      closest: selector => selector === "[data-account-action]" ? controls[id] : editor});
    return controls[id];
  }
  const context = {
    view: element(), document: {getElementById: id => controls[id]},
    esc: value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"),
    settingsNavigation: section => `<nav>${section}</nav>`,
    beginRender: () => () => current,
    confirm: message => { confirmations.push(message); return confirmed; },
    api: async (method, url, body) => {
      calls.push([method, url, body]);
      return serve(method, url, body, {accounts, agents});
    },
  };
  vm.runInNewContext(source, context);
  const event = target => ({target, preventDefault() { this.prevented = true; }});
  return {context, calls, confirmations, status, retry, addForm, list, controls, event, button,
    leave: () => { current = false; }, decline: () => { confirmed = false; }};
}

(async () => {
  const response = (method, url, body, data) => {
    if (method === "GET") return data;
    if (method === "PUT") throw Error("Conta alterada em outra janela.");
    if (url.endsWith("/logout")) throw Error("CLI indisponível.");
    if (url.endsWith("/remove")) return {removed: true};
    if (url.endsWith("/login")) return {id: "two", state: "connecting"};
    if (url.endsWith("/inspect")) return {opened: true};
    if (url.endsWith("/status")) return {id: "two", state: "connected"};
    return {id: "new"};
  };
  const f = fixture(response);
  await f.context.renderAgentAccounts();
  assert.match(f.context.view.innerHTML, /<nav>accounts<\/nav>/);
  assert.equal(f.addForm.fieldset.disabled, false);
  assert.match(f.addForm.fields.agent.innerHTML, /<option value="future">Agente futuro<\/option>/);
  assert.equal((f.list.html.match(/data-account-id=/g) || []).length, 3);
  assert.match(f.list.html, /<h2>OpenAI<\/h2>[\s\S]*Principal &lt;dev&gt;[\s\S]*Codex QA[\s\S]*<h2>Anthropic<\/h2>[\s\S]*Claude Design/);
  assert.match(f.list.html, /Modelo &lt;controlado&gt;/);
  assert.match(f.list.html, /Versão do CLI<\/dt><dd>0\.164\.0/);
  assert.match(f.list.html, /C:\/CLI &lt;antigo&gt;\/codex\.exe/);
  assert.match(f.list.html, /Codex CLI desatualizado.*0\.166\.0/);
  assert.match(f.list.html, /O executável do CLI mudou/);
  assert.match(f.list.html, /Última consulta nesta execução/);
  assert.match(f.list.html, /100% restante/);
  assert.match(f.list.html, /Desabilitada no Studio/);
  assert.match(f.list.html, /Autenticação expirada/);
  assert.match(f.list.html, /Sessões associadas<\/dt><dd>3/);
  assert.match(f.list.html, /Atividade<\/dt><dd>Em uso pelo Studio/);
  assert.match(f.list.html, /Atividade<\/dt><dd>Indisponível/);
  assert.match(f.list.html, /<dt>Franquia informada<\/dt><dd>Indisponível/);
  assert.match(f.list.html, /Versão do CLI<\/dt><dd>2\.1\.325/);
  assert.match(f.list.html, /Consulte \/model no Claude Code/);
  assert.match(f.list.html, /Consulte \/usage no Claude Code/);
  assert.match(f.list.html, /janelas de cinco horas e semanal/);
  assert.doesNotMatch(f.list.html, /<dev>|<controlado>/);

  const verifiedAt = "2026-12-10T12:05:06+00:00";
  const expiresAt = "2026-12-20T12:05:06+00:00";
  const reopened = fixture(response, [{...profiles[0], state: "unchecked", plan: null, models: null, limits: null,
    last_verification: {state: "limited", plan: "Pro", model_count: 2, limits: [
      {...profiles[0].limits[0], window_minutes: 300, used_percent: 70},
      {...profiles[0].limits[0], window_minutes: 10080, used_percent: 15},
    ],
      login_expires_at: expiresAt, verified_at: verifiedAt}}]);
  await reopened.context.renderAgentAccounts();
  assert.ok(reopened.list.html.includes(`Verificada em ${new Date(verifiedAt).toLocaleString("pt-BR")}`));
  assert.ok(reopened.list.html.includes(`Expiração do login</dt><dd>${new Date(expiresAt).toLocaleString("pt-BR")}`));
  assert.match(reopened.list.html, /Limite de uso atingido/);
  assert.match(reopened.list.html, /<dt>Plano<\/dt><dd>Pro/);
  assert.match(reopened.list.html, /<dt>Modelos<\/dt><dd>2 modelos informados/);
  assert.match(reopened.list.html, /Histórico de/);
  assert.doesNotMatch(reopened.list.html, /Última consulta nesta execução/);
  assert.match(reopened.list.html, /30% restante\s+· 5 horas/);
  assert.match(reopened.list.html, /85% restante\s+· semanal/);
  assert.doesNotMatch(reopened.list.html, /Autenticação ainda não verificada|test-model|<details>/);
  assert.match(reopened.list.html, /data-account-action="status">Verificar e atualizar catálogo/);
  await reopened.list.onclick(reopened.event(reopened.button("status", reopened.list.editors[0])));
  assert.equal(reopened.calls.at(-2)[1], "/api/agent-accounts/one/status");

  await f.list.onclick(f.event(f.button("inspect", f.list.editors[2])));
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls.at(-2))), ["POST", "/api/agent-accounts/three/inspect", {confirm: true}]);
  assert.match(f.status.textContent, /Digite \/model ou \/usage/);

  const first = f.list.editors[0];
  f.list.onchange({target: {name: "enabled", checked: false, form: first}});
  assert.equal(first.fields.default.disabled, true);
  assert.equal(first.fields.default.checked, false);
  f.list.onchange({target: {name: "enabled", checked: true, form: first}});
  assert.equal(first.fields.default.disabled, false);
  first.fields.default.checked = true;
  first.fields.name.value = "Novo nome em rascunho";
  first.fields.subscription_only.checked = true;
  await f.list.onsubmit(f.event(first));
  assert.equal(first.progress.textContent, "Conta alterada em outra janela.");
  assert.equal(first.fields.name.value, "Novo nome em rascunho");
  assert.equal(first.fieldset.disabled, false);
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls.at(-1))), ["PUT", "/api/agent-accounts/one", {
    name: "Novo nome em rascunho", enabled: true, default: true, subscription_only: true,
  }]);

  const second = f.list.editors[1];
  await f.list.onclick(f.event(f.button("login", second)));
  assert.equal(f.calls.at(-2)[1], "/api/agent-accounts/two/login");
  assert.match(f.status.textContent, /Conclua.+terminal oficial.+Verificar autenticação/);
  assert.match(f.list.html, /value="Novo nome em rascunho"/);
  assert.equal(second.fieldset.disabled, false);
  const twoReloaded = f.list.editors[1];
  const logout = f.button("logout", twoReloaded);
  await f.list.onclick(f.event(logout));
  assert.equal(logout.focused, true);
  assert.match(twoReloaded.progress.textContent, /CLI indisponível/);
  assert.equal(f.calls.at(-1)[1], "/api/agent-accounts/two/logout");
  await f.list.onclick(f.event(f.button("status", twoReloaded)));
  assert.equal(f.calls.at(-2)[1], "/api/agent-accounts/two/status");
  assert.match(f.status.textContent, /Consulta de autenticação concluída/);

  f.addForm.fields.agent.value = "claude";
  f.addForm.fields.name.value = "Conta extra";
  await f.addForm.onsubmit(f.event(f.addForm));
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls.at(-2))), ["POST", "/api/agent-accounts", {agent: "claude", name: "Conta extra"}]);
  assert.match(f.status.textContent, /Perfil cadastrado/);
  assert.equal(f.addForm.fields.name.value, "");
  const third = f.list.editors[2];
  await f.list.onclick(f.event(f.button("remove", third)));
  assert.equal(f.calls.at(-2)[1], "/api/agent-accounts/three/remove");
  assert.equal(f.controls["account-add-name"].focused, true);
  f.decline();
  const before = f.calls.length;
  await f.list.onclick(f.event(f.button("remove", f.list.editors[1])));
  assert.equal(f.calls.length, before);
  assert.match(f.confirmations.at(-1), /Remover este perfil/);

  let failLoad = true;
  const offline = fixture((method, url, body, data) => {
    if (failLoad) { failLoad = false; throw Error("Serviço local indisponível."); }
    return data;
  }, []);
  await offline.context.renderAgentAccounts();
  assert.equal(offline.retry.hidden, false);
  assert.match(offline.status.textContent, /Não foi possível carregar contas/);
  await offline.retry.onclick();
  assert.equal(offline.retry.hidden, true);
  assert.match(offline.status.textContent, /Nenhuma conta cadastrada/);

  let complete;
  const racing = fixture((...[, , , data]) => new Promise(resolve => { complete = () => resolve(data); }));
  const loading = racing.context.renderAgentAccounts();
  racing.leave();
  complete();
  await loading;
  assert.equal(racing.list.html, undefined);
  console.log("Contas e agentes — regressão da interface: OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
