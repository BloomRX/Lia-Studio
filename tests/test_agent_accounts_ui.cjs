"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/agent-accounts.js"), "utf8");
const app = fs.readFileSync(path.join(__dirname, "../app/static/app.js"), "utf8").replace(/navigate\(\);\s*$/, "");
const providers = [
  {id: "codex", provider: "openai", label: "Codex", available: true,
    cli: {version: "0.164.0", path: "C:/CLI <antigo>/codex.exe", minimum_version: "0.166.0", outdated: true}},
  {id: "claude", provider: "anthropic", label: "Claude Code", available: true,
    cli: {version: "2.1.325", path: "C:/CLI/claude.exe"}},
  {id: "future", provider: "Futuro", label: "Agente futuro", available: false},
];
const sampleAt = "2026-12-10T12:05:06+00:00";
const renewal = 1_800_000_000;
const unavailable = kind => ({kind, source: "unavailable", sample_at: null, age_seconds: null, renews_at: null});
const fiveHour = {kind: "five_hour", label: "codex", source: "current", sample_at: sampleAt,
  age_seconds: 720, used_percent: 0, renews_at: renewal, renewed_since_sample: false};
const profiles = [
  {id: "one", agent: "codex", name: "Principal <dev>", enabled: true, default: true, subscription_only: false,
    state: "connected", activity: "session_in_use", plan: "Pro", models: [{id: "test-model", label: "Modelo <controlado>"}],
    quota_windows: [fiveHour, unavailable("weekly")], sessions: 0,
    tokens: {input: 21, cached: 0, output: 7, reasoning: null},
    last_mission: {name: "Missão <ativa>"}, last_session: {id: "thread-previous", mission: {name: "Missão anterior"}},
    active_session: {id: "thread-live", mission: {name: "Missão <ativa>"}}},
  {id: "two", agent: "codex", name: "Codex QA", enabled: false, default: false, subscription_only: false,
    state: "disconnected", plan: null, models: null, limits: null, sessions: null, catalog_stale: true,
    quota_windows: [unavailable("five_hour"), unavailable("weekly")], tokens: null},
  {id: "three", agent: "claude", name: "Claude Design", enabled: true, default: true, subscription_only: true,
    state: "expired", plan: "Max", models: [], limits: [], sessions: 3},
];

function fixture(serve, accounts = profiles, agents = providers, serveHygiene = () => ({status: "unavailable"})) {
  const calls = [];
  const hygieneCalls = [];
  const confirmations = [];
  let confirmed = true;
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
    view: element(),
    "account-add": addForm, "account-list": list, "account-list-status": status,
    "account-list-retry": retry, "account-add-submit": element(), "account-add-name": element(),
    "hygiene-refresh": element(), "hygiene-status": element(), "hygiene-details": element(),
  };
  function button(action, editor) {
    const id = `account-${action}-${editor.dataset.accountId}`;
    controls[id] = element({id, dataset: {accountAction: action},
      closest: selector => selector === "[data-account-action]" ? controls[id] : editor});
    return controls[id];
  }
  const context = {
    document: {getElementById: id => controls[id]},
    window: {addEventListener() {}, LiaV2Settings: {render() { context.beginRender(); }}},
    location: {hash: "#/config/accounts"},
    confirm: message => { confirmations.push(message); return confirmed; },
  };
  vm.runInNewContext(source, context);
  vm.runInNewContext(app, context);
  context.api = async (method, url, body) => {
    if (url === "/api/supervision/hygiene") {
      hygieneCalls.push([method, url, body]);
      return serveHygiene();
    }
    calls.push([method, url, body]);
    return serve(method, url, body, {accounts, agents});
  };
  function go(hash) {
    context.location.hash = hash;
    return context.navigate();
  }
  const event = target => ({target, preventDefault() { this.prevented = true; }});
  return {context, calls, hygieneCalls, confirmations, status, retry, addForm, list, controls, event, button,
    leave: () => go("#/config/v2/general"), enter: () => go("#/config/accounts"),
    decline: () => { confirmed = false; }};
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
  let finishAccounts;
  const drafts = fixture((method, url, body, data) => drafts.calls.length === 2
    ? new Promise(resolve => { finishAccounts = () => resolve(data); }) : data);
  await drafts.enter();
  drafts.addForm.fields.agent.value = "claude";
  drafts.addForm.fields.name.value = "Nova conta";
  const edited = drafts.list.editors[1].fields;
  edited.name.value = "Nome <editado>";
  edited.enabled.checked = true;
  edited.default.checked = true;
  edited.subscription_only.checked = true;
  await drafts.leave();
  drafts.addForm.fields.agent.value = "codex";
  drafts.addForm.fields.name.value = "";
  drafts.list.editors = [];
  const pendingAccounts = drafts.enter();
  await drafts.leave();
  finishAccounts();
  await pendingAccounts;
  await drafts.enter();
  assert.equal(drafts.addForm.fields.agent.value, "claude");
  assert.equal(drafts.addForm.fields.name.value, "Nova conta");
  const editorHtml = drafts.list.html.split('data-account-id="two"')[1].split("</form>")[0];
  assert.match(editorHtml, /value="Nome &lt;editado&gt;"/);
  assert.match(editorHtml, /name="enabled" checked/);
  assert.match(editorHtml, /name="default" checked/);
  assert.match(editorHtml, /name="subscription_only"[^>]* checked/);
  assert.ok(drafts.calls.every(([method]) => method === "GET"));
  const f = fixture(response);
  await f.context.renderAgentAccounts();
  assert.match(f.controls.view.innerHTML, /href="#\/config\/accounts" aria-current="page"/);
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
  assert.ok(f.list.html.includes(`5 horas · ATUAL · 100% restante · há 12 min · Renovação em ${new Date(renewal * 1000).toLocaleString("pt-BR")}`));
  assert.match(f.list.html, /semanal · INDISPONÍVEL/);
  assert.match(f.list.html, /5 horas · INDISPONÍVEL/);
  assert.match(f.list.html, /Tokens da última execução<\/dt><dd>Entrada sem cache 21 · Cache 0 · Saída 7 · Raciocínio indisponível/);
  assert.match(f.list.html, /Tokens da última execução<\/dt><dd>Indisponível/);
  assert.match(f.list.html, /Última missão<\/dt><dd>Missão &lt;ativa&gt;/);
  assert.match(f.list.html, /Última sessão registrada<\/dt><dd>thread-previous · Missão anterior/);
  assert.match(f.list.html, /Sessão ativa<\/dt><dd>thread-live · Missão &lt;ativa&gt;/);
  assert.match(f.list.html, /Sessão ativa<\/dt><dd>Sem sessão ativa/);
  assert.match(f.list.html, /Desabilitada no Studio/);
  assert.match(f.list.html, /Autenticação expirada/);
  assert.match(f.list.html, /Sessões associadas<\/dt><dd>3/);
  assert.match(f.list.html, /Atividade<\/dt><dd>Em uso pelo Studio/);
  assert.match(f.list.html, /Atividade<\/dt><dd>Indisponível/);
  assert.match(f.list.html, /Versão do CLI<\/dt><dd>2\.1\.325/);
  assert.match(f.list.html, /Consulte \/model no Claude Code/);
  assert.match(f.list.html, /Consulte \/usage no Claude Code/);
  assert.match(f.list.html, /janelas de cinco horas e semanal/);
  assert.doesNotMatch(f.list.html, /<dev>|<controlado>|<ativa>/);

  const verifiedAt = sampleAt;
  const expiresAt = "2026-12-20T12:05:06+00:00";
  const reopened = fixture(response, [{...profiles[0], state: "unchecked", plan: null, models: null, limits: null,
    quota_windows: [
      {...fiveHour, source: "history", age_seconds: 10800, used_percent: 70, renewed_since_sample: true},
      {...fiveHour, kind: "weekly", source: "history", age_seconds: 10800, used_percent: 15, renews_at: null},
      {...fiveHour, kind: "other", label: "modelo-extra", source: "history", age_seconds: 10800},
    ],
    last_verification: {state: "limited", plan: "Pro", model_count: 2, login_expires_at: expiresAt, verified_at: verifiedAt}}]);
  await reopened.context.renderAgentAccounts();
  assert.ok(reopened.list.html.includes(`Verificada em ${new Date(verifiedAt).toLocaleString("pt-BR")}`));
  assert.ok(reopened.list.html.includes(`Expiração do login</dt><dd>${new Date(expiresAt).toLocaleString("pt-BR")}`));
  assert.match(reopened.list.html, /Limite de uso atingido/);
  assert.match(reopened.list.html, /<dt>Plano<\/dt><dd>Pro/);
  assert.match(reopened.list.html, /<dt>Modelos<\/dt><dd>2 modelos informados/);
  assert.match(reopened.list.html, /Histórico de/);
  assert.doesNotMatch(reopened.list.html, /Última consulta nesta execução/);
  assert.match(reopened.list.html, /5 horas · HISTÓRICA · 30% restante · há 3 h.*O horário de renovação informado na amostra já passou/);
  assert.match(reopened.list.html, /semanal · HISTÓRICA · 85% restante · há 3 h · Renovação indisponível/);
  assert.match(reopened.list.html, /modelo-extra · HISTÓRICA/);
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

  const hygieneResponses = [
    {status: "ok", generated_at: sampleAt, host_ok: true, contagens: {processos: 30, candidatos_limpeza: 0},
      recursos: {ram_livre_gb: 6.25, ram_uso_pct: 70, cpu_pct: 12.5, vram_gb: 2, menor_disco_livre_gb: 19.5},
      anomalias: [], anomalias_total: 0, acoes: [], recuperado: {processos: 0, ram_mb: 0}},
    {status: "attention", reason: "Coleta incompleta do Agent Hub.", host_ok: false,
      recursos: {vram_gb: null, vram_motivo: "contador_indisponivel"},
      contagens: {descendente_orfao: 2, temporarios_antigos: 3}, anomalias_total: 6,
      anomalias: [
        {codigo: "descendente_orfao", severidade: "aviso", qtd: 2, resumo: "Detalhe <local>"},
        ...Array.from({length: 5}, (_, i) => ({codigo: "ram_livre_baixa", resumo: "Amostra " + (i + 2)})),
      ],
      acoes: [{acao: "candidato", resultado: "observado"}],
      relatado_apenas: {temporarios: [{bytes: 123, entradas: 2, antigos: 1, parcial: true, idade_dias: 3}],
        caches: [], worktrees: [{idade_dias: 42, alteracoes: 1}]}},
    {status: "alert", acoes: [{acao: "encerrar", resultado: "encerrado", recuperado_mb: 512}],
      recuperado: {processos: 1, ram_mb: 512}},
    {status: "unavailable", reason: "O relatório expirou."},
  ];
  const supervision = fixture(response, [], providers, () => {
    if (!hygieneResponses.length) throw new Error("Detalhe interno");
    return hygieneResponses.shift();
  });
  assert.equal(supervision.hygieneCalls.length, 0);
  await supervision.context.renderAgentAccounts();
  assert.match(supervision.controls.view.innerHTML, /Supervisão — Higiene operacional/);
  const { "hygiene-refresh": refresh, "hygiene-status": hygieneStatus,
    "hygiene-details": hygieneDetails } = supervision.controls;
  assert.equal(hygieneStatus.textContent, "OK");
  assert.match(hygieneDetails.innerHTML, /Candidatos à limpeza<\/dt><dd>0/);
  assert.ok(hygieneDetails.innerHTML.includes(new Date(sampleAt).toLocaleString("pt-BR")));
  assert.match(hygieneDetails.innerHTML, /Idade do relatório<\/dt><dd>há /);
  assert.match(hygieneDetails.innerHTML, /Coleta do host<\/dt><dd>OK/);
  assert.match(hygieneDetails.innerHTML, /RAM livre<\/dt><dd>6,25 GiB/);
  assert.match(hygieneDetails.innerHTML, /Uso de RAM<\/dt><dd>70%/);
  assert.match(hygieneDetails.innerHTML, /CPU<\/dt><dd>12,5%/);
  assert.match(hygieneDetails.innerHTML, /VRAM<\/dt><dd>2 GiB/);
  assert.match(hygieneDetails.innerHTML, /Menor espaço livre em disco<\/dt><dd>19,5 GiB/);
  assert.match(hygieneDetails.innerHTML, /Nenhuma ação informada/);
  await refresh.onclick();
  assert.equal(hygieneStatus.textContent, "Atenção");
  assert.match(hygieneDetails.innerHTML, /Coleta incompleta do Agent Hub/);
  assert.match(hygieneDetails.innerHTML, /Coleta do host<\/dt><dd>Incompleta/);
  assert.match(hygieneDetails.innerHTML, /VRAM<\/dt><dd>Contador indisponível/);
  assert.match(hygieneDetails.innerHTML, /Processos órfãos de execuções supervisionadas<\/dt><dd>2/);
  assert.match(hygieneDetails.innerHTML, /Diretórios com temporários antigos<\/dt><dd>3/);
  assert.match(hygieneDetails.innerHTML, /Anomalias \(6\)/);
  assert.match(hygieneDetails.innerHTML, /Detalhe &lt;local&gt;/);
  assert.match(hygieneDetails.innerHTML, /Amostra 5/);
  assert.doesNotMatch(hygieneDetails.innerHTML, /Amostra 6/);
  assert.match(hygieneDetails.innerHTML, /Candidato à limpeza · Observado/);
  assert.match(hygieneDetails.innerHTML, /Somente relatado/);
  assert.match(hygieneDetails.innerHTML, /Temporários<\/dt><dd>1/);
  assert.match(hygieneDetails.innerHTML, /123 bytes.*Coleta parcial/);
  assert.match(hygieneDetails.innerHTML, /Caches<\/dt><dd>0/);
  assert.match(hygieneDetails.innerHTML, /Worktrees<\/dt><dd>1/);
  await refresh.onclick();
  assert.equal(hygieneStatus.textContent, "Alerta");
  assert.match(hygieneDetails.innerHTML, /Encerrar processo · Encerrado/);
  assert.match(hygieneDetails.innerHTML, /RAM recuperada<\/dt><dd>512 MiB/);
  await refresh.onclick();
  assert.equal(hygieneStatus.textContent, "Indisponível");
  assert.match(hygieneDetails.innerHTML, /O relatório expirou/);
  await refresh.onclick();
  assert.equal(hygieneStatus.textContent, "Indisponível");
  assert.match(hygieneDetails.textContent, /Não foi possível consultar o relatório/);
  assert.equal(refresh.disabled, false);
  assert.deepEqual(supervision.hygieneCalls, Array.from({length: 5}, () => ["GET", "/api/supervision/hygiene", undefined]));

  console.log("Contas e agentes — regressão da interface: OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
