"use strict";

const agentAccountsPath = "/api/agent-accounts";
const agentAccountStates = new Map([
  ["unchecked", "Autenticação ainda não verificada"],
  ["connecting", "Login em andamento"],
  ["connected", "Autenticação confirmada"],
  ["disconnected", "Desconectada"],
  ["unavailable", "Autenticação indisponível"],
  ["expired", "Autenticação expirada"],
  ["limited", "Limite de uso atingido"],
  ["api_paid", "Autenticada por API paga"],
  ["unsupported_auth", "Modo de autenticação incompatível"],
  ["identity_unavailable", "O CLI não informou a identidade da conta"],
  ["identity_changed", "Identidade alterada. Reconecte a conta."],
]);
const agentAccountProviders = new Map([["openai", "OpenAI"], ["anthropic", "Anthropic"]]);
const agentAccountActivities = new Map([
  ["session_in_use", "Em uso pelo Studio"],
  ["account_operation", "Operação de conta em andamento"],
  ["idle", "Ociosa no Studio"],
]);
const agentAccountQuotaSources = new Map([
  ["current", "ATUAL"], ["history", "HISTÓRICA"], ["unavailable", "INDISPONÍVEL"],
]);
const agentAccountTokenLabels = [["input", "Entrada sem cache"], ["cached", "Cache"],
  ["output", "Saída"], ["reasoning", "Raciocínio"]];

function agentAccountDate(value) {
  if (value == null) return "Indisponível";
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? "Indisponível" : date.toLocaleString("pt-BR");
}

function agentAccountAge(seconds) {
  if (!Number.isInteger(seconds)) return "";
  if (seconds < 60) return "há menos de 1 min";
  if (seconds < 3600) return `há ${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `há ${Math.floor(seconds / 3600)} h`;
  return `há ${Math.floor(seconds / 86400)} d`;
}

function agentAccountQuota(windows, compact) {
  if (!windows?.length) return "Consumo desconhecido";
  const provenance = [...new Set(windows.filter(window => ["current", "history"].includes(window.source)).map(window =>
    `${window.source === "current" ? "Última consulta nesta execução" : "Leitura salva em"} ${agentAccountDate(window.sample_at)}`))];
  return `${provenance.map(label => `<p>${esc(label)}</p>`).join("")}<ul class="clean">${windows.map(window => {
    const kind = window.kind === "five_hour" ? "5 horas" : window.kind === "weekly" ? "semanal" : "";
    const name = [window.label, kind].filter(Boolean).join(" · ") || "Limite do plano";
    const known = ["current", "history"].includes(window.source) &&
      Number.isFinite(window.used_percent) && window.used_percent >= 0 && window.used_percent <= 100;
    const source = known ? agentAccountQuotaSources.get(window.renewed_since_sample ? "history" : window.source) : "INDISPONÍVEL";
    const remaining = known && !window.renewed_since_sample ? Math.round((100 - window.used_percent) * 100) / 100 : null;
    const usage = remaining == null ? " · Consumo desconhecido" : ` · ${remaining}% restante`;
    const age = agentAccountAge(window.age_seconds);
    const renewal = !known || window.renewed_since_sample ? "" : window.renews_at == null ? " · Renovação indisponível" :
      ` · Renovação em ${agentAccountDate(window.renews_at)}`;
    const warning = window.renewed_since_sample ? " · O horário de renovação informado na amostra já passou" : "";
    const meter = compact && remaining != null
      ? `<meter min="0" max="100" value="${remaining}" aria-label="Franquia restante · ${esc(name)}"></meter>` : "";
    return `<li>${esc(`${name} · ${source}${usage}${age ? ` · ${age}` : ""}${renewal}${warning}`)}${meter}</li>`;
  }).join("")}</ul>`;
}

function codexAccountOptions(accounts, canUse = () => true) {
  const now = Date.now() / 1000;
  const closePercent = 5;
  let ranks = accounts.map(account => {
    const windows = (account.quota_windows || []).filter(window =>
      ["five_hour", "weekly"].includes(window.kind) && Number.isFinite(window.used_percent) &&
      Number.isFinite(window.renews_at) && window.renews_at > now);
    const used = ["five_hour", "weekly"].map(kind => {
      const samples = windows.filter(window => window.kind === kind);
      return samples.length ? Math.max(...samples.map(window => window.used_percent)) : null;
    });
    const unknown = used.includes(null);
    const nearLimit = windows.some(window => window.used_percent >= 90);
    const busy = Boolean(account.active_session || ["session_in_use", "account_operation"].includes(account.activity));
    const excluded = !canUse(account) || nearLimit;
    return {account, used, unknown, nearLimit, busy, excluded, renewsAt: Math.min(...windows.map(window => window.renews_at))};
  });
  ranks.sort((a, b) => Number(a.excluded) - Number(b.excluded) || Number(a.busy) - Number(b.busy) ||
    Number(a.unknown) - Number(b.unknown) || (a.unknown || b.unknown ? 0 :
      Math.max(...a.used) - Math.max(...b.used) || Math.min(...a.used) - Math.min(...b.used)));
  // Compare each group to its leader so successive near ties never accumulate into a large difference.
  const ordered = [];
  let earlierRenewal = false;
  while (ranks.length) {
    const [leader, ...rest] = ranks;
    const group = [leader];
    ranks = leader.excluded || leader.unknown ? rest : rest.filter(next => {
      const close = !next.excluded && !next.unknown && next.busy === leader.busy &&
        next.used.every((used, kind) => Math.abs(used - leader.used[kind]) <= closePercent);
      if (close) group.push(next);
      return !close;
    });
    group.sort((a, b) => a.renewsAt - b.renewsAt);
    if (!ordered.length && group.length > 1) earlierRenewal = group[0].renewsAt < group[1].renewsAt;
    ordered.push(...group);
  }
  const percentage = value => (100 - value).toLocaleString("pt-BR", {maximumFractionDigits: 2});
  return ordered.map(({account, used, unknown, nearLimit, busy, excluded}, index) => {
    const quota = unknown ? "franquia desconhecida" : `${percentage(used[0])}% em 5 h, ${percentage(used[1])}% na semana`;
    const reason = [busy ? "ocupada" : "", nearLimit ? "90% de uso ou mais" : quota].filter(Boolean).join(" · ");
    const note = index === 0 && !excluded ? `sugerida · ${reason}${earlierRenewal ? " · renova antes" : ""}` :
      nearLimit || busy || unknown ? reason : "";
    return {account, label: [account.name, note].filter(Boolean).join(" · ")};
  });
}

function agentAccountSession(session) {
  if (!session) return "Indisponível";
  const mission = session.mission?.name || session.mission?.task_id;
  return esc([session.id || `Execução ${session.run_id} · ID da sessão indisponível`, mission].filter(Boolean).join(" · "));
}

const accountAgents = {
  codex: {label: "Codex", icon: "⌘", quota: true},
  claude: {label: "Claude Code", icon: "✳", native: true},
  ollama: {label: "Ollama local", local: true},
};

const accountStatesShort = {
  unchecked: "Não conferida", connecting: "Conectando", connected: "Conectada",
  disconnected: "Desconectada", unavailable: "Indisponível", expired: "Autenticação expirada",
  limited: "Limite atingido", api_paid: "API paga", unsupported_auth: "Autenticação incompatível",
  identity_unavailable: "Identidade indisponível", identity_changed: "Identidade alterada",
};

function accountWhen(date, renewal = false) {
  if (Number.isNaN(date.getTime())) return "data indisponível";
  const time = date.toLocaleTimeString("pt-BR", {hour: "2-digit", minute: "2-digit"});
  if (date.toDateString() === new Date().toDateString()) return "hoje, " + time;
  const day = date.toLocaleDateString("pt-BR", {day: "2-digit", month: "2-digit"});
  return "em " + day + (renewal ? ", " + time : "");
}

function accountMeasure(account, kind, label) {
  const windows = account.quota_windows?.filter(w => w.kind === kind) || [];
  const sample = windows.length === 1 ? windows[0] : windows.find(w => w.label === account.agent);
  const valid = sample && ["current", "history"].includes(sample.source) && !sample.renewed_since_sample &&
    Number.isFinite(sample.used_percent) && sample.used_percent >= 0 && sample.used_percent <= 100 &&
    Number.isFinite(sample.renews_at) && sample.renews_at * 1000 > Date.now();
  if (!valid) return `<span class="account-measure">${label}<strong>sem leitura</strong></span>`;
  const free = 100 - sample.used_percent;
  const remaining = free.toLocaleString("pt-BR", {maximumFractionDigits: 2});
  const reset = accountWhen(new Date(sample.renews_at * 1000), true);
  return `<span class="account-measure${free < 15 ? " account-low" : ""}">
    <span>${label}<meter min="0" max="100" value="${free}" aria-label="Franquia livre · ${label}"></meter>
      <strong>${remaining}% livre</strong></span>
    <span>renova ${esc(reset)}</span>${free < 15 ? "<strong>quase no fim</strong>" : ""}</span>`;
}

function agentAccountDetails(account, capabilities) {
  const models = Array.isArray(account.models) ? account.models : [];
  const count = account.last_verification?.model_count;
  const sessions = Array.isArray(account.sessions) ? account.sessions.length : account.sessions;
  const tokens = account.tokens && agentAccountTokenLabels.map(([key, label]) =>
    `${label} ${Number.isInteger(account.tokens[key]) ? account.tokens[key].toLocaleString("pt-BR") : "indisponível"}`).join(" · ");
  const quota = `<dt>Franquia informada</dt><dd>${capabilities.native ? "Consumo desconhecido no Studio. Consulte /usage no Claude Code" : agentAccountQuota(account.quota_windows, true)}</dd>`;
  return `<dl class="history-fields">${quota}
    <dt>Plano</dt><dd>${esc(account.plan || "Indisponível")}</dd>
    <dt>Expiração do login</dt><dd>${esc(agentAccountDate(account.login_expires_at))}</dd>
    <dt>Modelos</dt><dd>${models.length ? `<details><summary>${models.length} ${models.length === 1 ? "modelo informado" : "modelos informados"}</summary>
      <ul class="clean">${models.map(model => `<li>${esc(typeof model === "string" ? model : model.label || model.id)}</li>`).join("")}</ul></details>` :
        Number.isInteger(count) ? `${esc(count)} ${count === 1 ? "modelo informado" : "modelos informados"}` :
          capabilities.native ? "Consulte /model no Claude Code" : "Indisponível"}</dd>

    <dt>Atividade</dt><dd>${esc(agentAccountActivities.get(account.activity) || "Indisponível")}</dd>
    <dt>Sessões associadas</dt><dd>${Number.isInteger(sessions) ? esc(sessions) : "Indisponível"}</dd>
    ${capabilities.quota ? `
      <dt>Tokens da última execução</dt><dd>${esc(tokens || "Indisponível")}</dd>
      <dt>Última missão</dt><dd>${esc(account.last_mission?.name || account.last_mission?.task_id || "Indisponível")}</dd>
      <dt>Última sessão registrada</dt><dd>${agentAccountSession(account.last_session)}</dd>
      <dt>Sessão ativa</dt><dd>${account.active_session ? agentAccountSession(account.active_session) :
        Number.isInteger(sessions) ? "Sem sessão ativa" : "Indisponível"}</dd>` : ""}
  </dl>`;
}

function agentAccountCard(account, agent, draft = {}) {
  const verification = account.last_verification;
  const historical = account.state === "unchecked" && verification;
  if (historical) account = {...account, ...verification};
  const info = {...accountAgents[account.agent], ...agent};
  const id = esc(account.id);
  const values = {...account, ...draft};
  const missing = !info.available ? info.label + " não encontrado" : "";
  const state = missing || (!account.enabled ? "Desabilitada no Studio" : accountStatesShort[account.state] || "Indisponível");
  const checked = verification?.verified_at && !missing && account.state !== "connecting"
    ? "conferida " + accountWhen(new Date(verification.verified_at)) : "";
  const login = ["unchecked", "disconnected"].includes(account.state) ? "Conectar" : "Reautenticar";
  const blocked = missing || account.profile_issue;
  const cli = blocked ? ` disabled title="${esc(blocked)}"` : "";
  const symbol = !blocked && account.state === "connected" && account.enabled ? "✓" : account.state === "connecting" ? "…" : "!";
  const declaration = !account.subscription_only ? "Ainda não declarado" : account.declared_at
    ? "Declarado por você em " + agentAccountDate(account.declared_at) : "Declarado por você · data indisponível";
  return `<form class="account-row" data-account-id="${id}" aria-labelledby="account-heading-${id}">
    <div class="account-line">
      <div><strong id="account-heading-${id}">${esc(info.icon || "")} ${esc(info.label)} · ${esc(account.name)}</strong>
        <span>${esc(account.plan || "Plano sem leitura")}${account.default ? " · Padrão" : ""}</span></div>
      <div class="account-state"><b aria-hidden="true">${symbol}</b> ${esc(state)}
        ${checked ? `<span>${esc(checked)}</span>` : ""}</div>
      ${accountMeasure(account, "five_hour", "5 horas")}
      ${accountMeasure(account, "weekly", "Semana")}
      <button type="button" id="account-status-${id}" class="ghost" data-account-action="status"${blocked ? " disabled" : ""}
        title="${esc(blocked || (info.quota ? "Verificar e atualizar catálogo" : "Verificar autenticação"))}">Verificar</button>
      <details class="account-more"${Object.keys(draft).length ? " open" : ""}>
        <summary id="account-more-${id}">Mais ações</summary>
        <fieldset>
          <div class="account-options">
            <label for="account-name-${id}">Renomear conta</label>
            <input id="account-name-${id}" name="name" type="text" value="${esc(values.name)}" maxlength="80" required />
            <label><input type="checkbox" id="account-enabled-${id}" name="enabled"${values.enabled ? " checked" : ""} /> Habilitar no Studio</label>
            <label><input type="checkbox" name="default"${values.enabled ? (values.default ? " checked" : "") : " disabled"} /> Usar como padrão para ${esc(info.label)}</label>
          </div>
          <div>
            <strong>Limites e créditos extras</strong>
            <p>Confira no provedor se os créditos extras e as recargas automáticas estão desativados.</p>
            <label><input type="checkbox" id="account-declare-${id}" name="subscription_only"${values.subscription_only ? " checked" : ""} /> Declaro que uso só a franquia incluída</label>
            <p>${esc(declaration)}. Esta declaração não verifica a cobrança no provedor.</p>
            <div class="actions">
              <button type="submit" id="account-save-${id}">Salvar alterações</button>
              ${account.external ? "" : `<button type="button" id="account-login-${id}" class="ghost" data-account-action="login"${account.state === "connecting" ? " disabled" : cli}>${login}</button>`}
              ${info.native ? `<button type="button" id="account-inspect-${id}" class="ghost" data-account-action="inspect"
                aria-describedby="account-native-help-${id}"${account.client_open || account.state === "connecting" ? " disabled" : cli}>Consultar modelos e uso no Claude Code</button>` : ""}
              ${account.external ? "" : `<button type="button" id="account-logout-${id}" class="ghost" data-account-action="logout"${cli}>Desconectar</button>`}
            </div>
            <div class="account-removal">
              <button type="button" id="account-remove-${id}" class="danger" data-account-action="remove">${account.external ? "Remover vínculo" : "Remover perfil"}</button>
            </div>
          </div>
        </fieldset>
      </details>
      <details class="account-tech"><summary id="account-tech-${id}">Detalhes</summary>
        <div>
          <p id="account-response-${id}"></p>
          ${verification ? `<p>Verificada em ${esc(agentAccountDate(verification.verified_at))} · ${esc(agentAccountStates.get(verification.state) || "Indisponível")}</p>` : ""}
          ${info.native ? `<p id="account-native-help-${id}">No terminal oficial, use <code>/model</code> para ver os modelos e as opções de esforço.
            Use <code>/usage</code> para ver as janelas de cinco horas e semanal, limites por modelo e horários de renovação.</p>` : ""}
          ${agentAccountDetails(account, info)}
        </div>
      </details>
    </div>
    ${account.profile_issue ? `<p class="banner warn">${esc(account.profile_issue)}</p>` : ""}
    ${account.extra_credits_reported ? '<p class="banner warn">O provedor informou créditos adicionais nesta conta.</p>' : ""}
    ${info.available && account.catalog_stale ? '<p class="banner warn">O programa mudou. Use Verificar para atualizar o catálogo.</p>' : ""}
    <p data-account-message role="status" aria-live="polite"></p>
  </form>`;
}

function agentAccountValues(form) {
  return {
    name: form.elements.namedItem("name").value.trim(),
    enabled: form.elements.namedItem("enabled").checked,
    default: form.elements.namedItem("enabled").checked && form.elements.namedItem("default").checked,
    subscription_only: form.elements.namedItem("subscription_only").checked,
  };
}

function agentExecutors(agents, checked = false) {
  return agents.map(({label, provider, available, cli}) => {
    const version = cli?.version || (checked ? "Indisponível" : "Não verificada");
    const build = cli ? `<dl class="history-fields"><dt>Versão do CLI</dt><dd>${esc(version)}</dd>
      <dt>Executável</dt><dd><code>${esc(cli.path?.split(/[\\/]/).pop() || "Indisponível")}</code></dd></dl>` : "";
    const update = cli?.outdated ? `<p class="banner warn">Codex CLI desatualizado. GPT-6.2 Astra e Sol exigem ${esc(cli.minimum_version)} ou superior.</p>` : "";
    return `<div class="card"><h3>${esc(label)}</h3><p>${esc(agentAccountProviders.get(provider) || provider)} · ${available ? "programa encontrado" : "programa não encontrado"}</p>${build}${update}</div>`;
  }).join("");
}

function accountRowMarkup(data, account, drafts) {
  return agentAccountCard(account, data.agents.find(agent => agent.id === account.agent), drafts.get(account.id));
}

const hygieneLabels = new Map(Object.entries({
  console_openconsole_sem_cliente: "Consoles OpenConsole sem cliente",
  console_conhost_pai_morto: "Consoles conhost sem processo pai",
  descendente_orfao: "Processos órfãos de execuções supervisionadas",
  worker_concluido_vivo: "Processos ativos após a conclusão da execução",
  temporarios_antigos: "Diretórios com temporários antigos",
  caches_grandes: "Caches acima do limite",
  worktrees_abandonadas: "Worktrees acima do limite de idade",
  processos: "Processos observados",
  processos_sem_consulta: "Processos sem consulta",
  candidatos_limpeza: "Candidatos à limpeza",
  sessao_sem_progresso: "Execuções sem progresso",
  servidor_sem_consumidor: "Servidores sem consumidor observado",
  cpu_total_alta: "CPU total acima do limite",
  ram_livre_baixa: "RAM livre abaixo do limite",
  ram_uso_alto: "Uso de RAM acima do limite",
  vram_alta: "Uso de VRAM acima do limite",
  disco_livre_baixo: "Espaço em disco abaixo do limite",
  proc_ram_alta: "Processos acima do limite de RAM",
  proc_cpu_alta: "Processos acima do limite de CPU",
  cmdline_indisponivel: "Linhas de comando indisponíveis",
  janelas_indisponiveis: "Coleta de janelas indisponível",
  tcp_indisponivel: "Coleta de conexões TCP indisponível",
  ram_indisponivel: "Coleta de RAM indisponível",
  cpu_indisponivel: "Coleta de CPU indisponível",
  disco_indisponivel: "Coleta de discos indisponível",
  saida_indisponivel: "Coleta de saída indisponível",
  worktrees_coleta_incompleta: "Coleta de worktrees incompleta",
  contador_sem_amostra: "Contador sem amostra",
  contador_timeout: "Contador excedeu o tempo limite",
  contador_indisponivel: "Contador indisponível",
  plataforma_indisponivel: "Coleta indisponível nesta plataforma",
  sem_amostra: "Sem amostra",
  limite_de_limpeza_excedido: "Limite de candidatos à limpeza excedido",
  limpeza_concluida: "Limpeza concluída",
  falha_limpeza: "Falha na limpeza",
  candidato: "Candidato à limpeza",
  simular: "Simular encerramento",
  encerrar: "Encerrar processo",
  observado: "Observado",
  encerraria: "Encerramento simulado",
  encerrado: "Encerrado",
  limite_excedido: "Limite excedido",
  acesso_negado: "Acesso negado",
  condicao_mudou: "Condição mudou",
  erro: "Erro",
  info: "Informação",
  aviso: "Aviso",
  critico: "Crítico",
}));

function hygieneLabel(value) {
  const key = value.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/[ -]+/g, "_");
  return hygieneLabels.get(key) || value.replaceAll("_", " ");
}

function hygieneReportDetails(report) {
  const notice = report.reason ? `<p>${esc(report.reason)}</p>` : "";
  if (report.status === "unavailable") return notice || "<p>Relatório indisponível.</p>";

  const number = (value, unit = "") => value == null ? "Indisponível" : value.toLocaleString("pt-BR") + unit;
  const fields = rows => rows.length ? `<dl class="history-fields">${rows.map(([label, value]) =>
    `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join("")}</dl>` : "";
  const list = rows => rows.length ? `<ul class="clean">${rows.map(row =>
    `<li>${esc(row.filter(Boolean).join(" · "))}</li>`).join("")}</ul>` : "";
  const metrics = (data, labels) => Object.entries(labels)
    .filter(([key]) => key in data)
    .map(([key, [label, unit]]) => [label, number(data[key], unit)]);

  const host = [];
  if (report.generated_at) {
    const age = Math.max(0, Math.floor((Date.now() - Date.parse(report.generated_at)) / 1000));
    host.push(["Gerado em", agentAccountDate(report.generated_at)], ["Idade do relatório", agentAccountAge(age)]);
  }
  if (typeof report.host_ok === "boolean") host.push(["Coleta do host", report.host_ok ? "OK" : "Incompleta"]);
  const resources = report.recursos || {};
  host.push(...metrics(resources, {
    ram_livre_gb: ["RAM livre", " GiB"], ram_uso_pct: ["Uso de RAM", "%"], cpu_pct: ["CPU", "%"],
    menor_disco_livre_gb: ["Menor espaço livre em disco", " GiB"],
  }));
  if ("vram_gb" in resources || resources.vram_motivo) {
    host.push(["VRAM", resources.vram_gb == null && resources.vram_motivo
      ? hygieneLabel(resources.vram_motivo) : number(resources.vram_gb, " GiB")]);
  }

  const counts = Object.entries(report.contagens || {}).map(([key, value]) => [hygieneLabel(key), number(value)]);
  const anomalies = (report.anomalias || []).slice(0, 5).map(({codigo, severidade, qtd, resumo}) =>
    [hygieneLabel(codigo), severidade && hygieneLabel(severidade), qtd && number(qtd), resumo]);
  const actions = (report.acoes || []).map(({categoria, acao, resultado, recuperado_mb}) =>
    [...[categoria, acao, resultado].filter(Boolean).map(hygieneLabel),
      recuperado_mb > 0 && number(recuperado_mb, " MiB recuperados")]);
  const recovered = metrics(report.recuperado || {}, {
    processos: ["Processos encerrados"], ram_mb: ["RAM recuperada", " MiB"],
  });
  const inventory = report.relatado_apenas || {};
  const inventoryGroups = Object.entries({temporarios: "Temporários", caches: "Caches", worktrees: "Worktrees"})
    .filter(([key]) => key in inventory)
    .map(([key, label]) => `<dt>${label}</dt><dd>${number(inventory[key].length)}
      ${list(inventory[key].map(row => [
        "bytes" in row && number(row.bytes, " bytes"),
        "entradas" in row && number(row.entradas, " entradas"),
        "antigos" in row && number(row.antigos, " antigas"),
        "alteracoes" in row && number(row.alteracoes, " alterações"),
        row.idade_dias != null && number(row.idade_dias, " dias"),
        row.parcial && "Coleta parcial",
      ]))}</dd>`).join("");

  return `${notice}${fields(host)}
    ${counts.length ? `<h3>Contagens por categoria</h3>${fields(counts)}` : ""}
    ${"anomalias_total" in report ? `<h3>Anomalias (${number(report.anomalias_total)})</h3>${list(anomalies)}` : ""}
    ${"acoes" in report ? `<h3>Ações do Agent Hub</h3>${list(actions) || "<p>Nenhuma ação informada.</p>"}` : ""}
    ${recovered.length ? `<h3>Recuperado</h3>${fields(recovered)}` : ""}
    ${inventoryGroups ? `<h3>Somente relatado</h3><dl class="history-fields">${inventoryGroups}</dl>` : ""}`;
}

function bindHygieneSection(current) {
  const button = document.getElementById("hygiene-refresh");
  const status = document.getElementById("hygiene-status");
  const details = document.getElementById("hygiene-details");
  const states = new Map([["ok", "OK"], ["attention", "Atenção"], ["alert", "Alerta"], ["unavailable", "Indisponível"]]);
  button.onclick = async () => {
    if (button.disabled || !current()) return;
    button.disabled = true;
    status.textContent = "Consultando relatório…";
    details.innerHTML = "";
    try {
      const report = await api("GET", "/api/supervision/hygiene");
      if (!current()) return;
      if (!states.has(report?.status)) throw new Error();
      details.innerHTML = hygieneReportDetails(report);
      status.textContent = states.get(report.status);
    } catch {
      if (!current()) return;
      status.textContent = "Indisponível";
      details.textContent = "Não foi possível consultar o relatório de higiene.";
    } finally {
      if (current()) button.disabled = false;
    }
  };
}

function accountFeedback(node, text, kind = "") {
  node.className = kind ? "account-" + kind : "";
  node.textContent = (kind === "success" ? "✓ " : "") + text;
}

function roleIssue(reason, option, agents) {
  const id = option?.account_id;
  const agent = agents.find(item => item.id === option?.agent);
  if (agent?.available === false || reason === "Cliente oficial indisponível.") {
    return [(agent?.label || accountAgents[option?.agent]?.label || "Programa") + " não encontrado", "account-list-retry"];
  }
  switch (reason) {
    case "Confirme o uso exclusivo da assinatura.":
      return ["Falta declarar o uso só da franquia", "account-declare-" + id];
    case "Conta desabilitada.": return ["Conta desabilitada", "account-enabled-" + id];
    case "Identidade ausente ou divergente.":
    case "Verifique a autenticação e os limites da conta.":
    case "Verifique a conta para confirmar catálogo e ausência de créditos extras.":
      return ["Falta verificar a conta", "account-status-" + id];
    case "Franquia ausente, esgotada ou vencida.": return ["Franquia indisponível", "account-status-" + id];
    case "Perfil local indisponível.": return ["Perfil indisponível", "account-more-" + id];
    case "Perfil externo indisponível. Remova o vínculo e localize a conta novamente.":
      return ["Vincule o perfil novamente", "account-more-" + id];
    case "Conta ausente ou de outro agente.": return ["Escolha outra conta"];
    case "Modelo ou esforço indisponível para a conta.": return ["Confira modelo e esforço"];
    case "Consulte os modelos locais.":
    case "Consulte o Ollama local e selecione um modelo disponível.":
      return ["Consulte o Ollama local", "role-local"];
    default: return [reason];
  }
}

function bindRolePreferences(current, accounts, agents = () => []) {
  const form = document.getElementById("role-form");
  const fields = document.getElementById("role-fields");
  let owner;
  const local = document.getElementById("role-local");
  const notice = document.getElementById("role-status");
  const titles = {chat: "Principal / chat", coordinator: "Coordenador", executors: "Executores"};
  const levels = {low: "Baixo", medium: "Médio", high: "Alto", xhigh: "Muito alto", max: "Máximo", minimal: "Mínimo"};
  const save = document.getElementById("role-save");
  const original = new Map();
  let revision, busy = false;
  function editRole(role) {
    if (JSON.stringify(editors.get(role)()) === original.get(role)) changed.delete(role);
    else changed.add(role);
    save.hidden = !changed.size;
    accountFeedback(notice, changed.size ? "Alterações sem salvar." : "");
  }
  const editors = new Map();
  const changed = new Set();
  function element(tag, props, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  }
  function render(data, drafts = {}) {
    revision = data.revision;
    editors.clear();
    save.hidden = true;
    changed.clear();
    const columns = ["Conta", "Modelo", "Esforço"];
    fields.replaceChildren(element("div", {className: "role-header"},
      ...["Papel", ...columns].map(textContent => element("strong", {textContent}))));
    for (const [role, title] of Object.entries(titles)) {
      const group = element("div", {className: "role-group"}, element("strong", {}, title));
      const multiple = role === "executors";
      const options = data.options.filter(o => (!o.pending || multiple) && (role === "chat" || !accountAgents[o.agent]?.local));
      const entries = new Set();
      editors.set(role, () => {
        const selected = [...entries].map(read => read()).filter(Boolean);
        return multiple ? selected : selected[0] || null;
      });
      const rows = element("div", {});
      group.append(rows);
      function add(item) {
        const saved = item?.selection;
        const choices = [...options];
        if (saved && !choices.some(o => o.account_id === saved.account_id)) {
          choices.push({...saved, models: {}, reason: item.reason});
        }
        const account = element("select", {}, new Option("Sem seleção", ""));
        const display = element("span", {className: "role-name", ariaHidden: "true"});
        for (const option of choices) {
          const name = accounts().find(a => a.id === option.account_id)?.name;
          const info = accountAgents[option.agent];
          const label = info?.local ? info.label : option.pending ? option.agent :
            (info?.label || option.agent) + " · " + (name || option.account_id.slice(0, 8));
          account.append(new Option(label, option.account_id));
        }
        account.value = saved?.account_id || "";
        const model = element("select", {});
        const effort = element("select", {});
        const status = element("p", {role: "status"});
        const selected = () => choices.find(o => o.account_id === account.value);
        const read = () => selected() && ({agent: selected().agent, account_id: account.value,
          model: model.value, effort: effort.value});
        entries.add(read);
        function fillEffort(value = "") {
          const supported = selected()?.models[model.value] || [];
          const available = Array.isArray(supported) ? supported : [];
          effort.replaceChildren(new Option("Padrão", ""),
            ...available.map(id => new Option(levels[id] || id, id)));
          if (value && !available.includes(value)) effort.append(new Option(value, value));
          effort.value = value;
          effort.disabled = !available.length && !value;
        }
        function fillModel(value = "") {
          const option = selected();
          const names = Object.keys(option?.models || {});
          model.replaceChildren(new Option("Padrão", ""), ...names.map(id => {
            if (!accountAgents[option.agent]?.native || !option.aliases) return new Option(id, id);
            const kind = option.aliases.includes(id) ? "apelido (acompanha a versão atual)" : "versão fixa";
            return new Option(id + " · " + kind, id);
          }));
          if (value && !names.includes(value)) model.append(new Option(value, value));
          model.value = value;
          model.disabled = !names.length && !value;
        }
        function showStatus(reason) {
          const option = selected();
          display.textContent = [...account.children].find(o => o.value === account.value)?.textContent || "Sem seleção";
          status.textContent = "";
          if (reason) {
            const [message, target] = roleIssue(reason, option, agents());
            if (target) {
              const shortcut = element("button", {type: "button", className: "ghost role-shortcut",
                textContent: message, title: "Ir para a ação que resolve esta pendência", onclick() {
                  const control = document.getElementById(target);
                  if (!control) return;
                  const panel = control.closest("details");
                  if (panel) panel.open = true;
                  control.focus();
                }});
              status.append(shortcut);
            } else status.textContent = message;
            return;
          }
          if (!accountAgents[option?.agent]?.native || (model.value && !Object.hasOwn(option.models, model.value))) return;
          const observed = option.observed_models?.[model.value];
          status.textContent += model.value ? " Modelo conhecido." : " Padrão do cliente.";
          status.textContent += observed?.length ? " Uso observado nesta conta · " + observed.join(", ") + "." :
            " Não verificado nesta conta.";
        }
        function edit() {
          editRole(role);
          const option = selected();
          const supported = option?.models[model.value];
          const unsupported = model.value && (!Array.isArray(supported) || effort.value && !supported.includes(effort.value));
          showStatus(option?.reason || (unsupported ? "Confira modelo e esforço" : ""));
        }
        account.onchange = () => { fillModel(); fillEffort(); edit(); };
        model.onchange = () => { fillEffort(); edit(); };
        effort.onchange = edit;
        fillModel(saved?.model);
        fillEffort(saved?.effort);
        showStatus(item?.available || !saved ? "" : item?.reason || "Escolha uma conta.");
        const labels = [account, model, effort].map((field, index) => {
          field.ariaLabel = title + " · " + columns[index];
          return element("label", {}, element("span", {className: "role-caption", textContent: columns[index]}), field);
        });
        labels[0].append(display);
        const row = element("div", {className: "role-choice"}, ...labels, status);
        if (multiple) row.append(element("button", {type: "button", className: "ghost", onclick() {
          entries.delete(read);
          editRole(role);
          row.remove();
          group.lastElementChild?.focus({preventScroll: true});
        }}, "Retirar"));
        rows.append(row);
        return account;
      }
      const items = multiple ? data.roles[role] : [data.roles[role]];
      const values = items.map(item => {
        if (!item?.selection) return null;
        const {agent, account_id, model, effort} = item.selection;
        return {agent, account_id, model, effort};
      });
      original.set(role, JSON.stringify(multiple ? values : values[0]));
      const pending = Object.hasOwn(drafts, role);
      const choices = pending ? (multiple ? drafts[role] : [drafts[role]]).map(selection => {
        const option = options.find(o => o.account_id === selection?.account_id);
        return {selection, available: option && !option.reason, reason: option?.reason};
      }) : items;
      choices.forEach(add);
      if (multiple) {
        if (!choices.length) add();
        group.append(element("button", {type: "button", className: "ghost", onclick: () => add().focus({preventScroll: true})}, "Adicionar executor"));
      }
      if (pending) editRole(role);
      fields.append(group);
    }
  }
  const edits = () => Object.fromEntries([...changed].map(k => [k, editors.get(k)()]));
  async function transfer(write, restored = {}) {
    if (!current() || busy || (write && !changed.size)) return;
    const headers = {};
    if (owner) {
      if (!owner.value) { accountFeedback(notice, "Informe a credencial do proprietário para esta operação.", "error"); owner.focus(); return; }
      headers.Authorization = "Bearer " + owner.value;
      owner.value = "";
    }
    if (local.checked) headers["X-Lia-Probe-Local"] = "1";
    const body = write ? {version: 1, revision, roles: edits()} : undefined;
    const url = "/api/preferences/roles";
    busy = fields.disabled = true;
    accountFeedback(notice, "Consultando o Studio…");
    try {
      let result = await api(write ? "PUT" : "GET", url, body, headers);
      if (result.state === "preview") {
        if (result.action !== "role_preferences" || !result.subject_digest) throw Error("Prévia inválida.");
        notice.textContent = "Confira as alterações no Windows.";
        const id = await window.LiaConversation.consent({action: result.action, subject_digest: result.subject_digest}, current);
        if (!current() || !id) return;
        result = await api("PUT", url, {...body, consent_id: id}, headers);
        if (result.state === "preview") throw Error("A gravação não foi confirmada. Confira as escolhas.");
      }
      if (!current()) return;
      const restore = document.activeElement === save;
      render(result, write ? {} : {...restored, ...edits()});
      accountFeedback(notice, write ? "Papéis salvos." : changed.size ? "Confira as escolhas e salve novamente." : "Papéis carregados.",
        write ? "success" : "");
      if (restore) notice.focus({preventScroll: true});
    } catch (error) {
      if (!current()) return;
      if (!write && error.status === 403 && !owner) {
        owner = element("input", {type: "password", autocomplete: "new-password", required: true});
        form.prepend(element("label", {}, "Credencial do proprietário no navegador ", owner));
        notice.textContent = "Abra a janela do Studio ou autorize a leitura no navegador.";
      } else {
        accountFeedback(notice, error.status === 409 ? "Os dados mudaram. Recarregue os papéis e confira suas escolhas." :
          "Não foi possível concluir. " + error.message + " Confira as escolhas e tente novamente.", "error");
      }
    } finally { busy = fields.disabled = false; }
  }
  form.onsubmit = event => { event.preventDefault(); return transfer(false); };
  save.onclick = () => transfer(true);
  return {
    refresh: restored => !owner && !fields.contains?.(document.activeElement) && transfer(false, restored),
    dirty: () => changed.size > 0, edits,
  };
}

let accountDraft;
async function renderAgentAccounts(container = view) {
  const current = beginRender();
  const compact = container !== view;
  container.innerHTML = `${compact ? "" : `<h1>Configurações — Contas e agentes</h1>${settingsNavigation("accounts")}`}
    <div class="account-page">
      <div class="account-bar">
        <h2>Contas e agentes</h2>
        <p id="account-list-status" role="status" aria-live="polite">Carregando contas…</p>
        <button id="account-list-retry" class="ghost" type="button" hidden>Procurar de novo</button>
        <button id="account-open" type="button" disabled>Adicionar conta</button>
      </div>
      <dialog class="v2-dialog" id="account-dialog" aria-labelledby="account-add-heading">
        <form id="account-add">
          <h2 id="account-add-heading">Adicionar conta</h2>
          <fieldset disabled>
            <label for="account-agent">1. Escolha o agente</label>
            <select id="account-agent" name="agent" required></select>
            <label for="account-profile">2. Escolha como entrar</label>
            <select id="account-profile"></select>
            <label for="account-add-name">Nome da conta</label>
            <input id="account-add-name" name="name" type="text" maxlength="80" required />
            <p id="account-instructions">3. Confira a operação no Windows.</p>
          </fieldset>
          <p id="account-add-status" role="status" aria-live="polite"></p>
          <div class="actions">
            <button id="account-cancel" type="button" class="ghost">Cancelar</button>
            <button id="account-add-submit" type="submit">Continuar</button>
          </div>
        </form>
      </dialog>
      <div id="account-list"></div>
      <section class="account-roles" aria-labelledby="roles-heading">
        <div class="account-bar">
          <h2 id="roles-heading">Quem faz o quê</h2>
          <p id="role-status" role="status" aria-live="polite" tabindex="-1"></p>
          <button id="role-save" type="button" hidden>Salvar papéis</button>
          <form id="role-form" autocomplete="off">
            <label><input type="checkbox" id="role-local" /> Consultar Ollama local</label>
            <button type="submit" class="ghost">Recarregar papéis</button>
          </form>
        </div>
        <p id="role-guide">A conta principal conversa com você. O coordenador planeja a tarefa. Os executores realizam os passos autorizados.</p>
        <fieldset id="role-fields" aria-describedby="role-guide"></fieldset>
      </section>
      <details class="account-advanced">
        <summary>Detalhes avançados</summary>
    <section aria-labelledby="executor-heading">
      <h2 id="executor-heading">Agentes locais</h2>
      <p>Se o programa já estiver instalado, confira o PATH e reinicie o Studio.</p>
      <p>Verificar versões executa os programas encontrados com <code>--version</code>.</p>
      <button id="executor-verify" class="ghost" type="button" disabled>Verificar versões</button>
      <p id="executor-status" role="status"></p>
      <div id="executor-list"></div>
    </section>
    <section class="card" aria-labelledby="hygiene-heading">
      <h2 id="hygiene-heading">Supervisão — Higiene operacional</h2>
      <button id="hygiene-refresh" class="ghost" type="button">Consultar relatório</button>
      <p id="hygiene-status" role="status"></p>
      <div id="hygiene-details"></div>
    </section>
      </details>
    </div>`;
  bindHygieneSection(current);
  const executors = document.getElementById("executor-list");
  const verify = document.getElementById("executor-verify");
  const versionStatus = document.getElementById("executor-status");
  let data = { accounts: [], agents: [] };
  const roles = bindRolePreferences(current, () => data.accounts, () => data.agents);
  let checkingVersions = false;
  verify.onclick = async () => {
    if (!current() || verify.disabled) return;
    const inventory = data;
    checkingVersions = verify.disabled = true;
    accountFeedback(versionStatus, "Verificando versões…");
    try {
      const response = await api("POST", `${agentAccountsPath}/versions`, {confirm: true});
      if (!current() || data !== inventory) return;
      data.agents = response.agents;
      updateRegistration();
      executors.innerHTML = agentExecutors(response.agents, true);
      accountFeedback(versionStatus, "Verificação concluída.", "success");
    } catch {
      if (current() && data === inventory) accountFeedback(versionStatus, "Confira os programas e tente novamente.", "error");
    } finally {
      checkingVersions = false;
      if (current()) verify.disabled = !data.agents.some(agent => agent.available);
    }
  };
  const form = document.getElementById("account-add");
  const list = document.getElementById("account-list");
  const status = document.getElementById("account-list-status");
  const retry = document.getElementById("account-list-retry");
  const agentSelect = form.elements.namedItem("agent");
  const addButton = document.getElementById("account-add-submit");
  const dialog = document.getElementById("account-dialog");
  const opener = document.getElementById("account-open");
  const cancel = document.getElementById("account-cancel");
  const profile = document.getElementById("account-profile");
  const instructions = document.getElementById("account-instructions");
  const feedback = document.getElementById("account-add-status");
  const signup = form.querySelector("fieldset");
  let busy = false, flow;

  function updateRegistration(message) {
    const anyCLI = data.agents.some(agent => agent.available);
    const selected = data.agents.find(agent => agent.id === agentSelect.value);
    opener.disabled = !anyCLI;
    signup.disabled = opener.disabled;
    addButton.disabled = !selected?.available;
    retry.hidden = !addButton.disabled && !data.accounts.some(a => data.agents.some(agent => agent.id === a.agent && !agent.available));
    status.className = "";
    if (!anyCLI) {
      status.textContent = "Não encontrei o Codex nem o Claude Code neste computador. Instale um deles pelo site oficial e clique em Procurar de novo.";
    } else if (addButton.disabled) {
      status.textContent = "Selecione um programa encontrado ou clique em Procurar de novo.";
    } else {
      status.textContent = message || (data.accounts.length
        ? `${data.accounts.length} ${data.accounts.length === 1 ? "conta cadastrada" : "contas cadastradas"}`
        : "Nenhuma conta cadastrada. Use Adicionar conta para entrar ou vincular um perfil existente.");
    }
  }

  function showProfiles() {
    const choices = (flow?.profiles || []).filter(item => item.agent === agentSelect.value);
    const login = flow?.desktop ? "Entrar pelo login oficial" : "Criar perfil para login oficial";
    profile.innerHTML = choices.map(item => {
      const blocked = item.busy || !item.ref;
      const reason = item.busy ? " · em uso" : blocked ? " · indisponível" : "";
      return `<option value="${esc(item.ref || "")}"${blocked ? " disabled" : ""}>${esc(item.label)}${reason}</option>`;
    }).join("") + `<option value="">${login}</option>`;
    profile.onchange();
  }
  profile.onchange = () => {
    instructions.textContent = !flow?.desktop ? "Na janela do Studio você também pode vincular um perfil existente." :
      profile.value ? "3. Confirme no Windows a consulta do perfil e depois o vínculo. Confira antes se a cobrança adicional está desativada no provedor." :
        "3. Confirme no Windows a criação do perfil e entre no cliente oficial.";
  };
  agentSelect.onchange = () => { updateRegistration(); showProfiles(); };

  function dismiss() {
    if (!flow || flow.committing) return;
    const done = flow.done;
    flow.controller.abort();
    flow = null;
    dialog.close();
    form.reset();
    agentSelect.value = data.agents.find(a => a.available)?.id || "";
    if (!done) updateRegistration("Adição cancelada. Use Adicionar conta para tentar novamente.");
    opener.focus({preventScroll: true});
  }
  cancel.onclick = dismiss;
  dialog.oncancel = event => { event.preventDefault(); dismiss(); };
  dialog.onkeydown = event => { if (event.key === "Escape") event.stopPropagation(); };
  opener.onclick = () => !busy && openDialog();
  async function openDialog() {
    if (opener.disabled || !current() || flow) return;
    const request = flow = {controller: new AbortController()};
    accountFeedback(feedback, "Procurando perfis locais…");
    cancel.textContent = "Cancelar";
    signup.disabled = addButton.disabled = true;
    dialog.showModal();
    try {
      const setup = await api("GET", "/api/setup");
      request.desktop = true;
      request.profiles = setup.discoverable_accounts;
    } catch (error) {
      if (!current() || flow !== request) return;
      accountFeedback(feedback, error.status === 403 ? "Abra a janela do Studio para confirmar o cadastro no Windows." :
        "Não foi possível consultar os perfis. Cancele e tente novamente.", "error");
      return;
    }
    if (!current() || flow !== request) return;
    feedback.textContent = "";
    showProfiles();
    updateRegistration();
    if (document.activeElement === cancel) agentSelect.focus({preventScroll: true});
  }

  function focusAccountControl(id, initialFocus) {
    const active = document.activeElement;
    if (!id || (active && active !== document.body && active !== initialFocus)) return;
    const control = document.getElementById(id);
    const target = control && !control.disabled ? control : opener;
    const details = target.closest("details");
    if (details) details.open = true;
    target.focus({preventScroll: true});
  }

  function editedAccounts(savedId) {
    const drafts = new Map();
    for (const editor of list.querySelectorAll("form[data-account-id]")) {
      const id = editor.dataset.accountId;
      if (id === savedId) continue;
      const saved = data.accounts.find(account => account.id === id);
      const values = {...agentAccountValues(editor), name: editor.elements.namedItem("name").value};
      const changed = Object.entries(values).filter(([key, value]) => value !== saved?.[key]);
      if (changed.length) drafts.set(id, Object.fromEntries(changed));
    }
    return drafts;
  }

  function hasEdits(edits) {
    return !!(edits.size || form.elements.namedItem("name").value ||
      (agentSelect.value && agentSelect.value !== (data.agents.find(agent => agent.available) || data.agents[0])?.id));
  }
  const panel = trackSettingsDraft(() => {
    const edits = editedAccounts();
    flow?.controller.abort();
    accountDraft = {
      agent: agentSelect.value, name: form.elements.namedItem("name").value, roles: roles.edits(),
      adding: dialog.open && !flow?.done, profile: profile.value,
      edits, dirty: hasEdits(edits) || roles.dirty(),
    };
  });
  panel.hasDrafts = () => panel.restored && (hasEdits(editedAccounts()) || roles.dirty());

  function reconcile(next, drafts, savedId) {
    const markup = account => accountRowMarkup(next, account, drafts);
    const existing = new Map([...list.querySelectorAll("form[data-account-id]")].map(node => [node.dataset.accountId, node]));
    if (!existing.size) {
      list.innerHTML = next.accounts.map(markup).join("");
      return;
    }
    for (const account of next.accounts) {
      const id = account.id;
      const editor = existing.get(id);
      if (!editor) {
        list.insertAdjacentHTML("beforeend", markup(account));
        continue;
      }
      existing.delete(id);
      const old = data.accounts.find(item => item.id === id);
      const agent = inventory => inventory.agents.find(item => item.id === account.agent);
      // O tempo desde a amostra avança mesmo quando nenhuma leitura mudou.
      const snapshot = item => JSON.stringify(item, (key, value) => key === "age_seconds" ? undefined : value);
      if (id !== savedId && snapshot(old) === snapshot(account) &&
          agent(data)?.available === agent(next)?.available) continue;
      const active = document.activeElement;
      const focused = editor.contains(active);
      const selection = focused && active.type === "text" ? [active.selectionStart, active.selectionEnd] : null;
      const open = [...editor.querySelectorAll("details")].map(node => node.open);
      const previous = editor.querySelector("[data-account-message]");
      const previousDetail = document.getElementById("account-response-" + id).textContent;
      editor.outerHTML = markup(account);
      const updated = document.getElementById("account-status-" + id).closest("form[data-account-id]");
      const progress = updated.querySelector("[data-account-message]");
      progress.textContent = previous.textContent;
      progress.className = previous.className;
      document.getElementById("account-response-" + id).textContent = previousDetail;
      updated.querySelectorAll("details").forEach((node, index) => { if (open[index]) node.open = true; });
      if (focused) {
        const target = active.id ? document.getElementById(active.id) : updated.elements.namedItem(active.name);
        target?.focus({preventScroll: true});
        if (selection) target?.setSelectionRange(...selection);
      }
    }
    for (const removed of existing.values()) removed.remove();
  }

  async function load(savedId) {
    const response = await api("GET", agentAccountsPath);
    if (!current()) return;
    const drafts = accountDraft?.edits ?? editedAccounts(savedId);
    reconcile(response, drafts, savedId);
    data = response;
    const previous = agentSelect.value;
    agentSelect.innerHTML = data.agents.map(agent => `<option value="${esc(agent.id)}"${agent.available ? "" : " disabled"}>${esc(agent.label)}</option>`).join("");
    const selected = data.agents.find(agent => agent.id === previous && (agent.available || form.elements.namedItem("name").value)) ||
      data.agents.find(agent => agent.available);
    if (selected) agentSelect.value = selected.id;
    if (accountDraft) {
      if (data.agents.some(agent => agent.id === accountDraft.agent)) agentSelect.value = accountDraft.agent;
      form.elements.namedItem("name").value = accountDraft.name;
    }
    executors.innerHTML = agentExecutors(data.agents);
    versionStatus.textContent = "";
    verify.disabled = checkingVersions || !data.agents.some(agent => agent.available);
    panel.restored = data.agents.length > 0;
    const restored = accountDraft;
    if (panel.restored) accountDraft = null;
    updateRegistration();
    if (window.LiaConversation && !roles.dirty()) roles.refresh(restored?.roles);
    if (restored?.adding && !opener.disabled) {
      await openDialog();
      if (current() && dialog.open && restored.profile !== undefined) {
        if ([...profile.options].some(option => !option.disabled && option.value === restored.profile)) {
          profile.value = restored.profile;
        }
        profile.onchange();
      }
    }
  }

  function announce(id, message, kind) {
    const row = document.getElementById("account-status-" + id)?.closest("form[data-account-id]");
    if (!row) {
      accountFeedback(status, message, kind);
      return;
    }
    const progress = row.querySelector("[data-account-message]");
    const detail = document.getElementById("account-response-" + id);
    detail.textContent = "";
    accountFeedback(progress, message, kind);
    // Mensagens do servidor podem ser longas. Preserve o texto completo em Detalhes.
    if (progress.scrollHeight > progress.clientHeight) {
      detail.textContent = message;
      const summary = kind === "error" ? "Confira os detalhes e tente novamente." :
        kind === "success" ? "Concluído. Veja os detalhes." : "Aguarde…";
      accountFeedback(progress, summary, kind);
    }
  }

  async function change(editor, method, path, body, message, {focusId, nextFocusId, savedId} = {}) {
    if (busy || !current()) return;
    busy = true;
    const id = editor.dataset.accountId;
    const activeFieldset = editor.querySelector("fieldset");
    const initialFocus = document.activeElement;
    activeFieldset.disabled = true;
    announce(id, "Aguarde, atualizando a conta…");
    let restoreFocus = focusId;
    try {
      const result = await api(method, path, body);
      if (!current()) return;
      let kind = "success";
      if (path.endsWith("/status") && result?.state !== "connected") {
        kind = "error";
        message = (accountStatesShort[result?.state] || "Verificação indisponível") + ". Confira a conta em Mais ações e tente novamente.";
      }
      try {
        await load(savedId);
        if (!current()) return;
        announce(id, message, kind);
        restoreFocus = nextFocusId || focusId;
      } catch (error) {
        if (current()) {
          announce(id, `${message} Não foi possível recarregar a lista. Use Procurar de novo.`, "error");
          retry.hidden = false;
        }
      }
    } catch (error) {
      if (current()) announce(id, error.message + " Confira a conta e tente novamente.", "error");
    } finally {
      activeFieldset.disabled = false;
      if (current()) focusAccountControl(restoreFocus, initialFocus);
      busy = false;
    }
  }

  form.onsubmit = async event => {
    event.preventDefault();
    if (!data.agents.some(agent => agent.id === agentSelect.value && agent.available)) return;
    const request = flow;
    if (!request?.desktop || request.busy || request.done || !current()) return;
    const name = form.elements.namedItem("name").value.trim();
    if (!name) { accountFeedback(feedback, "Informe o nome da conta.", "error"); return; }
    const live = () => current() && flow === request;
    const signal = request.controller.signal;
    const onCommit = () => {
      request.committing = cancel.disabled = true;
      feedback.textContent = "Concluindo o cadastro…";
    };
    request.busy = signup.disabled = addButton.disabled = true;
    accountFeedback(feedback, "Preparando a solicitação…");
    let kind = "success";
    let account, message;
    try {
      if (profile.value) {
        account = await window.LiaConversation.adopt(profile.value, name, live, feedback, signal, onCommit);
        message = `Conta ${name} vinculada. Confira o plano e os limites abaixo.`;
      } else {
        account = await window.LiaConversation.createAccount(agentSelect.value, name, live, feedback, signal, onCommit);
        if (!account) return;
        message = "Perfil cadastrado. Use Conectar em Mais ações para entrar.";
        if (live()) {
          feedback.textContent = "Perfil cadastrado. Abrindo o login oficial…";
          try {
            await api("POST", `${agentAccountsPath}/${encodeURIComponent(account.id)}/login`, {confirm: true});
            message = "Perfil cadastrado. Entre no terminal oficial e depois use Verificar.";
          } catch (error) {
            kind = "error";
            message = `Perfil cadastrado. O login não abriu. ${error.message} Use Conectar em Mais ações.`;
          }
        }
      }
      if (!current() || !account?.id) return;
      request.done = true;
      try {
        await load();
        if (current()) announce(account.id, message, kind);
      } catch {
        kind = "error";
        message += " Não foi possível atualizar a lista. Use Procurar de novo.";
        retry.hidden = false;
      }
      if (live()) {
        accountFeedback(feedback, message, kind);
        addButton.disabled = signup.disabled = true;
        cancel.textContent = "Concluir";
        cancel.disabled = false;
        cancel.focus({preventScroll: true});
      }
    } catch (error) {
      if (live() && request.committing) {
        request.done = true;
        try { await load(); } catch { retry.hidden = false; }
        accountFeedback(feedback, `${error.message} Confira a lista de contas antes de tentar novamente.`, "error");
        cancel.textContent = "Concluir";
      } else if (live()) accountFeedback(feedback, `${error.message} Confira os dados e tente novamente ou cancele.`, "error");
    } finally {
      if (live()) request.committing = cancel.disabled = false;
      if (live() && !request.done) request.busy = signup.disabled = addButton.disabled = false;
    }
  };

  list.onkeydown = event => {
    const menu = event.target.closest(".account-more");
    if (!menu) return;
    if (event.key === "Escape" && menu.open) {
      event.preventDefault();
      event.stopPropagation();
      menu.open = false;
      menu.querySelector("summary").focus({preventScroll: true});
    } else if (event.key === "ArrowDown" && event.target === menu.querySelector("summary")) {
      event.preventDefault();
      menu.open = true;
      menu.querySelector("input").focus({preventScroll: true});
    }
  };
  list.onsubmit = event => {
    const editor = event.target;
    event.preventDefault();
    const id = editor.dataset.accountId;
    const values = agentAccountValues(editor);
    if (!values.name) { announce(id, "Informe o nome da conta.", "error"); return; }
    return change(editor, "PUT", `${agentAccountsPath}/${encodeURIComponent(id)}`, values,
      "Alterações salvas.", {focusId: document.activeElement?.form === editor && document.activeElement.id ||
        `account-save-${id}`, savedId: id});
  };
  list.onchange = event => {
    if (event.target.name !== "enabled") return;
    const preferred = event.target.form.elements.namedItem("default");
    preferred.disabled = !event.target.checked;
    if (preferred.disabled) preferred.checked = false;
  };
  const actions = {
    login: "Conclua a autenticação no terminal oficial e depois selecione Verificar autenticação.",
    status: "Consulta de autenticação concluída.",
    logout: "Solicitação de desconexão concluída.",
    remove: "Perfil removido do cadastro.",
    inspect: "Terminal oficial aberto para esta conta. Digite /model ou /usage para consultar.",
  };
  list.onclick = async event => {
    const button = event.target.closest("[data-account-action]");
    if (!button || button.disabled || busy || !current()) return;
    const action = button.dataset.accountAction;
    if (!Object.hasOwn(actions, action)) return;
    const editor = button.closest("form[data-account-id]");
    const id = editor.dataset.accountId;
    if (action === "logout" && !await LiaV2.confirm("Desconectar esta conta do CLI oficial?", "Desconectar",
      "Para voltar a usar a conta, será preciso entrar novamente.")) return;
    if (action === "remove" && !await LiaV2.confirm("Remover este perfil do cadastro do Studio?", "Remover perfil",
      "O perfil deixará de estar disponível para conversas e tarefas no Studio.")) return;
    if (!current() || busy || editor.isConnected === false) return;
    const nextFocusId = action === "remove" ? "account-open" : ["login", "inspect"].includes(action) ? `account-status-${id}` : button.id;
    return change(editor, "POST", `${agentAccountsPath}/${encodeURIComponent(id)}/${action}`, {confirm: true}, actions[action],
      {focusId: button.id, nextFocusId});
  };
  retry.onclick = async () => {
    if (busy || !current()) return;
    busy = retry.disabled = true;
    try { await load(); }
    catch (error) {
      if (current()) accountFeedback(status, "Não foi possível carregar contas. Use Procurar de novo.", "error");
    } finally { busy = retry.disabled = false; }
  };
  try { await load(); }
  catch (error) {
    if (current()) {
      accountFeedback(status, "Não foi possível carregar contas. Use Procurar de novo.", "error");
      retry.hidden = false;
    }
  }
}
