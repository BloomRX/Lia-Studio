"use strict";
// DOM mínimo. A credencial é um valor sintético e o transporte fica em memória.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.value = ""; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  remove() { this.removed = true; }
  focus() { this.focused = true; }
}
class Option extends Element {
  constructor(text, value) { super("option"); this.textContent = text; this.value = value; }
}
const controls = Object.fromEntries(["owner", "local", "fields", "form", "status"].map(key => [key, new Element(key)]));
const document = {createElement: tag => new Element(tag), getElementById: id => controls[id.slice(5)]};
const choice = {agent: "codex", account_id: "one", model: "fixture", effort: "high"};
const ready = {available: true, selection: choice};
const blocked = {available: false, reason: "Cliente ausente.", selection: {...choice, agent: "claude", account_id: "two"}};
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
const group = i => controls.fields.children[i];
const row = (i, n = 0) => group(i).children[1].children[n];
const select = (i, index, n) => row(i, n).children[index].children[1];
const save = () => controls.fields.children[3].onclick();
(async () => {
  await submit();
  assert.equal(calls.length, 0);
  assert.ok(controls.owner.focused);
  controls.local.checked = true;
  controls.owner.value = "fixture";
  await submit();
  assert.equal(calls[0][0], "GET");
  assert.equal(controls.status.textContent, "Papéis carregados.");
  assert.equal(select(0, 2).value, "high");
  assert.match(row(1).children[3].textContent, /Indisponível.*Cliente ausente/);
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
  console.log("Papéis nas configurações · OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
