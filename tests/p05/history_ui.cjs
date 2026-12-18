"use strict";

// O cwd é o snapshot validado. O código do app só recebe DOM e fetch falsos.
const assert = require("node:assert/strict");
const vm = require("node:vm");
const source = require("node:fs").readFileSync("app/static/app.js", "utf8");

function tab(fetch) {
  const fields = new Map();
  function element(id) {
    if (!id.startsWith("lia-chat-") && !["view", "toast", "desktop-reload"].includes(id)) return null;
    if (!fields.has(id)) fields.set(id, {
      value: "", hidden: true, addEventListener(event, callback) { this[event] = callback; },
    });
    return fields.get(id);
  }
  const page = {
    document: {getElementById: element, querySelectorAll: () => [], body: {dataset: {}}},
    window: {addEventListener() {}}, location: {hash: "#/project/p"},
    confirm: () => true, setTimeout: () => 1, clearTimeout() {}, fetch,
  };
  vm.runInNewContext(source.replace(/navigate\(\);\s*$/, ""), page, {timeout: 2000});
  return {page, element};
}

function response(status, data) {
  return {ok: status < 400, status, json: async () => data};
}

async function staleRead() {
  let release;
  const first = tab((url, options) => {
    assert.deepEqual([options.method, url], ["GET", "/api/projects/p"]);
    return new Promise(resolve => { release = resolve; });
  });
  const pending = first.page.renderProject("p");
  let archived = false;
  const second = tab(async (url, options) => {
    assert.deepEqual([options.method, url], ["POST", "/api/projects/p/archive"]);
    archived = true;
    return response(200, {id: "p", archived, rev: {boot: "fixture", seq: 5}});
  });
  second.page.renderHome = async () => {};
  await second.page.archiveProject("p", false, {});
  assert.equal(archived, true);
  release(response(200, {entry: {id: "p", name: "P", archived: false}, stage_gate: {stage: "docs"},
                         rev: {boot: "fixture", seq: 4}}));
  await pending;
  return first.element("view").innerHTML.includes('id="lia-chat-send"') &&
         typeof first.element("lia-chat-send").click === "function";
}

async function delayedChat(id) {
  let release;
  const calls = [];
  const {page, element} = tab((url, options) => {
    calls.push([options.method, url]);
    if (options.method === "GET") return response(404, {});
    assert.equal(url, "/api/providers/local-model/chat");
    assert.equal(JSON.parse(options.body).prompt, "X");
    return new Promise((resolve, reject) => {
      release = () => id === "U3"
        ? resolve(response(409, {outcome: "refused", transmitted: false, current: {id: "p", archived: true}}))
        : reject(new TypeError("offline"));
    });
  });
  page.wireChat("p");
  const composer = element("lia-chat-prompt");
  element("lia-chat-model").value = "fixture";
  composer.value = "X";
  composer.input();
  assert.equal(element("lia-chat-send").disabled, false);
  const pending = element("lia-chat-send").click();
  composer.value = "Y";
  composer.input();
  release();
  await pending;
  assert.equal(composer.value, "Y");
  if (id === "U3") {
    const state = page.projectChat("p");
    return !state.messages && !state.turns.some(turn => turn.state === "not_sent");
  }
  // Nas revisões antigas nem há consulta após a queda. O 404 está armado.
  return calls.length === 1 && calls[0][0] === "POST";
}

const id = process.argv[2];
assert.ok(["U1", "U3", "U9"].includes(id));
(id === "U1" ? staleRead() : delayedChat(id)).then(red => {
  console.log(red ? "RED" : "NOT_REPRODUCED");
}).catch(() => { process.exitCode = 1; });
