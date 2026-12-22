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
  scrollIntoView() {}
  contains(node) { return this.all.includes(node); }
  click() { if (!this.disabled) return this.onclick(); }
}
const principal = {agent: "codex", account_id: "a", effort: "", model: ""};
const chosen = {available: true, selection: principal};
const executor = {...principal, account_id: "b", name: "Revisão"};
const plan = {objective: "<em>Texto</em>", paths: ["guia.md"], verify: "Conferir links", mode: "edit"};
async function fixture({empty, denied, turns = []} = {}) {
  const calls = [];
  const root = new Node("div"), input = new Node("textarea"), send = new Node("button");
  const composer = input.parentElement = new Node("section");
  const item = {id: "id", message: "Organize", principal: {...principal, name: "Oficina"}, executor, plan,
    state: "proposed", card: "c"};
  const window = {LiaV2Shell: {accountsHref: "#/config/v2/accounts"}};
  const prefs = {roles: empty ? {chat: {}, coordinator: {}, executors: []} :
    {chat: chosen, coordinator: chosen, executors: [{selection: executor, available: true}]},
    configured: ["chat"], options: []};
  const setup = {owner: "ready", next: empty ? "account" : "ready", clis: [{agent: "codex", available: true}],
    accounts: empty ? [] : [{agent: "codex", id: "a", name: "Oficina"}],
    discoverable_accounts: empty ? [{ref: "opaque", label: "Pessoal", agent: "codex", busy: false},
      {ref: "other", label: "Outra", agent: "codex", busy: true}] : []};
  const api = async (method, url, data, headers) => {
    calls.push([method, url, data && JSON.parse(JSON.stringify(data)), headers]);
    if (url === "/api/setup") return setup;
    if (url === "/api/preferences/roles") return prefs;
    if (url === "/api/consents") return {id: "native", state: "pending"};
    if (url === "/api/consents/native") return {state: denied ? "denied" : "approved"};
    if (url === "/api/setup/accounts/adopt") return headers ? {} : {subject_digest: "d"};
    if (url.endsWith("/diff")) return {diff: "+<script>"};
    if (url !== "/api/projects/p/conversation") throw Error(url);
    if (method === "GET") return {turns};
    if (data.action === "message") return item;
    if (data.action === "authorize") return {...item, pending: {action: "development_scope", subject_digest: "d"}};
    if (data.action === "confirm") return {...item, state: "review", files: ["guia.md"], run_id: "run"};
    if (data.action === "adjust") return {...item, state: "discarded"};
    throw Error("ação inesperada");
  };
  vm.runInNewContext(source, {window, api, crypto: {randomUUID: () => "abc"},
    document: {createElement: tag => new Node(tag), getElementById: id => ({
      "project-conversation": root, "lia-chat-send": send, "lia-chat-prompt": input})[id]},
    setTimeout: fn => setImmediate(fn), Option: class extends Node {
      constructor(label, value) { super("option"); this.value = value; this.textContent = label; }
    }, LiaV2: {button: text => Object.assign(new Node("button"), {textContent: text})}});
  await window.LiaConversation.mount("p", {draft: "Organize"});
  return {root, calls, input, send, mode: composer.all.find(n => n.tag === "select"), composer,
    find: label => root.all.find(n => n.textContent === label)};
}

test("Conta ocupada, adoção por referência e consentimento único", async () => {
  const {find, calls, send} = await fixture({empty: true});
  assert.equal(send.disabled, true);
  assert.equal(find("Conta ocupada").disabled, true);
  assert.ok(find("Entrar com Codex"));
  await find("Usar conta existente").click();
  const requests = calls.filter(c => c[0] === "POST");
  assert.deepEqual(requests[0][2], {ref: "opaque", name: "Pessoal"});
  assert.deepEqual(requests[1][2], {action: "adopt_account", subject_digest: "d"});
  assert.equal(requests[2][3]["X-Lia-Consent"], "native");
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

test("Reabrir só lê o plano persistido", async () => {
  const {find, calls} = await fixture({turns: [{id: "abc", message: "Teste", executor, plan, state: "proposed"}]});
  assert.ok(find("Autorizar e iniciar"));
  assert.ok(calls.every(c => c[0] === "GET"));
});
