"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.disabled = false; this.hidden = false; this.isConnected = true; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; delete this._value; }
  set textContent(value) { this._text = value; this.children = []; }
  get textContent() { return this._text; }
  set value(value) { this._value = String(value); }
  get value() {
    if (this.tagName !== "select") return this._value || "";
    return this._value ?? this.children.find(x => x.selected)?.value ?? this.children[0]?.value ?? "";
  }
  get selectedOptions() { return this.children.filter(option => option.value === this.value); }
  focus() { this.focused = true; }
}
class Option extends Element {
  constructor(label, value, defaultSelected, selected) { super("option"); this.textContent = label; this.value = value; this.selected = selected; }
}

const source = fs.readFileSync(path.join(__dirname, "../app/static/agents.js"), "utf8");
const accountSource = fs.readFileSync(path.join(__dirname, "../app/static/agent-accounts.js"), "utf8");
const chat = {window: {}, document: {createElement: tag => new Element(tag), addEventListener() {}, body: new Element("body")}};
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/static/project-chat.js"), "utf8"), chat);
const {reveal, hides, hiddenText} = chat.window.LiaConversation;
const catalog = [{id: "model-1", label: "Modelo Oficial", efforts: ["low", "high"], default_effort: "low"}];
const rows = [
  {id: "one", agent: "codex", name: "Codex principal", default: true, enabled: true, subscription_only: true, state: "connected", models: catalog},
  {id: "two", agent: "codex", name: "Codex QA", default: false, enabled: true, subscription_only: true, state: "unchecked", models: []},
  {id: "three", agent: "claude", name: "Claude Design", default: true, enabled: true, subscription_only: true, state: "connected", models: []},
  {id: "blocked", agent: "codex", name: "Codex bloqueado", default: false, enabled: true, subscription_only: false, state: "connected"},
];
const prior = {id: "prior", account: {id: "one", name: "Codex principal"}, agent: "codex", model: "model-1", effort: "high",
  transport: "managed_cli", mode: "read_only", module_id: "mod", task_id: "task2", workspace: "J:/Fixture/Original",
  status: "failed", result: {session_id: "original-session", error_kind: "usage_limit"}};

const nodes = root => [root, ...root.children.filter(item => item instanceof Element).flatMap(nodes)];
const text = root => (root.textContent || "") + root.children.map(child => child instanceof Element ? text(child) : child).join("");

async function fixture(accounts = rows, runs = [prior], archived = false, startError = null, {
  runtimeConfig = {}, preferences = new Map(), approvals = [{action: "development_scope", state: "approved"}],
  continueError = null, modules = [], pid = "project", queueDelegation = false, confirmAction = () => true,
  tasks = [["mod/task1", "Task 1"], ["mod/task2", "Task 2"]], game = true, consent, diff = "+<exemplo>",
} = {}) {
  const requests = [];
  let available = true;
  let liveAccounts = accounts;
  const root = new Element("main");
  const confirmDialog = [];
  let refreshRuns;
  const context = {
    window: {LiaConversation: {consent, reveal, hides, hiddenText}}, document: {getElementById: () => root, createElement: tag => new Element(tag)}, Option,
    localStorage: {getItem: key => preferences.get(key) ?? null, setItem: (key, value) => preferences.set(key, value)},
    confirm: message => { confirmDialog.push(message); return confirmAction(); }, toast() {},
    setTimeout: callback => { refreshRuns = callback; return 1; }, clearTimeout() {},
    fetch: async (url, options) => {
      const method = options.method;
      const body = options.body ? JSON.parse(options.body) : undefined;
      requests.push({url, method, body});
      let data;
      if (url === "/api/agent-accounts") {
        if (!available) return {ok: false, json: async () => ({error: "Cadastro offline"})};
        data = {accounts: liveAccounts};
      } else if (url.endsWith("/agent-runtime") && method === "PUT" && consent && !body.consent_id) {
        data = {state: "preview", action: "runtime_config", subject_digest: "digest"};
      } else if (url.endsWith("/agent-runtime")) data = {revision: "rev", enabled: true, agents: {}, ...runtimeConfig};
      else if (url.endsWith("/approvals")) data = {requests: approvals};
      else if (url.endsWith("/agent-runs/prior/diff") && method === "GET") data = {diff};
      else if (url.endsWith("/agent-runs/prior/continue") && method === "POST") {
        if (continueError) return {ok: false, status: 409, json: async () => continueError};
        data = {run_id: "continued", task_id: "task2"};
      } else if (url.endsWith("/modules")) {
        if (method === "GET") data = {modules};
        else {
          data = {id: "delegations", ...body, tasks: []};
          modules.push(data);
        }
      } else if (url.endsWith("/modules/delegations/tasks") && method === "POST") {
        const module = modules.find(item => item.id === "delegations");
        data = {id: `new-${module.tasks.length + 1}`, ...body};
        module.tasks.push(data);
      } else if (url.endsWith("/reply")) data = {reply: "Resposta literal <b>sem HTML</b>"};
      else if (url.endsWith("/agent-runs/waiting/cancel") && method === "POST") {
        runs.find(run => run.id === "waiting").status = "cancelled";
        data = {status: "cancelled"};
      } else if (url.endsWith("/agent-runs/orphan/confirm-interruption") && method === "POST") {
        data = Object.assign(runs[0], {status: "failed", state: "failed", result: {code: "interrupted"}});
      } else if (url.endsWith("/agent-runs/behind?handoff=1")) data = {handoff: "Contexto da fila"};
      else if (url.endsWith("/agent-runs")) {
        if (method === "GET") data = {runs};
        else {
          if (startError) {
            const error = startError;
            startError = null;
            return {ok: false, status: 409, json: async () => error};
          }
          if (queueDelegation) {
            data = {id: "behind", status: "queued", queue_position: 2, agent: body.agent, mode: body.mode};
            runs.push(data);
          } else {
            data = body.agent === "claude" && body.account_id ?
              {id: "run", transport: "native", account: {id: "three", name: "Claude Design"}, handoff: "Contexto <seguro>"} :
              {id: "run", transport: "managed_cli"};
          }
        }
      } else if (url.endsWith("/coordinate")) data = {id: "chain"};
      else if (url.endsWith("/unreal")) data = {unreal_run_id: "started-unreal"};
      else if (url.endsWith("/agent-chains")) data = {chains: []};
      else if (url.endsWith("/agent-chains/chain")) data = {state: "completed", steps: []};
      else throw Error("unexpected route " + url);
      return {ok: true, json: async () => data};
    },
  };
  vm.runInNewContext(accountSource, context);
  vm.runInNewContext(source, context);
  await context.window.mountAgentPanel(pid, tasks, archived, "preparation", game);
  const field = label => nodes(root).find(node => node.tagName === "label" && node.children[0] === label);
  const control = label => field(label).children.at(-1);
  const button = label => nodes(root).find(node => node.tagName === "button" && text(node) === label);
  const latest = suffix => requests.findLast(req => req.method === "POST" && req.url.endsWith(suffix));
  return {root, requests, confirmDialog, field, control, button, latest,
    refreshRuns: () => refreshRuns(), changeAccounts: next => { liveAccounts = next; }, offline: () => { available = false; }};
}

(async () => {
  const configured = {path:"codex.exe", ref:"cli:old"};
  const detected = {path:"codex.exe", ref:"cli:new"};
  const panel = await fixture(rows, [], false, null, {runtimeConfig:{
    agents:{codex:{executable:configured.ref}}, candidates:{codex:detected.ref}, codex_cli:{configured, detected}
  }});
  const change = panel.button("Usar o Codex detectado");
  assert.equal(change.hidden, false);
  await panel.button("Aprovar e salvar contrato").onclick();
  change.onclick();
  await panel.button("Aprovar e salvar contrato").onclick();
  assert.deepEqual(panel.requests.filter(r => r.method === "PUT").map(r => r.body.agents.codex.executable),
    [configured.ref, detected.ref]);
  for (const denied of [false, true]) {
    const contract = await fixture(rows, [], false, null, {consent: async pending => {
      assert.equal(pending.action, "runtime_config");
      assert.equal(pending.subject_digest, "digest");
      if (denied) throw Error("Recusado");
      return "native";
    }});
    await contract.button("Aprovar e salvar contrato").onclick();
    const writes = contract.requests.filter(r => r.method === "PUT");
    assert.equal(writes.length, denied ? 1 : 2);
    if (denied) assert.match(text(contract.root), /Recusado/);
    else assert.deepEqual(writes[1].body, {...writes[0].body, consent_id: "native"});
  }
  const f = await fixture();
  const agent = f.control("Agente");
  const account = f.control("Conta");
  const model = f.control("Modelo Codex");
  const alias = f.control("Modelo ou alias do Claude Code");
  const effort = f.control("Esforço de raciocínio");
  const draft = f.control("Instrução");
  const start = f.button("Delegar (execução real)");
  const reload = f.button("Atualizar contas");
  assert.equal(account.value, "three");
  assert.equal(f.field("Modelo Codex").hidden, true);
  assert.equal(f.field("Modelo ou alias do Claude Code").hidden, false);
  assert.equal(f.field("Esforço de raciocínio").hidden, true);
  alias.value = "sonnet";
  f.control("Esforço conferido no Claude Code").value = "medium";
  draft.value = "Solicitação original";
  f.control("Workspace").value = "J:/Fixture/Studio";
  await start.onclick();
  assert.deepEqual(f.latest("/agent-runs").body, {agent:"claude", mode:"read_only", module_id:"mod", task_id:"task1",
    workspace:"J:/Fixture/Studio", instruction:"Solicitação original", revision:"rev", confirm:true, queue_if_busy:true,
    tier:"T1", tier_reason:"", account_id:"three", model:"sonnet", effort:"medium"});
  assert.equal(f.field("Contexto para colar no terminal Claude Code").hidden, false);
  assert.equal(f.control("Contexto para colar no terminal Claude Code").value, "Contexto <seguro>");
  assert.equal(f.control("Contexto para colar no terminal Claude Code").readOnly, true);

  agent.value = "codex";
  agent.onchange();
  assert.equal(account.value, "");
  const lastExplicitRun = f.latest("/agent-runs");
  await start.onclick();
  assert.equal(f.latest("/agent-runs"), lastExplicitRun);
  assert.equal(account.children.find(option => option.value === "blocked").disabled, true);
  account.value = "one";
  account.onchange();
  model.value = "model-1";
  model.onchange();
  assert.deepEqual(effort.children.map(option => option.value), ["", "low", "high"]);
  effort.value = "high";
  await reload.onclick();
  assert.equal(model.value, "model-1");
  assert.equal(effort.value, "high");
  assert.equal(draft.value, "Solicitação original");
  await start.onclick();
  assert.equal(f.latest("/agent-runs").body.account_id, "one");
  assert.equal(f.latest("/agent-runs").body.model, "model-1");
  assert.equal(f.latest("/agent-runs").body.effort, "high");
  account.value = "two";
  account.onchange();
  assert.equal(model.value, "");
  assert.equal(effort.value, "");

  assert.match(text(f.root), /Limite de uso atingido nesta conta/);
  assert.match(text(f.root), /original-session/);
  await f.button("Ler resposta do Codex").onclick();
  assert.equal(f.control("Resposta do Codex").value, "Resposta literal <b>sem HTML</b>");
  f.button("Retomar sessão").onclick();
  assert.equal(account.value, "one");
  assert.equal(account.disabled, true);
  assert.equal(f.control("Task").value, "mod/task2");
  assert.equal(f.control("Task").disabled, true);
  assert.equal(f.control("Workspace").value, "J:/Fixture/Original");
  assert.equal(model.value, "model-1");
  assert.equal(effort.value, "high");
  await start.onclick();
  assert.equal(f.latest("/agent-runs").body.resume_of, "prior");
  assert.equal(f.latest("/agent-runs").body.account_id, "one");
  assert.equal(f.latest("/agent-runs").body.task_id, "task2");
  assert.equal(f.latest("/continue"), undefined);

  const approvals = [{action: "development_scope", policy_configured_at: "2026-12-01", state: "stale"}];
  const governed = await fixture(rows, [prior], false, null, {approvals});
  governed.button("Retomar sessão").onclick();
  governed.control("Instrução").value = "Continue a análise";
  await governed.button("Delegar (execução real)").onclick();
  assert.equal(governed.latest("/agent-runs"), undefined);
  assert.deepEqual(governed.latest("/continue"), {url: "/api/projects/project/agent-runs/prior/continue",
    method: "POST", body: {instruction: "Continue a análise"}});
  assert.match(text(governed.root), /Execução continued iniciada/);

  const denied = await fixture(rows, [prior], false, null, {approvals,
    continueError: {error: "A operação exige autoridade de desenvolvimento vigente."}});
  denied.button("Retomar sessão").onclick();
  denied.control("Instrução").value = "Continue a análise";
  await denied.button("Delegar (execução real)").onclick();
  assert.equal(denied.latest("/agent-runs"), undefined);
  assert.match(text(denied.root), /Não foi possível retomar a sessão\. A operação exige autoridade de desenvolvimento vigente\./);

  const modules = [];
  const preferences = new Map();
  const reuse = await fixture(rows, [prior], false, {error: "Aguarde a execução ativa."}, {modules, preferences, tasks: []});
  const reuseTask = reuse.control("Task");
  const newTask = reuseTask.children.find(option => text(option) === "Nova Task a partir da instrução").value;
  assert.equal(reuseTask.value, newTask);
  const reuseStart = reuse.button("Delegar (execução real)");
  await reuseStart.onclick();
  assert.match(text(reuse.root), /Escreva a primeira linha da instrução para dar nome à Task/);
  assert.equal(reuse.latest("/modules"), undefined);
  reuse.control("Agente").value = "codex";
  reuse.control("Agente").onchange();
  reuse.control("Conta").value = "one";
  reuse.control("Conta").onchange();
  reuse.control("Modelo Codex").value = "model-1";
  reuse.control("Modelo Codex").onchange();
  reuse.control("Esforço de raciocínio").value = "high";
  reuse.control("Modo de permissão").value = "edit";
  const newInstruction = "A".repeat(79) + "🚀continuação\r\nInstrução que não deve ser lembrada";
  reuse.control("Instrução").value = newInstruction;
  reuse.control("Workspace").value = "J:/Fixture/Reutilizar";
  await Promise.all([reuseStart.onclick(), reuseStart.onclick()]);
  await reuseStart.onclick({detail: 2});
  assert.deepEqual(reuse.requests.filter(req => req.method === "POST").map(req => req.url), [
    "/api/projects/project/modules", "/api/projects/project/modules/delegations/tasks", "/api/projects/project/agent-runs",
  ]);
  assert.equal(reuse.latest("/modules").body.name, "Delegações");
  assert.deepEqual(reuse.latest("/tasks").body, {name: "A".repeat(79) + "🚀", objective: newInstruction});
  assert.equal(reuseTask.value, "delegations/new-1");
  const saved = {workspace: "J:/Fixture/Reutilizar", agent: "codex", mode: "edit", accountId: "one", model: "model-1", effort: "high"};
  assert.deepEqual([...preferences.values()].map(JSON.parse), [saved]);
  await reuseStart.onclick();
  assert.equal(reuse.latest("/agent-runs").body.task_id, "new-1");
  assert.equal(modules[0].tasks.length, 1);

  const reopened = await fixture(rows, [], false, null, {modules, preferences});
  assert.equal(reopened.control("Instrução").value, "");
  for (const [label, value] of [["Workspace", saved.workspace], ["Agente", saved.agent], ["Modo de permissão", saved.mode],
    ["Conta", saved.accountId], ["Modelo Codex", saved.model], ["Esforço de raciocínio", saved.effort]]) {
    assert.equal(reopened.control(label).value, value);
  }
  reopened.control("Task").value = newTask;
  reopened.control("Instrução").value = "Segunda delegação";
  await reopened.button("Delegar (execução real)").onclick();
  assert.equal(reopened.latest("/modules"), undefined);
  assert.equal(reopened.latest("/agent-runs").body.module_id, "delegations");
  assert.equal(reopened.latest("/agent-runs").body.task_id, "new-2");
  assert.equal(modules.length, 1);
  assert.equal(modules[0].tasks.length, 2);
  assert.deepEqual([...preferences.values()].map(JSON.parse), [saved]);

  const disabled = await fixture(rows.map(row => row.id === "one" ? {...row, enabled: false} : {...row, default: true}),
    [], false, null, {preferences});
  assert.equal(disabled.control("Conta").value, "");
  assert.equal(disabled.control("Modelo Codex").value, "");
  assert.equal(disabled.control("Esforço de raciocínio").value, "");
  const other = await fixture(rows, [], false, null, {preferences, pid: "outro projeto"});
  assert.equal(other.control("Workspace").value, "");
  assert.equal(other.control("Agente").value, "claude");

  f.changeAccounts(rows.filter(a => a.id !== "one"));
  await reload.onclick();
  f.button("Retomar sessão").onclick();
  const requested = f.latest("/agent-runs");
  await start.onclick();
  assert.equal(f.latest("/agent-runs"), requested);
  f.button("Cancelar retomada").onclick();
  assert.equal(account.disabled, false);
  assert.match(text(f.root), /Retomada cancelada/);
  f.changeAccounts(rows);
  await reload.onclick();
  f.control("Conta Codex do primeiro passo").value = "one";
  f.control("Conta Codex do segundo passo").value = "two";
  nodes(f.root).find(node => node.placeholder?.startsWith("Passo 1")).value = "Analisar";
  nodes(f.root).find(node => node.placeholder?.startsWith("Passo 2")).value = "Revisar";
  await f.button("Coordenar duas etapas Codex").onclick();
  assert.deepEqual(f.latest("/coordinate").body.steps, [
    {agent:"codex", mode:"read_only", instruction:"Analisar", account_id:"one"},
    {agent:"codex", mode:"read_only", instruction:"Revisar", account_id:"two"},
  ]);

  const legacy = await fixture([], []);
  assert.equal(legacy.field("Conta").hidden, true);
  assert.match(text(legacy.root), /login legado/);
  await legacy.button("Delegar (execução real)").onclick();
  assert.equal(Object.hasOwn(legacy.latest("/agent-runs").body, "account_id"), false);
  assert.equal(Object.hasOwn(legacy.latest("/agent-runs").body, "model"), false);
  legacy.offline();
  await legacy.button("Atualizar contas").onclick();
  const before = legacy.requests.length;
  await legacy.button("Delegar (execução real)").onclick();
  assert.equal(legacy.requests.length, before);

  const now = Math.floor(Date.now() / 1000);
  const windows = (fiveHour, weekly, renewsAt = now + 3600) => [
    {kind: "five_hour", used_percent: fiveHour, renews_at: renewsAt},
    {kind: "weekly", used_percent: weekly, renews_at: now + 86400},
  ];
  const profile = (id, quota_windows, extra) => ({...rows[0], id, name: id, quota_windows, ...extra});
  const quotaRows = [
    profile("missing-reset", windows(99, 20, null)),
    profile("limit", windows(15, 90)),
    profile("busy", windows(2, 3), {activity: "session_in_use"}),
    profile("renewed", windows(100, 0, now)),
    profile("balanced", windows(20, 25)),
    profile("weekly-tight", windows(0, 50, now + 60)),
    profile("renews-first", windows(24, 26, now + 120)),
    profile("missing-usage", windows(null, 2)),
    profile("missing-window", windows(2, 3).slice(0, 1)),
  ];
  const ranked = await fixture(quotaRows, [], false, null, {preferences: new Map([
    ["lia-agent-delegation:project", JSON.stringify({agent: "codex"})],
  ])});
  const rankedAccount = ranked.control("Conta");
  assert.deepEqual(rankedAccount.children.map(option => option.value), [
    "", "renews-first", "balanced", "weekly-tight", "missing-reset", "renewed", "missing-usage", "missing-window", "busy", "limit",
  ]);
  assert.match(text(rankedAccount.children[1]), /sugerida · 76% em 5 h, 74% na semana · renova antes/);
  assert.match(text(rankedAccount.children.find(option => option.value === "renewed")), /franquia desconhecida/);
  assert.equal(rankedAccount.value, "");
  const chainAccount = ranked.control("Conta Codex do primeiro passo");
  assert.deepEqual(chainAccount.children.map(option => option.value), rankedAccount.children.map(option => option.value));
  assert.equal(chainAccount.value, "");
  rankedAccount.value = "limit";
  rankedAccount.onchange();
  const newRanking = quotaRows.map(row => row.id === "renews-first" ? {...row, activity: "account_operation"} : row);
  ranked.changeAccounts(newRanking);
  await ranked.button("Atualizar contas").onclick();
  assert.match(text(rankedAccount.children[1]), /balanced · sugerida/);
  assert.equal(rankedAccount.value, "limit");
  await ranked.button("Delegar (execução real)").onclick();
  assert.equal(ranked.latest("/agent-runs").body.account_id, "limit");
  ranked.changeAccounts([]);
  await ranked.button("Atualizar contas").onclick();
  const lastRankedRun = ranked.latest("/agent-runs");
  await ranked.button("Delegar (execução real)").onclick();
  assert.equal(ranked.latest("/agent-runs"), lastRankedRun);

  const memoryError = "Há 1,2 GB de memória disponíveis e são necessários 2,7 GB livres para iniciar esta operação. " +
    "Feche aplicativos pesados ou aguarde o fim de outra execução do Studio.";
  const pressure = await fixture(rows, [], false, {error: memoryError,
    blocker: {code: "resource_pressure", category: "dependency", action: "aguarde os recursos e repita o mesmo pedido"}});
  pressure.control("Instrução").value = "Verificar a Task";
  await pressure.button("Delegar (execução real)").onclick();
  const firstAttempt = pressure.latest("/agent-runs");
  const retry = pressure.button("Tentar novamente");
  assert.equal(retry.disabled, false);
  const delegation = nodes(pressure.root).find(node => node.children.includes(retry));
  const warning = delegation.children[delegation.children.indexOf(retry) + 1];
  assert.equal(warning.className, "banner warn");
  assert.equal(warning.role, "status");
  assert.equal(warning.textContent, "Não iniciou: " + memoryError);
  await retry.onclick();
  assert.notEqual(pressure.latest("/agent-runs"), firstAttempt);
  assert.deepEqual(pressure.latest("/agent-runs").body, firstAttempt.body);
  assert.equal(pressure.confirmDialog.length, 2);
  assert.equal(pressure.button("Delegar (execução real)"), retry);
  assert.equal(warning.className, "muted");
  assert.match(warning.textContent, /Terminal aberto/);

  const blocked = await fixture(rows, [], false, {error: "Aguarde a execução ativa.",
    blocker: {code: "project_busy", category: "dependency"}});
  await blocked.button("Delegar (execução real)").onclick();
  assert.equal(blocked.button("Tentar novamente"), undefined);
  assert.match(text(blocked.root), /Não iniciou: Aguarde a execução ativa\./);

  const waiting = [{id: "waiting", agent: "claude", mode: "read_only", status: "queued", queue_position: 1}];
  const queued = await fixture(rows, waiting, false, null, {queueDelegation: true});
  assert.match(text(queued.root), /Aguardando recursos \(posição 1\)/);
  const cancel = queued.button("Cancelar");
  await queued.button("Delegar (execução real)").onclick();
  assert.equal(queued.latest("/agent-runs").body.queue_if_busy, true);
  assert.match(text(queued.root), /Execução behind entrou na fila/);
  await queued.refreshRuns();
  assert.match(text(queued.root), /Aguardando recursos \(posição 2\)/);
  await cancel.onclick();
  assert.deepEqual(queued.latest("/cancel").body, {confirm: true});
  Object.assign(waiting[1], {status: "running", transport: "native", handoff_available: true});
  await queued.refreshRuns();
  assert.doesNotMatch(text(queued.root), /Aguardando recursos/);
  await queued.button("Mostrar contexto para o terminal").onclick();
  assert.equal(queued.control("Contexto para colar no terminal Claude Code").value, "Contexto da fila");

  const orphan = {...prior, id: "orphan", state: "running", status: "interrupted", result: null};
  let approved = false;
  const pending = await fixture(rows, [{...orphan}], false, null, {confirmAction: () => approved});
  assert.match(text(pending.root), /interrompida, aguardando confirmação/i);
  assert.equal(pending.button("Cancelar"), undefined);
  assert.equal(pending.button("Ler resposta do Codex"), undefined);
  assert.equal(pending.confirmDialog.length, 0);
  const reconcile = pending.button("Confirmar interrupção");
  await reconcile.onclick();
  assert.match(pending.confirmDialog[0], /orphan.*falha/);
  assert.ok(pending.requests.every(request => request.method === "GET"));
  approved = true;
  await reconcile.onclick();
  assert.deepEqual(pending.latest("/confirm-interruption"), {
    url: "/api/projects/project/agent-runs/orphan/confirm-interruption", method: "POST", body: {confirm: true},
  });
  assert.equal(pending.button("Confirmar interrupção"), undefined);
  assert.match(text(pending.root), /falhou/);

  const archived = await fixture(rows, [prior, orphan], true);
  assert.match(text(archived.root), /interrompida, aguardando confirmação/i);
  assert.equal(archived.button("Confirmar interrupção"), undefined);
  assert.equal(archived.button("Delegar (execução real)").disabled, true);
  assert.equal(archived.button("Retomar sessão"), undefined);
  const generic = await fixture(rows, [{...prior, status: "completed", mode: "edit", review: "accepted",
    result: {diff: {files: ["docs/index.md"]}}}], false, null, {game: false});
  assert.ok(generic.button("Ver alterações"));
  await generic.button("Ver alterações").onclick();
  assert.deepEqual(generic.requests.at(-1), {
    url: "/api/projects/project/agent-runs/prior/diff", method: "GET", body: undefined,
  });
  assert.ok(nodes(generic.root).some(n => n.tagName === "pre" && !n.hidden && n.textContent === "+<exemplo>"));
  assert.doesNotMatch(text(generic.root), /\bdiff\b/i);
  assert.ok(!text(generic.root).includes("caracteres invisíveis"));
  const hidden = await fixture(rows, [{...prior, status: "completed", mode: "edit", review: "pending",
    result: {diff: {files: ["docs/index.md"]}}}], false, null, {game: false, diff: "+acesso = \"admin\u202E\""});
  await hidden.button("Ver alterações").onclick();
  assert.ok(nodes(hidden.root).some(n => n.tagName === "pre" && !n.hidden && n.textContent === "+acesso = \"admin⟨U+202E⟩\""));
  assert.ok(nodes(hidden.root).some(n => !n.hidden && n.textContent === hiddenText));
  assert.equal(generic.button("Compilar no worktree"), undefined);
  assert.equal(generic.button("Executar Automation"), undefined);
  const qa = await fixture(rows, [{...prior, status: "completed", mode: "edit", review: "accepted", result: {
    diff: {files: ["Source/Game.cpp"]}, unreal_runs: [
      {action: "build", status: "completed", exit_code: 0, target: "GameEditor", unreal_run_id: "editor-build"},
      {action: "build", status: "failed", exit_code: 1, target: "GameEditor", unreal_run_id: "failed-build"},
    ],
  }}]);
  const build = qa.control("Build para Automation");
  assert.deepEqual(build.children.map(option => option.value), ["", "editor-build"]);
  assert.ok(nodes(qa.root).some(node => node.href === "#/project/project/runs/preparation/run/editor-build"));
  qa.control("Filtro de Automation").value = "Project.Smoke";
  await qa.button("Executar Automation").onclick();
  assert.equal(qa.latest("/unreal"), undefined);
  build.value = "editor-build";
  await qa.button("Executar Automation").onclick();
  assert.deepEqual(qa.latest("/unreal").body, {action: "test", build_run_id: "editor-build", test_filter: "Project.Smoke", confirm: true});
  console.log("Delegação multi-contas — regressão da interface: OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
