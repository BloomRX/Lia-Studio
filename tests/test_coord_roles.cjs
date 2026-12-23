"use strict";
// DOM mínimo. A credencial é um valor sintético e o transporte fica em memória.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.value = ""; }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  remove() { this.removed = true; }
  focus() { this.focused = true; }
}
class Option extends Element {
  constructor(text, value) { super("option"); this.textContent = text; this.value = value; }
}
const controls = Object.fromEntries(["local", "fields", "form", "status", "save"].map(key => [key, new Element(key)]));
const document = {createElement: tag => new Element(tag), getElementById: id => controls[id.slice(5)]};
const choice = {agent: "codex", account_id: "one", model: "fixture", effort: "high"};
const ready = {available: true, selection: choice};
const blocked = {available: false, reason: "Cliente oficial indisponível.", selection: {...choice, agent: "claude", account_id: "two"}};
const fixed = "claude-sonnet-5-6";
const claude = {agent: "claude", account_id: "three", models: {sonnet: ["high"], [fixed]: ["high"]},
  aliases: ["sonnet"], observed_models: {sonnet: [fixed], [fixed]: [fixed]}};
const data = {revision: "current", roles: {chat: ready, coordinator: blocked, executors: [ready]},
  options: [{agent: "codex", account_id: "one", models: {fixture: ["low", "high"]}},
    {agent: "ollama", account_id: "local", models: {"tiny:1": []}},
    {agent: "claude", account_id: "two", models: {}, reason: blocked.reason},
    claude, {...claude, account_id: "four", observed_models: {}}]};
const calls = [];
let active = true;
const context = {document, Option, api: async (method, url, body, headers) => {
  assert.equal(url, "/api/preferences/roles");
  if (!controls.owner) throw Object.assign(Error("Acesso restrito"), {status: 403});
  assert.equal(controls.owner.value, "");
  assert.equal(headers.Authorization, "Bearer fixture");
  assert.equal(headers["X-Lia-Probe-Local"], "1");
  calls.push([method, body && JSON.parse(JSON.stringify(body))]);
  return data;
}};
const source = fs.readFileSync(path.join(__dirname, "../app/static/agent-accounts.js"), "utf8");
vm.runInNewContext(source, context);
context.bindRolePreferences(() => active, () => [{id: "one", name: "Teste"}]);
const submit = () => controls.form.onsubmit({preventDefault() {}});
const group = i => controls.fields.children.filter(node => node.className === "role-group")[i];
const row = (i, n = 0) => group(i).children[1].children[n];
const select = (i, index, n) => row(i, n).children[index].children[1];
const save = () => controls.save.onclick();
(async () => {
  await submit();
  controls.owner = controls.form.children[0].children[1];
  assert.equal(controls.owner.type, "password");
  await submit();
  assert.equal(calls.length, 0);
  assert.ok(controls.owner.focused);
  controls.local.checked = true;
  controls.owner.value = "fixture";
  await submit();
  assert.equal(calls[0][0], "GET");
  assert.equal(controls.status.textContent, "Papéis carregados.");
  const header = controls.fields.children[0];
  assert.equal(header.className, "role-header");
  assert.deepEqual(header.children.map(node => node.textContent), ["Papel", "Conta", "Modelo", "Esforço"]);
  assert.equal(group(2).children.at(-1).children[0], "Adicionar executor");
  const css = fs.readFileSync(path.join(__dirname, "../app/static/v2.css"), "utf8");
  assert.match(css, /@media \(min-width: 900px\)[\s\S]*\.role-caption\s*\{ display: none/);
  assert.equal(row(0).children[0].children[0].textContent, "Conta");
  assert.equal(select(0, 0).ariaLabel, "Principal / chat · Conta");
  assert.equal(select(0, 2).value, "high");
  const reason = row(1).children[3];
  assert.equal(reason.textContent, "");
  assert.equal(reason.children.length, 1);
  assert.equal(reason.children[0].textContent, "Claude Code não encontrado");
  for (const i of [0, 1, 2]) {
    assert.ok(!select(1, i).children.some(o => /indisponível/i.test(o.textContent)));
  }
  assert.equal(row(0).children[0].children[2].textContent, "Codex · Teste");
  assert.equal(select(1, 0).children.some(o => o.value === "local"), false);
  select(0, 0).value = "local";
  select(0, 0).onchange();
  select(0, 1).value = "tiny:1";
  select(0, 1).onchange();
  assert.ok(select(0, 2).disabled);
  assert.equal(select(2, 2).value, "high");
  controls.owner.value = "fixture";
  await save();
  assert.deepEqual(calls[1], ["PUT", {version: 1, revision: "current", roles: {
    chat: {agent: "ollama", account_id: "local", model: "tiny:1", effort: ""}}}]);
  group(2).children[2].onclick();
  assert.equal(group(2).children[1].children.length, 2);
  row(2).children[4].onclick();
  controls.owner.value = "fixture";
  await save();
  assert.deepEqual(calls[2][1].roles, {executors: []});
  active = false;
  await submit();
  assert.equal(calls.length, 3);
  active = true;
  function change(control, value) {
    control.value = value;
    control.onchange();
  }
  for (const i of [0, 1, 2]) {
    change(select(i, 0), "three");
    const options = select(i, 1).children;
    assert.deepEqual(options.map(o => o.value), ["", "sonnet", fixed]);
    assert.match(options[1].textContent, /sonnet.*apelido.*acompanha a versão atual/);
    assert.match(options[2].textContent, /claude-sonnet-5-6.*versão fixa/);
    change(select(i, 1), "sonnet");
    assert.match(row(i).children[3].textContent, /observado nesta conta.*claude-sonnet-5-6/);
    change(select(i, 0), "four");
    assert.equal(select(i, 1).value, "");
    assert.ok(select(i, 2).disabled);
    change(select(i, 1), i === 1 ? "sonnet" : fixed);
    assert.match(row(i).children[3].textContent, /Modelo conhecido.*não verificado nesta conta/i);
    assert.doesNotMatch(row(i).children[3].textContent, /claude-sonnet-5-6/);
    assert.equal(select(i, 2).children[1].value, "high");
    change(select(i, 2), "high");
  }
  const version = {agent: "claude", account_id: "four", model: fixed, effort: "high"};
  controls.owner.value = "fixture";
  await save();
  assert.deepEqual(calls[3], ["PUT", {version: 1, revision: "current", roles: {
    chat: version, coordinator: {...version, model: "sonnet"}, executors: [version]}}]);
  assert.equal(calls.length, 4);
  delete controls.owner;
  const native = [];
  let denied = true;
  context.window = {LiaConversation: {consent: async preview => {
    native.push(preview.action);
    if (denied) throw Error("Confirmação recusada.");
    return "approved";
  }}};
  context.api = async (method, url, body, headers) => {
    assert.equal(headers.Authorization, undefined);
    if (method === "GET") return data;
    if (!body.consent_id) return {state: "preview", action: "role_preferences", subject_digest: "digest"};
    assert.equal(body.consent_id, "approved");
    assert.deepEqual(Object.keys(body.roles), ["chat", "coordinator"]);
    return data;
  };
  const binding = context.bindRolePreferences(() => true, () => []);
  await binding.refresh();
  assert.ok(controls.save.hidden);
  change(select(0, 2), "low");
  assert.ok(!controls.save.hidden);
  change(select(0, 2), "high");
  assert.ok(controls.save.hidden);
  await save();
  assert.equal(native.length, 0);
  change(select(0, 2), "low");
  change(select(1, 0), "three");
  await save();
  assert.match(controls.status.textContent, /recusada/);
  assert.equal(select(0, 2).value, "low");
  assert.equal(select(1, 0).value, "three");
  denied = false;
  await save();
  assert.deepEqual(native, ["role_preferences", "role_preferences"]);
  assert.equal(controls.status.textContent, "✓ Papéis salvos.");
  assert.equal(controls.status.className, "account-success");
  assert.ok(controls.save.hidden);
  const declaration = "Confirme o uso exclusivo da assinatura.";
  data.options[2].reason = blocked.reason = declaration;
  const label = "Conta " + "A".repeat(74);
  const bindingLong = context.bindRolePreferences(() => true, () => [{id: "two", name: label}]);
  await bindingLong.refresh();
  assert.equal(row(1).children[0].children[2].textContent, "Claude Code · " + label);
  const action = row(1).children[3].children[0];
  assert.equal(action.textContent, "Falta declarar o uso só da franquia");
  const details = {open: false};
  const field = Object.assign(new Element("input"), {closest: () => details});
  const lookup = document.getElementById;
  document.getElementById = id => id === "account-declare-two" ? field : lookup(id);
  action.onclick();
  assert.ok(details.open && field.focused);
  assert.equal(select(1, 0).value, "two");
  console.log("Papéis nas configurações · OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
