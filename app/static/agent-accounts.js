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
    `${window.source === "current" ? "Última consulta nesta execução" : "Histórico de"} ${agentAccountDate(window.sample_at)}`))];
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

function agentAccountDetails(account, compact) {
  const models = Array.isArray(account.models) ? account.models : [];
  const count = account.last_verification?.model_count;
  const sessions = Array.isArray(account.sessions) ? account.sessions.length : account.sessions;
  const tokens = account.tokens && agentAccountTokenLabels.map(([key, label]) =>
    `${label} ${Number.isInteger(account.tokens[key]) ? account.tokens[key].toLocaleString("pt-BR") : "indisponível"}`).join(" · ");
  const quota = `<dt>Franquia informada</dt><dd>${account.agent === "claude" ? "Consumo desconhecido no Studio. Consulte /usage no Claude Code" : agentAccountQuota(account.quota_windows, compact)}</dd>`;
  return `${compact ? `<dl class="history-fields">${quota}</dl><details><summary>Plano, modelos e atividade</summary>` : ""}
    <dl class="history-fields">
    <dt>Plano</dt><dd>${esc(account.plan || "Indisponível")}</dd>
    <dt>Expiração do login</dt><dd>${esc(agentAccountDate(account.login_expires_at))}</dd>
    <dt>Modelos</dt><dd>${models.length ? `<details><summary>${models.length} ${models.length === 1 ? "modelo informado" : "modelos informados"}</summary>
      <ul class="clean">${models.map(model => `<li>${esc(typeof model === "string" ? model : model.label || model.id)}</li>`).join("")}</ul></details>` :
        Number.isInteger(count) ? `${esc(count)} ${count === 1 ? "modelo informado" : "modelos informados"}` :
          account.agent === "claude" ? "Consulte /model no Claude Code" : "Indisponível"}</dd>
    ${compact ? "" : quota}
    <dt>Atividade</dt><dd>${esc(agentAccountActivities.get(account.activity) || "Indisponível")}</dd>
    <dt>Sessões associadas</dt><dd>${Number.isInteger(sessions) ? esc(sessions) : "Indisponível"}</dd>
    ${account.agent === "codex" ? `
      <dt>Tokens da última execução</dt><dd>${esc(tokens || "Indisponível")}</dd>
      <dt>Última missão</dt><dd>${esc(account.last_mission?.name || account.last_mission?.task_id || "Indisponível")}</dd>
      <dt>Última sessão registrada</dt><dd>${agentAccountSession(account.last_session)}</dd>
      <dt>Sessão ativa</dt><dd>${account.active_session ? agentAccountSession(account.active_session) :
        Number.isInteger(sessions) ? "Sem sessão ativa" : "Indisponível"}</dd>` : ""}
  </dl>${compact ? "</details>" : ""}`;
}

function agentAccountCard(account, agent, draft = {}, compact = false) {
  const verification = account.last_verification;
  const historical = account.state === "unchecked" && verification;
  if (historical) account = {...account, ...verification};
  const id = esc(account.id);
  const values = { ...account, ...draft };
  const state = agentAccountStates.get(account.state) || "Estado de autenticação indisponível";
  const login = ["connected", "expired", "limited", "api_paid", "unsupported_auth", "identity_changed",
    "identity_unavailable"].includes(account.state) ? "Reautenticar" : "Conectar";
  const cli = agent.available && !account.profile_issue ? "" : " disabled";
  return `<form class="card history-form history-list" data-account-id="${id}" aria-labelledby="account-heading-${id}">
    <h3 id="account-heading-${id}">${esc(account.name)}</h3>
    ${account.profile_issue ? `<p class="banner warn">${esc(account.profile_issue)}</p>` : ""}
    <p>${esc(agent.label)} · ${historical ? "Última verificação salva · " : ""}${esc(state)}${verification ? ` · Verificada em ${esc(agentAccountDate(verification.verified_at))}` : ""}${account.default ? " · Padrão" : ""}${account.enabled ? "" : " · Desabilitada no Studio"}</p>
    ${agent.available ? "" : '<p class="muted">CLI oficial indisponível neste computador.</p>'}
    ${agent.native ? '<p class="muted">As sessões são abertas no CLI oficial.</p>' : ""}
    ${account.extra_credits_reported ? '<p class="banner warn">O provedor informou créditos adicionais nesta conta.</p>' : ""}
    ${account.catalog_stale ? '<p class="banner warn">O executável do CLI mudou. Atualize o catálogo desta conta.</p>' : ""}
    ${agentAccountDetails(account, compact)}
    ${compact ? `<details${Object.keys(draft).length ? " open" : ""}><summary>Gerenciar conta</summary>` : ""}
    ${account.agent === "claude" ? `<p class="muted" id="account-native-help-${id}">
      A consulta de autenticação do Claude Code informa o plano e a expiração, quando disponíveis. No terminal oficial, use <code>/model</code>
      para ver os modelos e as opções de esforço. Use <code>/usage</code> para ver as janelas de cinco horas e semanal, limites por modelo e horários de renovação que o plano disponibiliza.</p>` : ""}
    <fieldset>
      <label for="account-name-${id}">Nome da conta</label>
      <input id="account-name-${id}" name="name" type="text" value="${esc(values.name)}" maxlength="80" required />
      <label><input type="checkbox" name="enabled"${values.enabled ? " checked" : ""} /> Habilitar no Studio</label>
      <label><input type="checkbox" name="default"${values.enabled ? (values.default ? " checked" : "") : " disabled"} /> Usar como padrão para ${esc(agent.label)}</label>
      <label><input type="checkbox" name="subscription_only" aria-describedby="account-billing-note"${values.subscription_only ? " checked" : ""} /> Confirmei o uso exclusivo da franquia incluída</label>
      <div class="actions">
        <button type="submit" id="account-save-${id}">Salvar alterações</button>
        ${account.external ? "" : `<button type="button" id="account-login-${id}" class="ghost" data-account-action="login"${account.state === "connecting" ? " disabled" : cli}>${login}</button>`}
        <button type="button" id="account-status-${id}" class="ghost" data-account-action="status"${cli}>${agent.id === "codex" ? "Verificar e atualizar catálogo" : "Verificar autenticação"}</button>
        ${account.agent === "claude" ? `<button type="button" id="account-inspect-${id}" class="ghost" data-account-action="inspect"
          aria-describedby="account-native-help-${id}"${account.client_open || account.state === "connecting" ? " disabled" : cli}>Consultar modelos e uso no Claude Code</button>` : ""}
        ${account.external ? "" : `<button type="button" id="account-logout-${id}" class="ghost" data-account-action="logout"${cli}>Desconectar</button>`}
        <button type="button" id="account-remove-${id}" class="ghost" data-account-action="remove">${account.external ? "Remover vínculo" : "Remover perfil"}</button>
      </div>
    </fieldset>
    ${compact ? "</details>" : ""}
    <p data-account-message role="status" class="muted"></p>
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
      <dt>Executável</dt><dd><code>${esc(cli.path)}</code></dd></dl>` : "";
    const update = cli?.outdated ? `<p class="banner warn">Codex CLI desatualizado. GPT-6.2 Astra e Sol exigem ${esc(cli.minimum_version)} ou superior.</p>` : "";
    return `<div class="card"><h3>${esc(label)}</h3><p>${esc(agentAccountProviders.get(provider) || provider)} · ${available ? "CLI detectado" : "CLI indisponível"}</p>${build}${update}</div>`;
  }).join("");
}

function agentAccountsGroups(data, drafts, compact) {
  if (compact) return data.accounts.map(account =>
    agentAccountCard(account, data.agents.find(agent => agent.id === account.agent), drafts.get(account.id), true)).join("");
  const providers = new Map();
  for (const agent of data.agents) {
    const provider = agentAccountProviders.get(agent.provider) || agent.provider;
    if (!providers.has(provider)) providers.set(provider, []);
    providers.get(provider).push(agent);
  }
  return [...providers].map(([provider, agents]) => `<section>
    <h2>${esc(provider)}</h2>
    ${agents.map(agent => {
      const accounts = data.accounts.filter(account => account.agent === agent.id);
      return accounts.length ? accounts.map(account => agentAccountCard(account, agent, drafts.get(account.id))).join("") :
        `<p class="muted">Nenhuma conta de ${esc(agent.label)} cadastrada.</p>`;
    }).join("")}
  </section>`).join("");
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

function bindRolePreferences(current, accounts) {
  const form = document.getElementById("role-form");
  const fields = document.getElementById("role-fields");
  const owner = document.getElementById("role-owner");
  const local = document.getElementById("role-local");
  const notice = document.getElementById("role-status");
  const titles = {chat: "Principal / chat", coordinator: "Coordenador", executors: "Executores e subagentes"};
  const levels = {low: "Baixo", medium: "Médio", high: "Alto", xhigh: "Muito alto", max: "Máximo", minimal: "Mínimo"};
  let revision, busy = false;
  const editors = new Map();
  const changed = new Set();
  function element(tag, props, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  }
  function render(data) {
    revision = data.revision;
    editors.clear();
    changed.clear();
    fields.replaceChildren();
    for (const [role, title] of Object.entries(titles)) {
      const group = element("fieldset", {}, element("legend", {}, title));
      const multiple = role === "executors";
      const options = data.options.filter(o => (!o.pending || multiple) && (role === "chat" || o.agent !== "ollama"));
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
        for (const option of choices) {
          const name = accounts().find(a => a.id === option.account_id)?.name;
          const label = option.agent === "ollama" ? "Ollama local" : option.pending ? option.agent :
            option.agent + " · " + (name || option.account_id.slice(0, 8));
          account.append(new Option(label + (option.reason ? " · indisponível" : ""), option.account_id));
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
          if (value && !available.includes(value)) effort.append(new Option(value + " · indisponível", value));
          effort.value = value;
          effort.disabled = !available.length && !value;
        }
        function fillModel(value = "") {
          const option = selected();
          const names = Object.keys(option?.models || {});
          model.replaceChildren(new Option("Padrão", ""), ...names.map(id => {
            if (option.agent !== "claude" || !option.aliases) return new Option(id, id);
            const kind = option.aliases.includes(id) ? "apelido (acompanha a versão atual)" : "versão fixa";
            return new Option(id + " · " + kind, id);
          }));
          if (value && !names.includes(value)) model.append(new Option(value + " · indisponível", value));
          model.value = value;
          model.disabled = !names.length && !value;
        }
        function showStatus(message) {
          const option = selected();
          status.textContent = message;
          if (option?.agent !== "claude" || (model.value && !Object.hasOwn(option.models, model.value))) return;
          const observed = option.observed_models?.[model.value];
          status.textContent += model.value ? " Modelo conhecido." : " Padrão do cliente.";
          status.textContent += observed?.length ? " Uso observado nesta conta · " + observed.join(", ") + "." :
            " Não verificado nesta conta.";
        }
        function edit() {
          changed.add(role);
          showStatus(selected()?.reason ? "Indisponível · " + selected().reason : "Alteração sem salvar.");
        }
        account.onchange = () => { fillModel(); fillEffort(); edit(); };
        model.onchange = () => { fillEffort(); edit(); };
        effort.onchange = edit;
        fillModel(saved?.model);
        fillEffort(saved?.effort);
        showStatus(item?.available ? "Disponível para seleção." : "Indisponível · " + (item?.reason || "Escolha uma conta."));
        const row = element("div", {className: "row"}, element("label", {}, "Conta ", account),
          element("label", {}, "Modelo ", model), element("label", {}, "Esforço de raciocínio ", effort), status);
        if (multiple) row.append(element("button", {type: "button", className: "ghost", onclick() {
          entries.delete(read);
          changed.add(role);
          row.remove();
        }}, "Retirar da seleção"));
        rows.append(row);
      }
      if (multiple) {
        data.roles[role].forEach(add);
        group.append(element("button", {type: "button", className: "ghost", onclick: () => add()}, "Adicionar executor"));
      } else add(data.roles[role]);
      fields.append(group);
    }
    fields.append(element("button", {type: "button", onclick: () => transfer(true)}, "Salvar papéis"));
  }
  async function transfer(save) {
    if (!current() || busy) return;
    if (save && !changed.size) { notice.textContent = "Nenhuma alteração."; return; }
    if (!owner.value) { notice.textContent = "Informe a credencial do proprietário para esta operação."; owner.focus(); return; }
    const headers = {Authorization: "Bearer " + owner.value};
    owner.value = "";
    if (local.checked) headers["X-Lia-Probe-Local"] = "1";
    const body = save ? {version: 1, revision, roles: Object.fromEntries([...changed].map(k => [k, editors.get(k)()]))} : undefined;
    busy = fields.disabled = true;
    notice.textContent = "Consultando o Studio…";
    try {
      const result = await api(save ? "PUT" : "GET", "/api/preferences/roles", body, headers);
      if (!current()) return;
      render(result);
      notice.textContent = save ? "Papéis salvos." : "Papéis carregados.";
    } catch (error) {
      if (current()) notice.textContent = "Indisponível · " + error.message;
    } finally { busy = fields.disabled = false; }
  }
  form.onsubmit = event => { event.preventDefault(); return transfer(false); };
}

let accountDraft;
async function renderAgentAccounts(container = view) {
  const current = beginRender();
  const compact = container !== view;
  const addForm = `
      <form id="account-add" class="history-form">
        <fieldset disabled>
          <label for="account-agent">Agente</label>
          <select id="account-agent" name="agent" required></select>
          <label for="account-add-name">Nome da conta</label>
          <input id="account-add-name" name="name" type="text" maxlength="80" required />
          <button id="account-add-submit" type="submit">Cadastrar perfil</button>
        </fieldset>
      </form>`;
  container.innerHTML = `${compact ? "" : `<h1>Configurações — Contas e agentes</h1>${settingsNavigation("accounts")}`}
    <div class="account-layout"><div>
    ${compact
      ? `<details class="account-create"${accountDraft?.adding || accountDraft?.name ? " open" : ""}><summary>Adicionar conta</summary>${addForm}</details>`
      : `<section class="card" aria-labelledby="account-add-heading"><h2 id="account-add-heading">Adicionar conta</h2>${addForm}</section>`}
    <p id="account-list-status" role="status">Carregando contas…</p>
    <button id="account-list-retry" class="ghost" type="button" hidden>Recarregar contas</button>
    <p id="account-billing-note">Desative créditos extras e recargas automáticas nas configurações do provedor antes de confirmar o uso exclusivo da franquia incluída.</p>
    <div id="account-list"></div>
    </div>
    <section aria-labelledby="executor-heading">
      <h2 id="executor-heading">Agentes locais</h2>
      <p>Verificar versões executa os CLIs detectados com <code>--version</code>.</p>
      <button id="executor-verify" class="ghost" type="button" disabled>Verificar versões</button>
      <p id="executor-status" role="status"></p>
      <div id="executor-list"></div>
    </section>
    </div>
    <details class="card">
      <summary>Contas e modelos por papel</summary>
      <p>Escolha cada papel separadamente. Salvar não inicia agentes nem concede permissões.</p>
      <form id="role-form" autocomplete="off">
        <label>Credencial do proprietário para esta operação
          <input id="role-owner" type="password" autocomplete="new-password" required /></label>
        <label><input type="checkbox" id="role-local" /> Consultar modelos do Ollama local</label>
        <button type="submit" class="ghost">Carregar papéis</button>
      </form>
      <p id="role-status" role="status"></p>
      <fieldset id="role-fields"></fieldset>
    </details>
    <section class="card" aria-labelledby="hygiene-heading">
      <h2 id="hygiene-heading">Supervisão — Higiene operacional</h2>
      <button id="hygiene-refresh" class="ghost" type="button">Consultar relatório</button>
      <p id="hygiene-status" role="status"></p>
      <div id="hygiene-details"></div>
    </section>`;
  bindHygieneSection(current);
  const executors = document.getElementById("executor-list");
  const verify = document.getElementById("executor-verify");
  const versionStatus = document.getElementById("executor-status");
  let data = { accounts: [], agents: [] };
  bindRolePreferences(current, () => data.accounts);
  let checkingVersions = false;
  verify.onclick = async () => {
    if (!current() || verify.disabled) return;
    const inventory = data;
    checkingVersions = verify.disabled = true;
    versionStatus.textContent = "Verificando versões…";
    try {
      const response = await api("POST", `${agentAccountsPath}/versions`, {confirm: true});
      if (!current() || data !== inventory) return;
      data.agents = response.agents;
      updateRegistration();
      executors.innerHTML = agentExecutors(response.agents, true);
      versionStatus.textContent = "Verificação concluída.";
    } catch {
      if (current() && data === inventory) versionStatus.textContent = "Não foi possível verificar as versões.";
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
  let busy = false;

  function updateRegistration(message) {
    const anyCLI = data.agents.some(agent => agent.available);
    const selected = data.agents.find(agent => agent.id === agentSelect.value);
    form.querySelector("fieldset").disabled = !anyCLI;
    addButton.disabled = !selected?.available;
    retry.hidden = !addButton.disabled;
    if (!anyCLI) {
      status.textContent = "Nenhuma CLI de agente encontrada. Instale a CLI oficial do Codex ou do Claude Code. " +
        "Se já estiver instalada, adicione a pasta de codex.exe ou claude.exe ao PATH e reinicie o Studio.";
    } else if (addButton.disabled) {
      status.textContent = "CLI indisponível para este agente. Selecione um agente detectado ou confira o PATH e reinicie o Studio.";
    } else {
      status.textContent = message || (data.accounts.length
        ? `${data.accounts.length} ${data.accounts.length === 1 ? "conta cadastrada" : "contas cadastradas"}`
        : "Nenhuma conta cadastrada.");
    }
  }
  agentSelect.onchange = () => updateRegistration();

  function focusAccountControl(id, initialFocus) {
    const active = document.activeElement;
    if (!id || (active && active !== document.body && active !== initialFocus)) return;
    const control = document.getElementById(id);
    const target = control && !control.disabled ? control : agentSelect;
    const details = target.closest("details");
    if (details) details.open = true;
    target.focus();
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
    accountDraft = {
      agent: agentSelect.value, name: form.elements.namedItem("name").value,
      adding: form.closest("details")?.open,
      edits, dirty: hasEdits(edits),
    };
  });
  panel.hasDrafts = () => panel.restored && hasEdits(editedAccounts());

  async function load(keepFocus, savedId, message) {
    const initialFocus = document.activeElement;
    const response = await api("GET", agentAccountsPath);
    if (!current()) return;
    const drafts = accountDraft?.edits ?? editedAccounts(savedId);
    data = response;
    const previous = agentSelect.value;
    agentSelect.innerHTML = data.agents.map(agent => `<option value="${esc(agent.id)}">${esc(agent.label)}</option>`).join("");
    const selected = data.agents.find(agent => agent.id === previous && (agent.available || form.elements.namedItem("name").value)) ||
      data.agents.find(agent => agent.available);
    if (selected) agentSelect.value = selected.id;
    if (accountDraft) {
      if (data.agents.some(agent => agent.id === accountDraft.agent)) agentSelect.value = accountDraft.agent;
      form.elements.namedItem("name").value = accountDraft.name;
    }
    list.innerHTML = agentAccountsGroups(data, drafts, compact);
    executors.innerHTML = agentExecutors(data.agents);
    versionStatus.textContent = "";
    verify.disabled = checkingVersions || !data.agents.some(agent => agent.available);
    panel.restored = data.agents.length > 0;
    if (panel.restored) accountDraft = null;
    updateRegistration(message);
    focusAccountControl(keepFocus, initialFocus);
  }

  async function change(editor, method, path, body, message, {focusId, nextFocusId, savedId, reset = false} = {}) {
    if (busy || !current()) return;
    busy = true;
    const activeFieldset = editor.querySelector("fieldset");
    const progress = editor.querySelector("[data-account-message]") || status;
    let restoreFocus = focusId;
    const initialFocus = document.activeElement;
    activeFieldset.disabled = true;
    progress.textContent = "Executando solicitação…";
    try {
      const result = await api(method, path, body);
      if (!current()) return;
      if (reset) editor.reset();
      try {
        await load(null, savedId, message);
        restoreFocus = reset && result?.id ? `account-login-${result.id}` : nextFocusId || focusId;
      }
      catch (error) {
        if (current()) {
          status.textContent = `${message} Não foi possível recarregar a lista. ${error.message}`;
          if (progress !== status) progress.textContent = "";
          retry.hidden = false;
        }
      }
    } catch (error) {
      if (current()) progress.textContent = error.message;
    } finally {
      activeFieldset.disabled = editor === form && !data.agents.some(agent => agent.available);
      if (current()) focusAccountControl(restoreFocus, initialFocus);
      busy = false;
    }
  }

  form.onsubmit = event => {
    event.preventDefault();
    if (!data.agents.some(agent => agent.id === agentSelect.value && agent.available)) return;
    const name = form.elements.namedItem("name").value.trim();
    if (!name) { status.textContent = "Informe o nome da conta."; return; }
    return change(form, "POST", agentAccountsPath, {agent: agentSelect.value, name},
      "Perfil cadastrado. Use Conectar para abrir o login oficial.", {focusId: "account-add-submit", reset: true});
  };
  list.onsubmit = event => {
    const editor = event.target;
    event.preventDefault();
    const id = editor.dataset.accountId;
    const values = agentAccountValues(editor);
    if (!values.name) { editor.querySelector("[data-account-message]").textContent = "Informe o nome da conta."; return; }
    return change(editor, "PUT", `${agentAccountsPath}/${encodeURIComponent(id)}`, values,
      "Alterações salvas.", {focusId: `account-save-${id}`, savedId: id});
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
    const nextFocusId = action === "remove" ? "account-add-name" : ["login", "inspect"].includes(action) ? `account-status-${id}` : button.id;
    return change(editor, "POST", `${agentAccountsPath}/${encodeURIComponent(id)}/${action}`, {confirm: true}, actions[action],
      {focusId: button.id, nextFocusId});
  };
  retry.onclick = async () => {
    if (busy || !current()) return;
    busy = retry.disabled = true;
    try { await load("account-agent"); }
    catch (error) {
      if (current()) status.textContent = `Não foi possível carregar contas. ${error.message}`;
    } finally { busy = retry.disabled = false; }
  };
  try { await load(); }
  catch (error) {
    if (current()) {
      status.textContent = `Não foi possível carregar contas. ${error.message}`;
      retry.hidden = false;
    }
  }
}
