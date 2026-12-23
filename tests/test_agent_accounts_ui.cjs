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
const renewal = Math.floor(Date.now() / 1000) + 86400;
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
    state: "expired", plan: "Max", models: [], limits: [], sessions: 3, declared_at: sampleAt},
];

function fixture(serve, accounts = profiles, agents = providers, serveHygiene = () => ({status: "unavailable"}), script = source) {
  const calls = [];
  const hygieneCalls = [];
  const confirmations = [];
  let confirmed = true;
  const accountControls = require("./agent_accounts_dom.cjs");
  let controls = {};
  const view = {
    set innerHTML(markup) {
      this.html = markup;
      controls = markup.includes('id="account-add"') ? accountControls(markup) : {};
    },
    get innerHTML() { return this.html; },
  };
  function button(action, editor) {
    return controls[`account-${action}-${editor.dataset.accountId}`];
  }
  const context = {
    AbortController, setTimeout: callback => setImmediate(callback),
    document: {getElementById: id => id === "view" ? view : controls[id]},
    window: {addEventListener() {}, LiaV2Settings: {render() { context.beginRender(); view.innerHTML = ""; }}},
    location: {hash: "#/config/accounts"},
    LiaV2: {confirm: message => { confirmations.push(message); return confirmed; }},
  };
  vm.runInNewContext(script, context);
  vm.runInNewContext(app, context);
  context.api = async (method, url, body) => {
    if (url === "/api/supervision/hygiene") {
      hygieneCalls.push([method, url, body]);
      return serveHygiene();
    }
    calls.push([method, url, body]);
    if (url.endsWith("/versions")) return serve(method, url, body, {agents});
    return serve(method, url, body, {accounts, agents: agents.map(agent => ({...agent,
      cli: agent.cli && {...agent.cli, version: null, outdated: null}}))});
  };
  function go(hash) {
    context.location.hash = hash;
    return context.navigate();
  }
  const event = target => ({target, preventDefault() { this.prevented = true; }});
  return {context, calls, hygieneCalls, confirmations, event, button,
    get status() { return controls["account-list-status"]; }, get retry() { return controls["account-list-retry"]; },
    get addForm() { return controls["account-add"]; }, get list() { return controls["account-list"]; },
    get controls() { return {view, ...controls}; },
    leave: () => go("#/config/v2/general"), enter: () => go("#/config/accounts"),
    decline: () => { confirmed = false; }};
}

(async () => {
  const response = (method, url, body, data) => {
    if (url === "/api/setup") throw Object.assign(Error(), {status: 403});
    if (url.endsWith("/versions")) return data;
    if (method === "GET") return data;
    if (method === "PUT") throw Error("Conta alterada em outra janela.");
    if (url.endsWith("/logout")) throw Error("CLI indisponível.");
    if (url.endsWith("/remove")) return {removed: true};
    if (url.endsWith("/login")) return {id: "two", state: "connecting"};
    if (url.endsWith("/inspect")) return {opened: true};
    if (url.endsWith("/status")) return {id: "two", state: "connected"};
    return {id: "new"};
  };
  const review = fixture(response, profiles, providers.map(agent => ({...agent, available: false})));
  await review.enter();
  assert.equal(review.status.textContent, "Não encontrei o Codex nem o Claude Code neste computador. Instale um deles pelo site oficial e clique em Procurar de novo.");
  assert.doesNotMatch(review.list.html, /Cliente oficial indisponível neste computador|PATH|Instale um deles/);
  assert.match(review.list.html, /class="account-state"[^>]*>[^<]*.*Claude Code não encontrado/);
  assert.match(review.list.html, /data-account-action="status" disabled\s+title="Claude Code não encontrado[^"]*"/);
  assert.match(review.controls.view.innerHTML, /Detalhes avançados[\s\S]*PATH.*reinicie/);
  const saved = fixture((method, url, body, data) => method === "PUT" ? {} : data);
  await saved.enter();
  await saved.list.onsubmit(saved.event(saved.list.editors[0]));
  const success = saved.list.editors[0].progress;
  assert.equal(success.className, "account-success");
  assert.equal(success.textContent, "✓ Alterações salvas.");
  const failure = fixture(response);
  await failure.enter();
  await failure.list.onsubmit(failure.event(failure.list.editors[0]));
  const failed = failure.list.editors[0].progress;
  assert.equal(failed.className, "account-error");
  assert.match(failed.textContent, /^Conta alterada em outra janela\. Confira.*tente novamente\.$/);
  const css = fs.readFileSync(path.join(__dirname, "../app/static/v2.css"), "utf8");
  assert.match(css, /\.account-error\s*\{[^}]*color: var\(--v2-error\)/);
  assert.match(css, /\[data-account-message\]\s*\{ block-size: 1lh;/);
  assert.match(css, /\.shell-v2 main#view\[tabindex="-1"\]:focus-visible \{\s*outline: 2px solid var\(--v2-focus\)/);
  assert.doesNotMatch(css, /main#view[^{]*:focus[^{]*\{[^}]*outline: none/);
  assert.match(css, /\.account-page :is\(button, input, select, summary\):focus-visible \{ outline: 3px solid var\(--v2-focus\)/);
  Object.assign(failed, {scrollHeight: 60, clientHeight: 20});
  await failure.list.onsubmit(failure.event(failure.list.editors[0]));
  assert.equal(failed.textContent, "Confira os detalhes e tente novamente.");
  assert.equal(failure.controls["account-response-one"].textContent, "Conta alterada em outra janela. Confira a conta e tente novamente.");
  const expired = fixture((method, url, body, data) => url.endsWith("/status") ? {state: "expired"} : data);
  await expired.enter();
  await expired.list.onclick(expired.event(expired.button("status", expired.list.editors[2])));
  assert.equal(expired.list.editors[2].progress.className, "account-error");
  assert.match(expired.list.editors[2].progress.textContent, /^Autenticação expirada.*Mais ações/);
  assert.equal(expired.list.editors[0].progress.textContent, "");
  for (const moved of [true, false]) {
    let finishLogin;
    const delayed = fixture((method, url, body, data) => url.endsWith("/login")
      ? new Promise(resolve => { finishLogin = () => resolve({id: "two"}); }) : data);
    await delayed.enter();
    const login = delayed.button("login", delayed.list.editors[1]);
    const doc = delayed.context.document;
    doc.activeElement = login;
    const pending = delayed.list.onclick(delayed.event(login));
    if (moved) {
      doc.activeElement = delayed.addForm.fields.name;
      doc.activeElement.value = "Conta em edição";
    }
    finishLogin();
    await pending;
    assert.equal(Boolean(delayed.controls["account-status-two"].focused), !moved);
    if (moved) assert.equal(delayed.addForm.fields.name.value, "Conta em edição");
  }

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
  const pendingAccounts = drafts.enter();
  assert.equal(drafts.addForm.fields.agent.value, "");
  assert.equal(drafts.addForm.fieldset.disabled, true);
  await drafts.leave();
  finishAccounts();
  await pendingAccounts;
  await drafts.enter();
  assert.equal(drafts.addForm.fields.agent.value, "claude");
  assert.equal(drafts.addForm.fields.name.value, "Nova conta");
  assert.equal(drafts.list.editors[1].fields.name.value, "Nome <editado>");
  const editorHtml = drafts.list.html.split('data-account-id="two"')[1].split("</form>")[0];
  assert.match(editorHtml, /value="Nome &lt;editado&gt;"/);
  assert.match(editorHtml, /name="enabled" checked/);
  assert.match(editorHtml, /name="default" checked/);
  assert.match(editorHtml, /name="subscription_only"[^>]* checked/);
  assert.deepEqual(drafts.calls, Array.from({length: 3}, () => ["GET", "/api/agent-accounts", undefined]));
  assert.deepEqual(drafts.hygieneCalls, []);
  const f = fixture(response);
  await f.context.renderAgentAccounts();
  assert.match(f.controls.view.innerHTML, /href="#\/config\/accounts" aria-current="page"/);
  assert.equal(f.addForm.fieldset.disabled, false);
  assert.match(f.addForm.fields.agent.innerHTML, /<option value="future" disabled>Agente futuro<\/option>/);
  assert.equal((f.list.html.match(/data-account-id=/g) || []).length, 3);
  assert.match(f.list.html, /Codex · Principal &lt;dev&gt;[\s\S]*Codex · Codex QA[\s\S]*Claude Code · Claude Design/);
  assert.match(f.list.html, /5 horas<meter[^>]*value="100".*<\/meter>\s*<strong>100% livre[\s\S]*renova em \d\d\/\d\d, \d\d:\d\d<\/span>[\s\S]*Semana<strong>sem leitura/);
  const measure = used_percent => f.context.accountMeasure({quota_windows: [{...fiveHour, used_percent, source: "history"}]}, "five_hour", "5 horas");
  assert.match(measure(86), /account-low[\s\S]*value="14"[\s\S]*14% livre[\s\S]*quase no fim/);
  assert.doesNotMatch(measure(85), /account-low|quase no fim|Histórico/);
  assert.match(measure(36), /64% livre/);
  assert.doesNotMatch(measure(null), /<meter|livre|renova/);
  const today = new Date();
  today.setHours(22, 54);
  assert.equal(f.context.accountWhen(today), "hoje, 22:54");
  assert.equal(f.context.accountWhen(new Date(2000, 11, 20, 1, 54)), "em 20/12");
  assert.equal(f.context.accountWhen(new Date(2000, 11, 25, 20, 54), true), "em 25/12, 20:54");
  assert.match(f.context.agentAccountCard({...profiles[2], declared_at: undefined}, providers[1]), /Declarado por você · data indisponível/);
  assert.match(f.context.agentAccountCard({...profiles[0], state: "unchecked",
    last_verification: {state: "connected", verified_at: today.toISOString()}}, providers[0]),
    /✓<\/b> Conectada\s*<span>conferida hoje, 22:54/);
  assert.match(f.list.html, /aria-live="polite"/);
  assert.match(f.controls.view.innerHTML, /<details class="account-advanced">\s*<summary>Detalhes avançados/);
  const summary = f.controls["account-more-one"];
  const menu = summary.closest(".account-more");
  f.list.onkeydown({...f.event(summary), key: "ArrowDown"});
  assert.ok(menu.open && f.list.editors[0].fields.name.focused);
  f.list.onkeydown({...f.event(f.list.editors[0].fields.name), key: "Escape", stopPropagation() {}});
  assert.ok(!menu.open && summary.focused);
  assert.match(f.list.html, /Modelo &lt;controlado&gt;/);
  const executors = f.controls["executor-list"];
  assert.doesNotMatch(f.list.html, /Versão do CLI|Executável/);
  assert.match(executors.innerHTML, /Versão do CLI<\/dt><dd>Não verificada/);
  assert.match(executors.innerHTML, /Agente futuro.*programa não encontrado/);
  assert.match(executors.innerHTML, /Codex.*programa encontrado/);
  assert.match(executors.innerHTML, /<code>codex\.exe<\/code>/);
  assert.doesNotMatch(executors.innerHTML, /C:|antigo/);
  const verify = f.controls["executor-verify"];
  assert.equal(f.calls.length, 1);
  await Promise.all([verify.onclick(), verify.onclick()]);
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls.slice(1))), [["POST", "/api/agent-accounts/versions", {confirm: true}]]);
  assert.match(executors.innerHTML, /Versão do CLI<\/dt><dd>0\.164\.0/);
  assert.match(executors.innerHTML, /Codex CLI desatualizado.*0\.166\.0/);
  assert.match(f.list.html, /O programa mudou. Use Verificar para atualizar o catálogo/);
  assert.match(f.list.html, /Última consulta nesta execução/);
  assert.ok(f.list.html.includes(`5 horas · ATUAL · 100% restante · há 12 min · Renovação em ${new Date(renewal * 1000).toLocaleString("pt-BR")}`));
  assert.match(f.list.html, /semanal · INDISPONÍVEL/);
  assert.match(f.list.html, /5 horas · INDISPONÍVEL/);
  for (const window of [unavailable("weekly"), {...fiveHour, used_percent: null}, {...fiveHour, used_percent: -1},
    {...fiveHour, source: "unavailable"}, {...fiveHour, renewed_since_sample: true}]) {
    const quota = f.context.agentAccountQuota([window], true);
    assert.match(quota, /Consumo desconhecido/);
    assert.doesNotMatch(quota, /% restante|<meter/);
  }
  assert.match(f.context.agentAccountQuota([fiveHour], true), /100% restante.*<meter[^>]+value="100"/);
  assert.match(f.context.agentAccountQuota([{...fiveHour, used_percent: 100}], true), /0% restante.*<meter[^>]+value="0"/);
  assert.match(f.list.html, /Tokens da última execução<\/dt><dd>Entrada sem cache 21 · Cache 0 · Saída 7 · Raciocínio indisponível/);
  assert.match(f.list.html, /Tokens da última execução<\/dt><dd>Indisponível/);
  assert.match(f.list.html, /Última missão<\/dt><dd>Missão &lt;ativa&gt;/);
  assert.match(f.list.html, /Última sessão registrada<\/dt><dd>thread-previous · Missão anterior/);
  assert.match(f.list.html, /Sessão ativa<\/dt><dd>thread-live · Missão &lt;ativa&gt;/);
  assert.match(f.list.html, /Sessão ativa<\/dt><dd>Indisponível/);
  assert.match(f.list.html, /Desabilitada no Studio/);
  assert.match(f.list.html, /Autenticação expirada/);
  assert.ok(f.list.html.includes("Declarado por você em " + new Date(sampleAt).toLocaleString("pt-BR")));
  assert.doesNotMatch(f.list.html, /sem créditos/i);
  assert.match(f.list.html, /Sessões associadas<\/dt><dd>3/);
  assert.match(f.list.html, /Atividade<\/dt><dd>Em uso pelo Studio/);
  assert.match(f.list.html, /Atividade<\/dt><dd>Indisponível/);
  assert.match(executors.innerHTML, /Versão do CLI<\/dt><dd>2\.1\.325/);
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
  assert.ok(reopened.list.html.includes("Leitura salva em " + new Date(sampleAt).toLocaleString("pt-BR")));
  assert.doesNotMatch(reopened.list.html, /Última consulta nesta execução/);
  assert.match(reopened.list.html, /Limite atingido\s*<span>conferida (hoje, \d\d:\d\d|em \d\d\/\d\d)/);
  assert.doesNotMatch(reopened.list.html, /Última verificação salva|Histórico/);
  assert.match(reopened.list.html, /5 horas · HISTÓRICA · Consumo desconhecido · há 3 h.*O horário de renovação informado na amostra já passou/);
  assert.doesNotMatch(reopened.list.html, /30% restante/);
  assert.match(reopened.list.html, /semanal · HISTÓRICA · 85% restante · há 3 h · Renovação indisponível/);
  assert.match(reopened.list.html, /modelo-extra · HISTÓRICA/);
  assert.doesNotMatch(reopened.list.html, /Autenticação ainda não verificada|test-model|<details>/);
  assert.match(reopened.list.html, /data-account-action="status"\s+title="Verificar e atualizar catálogo">Verificar/);
  await reopened.list.onclick(reopened.event(reopened.button("status", reopened.list.editors[0])));
  assert.equal(reopened.calls.at(-2)[1], "/api/agent-accounts/one/status");

  await f.list.onclick(f.event(f.button("inspect", f.list.editors[2])));
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls.at(-2))), ["POST", "/api/agent-accounts/three/inspect", {confirm: true}]);
  assert.match(f.list.editors[2].progress.textContent, /^✓ .*Digite \/model ou \/usage/);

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
  assert.equal(first.progress.textContent, "Conta alterada em outra janela. Confira a conta e tente novamente.");
  assert.equal(first.fields.name.value, "Novo nome em rascunho");
  assert.equal(first.fieldset.disabled, false);
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls.at(-1))), ["PUT", "/api/agent-accounts/one", {
    name: "Novo nome em rascunho", enabled: true, default: true, subscription_only: true,
  }]);

  const second = f.list.editors[1];
  await f.list.onclick(f.event(f.button("login", second)));
  assert.equal(f.calls.at(-2)[1], "/api/agent-accounts/two/login");
  assert.match(second.progress.textContent, /Conclua.+terminal oficial.+Verificar autenticação/);
  assert.equal(f.list.editors[0], first);
  assert.equal(first.fields.name.value, "Novo nome em rascunho");
  assert.equal(second.fieldset.disabled, false);
  const twoReloaded = f.list.editors[1];
  const logout = f.button("logout", twoReloaded);
  await f.list.onclick(f.event(logout));
  assert.equal(logout.focused, true);
  assert.match(twoReloaded.progress.textContent, /CLI indisponível/);
  assert.equal(f.calls.at(-1)[1], "/api/agent-accounts/two/logout");
  await f.list.onclick(f.event(f.button("status", twoReloaded)));
  assert.equal(f.calls.at(-2)[1], "/api/agent-accounts/two/status");
  assert.equal(twoReloaded.progress.textContent, "✓ Consulta de autenticação concluída.");

  await f.controls["account-open"].onclick();
  f.addForm.fields.agent.value = "claude";
  f.addForm.fields.name.value = "Conta extra";
  await f.addForm.onsubmit(f.event(f.addForm));
  assert.ok(!f.calls.some(c => c[0] === "POST" && c[1] === "/api/agent-accounts"));
  assert.match(f.controls["account-add-status"].textContent, /janela do Studio/);
  f.controls["account-cancel"].onclick();
  assert.equal(f.addForm.fields.name.value, "");
  const third = f.list.editors[2];
  await f.list.onclick(f.event(f.button("remove", third)));
  assert.equal(f.calls.at(-2)[1], "/api/agent-accounts/three/remove");
  assert.equal(f.controls["account-open"].focused, true);
  f.decline();
  const before = f.calls.length;
  await f.list.onclick(f.event(f.button("remove", f.list.editors[1])));
  assert.equal(f.calls.length, before);
  assert.match(f.confirmations.at(-1), /Remover este perfil/);

  async function noCLI(agents, script = source) {
    const missing = fixture((method, url, ...args) => url === "/api/setup" ? {discoverable_accounts: []} :
      response(method, url, ...args), agents.length ? profiles : [], agents, undefined, script);
    await missing.context.renderAgentAccounts();
    assert.equal(missing.addForm.fieldset.disabled, true);
    assert.equal(missing.controls["account-open"].disabled, true);
    assert.equal(missing.controls["account-add-submit"].disabled, true);
    assert.equal(missing.controls["executor-verify"].disabled, true);
    assert.equal(missing.status.textContent, "Não encontrei o Codex nem o Claude Code neste computador. Instale um deles pelo site oficial e clique em Procurar de novo.");
    assert.match(missing.controls.view.innerHTML, /Detalhes avançados[\s\S]*PATH.*reinicie/);
    assert.equal(missing.retry.hidden, false);
    if (agents.length) assert.equal(missing.list.editors.length, profiles.length);
    missing.addForm.fields.name.value = "Teste";
    await missing.addForm.onsubmit(missing.event(missing.addForm));
    assert.equal(missing.calls.length, 1);
    if (agents.length) agents[0].available = true;
    else agents.push(providers[0]);
    await missing.retry.onclick();
    assert.equal(missing.addForm.fieldset.disabled, false);
    assert.equal(missing.retry.hidden, agents.length === 1);
    assert.doesNotMatch(missing.status.textContent, /Não encontrei/);
    if (agents.length > 1) {
      vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/static/project-chat.js"), "utf8"), missing.context);
      await missing.controls["account-open"].onclick();
      missing.addForm.fields.agent.value = agents[1].id;
      missing.addForm.fields.agent.onchange();
      const count = missing.calls.length;
      await missing.addForm.onsubmit(missing.event(missing.addForm));
      assert.equal(missing.calls.length, count);
    }
  }
  const unavailableAgents = () => providers.map(agent => ({...agent, available: false}));
  await noCLI([]);
  await noCLI(unavailableAgents());
  for (const [original, replacement] of [
    ["disabled = !anyCLI", "disabled = false"],
    ["Não encontrei o Codex nem o Claude Code", "Nenhuma conta cadastrada"],
    ["agent.id === agentSelect.value && agent.available", "agent.id === agentSelect.value"],
  ]) {
    assert.equal(source.split(original).length, 2);
    await assert.rejects(noCLI(unavailableAgents(), source.replace(original, replacement)), {code: "ERR_ASSERTION"});
  }
  const partial = fixture(response, [], [{...providers[0], available: false}, providers[1]]);
  await partial.context.renderAgentAccounts();
  assert.equal(partial.addForm.fields.agent.value, "claude");
  partial.addForm.fields.agent.value = "codex";
  partial.addForm.fields.agent.onchange();
  assert.equal(partial.controls["account-add-submit"].disabled, true);
  partial.addForm.fields.name.value = "Teste";
  await partial.addForm.onsubmit(partial.event(partial.addForm));
  assert.equal(partial.calls.length, 1);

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
  const inactive = racing.list;
  racing.leave();
  complete();
  await loading;
  assert.equal(inactive.html, undefined);

  let finishVersions;
  const stale = fixture((method, url, body, data) => url.endsWith("/versions")
    ? new Promise(resolve => { finishVersions = () => resolve(data); }) : response(method, url, body, data));
  await stale.enter();
  const checkVersions = stale.controls["executor-verify"];
  const pendingVersions = checkVersions.onclick();
  await stale.list.onclick(stale.event(stale.button("status", stale.list.editors[0])));
  assert.ok(checkVersions.disabled);
  finishVersions();
  await pendingVersions;
  assert.equal(checkVersions.disabled, false);
  assert.doesNotMatch(stale.controls["executor-list"].innerHTML, /0\.164\.0/);

  const chat = fs.readFileSync(path.join(__dirname, "../app/static/project-chat.js"), "utf8");
  for (const escape of [false, true]) {
    let started;
    const waiting = new Promise(resolve => { started = resolve; });
    const modal = fixture((method, url, body, data) => {
      if (url === "/api/setup") return {discoverable_accounts: escape ?
        [{agent: "codex", label: "Perfil disponível", ref: "perfil"}] : []};
      if (url.startsWith("/api/setup/accounts/")) return {state: "preview", subject_digest: "pedido",
        action: escape ? "inspect_account" : "create_account"};
      if (url === "/api/consents") {
        if (body.action === "cancel") return {state: "denied"};
        started();
        return {id: "pendente", state: "pending"};
      }
      return response(method, url, body, data);
    });
    await modal.enter();
    vm.runInNewContext(chat, modal.context);
    const dialog = modal.controls["account-dialog"];
    const open = modal.controls["account-open"];
    await open.onclick();
    assert.equal(dialog.open, true);
    modal.addForm.fields.name.value = "Vínculo";
    const adding = modal.addForm.onsubmit(modal.event(modal.addForm));
    await waiting;
    if (escape) dialog.oncancel(modal.event(dialog));
    else modal.controls["account-cancel"].onclick();
    await adding;
    assert.equal(dialog.open, false);
    assert.ok(open.focused);
    assert.match(modal.status.textContent, /cancelada/);
    assert.deepEqual(modal.calls.filter(c => c[1] === "/api/consents").map(c => c[2].action),
      [escape ? "inspect_account" : "create_account", "cancel"]);
    assert.equal(modal.calls.at(-1)[2].subject_digest, "pedido");
    assert.ok(!modal.calls.some(c => c[2]?.consent_id));
  }

  for (const existing of [true, false]) {
    let linked = false;
    let started, finish;
    const waiting = new Promise(resolve => { started = resolve; });
    const modal = fixture((method, url, body, data) => {
      if (url === "/api/setup") return {discoverable_accounts: existing ?
        [{agent: "codex", label: "Perfil disponível", ref: "perfil"}] : []};
      if (url === "/api/consents") return {id: body.action, state: "pending"};
      if (url.startsWith("/api/consents/")) return {state: "approved"};
      if (url.startsWith("/api/setup/accounts/")) {
        const action = existing ? body.consent_id ? "adopt_account" : "inspect_account" : "create_account";
        if (body.consent_id !== action) return {state: "preview", action, subject_digest: "pedido"};
        linked = true;
        started();
        return new Promise(resolve => { finish = () => resolve({id: "new"}); });
      }
      if (url === "/api/preferences/roles") throw Error("Sem catálogo");
      if (url === "/api/agent-accounts" && linked) return {...data, accounts: [...data.accounts,
        {...profiles[0], id: "new", name: "Vínculo", external: existing}]};
      return response(method, url, body, data);
    });
    await modal.enter();
    const preserved = modal.list.editors[0];
    vm.runInNewContext(chat, modal.context);
    await modal.controls["account-open"].onclick();
    modal.addForm.fields.name.value = "Vínculo";
    const adding = modal.addForm.onsubmit(modal.event(modal.addForm));
    await waiting;
    const dialog = modal.controls["account-dialog"];
    dialog.oncancel(modal.event(dialog));
    assert.equal(dialog.open, true);
    assert.equal(modal.controls["account-cancel"].disabled, true);
    finish();
    await adding;
    assert.equal(modal.list.editors[0], preserved);
    assert.deepEqual(modal.calls.filter(c => c[1] === "/api/consents").map(c => c[2].action),
      existing ? ["inspect_account", "adopt_account"] : ["create_account"]);
    assert.equal(modal.calls.some(c => c[1] === "/api/agent-accounts/new/login"), !existing);
    const message = modal.controls["account-add-status"].textContent;
    assert.match(message, existing ? /vinculada/ : /Perfil cadastrado.*Verificar/);
    assert.equal(modal.list.editors.at(-1).progress.textContent, message);
    modal.controls["account-cancel"].onclick();
    assert.ok(modal.controls["account-open"].focused);
  }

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
  assert.deepEqual(supervision.hygieneCalls, []);
  await Promise.all([refresh.onclick(), refresh.onclick()]);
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
