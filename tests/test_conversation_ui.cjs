"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.disabled = false;
    this.hidden = false;
    this.isConnected = true;
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this[name] = value; }
  focus() { this.focused = true; }
  set textContent(value) { this._text = value; this.children = []; }
  get textContent() { return this._text || ""; }
  set value(value) { this._value = String(value); }
  get value() { return this._value ?? this.children[0]?.value ?? ""; }
}
class Option extends Element {
  constructor(label, value) {
    super("option");
    this.textContent = label;
    this.value = value;
  }
}

const source = fs.readFileSync(path.join(__dirname, "../app/static/conversation.js"), "utf8");
const accountSource = fs.readFileSync(path.join(__dirname, "../app/static/agent-accounts.js"), "utf8");
const catalog = [{ id: "model-1", label: "Modelo Oficial", efforts: ["low", "high"], default_effort: "low" }];
const renews_at = Math.floor(Date.now() / 1000) + 3600;
const rows = [
  { id: "one", agent: "codex", name: "Codex principal", default: true, enabled: true, subscription_only: true, models: catalog },
  { id: "two", agent: "codex", name: "Codex QA", enabled: true, subscription_only: true, models: [],
    quota_windows: [{kind: "five_hour", used_percent: 20, renews_at}, {kind: "weekly", used_percent: 40, renews_at}] },
  { id: "three", agent: "claude", name: "Claude Design", enabled: true, subscription_only: true },
  { id: "disabled", agent: "codex", enabled: false, subscription_only: true },
  { id: "paid", agent: "codex", enabled: true, subscription_only: false },
];
const nodes = root => [root, ...root.children.filter(item => item instanceof Element).flatMap(nodes)];
const text = root => root.textContent + root.children.map(child => child instanceof Element ? text(child) : child).join("");
const project = "/api/projects/project";

async function fixture({ modules = [], archived = false, startError = null, failPoll = false, orphan = false } = {}) {
  const requests = [];
  const root = new Element("div");
  const storageWrites = [];
  const localStorage = new Proxy({
    setItem(...args) { storageWrites.push(args); },
  }, {
    set(_, key, value) { storageWrites.push([key, value]); return true; },
  });
  const context = {
    window: { localStorage },
    document: { getElementById: id => id === "conversation-panel" ? root : null, createElement: tag => new Element(tag) },
    Option, localStorage, setTimeout: callback => setImmediate(callback),
    fetch: async (url, options) => {
      const { method } = options;
      const body = options.body ? JSON.parse(options.body) : undefined;
      const answer = (data, status = 200) => ({ ok: status < 400, status, json: async () => structuredClone(data) });
      requests.push({ url, method, body });
      if (url === "/api/agent-accounts") return answer({ accounts: rows });
      if (url === project + "/agent-runtime") return answer({ revision: "rev", enabled: true });
      if (url === project + "/modules") {
        if (method === "GET") return answer({ modules });
        const module = { id: "mod", ...body, tasks: [] };
        modules.push(module);
        return answer(module, 201);
      }
      if (url === project + "/modules/mod/tasks") {
        const task = { id: "task", ...body };
        modules.find(module => module.id === "mod").tasks.push(task);
        return answer(task, 201);
      }
      if (url === project + "/agent-runs" && method === "POST") {
        if (startError) {
          const error = startError;
          startError = null;
          return answer(error, 409);
        }
        const id = "run-" + requests.filter(req => req.url === url && req.method === "POST").length;
        return answer({ id, status: "running", finished_at: null }, 201);
      }
      const run = /^\/api\/projects\/project\/agent-runs\/(run-\d+)(\/reply)?$/.exec(url);
      assert.ok(run, "rota inesperada " + url);
      assert.equal(method, "GET");
      if (run[2]) return answer({ reply: "Resposta literal <b>" + run[1] + "</b>" });
      if (failPoll) {
        failPoll = false;
        return answer({ error: "Consulta temporariamente indisponível." }, 503);
      }
      if (orphan) {
        orphan = false;
        return answer({ id: run[1], status: "interrupted", state: "running", finished_at: null });
      }
      return answer({ id: run[1], status: "completed", finished_at: "2026-12-11T00:00:00Z",
        result: { session_id: "session", observation: { counted_tokens: 42, tokens_complete: true } } });
    },
  };
  vm.runInNewContext(accountSource, context);
  vm.runInNewContext(source, context);
  const mount = () => context.window.mountConversation("project", archived);
  await mount();
  const control = label => nodes(root).find(node => node.tagName === "label" && node.children[0] === label)?.children.at(-1);
  const button = label => nodes(root).find(node => node.tagName === "button" && !node.hidden && text(node) === label);
  const posts = suffix => requests.filter(req => req.url === project + suffix && req.method === "POST");
  const submit = () => nodes(root).find(node => node.tagName === "form").onsubmit({ preventDefault() {} });
  const selectAccount = id => {
    control("Conta").value = id;
    control("Conta").onchange();
  };
  const send = message => {
    control("Mensagem").value = message;
    return submit();
  };
  return { root, requests, storageWrites, control, button, posts, mount, selectAccount, send, submit };
}

(async () => {
  const f = await fixture();
  assert.deepEqual(f.control("Conta").children.map(child => child.value), ["", "two", "one"]);
  assert.match(text(f.control("Conta")), /Codex QA · sugerida · 80% em 5 h, 60% na semana/);
  assert.equal(f.control("Conta").value, "");
  await f.send("Sem escolher conta");
  assert.equal(f.posts("/agent-runs").length, 0);
  f.selectAccount("one");
  await f.send("O projeto tem um loop jogável?");
  assert.equal(f.posts("/agent-runs").length, 0);
  assert.match(text(f.root), /Informe a raiz absoluta do repositório Git/);
  f.control("Workspace").value = "J:/Fixture/Studio";
  f.control("Modelo").value = "model-1";
  f.control("Modelo").onchange();
  assert.deepEqual(f.control("Esforço de raciocínio").children.map(child => child.value), ["", "low", "high"]);
  f.control("Esforço de raciocínio").value = "high";

  const first = f.submit();
  assert.match(text(f.root), /aguardando…/);
  assert.equal(f.button("Enviar").disabled, true);
  await f.submit();
  await first;
  assert.deepEqual(f.posts("/agent-runs").map(req => req.body), [{
    agent: "codex", account_id: "one", model: "model-1", effort: "high",
    workspace: "J:/Fixture/Studio", prompt: "O projeto tem um loop jogável?", mode: "read_only",
    tier: "T1", tier_reason: "", skills: [], confirm: true, module_id: "mod", task_id: "task", revision: "rev",
  }]);
  assert.match(text(f.root), /42 tokens informados/);
  await f.send("O que devo testar primeiro?");
  assert.equal(f.posts("/agent-runs")[1].body.resume_of, "run-1");
  assert.equal(f.posts("/agent-runs")[1].body.prompt, "O que devo testar primeiro?");
  assert.match(text(f.root), /O projeto tem um loop jogável\?.*Resposta literal <b>run-1<\/b>.*O que devo testar primeiro\?.*Resposta literal <b>run-2<\/b>/);

  f.selectAccount("two");
  assert.doesNotMatch(text(f.root), /Resposta literal/);
  await f.send("O que há neste projeto?");
  assert.equal(f.posts("/agent-runs")[2].body.account_id, "two");
  assert.equal(Object.hasOwn(f.posts("/agent-runs")[2].body, "resume_of"), false);
  assert.equal(f.posts("/agent-runs")[2].body.model, "");
  assert.equal(f.posts("/agent-runs")[2].body.effort, "");

  await f.mount();
  assert.doesNotMatch(text(f.root), /O que há neste projeto\?|Resposta literal/);
  assert.equal(f.control("Conta").value, "");
  f.selectAccount("one");
  f.control("Workspace").value = "J:/Fixture/Studio";
  await f.send("Nova visita");
  assert.equal(Object.hasOwn(f.posts("/agent-runs")[3].body, "resume_of"), false);
  assert.deepEqual(f.posts("/modules").map(req => req.body), [
    { name: "Conversas", description: "", acceptance: [], depends_on: [] },
  ]);
  assert.deepEqual(f.posts("/modules/mod/tasks").map(req => req.body), [{ name: "Conversa livre", objective: "" }]);
  assert.deepEqual(f.storageWrites, []);
  assert.match(text(f.root),
    /O histórico desta conversa não é salvo; ao fechar ou recarregar, ele some\. As execuções continuam no Histórico\./);

  const blocked = await fixture({ startError: { error: "Memória insuficiente.",
    blocker: { code: "resource_pressure" } } });
  blocked.selectAccount("one");
  blocked.control("Workspace").value = "J:/Fixture/Studio";
  await blocked.send("Verificar a Task");
  assert.match(text(blocked.root), /Memória insuficiente.*Feche aplicativos pesados ou aguarde a liberação de recursos/);
  await blocked.button("Tentar novamente").onclick();
  assert.deepEqual(blocked.posts("/agent-runs")[0].body, blocked.posts("/agent-runs")[1].body);
  assert.equal(blocked.posts("/modules").length, 1);
  assert.equal(blocked.posts("/modules/mod/tasks").length, 1);
  assert.equal(blocked.button("Tentar novamente"), undefined);
  assert.equal(nodes(blocked.root).filter(node => node.textContent === "Verificar a Task").length, 1);

  const interrupted = await fixture({ failPoll: true, modules: [{ id: "mod", name: "Conversas", tasks: [] }] });
  interrupted.selectAccount("one");
  interrupted.control("Workspace").value = "J:/Fixture/Studio";
  await interrupted.send("Acompanhar");
  assert.equal(interrupted.button("Enviar").disabled, true);
  await interrupted.button("Tentar novamente").onclick();
  assert.equal(interrupted.posts("/agent-runs").length, 1);
  assert.equal(interrupted.posts("/modules").length, 0);
  assert.equal(interrupted.posts("/modules/mod/tasks").length, 1);
  assert.match(text(interrupted.root), /Resposta literal/);

  const pending = await fixture({ orphan: true });
  pending.selectAccount("one");
  pending.control("Workspace").value = "J:/Fixture/Studio";
  await pending.send("Consultar");
  assert.match(text(pending.root), /interrompida, aguardando confirmação/);
  assert.equal(pending.requests.filter(req => req.url.includes("/agent-runs/")).length, 1);
  assert.equal(pending.posts("/agent-runs").length, 1);
  assert.equal(pending.button("Tentar novamente"), undefined);
  assert.equal(pending.button("Enviar").disabled, false);

  const archived = await fixture({ archived: true });
  assert.match(text(archived.root), /Reabra o projeto/);
  assert.equal(archived.button("Enviar"), undefined);
  assert.deepEqual(archived.requests, []);
  console.log("Conversa por projeto — regressão da interface: OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
