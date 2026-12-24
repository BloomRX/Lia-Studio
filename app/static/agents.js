/* Painel de delegação supervisionada a Claude Code / Codex.
   Só DOM por textContent (nunca innerHTML com dados). Mostra estados reais, não promessas. */
window.mountAgentPanel = async function mountAgentPanel(pid, tasks, archived, stage = "preparation", game = true) {
  const root = document.getElementById("agent-panel");
  if (!root) return;
  const base = `/api/projects/${encodeURIComponent(pid)}`;
  const request = async (method, url, body) => {
    const res = await fetch(url, { method, headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body) });
    let data = null; try { data = await res.json(); } catch (e) { /* sem JSON */ }
    if (!res.ok) throw new Error(data?.error || `HTTP ${res.status}`, { cause: data?.blocker });
    return data;
  };
  const call = (method, path, body) => request(method, base + path, body);
  const authorize = async (method, path, body) => {
    const preview = await call(method, path, body);
    if (preview.state !== "preview") return preview;
    const current = () => root.isConnected && document.getElementById("agent-panel") === root;
    const id = await window.LiaConversation.consent(
      {action: preview.action, subject_digest: preview.subject_digest}, current);
    if (!id || !current()) throw new Error("A tela mudou. Confira a operação novamente.");
    const applied = await call(method, path, {...body, consent_id: id});
    if (applied.state === "preview") throw new Error("A operação ainda exige confirmação.");
    return applied;
  };
  const h = (tag, props = {}, ...kids) => {
    const node = Object.assign(document.createElement(tag), props);
    kids.forEach(k => node.append(k));
    return node;
  };
  const field = (label, control) => h("label", {}, label, document.createElement("br"), control);
  const notify = msg => (typeof toast === "function" ? toast(msg) : alert(msg));
  let cfg;
  try { cfg = await call("GET", "/agent-runtime"); }
  catch (e) { root.textContent = "Agent Runtime indisponível (só no Studio local): " + e.message; return; }

  const BILLING = [["subscription", "Assinatura existente (franquia)"], ["local_model", "Modelo local"],
                   ["api_free", "API gratuita"]];
  const status = h("p", { className: "muted", role: "status" });
  const authBox = h("p", { className: "muted", role: "status" }, "Cobrança detectada: ainda não consultada.");
  const showStatus = () => {
    status.textContent = cfg.enabled ? "Runtime HABILITADO pelo Dev. API paga é sempre recusada."
      : "Runtime DESLIGADO. Aprove o contrato abaixo para habilitar.";
  };
  showStatus();
  const checkAuth = h("button", { type: "button", className: "ghost" }, "Conferir login/cobrança detectados");
  checkAuth.onclick = async () => {
    try {
      const r = await call("GET", "/agent-runtime/auth");
      const parts = Object.entries(r.agents).map(([a, v]) => v.mode === "managed_selection_required" ?
        `${a}: confira o perfil da assinatura em Contas e agentes.` :
        `${a}: ${v.mode}${v.plan ? " (" + v.plan + ")" : ""} · contrato ${v.contract_billing} · ${v.allowed ? "PERMITIDO" : "RECUSADO"}`);
      authBox.textContent = parts.length ? parts.join(" | ") : "Nenhum agente configurado.";
    } catch (e) { authBox.textContent = "Não foi possível conferir: " + e.message; }
  };

  const agentsCfg = cfg.agents || {};
  const rows = {};
  for (const name of ["claude", "codex"]) {
    const a = agentsCfg[name] || {};
    const executable = a.executable || cfg.candidates?.[name] || "";
    const ref = executable.startsWith("cli:") ? executable : null;
    rows[name] = {
      use: h("input", { type: "checkbox", checked: Boolean(agentsCfg[name]) }),
      ref,
      exe: h("input", { value: ref ? name + ".exe" : executable, size: 58,
        title: "Executável do agente. Para trocar, informe o caminho local completo." }),
      billing: h("select", {}, ...BILLING.map(([v, l]) => new Option(l, v, false, (a.billing || "subscription") === v))),
      model: h("input", { value: a.model || "", size: 14, placeholder: name === "claude" ? "ex.: haiku" : "padrão" }),
    };
    rows[name].exe.oninput = () => { rows[name].ref = null; };
  }
  const budget = h("input", { type: "number", min: "0.05", max: "5", step: "0.05", value: (agentsCfg.claude || {}).max_budget_usd || 0.25 });
  const timeout = h("input", { type: "number", min: "10", max: "1800", value: (agentsCfg.claude || {}).timeout_s || 150 });
  const enabled = h("input", { type: "checkbox", checked: cfg.enabled });
  const editRoots = h("textarea", { rows: 2, value: (cfg.edit_roots || []).join("\n"),
    placeholder: "Raízes liberadas para EDIÇÃO (uma por linha)" });
  const readRoots = h("textarea", { rows: 2, value: (cfg.read_roots || []).join("\n"),
    placeholder: "Raízes liberadas para LEITURA por agente (conteúdo vai ao provedor; Codex lê fora do workspace). Vazio = só fixtures .lia-disposable" });
  const save = h("button", { type: "button", className: "ghost", disabled: archived }, "Aprovar e salvar contrato");
  save.onclick = async () => {
    const agents = {};
    for (const [name, r] of Object.entries(rows)) {
      if (r.use.checked && r.exe.value.trim()) {
        agents[name] = { executable: r.ref || r.exe.value.trim(), max_budget_usd: Number(budget.value),
          timeout_s: Number(timeout.value), billing: r.billing.value, model: r.model.value.trim() };
      }
    }
    const lines = v => v.split("\n").map(s => s.trim()).filter(Boolean);
    if (!confirm(`Aprovar contrato do Agent Runtime?\nAgentes: ${Object.keys(agents).join(", ") || "nenhum"}\n` +
      `Habilitado: ${enabled.checked ? "SIM" : "não"}\nTeto de custo EQUIVALENTE por execução (não é cobrança): US$ ${budget.value}; tempo: ${timeout.value}s.\n` +
      `Orçamento financeiro adicional: ZERO. API paga é recusada. Flags e Job Object não são sandbox.`)) return;
    try {
      cfg = { ...(await authorize("PUT", "/agent-runtime", { enabled: enabled.checked, agents,
        edit_roots: lines(editRoots.value), read_roots: lines(readRoots.value), confirm: true })), candidates: cfg.candidates };
      showStatus();
    } catch (e) { status.textContent = "Não foi possível salvar: " + e.message; }
  };

  const agent = h("select", {}, new Option("Claude Code", "claude"), new Option("Codex", "codex"));
  const mode = h("select", {}, new Option("Somente leitura (análise)", "read_only"),
    new Option("Editar em cópia separada e revisar as alterações", "edit"));
  const newTask = "new-task";
  const task = h("select", {}, ...tasks.map(([key, label]) => new Option(label, key)),
    new Option("Nova Task a partir da instrução", newTask));
  const workspace = h("input", { size: 58, placeholder: "Raiz absoluta do repositório Git (workspace)" });
  const preferencesKey = `lia-agent-delegation:${encodeURIComponent(pid)}`;
  let preferences = {};
  try { preferences = JSON.parse(localStorage.getItem(preferencesKey)) || {}; }
  catch { /* O formulário também funciona sem armazenamento local. */ }
  if (["claude", "codex"].includes(preferences.agent)) agent.value = preferences.agent;
  if (["read_only", "edit"].includes(preferences.mode)) mode.value = preferences.mode;
  if (typeof preferences.workspace === "string") workspace.value = preferences.workspace;
  const skills = h("input", { size: 40, placeholder: "Skills do Hub verificadas (ex.: lia-xyz, até 3)" });
  const tier = h("select", {}, ...["T0", "T1", "T2", "T3", "T4", "T5"].map(v => new Option(v, v, false, v === "T1")));
  const tierReason = h("input", { size: 58, placeholder: "Motivo por evidência (obrigatório de T3 em diante)" });
  const suggestBtn = h("button", { type: "button", className: "ghost" }, "Sugerir Skills e modo para a Task");
  const suggestBox = h("p", { className: "muted", role: "status" },
    "Skills do Hub entram só se verificadas por hash (pacotes NÃO REVISADOS por humano). Alethe V19 fica por referência.");
  suggestBtn.onclick = async () => {
    const { module_id, task_id } = target();
    if (!task_id) return (suggestBox.textContent = "Escolha uma Task.");
    try {
      const s = await call("POST", "/agent-runtime/suggest", { module_id, task_id });
      skills.value = s.skills.map(x => x.id).join(", ");
      if (!resumeRun) mode.value = s.mode;
      suggestBox.textContent = `Sugestão (${s.considered_verified_skills} Skills verificadas consideradas): ` +
        (s.skills.length ? s.skills.map(x => `${x.id} [${x.matched_terms.join(", ")}]`).join("; ") : "nenhuma Skill compatível") +
        ` · modo ${s.mode}: ${s.mode_reason}. Confirme antes de delegar.`;
    } catch (e) { suggestBox.textContent = "Sem sugestão: " + e.message; }
  };
  const instruction = h("textarea", { rows: 3, placeholder: "Instrução (contexto da Task é anexado como dado)" });
  const account = h("select");
  const model = h("select");
  const alias = h("input", { type: "text", maxLength: 64, placeholder: "Vazio usa o padrão do CLI" });
  const effort = h("select");
  const claudeEffort = h("input", {type: "text", maxLength: 32, placeholder: "Vazio usa o padrão do CLI"});
  const accountField = field("Conta", account);
  const modelField = field("Modelo Codex", model);
  const aliasField = field("Modelo ou alias do Claude Code", alias);
  const effortField = field("Esforço de raciocínio", effort);
  const claudeEffortField = field("Esforço conferido no Claude Code", claudeEffort);
  const accountStatus = h("p", { className: "muted", role: "status" });
  const reloadAccounts = h("button", { type: "button", className: "ghost" }, "Atualizar contas");
  const clearResume = h("button", { type: "button", className: "ghost", hidden: true }, "Cancelar retomada");
  const handoff = h("textarea", { readOnly: true, rows: 6 });
  const handoffField = field("Contexto para colar no terminal Claude Code", handoff);
  handoffField.hidden = true;
  let inventory = null;
  let catalogUnavailable = false;
  let resumeRun = null;
  let pickedCodex = "";
  const unusableStates = new Set(["connecting", "disconnected", "expired", "limited", "unavailable", "unsupported_auth"]);
  const effortLabels = { minimal: "Mínimo", low: "Baixo", medium: "Médio", high: "Alto", xhigh: "Muito alto", max: "Máximo", ultracode: "Ultracode" };
  const useAccount = a => a && !accountReason(a);
  const byAgent = id => (inventory || []).filter(a => a.agent === id);
  const accountById = id => (inventory || []).find(a => a.id === id);
  const accountReason = a => {
    if (!a.enabled) return "desabilitada";
    if (!a.subscription_only) return "confirme a franquia incluída";
    if (a.extra_credits_reported) return "créditos adicionais informados";
    if (!unusableStates.has(a.state)) return "";
    return typeof agentAccountStates !== "undefined" ? agentAccountStates.get(a.state) || "indisponível" : "indisponível";
  };
  const fillAccounts = (select, entries, selected = "", missing = "Conta indisponível") => {
    const ordered = entries[0]?.agent === "codex" ? codexAccountOptions(entries, useAccount) :
      entries.map(account => ({account, label: account.name}));
    const options = ordered.map(({account: a, label}) => {
      const reason = accountReason(a);
      return Object.assign(new Option(reason ? `${a.name} · ${reason}` : label, a.id), { disabled: Boolean(reason) });
    });
    if (selected && !entries.some(a => a.id === selected)) options.push(Object.assign(new Option(missing, selected), {disabled: true}));
    select.replaceChildren(new Option("Selecione uma conta", ""), ...options);
    select.value = selected;
  };
  const fillEffort = (selected = "") => {
    const accountModels = accountById(account.value)?.models || [];
    const modelInfo = accountModels.find(item => item.id === model.value);
    const choices = modelInfo?.efforts || [];
    const defaultEffort = modelInfo?.default_effort;
    effort.replaceChildren(new Option(defaultEffort ? `Padrão do modelo (${effortLabels[defaultEffort] || defaultEffort})` : "Padrão do CLI", ""),
      ...choices.map(id => new Option(effortLabels[id] || id, id)));
    if (selected && !choices.includes(selected)) effort.append(Object.assign(new Option(`${effortLabels[selected] || selected} · indisponível`, selected), {disabled: true}));
    effort.value = selected;
    effort.disabled = !choices.length && !selected;
  };
  const setModel = (modelId = "", effortId = "") => {
    const selectedAccount = accountById(account.value);
    const show = Boolean(selectedAccount || resumeRun?.account);
    aliasField.hidden = !show || agent.value !== "claude";
    modelField.hidden = !show || agent.value !== "codex";
    effortField.hidden = !show || agent.value !== "codex";
    claudeEffortField.hidden = !show || agent.value !== "claude";
    alias.value = agent.value === "claude" ? modelId : "";
    claudeEffort.value = agent.value === "claude" ? effortId : "";
    const choices = selectedAccount?.models || [];
    model.replaceChildren(new Option("Padrão da conta", ""), ...choices.map(item => new Option(item.label || item.id, item.id)));
    if (agent.value === "codex" && modelId && !choices.some(item => item.id === modelId)) {
      model.append(Object.assign(new Option(`${modelId} · indisponível`, modelId), {disabled: true}));
    }
    model.value = agent.value === "codex" ? modelId : "";
    fillEffort(agent.value === "codex" ? effortId : "");
  };
  const updateAccountHint = () => {
    const selected = accountById(account.value);
    if (!selected && cfg.agents?.[agent.value]?.billing === "subscription") {
      return showStartStatus("Cadastre e selecione um perfil da assinatura em Contas e agentes.");
    }
    if (catalogUnavailable) accountStatus.textContent = "Cadastro de contas indisponível. Atualize as contas para delegar.";
    else if (inventory === null) accountStatus.textContent = "Carregando perfis de conta…";
    else if (resumeRun && (!resumeRun.account && byAgent(agent.value).length || resumeRun.account && !useAccount(selected))) {
      accountStatus.textContent = "A conta original da sessão não está disponível para retomada. Confira o cadastro em Contas e agentes.";
    } else if (!byAgent(agent.value).length && !account.value) {
      accountStatus.textContent = "Sem contas cadastradas para este agente. A delegação usa o login legado do CLI definido no contrato.";
    } else if (selected && agent.value === "claude") {
      accountStatus.textContent = "O Claude Code abrirá no terminal oficial. Consulte o modelo e esforço com /model ou deixe os campos em branco para usar o padrão da conta.";
    } else if (selected) {
      accountStatus.textContent = selected.models?.length ? "As opções de modelo e esforço foram informadas pelo Codex." : "Catálogo de modelos indisponível. Use o padrão da conta ou verifique a autenticação em Contas e agentes.";
    } else accountStatus.textContent = "Escolha uma conta habilitada com a franquia incluída confirmada.";
  };
  const setAccount = ({preferDefault = false, keepModel = false} = {}) => {
    const listed = byAgent(agent.value);
    const old = accountById(account.value);
    const picked = resumeRun ? resumeRun.account?.id : agent.value === "codex" ? pickedCodex :
      old?.agent === agent.value ? old.id : "";
    const chosen = picked || (preferDefault && !resumeRun && agent.value !== "codex" ?
      listed.find(a => a.default && useAccount(a))?.id : "");
    const oldModel = agent.value === "claude" ? alias.value : model.value;
    const oldEffort = agent.value === "claude" ? claudeEffort.value : effort.value;
    fillAccounts(account, listed, chosen || "", resumeRun?.account?.name || "Conta indisponível");
    accountField.hidden = !listed.length && !chosen;
    account.disabled = Boolean(resumeRun) || inventory === null;
    const preserveModel = keepModel && chosen && chosen === old?.id;
    setModel(preserveModel ? oldModel : resumeRun?.model || "", preserveModel ? oldEffort : resumeRun?.effort || "");
    updateAccountHint();
  };
  const rememberPreferences = () => {
    if (resumeRun || inventory === null || catalogUnavailable) return;
    const selected = accountById(account.value);
    const claude = agent.value === "claude";
    try {
      localStorage.setItem(preferencesKey, JSON.stringify({
        workspace: workspace.value.trim(), agent: agent.value, mode: mode.value,
        accountId: useAccount(selected) ? selected.id : "",
        model: claude ? alias.value.trim() : model.value,
        effort: claude ? claudeEffort.value.trim() : effort.value,
      }));
    } catch { /* O armazenamento local pode estar indisponível. */ }
  };
  agent.onchange = () => { setAccount({preferDefault: true}); rememberPreferences(); };
  account.onchange = () => {
    if (agent.value === "codex") pickedCodex = account.value;
    setModel(); updateAccountHint(); rememberPreferences();
  };
  model.onchange = () => { fillEffort(); rememberPreferences(); };
  mode.onchange = workspace.onchange = alias.onchange = effort.onchange = claudeEffort.onchange = rememberPreferences;
  const lockResume = locked => {
    agent.disabled = mode.disabled = task.disabled = workspace.readOnly = locked;
    clearResume.hidden = !locked;
  };
  clearResume.onclick = () => {
    if (start.disabled) return;
    resumeRun = null;
    lockResume(false);
    setAccount();
    showStartStatus("Retomada cancelada. A próxima delegação iniciará uma sessão.");
  };
  const startLabel = "Delegar (execução real)";
  const start = h("button", { type: "button", disabled: archived }, startLabel);
  const startStatus = h("p", { className: "muted", role: "status" });
  const showStartStatus = (message, resourcePressure = false) => {
    start.textContent = resourcePressure ? "Tentar novamente" : startLabel;
    startStatus.className = resourcePressure ? "banner warn" : "muted";
    startStatus.textContent = message;
  };
  const target = () => { const [module_id, task_id] = task.value ? task.value.split("/") : ["", ""]; return { module_id, task_id }; };
  const createDelegationTask = async (name, objective) => {
    const { modules } = await call("GET", "/modules");
    const moduleName = "Delegações";
    const module = modules.find(item => item.name === moduleName) ||
      await call("POST", "/modules", { name: moduleName, description: "", acceptance: [], depends_on: [] });
    const created = await call("POST", `/modules/${encodeURIComponent(module.id)}/tasks`, { name, objective });
    const key = `${module.id}/${created.id}`;
    task.append(new Option(created.name, key));
    task.value = key;
    return { module_id: module.id, task_id: created.id };
  };
  start.onclick = async event => {
    if (start.disabled || event?.detail > 1) return;
    const previous = resumeRun;
    const createTask = !previous && task.value === newTask;
    const objective = instruction.value;
    const name = createTask ? [...objective.split(/\r\n|\n|\r/, 1)[0].trim()].slice(0, 80).join("") : "";
    const { module_id, task_id } = target();
    if (createTask && !name) return showStartStatus("Escreva a primeira linha da instrução para dar nome à Task.");
    if (!previous && !createTask && !task_id) return showStartStatus("Escolha uma Task.");
    if (inventory === null || catalogUnavailable) return showStartStatus("Atualize as contas antes de delegar.");
    const selected = accountById(account.value);
    if ((byAgent(agent.value).length || account.value || resumeRun?.account) && !useAccount(selected)) {
      return showStartStatus("Escolha uma conta habilitada e confira a autenticação em Contas e agentes.");
    }
    if (resumeRun && (resumeRun.account?.id || "") !== (selected?.id || "")) {
      return showStartStatus("A sessão exige a conta original. Cancele a retomada para iniciar outra sessão.");
    }
    if (selected && (model.selectedOptions[0]?.disabled || effort.selectedOptions[0]?.disabled)) {
      return showStartStatus("Escolha um modelo e esforço disponíveis ou use o padrão da conta.");
    }
    if (!confirm(`Executar ${agent.value} em modo ${mode.value}?\nWorkspace: ${workspace.value}\n` +
      (selected ? `Conta: ${selected.name}. Uso pela franquia incluída. ` : `Login legado do CLI, conforme contrato. `) +
      (createTask ? "Uma Task será criada no módulo Delegações. " : "") +
      `As permissões do processo seguem o ambiente do usuário. ` +
      `${mode.value === "edit" ? "Edições ficam num worktree/branch próprio, sem merge." : "Somente leitura."}`)) return;
    start.disabled = true;
    if (createTask) task.disabled = true;
    try {
      rememberPreferences();
      const body = { agent: agent.value, mode: mode.value, module_id, task_id, workspace: workspace.value.trim(),
        instruction: objective, revision: cfg.revision, confirm: true, queue_if_busy: true };
      const ids = skills.value.split(",").map(s => s.trim()).filter(Boolean);
      if (ids.length) body.skills = ids;
      body.tier = tier.value; body.tier_reason = tierReason.value.trim();
      if (previous) Object.assign(body, { resume_of: previous.id, module_id: previous.module_id, task_id: previous.task_id });
      if (selected) Object.assign(body, { account_id: selected.id, model: agent.value === "claude" ? alias.value.trim() : model.value,
        effort: agent.value === "claude" ? claudeEffort.value.trim() : effort.value });
      if (createTask) Object.assign(body, await createDelegationTask(name, objective));
      let run;
      if (previous) {
        const { requests } = await call("GET", "/approvals");
        // O backend exige a política enquanto houver registro da configuração, mesmo que a concessão tenha expirado.
        if (requests.some(item => Object.hasOwn(item, "policy_configured_at"))) {
          const continued = await call("POST", `/agent-runs/${encodeURIComponent(previous.id)}/continue`, { instruction: objective });
          run = { ...continued, id: continued.run_id, transport: previous.transport, account: previous.account };
        }
      }
      if (!run) run = await call("POST", "/agent-runs", body);
      handoff.value = run.handoff || "";
      handoffField.hidden = !handoff.value;
      showStartStatus(run.status === "queued" ? `Execução ${run.id} entrou na fila.` :
        run.result?.code === "start_error" ? "O CLI não iniciou. Confira o executável e o histórico." :
        run.transport === "native" ? `Terminal aberto para ${run.account?.name || selected?.name}. Cole o contexto abaixo.` : `Execução ${run.id} iniciada.`);
      if (handoff.value) handoff.focus();
      resumeRun = null;
      lockResume(false);
      setAccount({keepModel: true});
      refresh();
    } catch (e) {
      showStartStatus((previous ? "Não foi possível retomar a sessão. " : "Não iniciou: ") + e.message,
        e.cause?.code === "resource_pressure");
    }
    finally {
      if (createTask) task.disabled = false;
      start.disabled = archived;
    }
  };

  const stepA = h("input", { size: 40, placeholder: "Passo 1 (Claude, leitura): instrução" });
  const stepB = h("input", { size: 40, placeholder: "Passo 2 (Codex, leitura): instrução" });
  const accountA = h("select");
  const accountB = h("select");
  const accountFieldA = field("Conta Codex do primeiro passo", accountA);
  const accountFieldB = field("Conta Codex do segundo passo", accountB);
  accountFieldA.hidden = accountFieldB.hidden = true;
  const chainBtn = h("button", { type: "button", className: "ghost", disabled: archived }, "Coordenar Claude → Codex");
  const chainStatus = h("p", { className: "muted", role: "status" });
  const managedChain = () => Boolean(inventory?.length || accountA.value || accountB.value);
  const setChainAccounts = () => {
    const accounts = byAgent("codex");
    const managed = managedChain();
    accountFieldA.hidden = accountFieldB.hidden = !managed;
    fillAccounts(accountA, accounts, accountA.value);
    fillAccounts(accountB, accounts, accountB.value);
    accountA.disabled = accountB.disabled = !accounts.some(useAccount);
    stepA.placeholder = managed ? "Passo 1 (Codex, leitura): instrução" : "Passo 1 (Claude, leitura): instrução";
    chainBtn.textContent = managed ? "Coordenar duas etapas Codex" : "Coordenar Claude → Codex";
  };
  const loadAccounts = async () => {
    if (reloadAccounts.disabled) return;
    reloadAccounts.disabled = true;
    accountStatus.textContent = "Atualizando contas…";
    try {
      const response = await request("GET", "/api/agent-accounts");
      if (!root.isConnected) return;
      const firstLoad = inventory === null;
      inventory = response.accounts;
      catalogUnavailable = false;
      setAccount({preferDefault: firstLoad, keepModel: !firstLoad});
      const remembered = accountById(preferences.accountId);
      if (firstLoad && !resumeRun && remembered?.agent === agent.value && useAccount(remembered)) {
        account.value = remembered.id;
        if (agent.value === "codex") pickedCodex = remembered.id;
        const modelId = typeof preferences.model === "string" ? preferences.model : "";
        const effortId = typeof preferences.effort === "string" ? preferences.effort : "";
        if (agent.value === "claude") setModel(modelId, effortId);
        else {
          const availableModel = remembered.models?.find(item => item.id === modelId);
          setModel(availableModel?.id || "", availableModel?.efforts?.includes(effortId) ? effortId : "");
        }
        updateAccountHint();
      }
      setChainAccounts();
    } catch (e) {
      catalogUnavailable = true;
      accountStatus.textContent = `Cadastro de contas indisponível. ${e.message}`;
    } finally { reloadAccounts.disabled = false; }
  };
  reloadAccounts.onclick = loadAccounts;
  async function pollChain(id) {
    if (!root.isConnected) return;
    try {
      const state = await call("GET", `/agent-chains/${id}`);
      chainStatus.textContent = `Coordenação ${state.state}: ` + state.steps.map(x => `${x.account?.name || x.agent} ${x.state}`).join(" → ") + (state.error ? ` · ${state.error}` : "");
      refresh();
      if (state.state === "running") setTimeout(() => pollChain(id), 2000);
      else refreshChains();
    } catch (e) { chainStatus.textContent = `Não foi possível acompanhar a coordenação. ${e.message}`; }
  }
  chainBtn.onclick = async () => {
    if (chainBtn.disabled) return;
    if (inventory === null || catalogUnavailable) return (chainStatus.textContent = "Atualize as contas antes de coordenar.");
    const { module_id, task_id } = target();
    if (!task_id || !stepA.value.trim() || !stepB.value.trim()) return (chainStatus.textContent = "Task e os dois passos são obrigatórios.");
    const managed = managedChain();
    if (!managed && ["claude", "codex"].some(id => cfg.agents?.[id]?.billing === "subscription")) {
      return (chainStatus.textContent = "Cadastre e selecione contas Codex para coordenar com assinaturas.");
    }
    const accounts = [accountA, accountB].map(select => accountById(select.value));
    if (managed && !accounts.every(useAccount)) return (chainStatus.textContent = "Escolha uma conta Codex habilitada para cada passo. Claude Code abre uma sessão individual no terminal.");
    const steps = [stepA, stepB].map((input, index) => ({
      agent: managed || index === 1 ? "codex" : "claude", mode: "read_only", instruction: input.value.trim(),
      ...(managed ? {account_id: accounts[index].id} : {}),
    }));
    const route = managed ? accounts.map(a => a.name).join(" → ") : "Claude → Codex pelos logins legados";
    if (!confirm(`Executar ${route} em leitura, em sequência? O segundo passo recebe um resumo curto do primeiro.`)) return;
    chainBtn.disabled = true;
    try {
      const c = await call("POST", "/agent-runs/coordinate", { module_id, task_id, workspace: workspace.value.trim(),
        revision: cfg.revision, confirm: true, steps });
      pollChain(c.id);
    } catch (e) { chainStatus.textContent = "Não iniciou: " + e.message; }
    finally { chainBtn.disabled = archived; }
  };

  const chainList = h("div", { className: "agent-chains" });
  async function refreshChains() {
    try {
      const chains = (await call("GET", "/agent-chains")).chains.slice().reverse();
      chainList.replaceChildren(...chains.slice(0, 5).map(c => {
        const row = h("div", { className: "muted" }, `Coordenação ${c.id}: ${c.state} · ` +
          c.steps.map(s => `${s.account?.name || s.agent} ${s.state}`).join(" → ") + (c.error ? ` · ${c.error}` : ""));
        if (c.state === "interrupted" || c.state === "failed") {
          const b = h("button", { type: "button", className: "ghost" }, "Retomar do primeiro passo não concluído");
          b.onclick = async () => {
            if (!confirm("Retomar a coordenação? Os passos pendentes serão executados de novo (resumo do passo anterior se perdeu).")) return;
            try { await call("POST", `/agent-chains/${c.id}/resume`, { workspace: workspace.value.trim(), revision: cfg.revision, confirm: true }); refreshChains(); refresh(); }
            catch (e) { notify(e.message); }
          };
          row.append(" ", b);
        }
        return row;
      }));
    } catch (e) { chainList.textContent = "Coordenações indisponíveis: " + e.message; }
  }
  const list = h("div", { className: "agent-runs" });
  const diffBox = h("pre", { className: "diff", hidden: true });
  const diffNote = h("p", { className: "muted", role: "status" });
  const replyText = h("textarea", { readOnly: true, rows: 8 });
  const replyStatus = h("p", { className: "muted", role: "status" });
  const replyBox = h("section", { className: "card", hidden: true }, replyStatus, field("Resposta do Codex", replyText));
  let replyRun = "";
  let timer = null;
  const STATE_LABEL = { running: "em execução", cancellation_pending: "cancelando", completed: "concluída (não verificada)",
    failed: "falhou", cancelled: "cancelada", interrupted: "interrompida (Studio reiniciado)" };
  const QUEUE_RESULT_LABEL = { cancelled_while_queued: "Cancelada enquanto aguardava recursos.",
    queue_interrupted: "Fila interrompida pelo reinício do Studio.",
    queued_start_blocked: "Não foi possível iniciar a delegação em fila. Confira o projeto, o contrato e a conta.",
    queue_supervision_error: "Não foi possível supervisionar a fila." };
  const ERROR_LABEL = { usage_limit: "Limite de uso atingido nesta conta.", authentication_required: "A conta precisa de autenticação." };
  const terminalStates = ["completed", "failed", "cancelled", "interrupted"];
  const unrealDrafts = new Map();
  const unrealActive = run => ["running", "cancellation_pending"].includes(run.status);
  const unrealHistory = id => `#/project/${encodeURIComponent(pid)}/runs/${stage}/run/${encodeURIComponent(id)}`;
  function unrealChecks(r, links) {
    const items = links.map(link => h("li", {}, h("a", {href: unrealHistory(link.unreal_run_id)},
      `${link.action === "build" ? "Compilação" : "Automation"} ${link.unreal_run_id}`),
      ` · ${link.status === "completed" ? "concluída" : STATE_LABEL[link.status] || "Ver detalhes"}${link.validation_status === "passed" ? " · Automation aprovada" : ""}`));
    const section = h("div", {}, h("h4", {}, "Verificação Unreal do worktree"));
    if (items.length) section.append(h("ul", {}, ...items));
    if (archived || links.some(unrealActive)) return section;
    if (!unrealDrafts.has(r.id)) unrealDrafts.set(r.id, { target: "", filter: "", build: "" });
    const draft = unrealDrafts.get(r.id);
    const target = h("input", { type: "text", value: draft.target, placeholder: "MeuJogoEditor" });
    const filter = h("input", { type: "text", value: draft.filter, placeholder: "Project.Smoke" });
    const builds = links.filter(run => run.action === "build" && run.status === "completed" && run.exit_code === 0 && run.target.endsWith("Editor"));
    const prerequisite = h("select", {}, new Option("Selecione um build concluído", ""), ...builds.map(run =>
      new Option(`${run.target} · ${run.unreal_run_id}`, run.unreal_run_id)));
    prerequisite.value = builds.some(run => run.unreal_run_id === draft.build) ? draft.build : "";
    target.oninput = () => { draft.target = target.value; };
    filter.oninput = () => { draft.filter = filter.value; };
    prerequisite.onchange = () => { draft.build = prerequisite.value; };
    const status = h("p", {role: "status", className: "muted"});
    const compile = h("button", {type: "button", className: "ghost"}, "Compilar no worktree");
    const test = h("button", {type: "button", className: "ghost"}, "Executar Automation");
    async function startCheck(body) {
      if (compile.disabled || !confirm("Executar a verificação no worktree desta Task?")) return;
      compile.disabled = test.disabled = true;
      try {
        const started = await call("POST", `/agent-runs/${r.id}/unreal`, { ...body, confirm: true });
        status.replaceChildren(h("a", {href: unrealHistory(started.unreal_run_id)}, "Abrir execução Unreal"));
        refresh();
      } catch (e) {
        status.textContent = e.message;
      } finally {
        compile.disabled = test.disabled = false;
      }
    }
    compile.onclick = () => target.value.trim() ? startCheck({action: "build", target: target.value.trim()}) :
      (status.textContent = "Informe o target Editor do projeto.");
    test.onclick = () => prerequisite.value && filter.value.trim() ? startCheck({action: "test", build_run_id: prerequisite.value, test_filter: filter.value.trim()}) :
      (status.textContent = "Escolha o build anterior e informe o filtro de Automation.");
    section.append(field("Target Editor", target), compile, field("Build para Automation", prerequisite),
      field("Filtro de Automation", filter), test, status);
    return section;
  }
  const renderRun = r => {
    const p = r.progress || {};
    const info = r.result || {};
    const bill = info.billing || {};
    const queued = r.status === "queued";
    const interrupted = r.status === "interrupted";
    const stateLabel = interrupted ? "interrompida, aguardando confirmação" :
      queued ? `Aguardando recursos (posição ${r.queue_position})` :
      r.transport === "native" && info.code === "terminal_closed" ? "terminal encerrado" : STATE_LABEL[r.status] || r.status;
    const card = h("div", { className: "card" },
      h("b", {}, `${r.agent} · ${r.mode} · ${stateLabel}`),
      ` (id ${r.id}${r.branch ? ", branch " + r.branch : ""}${r.resume_of ? ", retoma " + r.resume_of : ""})`);
    if (!queued && !interrupted) card.append(h("div", { className: "muted" },
        `eventos: ${(p.events ?? info.events) ?? 0} · ferramentas: ${JSON.stringify(p.tools || info.tools || {})}` +
        (info.code ? ` · resultado: ${QUEUE_RESULT_LABEL[info.code] || info.code}` : "") + " · resultado NÃO verificado pelo Studio"));
    if (r.account) {
      const modelLabel = r.model || "padrão da conta";
      const effortLabel = effortLabels[r.effort] || "padrão do CLI";
      card.append(h("div", { className: "muted" }, `Conta ${r.account.name} · modelo ${modelLabel} · esforço ${effortLabel}`));
      if (info.session_id) card.append(h("div", { className: "muted" }, r.transport === "native" ? "Sessão atribuída pelo Studio " : "Sessão informada pelo Codex ", h("code", {}, info.session_id)));
    }
    if (interrupted) {
      if (archived) {
        card.append(h("p", { className: "muted" }, "Reabra o projeto para confirmar a interrupção."));
        return card;
      }
      const register = h("button", { type: "button", className: "ghost" }, "Confirmar interrupção");
      register.onclick = async () => {
        const checkpoint = r.mode === "edit" && r.state !== "queued"
          ? "\nO Studio tentará salvar as alterações parciais para revisão." : "";
        if (!confirm(`Registrar a interrupção da execução ${r.id} como falha no histórico?${checkpoint}`)) return;
        register.disabled = true;
        try {
          await call("POST", `/agent-runs/${encodeURIComponent(r.id)}/confirm-interruption`, { confirm: true });
          await refresh();
        } catch (e) { register.disabled = false; notify(e.message); }
      };
      card.append(register);
      return card;
    }
    if (ERROR_LABEL[info.error_kind]) card.append(h("p", { className: "banner warn" }, ERROR_LABEL[info.error_kind]));
    if (info.identity_confirmed === false) card.append(h("p", { className: "banner warn" },
      "O CLI não confirmou a identidade ao fechar o terminal. A retomada fica indisponível."));
    if (bill.auth_mode) {
      card.append(h("div", { className: "muted" },
        `Cobrança — modo: ${bill.auth_mode}${bill.plan ? " (" + bill.plan + ")" : ""} · ` +
        `custo equivalente estimado pelo CLI: ${bill.equivalent_cost_estimate_usd == null ? "não informado" : "US$ " + bill.equivalent_cost_estimate_usd} · ` +
        `franquia consumida: ${bill.quota_consumption === "not_reported" ? "não informada" : bill.quota_consumption} · ` +
        `cobrança efetiva: ${bill.effective_charge_usd == null ? "não verificável pelo Studio (esperado 0 em assinatura)" : "US$ " + bill.effective_charge_usd}`));
    }
    if (queued || unrealActive(r)) {
      const b = h("button", { type: "button", className: "ghost" }, "Cancelar");
      b.onclick = async () => { try { await call("POST", `/agent-runs/${r.id}/cancel`, { confirm: true }); refresh(); } catch (e) { notify(e.message); } };
      card.append(b);
    }
    if (r.handoff_available) {
      const b = h("button", { type: "button", className: "ghost" }, "Mostrar contexto para o terminal");
      b.onclick = async () => {
        try {
          const active = await call("GET", `/agent-runs/${r.id}?handoff=1`);
          if (!active.handoff) return notify("O contexto desta execução saiu da memória.");
          handoff.value = active.handoff;
          handoffField.hidden = false;
          handoff.focus();
        } catch (e) { notify(e.message); }
      };
      card.append(b);
    }
    if (r.mode === "edit" && info.diff) {
      card.append(h("div", { className: "muted" }, "Arquivos: " + info.diff.files.join(", ")));
      const view = h("button", { type: "button", className: "ghost" }, "Ver alterações");
      view.onclick = async () => {
        try {
          const { diff } = await call("GET", `/agent-runs/${r.id}/diff`);
          const { reveal, hides, hiddenText } = window.LiaConversation;
          diffNote.textContent = hides(diff) ? hiddenText : "";
          diffBox.textContent = reveal(diff);
          diffBox.hidden = false;
        } catch (e) { notify(e.message); }
      };
      card.append(view);
      if (game && (r.review === "pending" || r.review === "accepted")) {
        card.append(unrealChecks(r, info.unreal_runs || []));
      }
      if (r.review === "pending") {
        for (const [decision, label] of [["accept", "Aceitar (commit na branch, sem merge)"], ["reject", "Rejeitar (descarta worktree)"]]) {
          const b = h("button", { type: "button", className: decision === "reject" ? "ghost" : "" }, label);
          b.onclick = async () => {
            if (!confirm(label + "?")) return;
            try { await authorize("POST", `/agent-runs/${r.id}/review`, { decision, confirm: true }); refresh(); } catch (e) { notify(e.message); }
          };
          card.append(b);
        }
      } else card.append(h("span", { className: "muted" }, ` revisão: ${r.review}`));
    }
    if (r.transport === "managed_cli" && terminalStates.includes(r.status)) {
      const showReply = h("button", { type: "button", className: "ghost" }, "Ler resposta do Codex");
      showReply.onclick = async () => {
        replyRun = r.id;
        replyBox.hidden = false;
        replyText.hidden = true;
        replyText.value = "";
        replyStatus.textContent = `Carregando resposta da execução ${r.id}…`;
        try {
          const result = await call("GET", `/agent-runs/${encodeURIComponent(r.id)}/reply`);
          if (!root.isConnected || replyRun !== r.id) return;
          replyText.value = result.reply || "";
          replyText.hidden = !replyText.value;
          replyStatus.textContent = replyText.value ? `Execução ${r.id} · ${r.account.name}. A resposta fica disponível em memória.` : `Resposta indisponível em memória para a execução ${r.id}.`;
          if (replyText.value) replyText.focus();
        } catch (e) {
          if (root.isConnected && replyRun === r.id) replyStatus.textContent = `Não foi possível ler a resposta. ${e.message}`;
        }
      };
      card.append(showReply);
    }
    if (!archived && terminalStates.includes(r.status) && info.session_id && !(r.mode === "edit" && r.review && r.review !== "pending")) {
      const b = h("button", { type: "button", className: "ghost" }, r.transport === "native" ? "Tentar retomar no Claude Code" : "Retomar sessão");
      b.onclick = () => {
        if (start.disabled) return;
        resumeRun = r;
        agent.value = r.agent;
        mode.value = r.mode;
        workspace.value = r.workspace;
        task.value = `${r.module_id}/${r.task_id}`;
        lockResume(true);
        setAccount();
        showStartStatus(`Retomada da execução ${r.id}${r.account ? ` pela conta ${r.account.name}` : " pelo login legado"}.`);
        instruction.focus();
      };
      card.append(b);
    }
    return card;
  };
  async function refresh() {
    clearTimeout(timer);
    if (!root.isConnected) return;
    try {
      const runs = (await call("GET", "/agent-runs")).runs.slice().reverse();
      list.replaceChildren(...(runs.length ? runs.map(renderRun) : [h("p", { className: "muted" }, "Nenhuma delegação ainda.")]));
      if (runs.some(r => r.status === "queued" || unrealActive(r) || r.result?.unreal_runs?.some(unrealActive))) timer = setTimeout(refresh, 2000);
    } catch (e) { list.textContent = "Histórico indisponível: " + e.message; }
  }
  const agentRows = Object.entries(rows).map(([name, r]) => h("div", {},
    h("b", {}, name), " ", r.use, " usar · ", r.exe, " · cobrança ", r.billing, " · modelo ", r.model));
  const codexNotice = h("p", {className: "muted", role: "status"});
  const updateCodex = h("button", {type: "button", className: "ghost", disabled: archived}, "Usar o Codex detectado");
  const detected = cfg.codex_cli?.detected;
  const configured = cfg.codex_cli?.configured;
  const differentCli = configured?.ref && detected?.ref && configured.ref !== detected.ref;
  if (configured) codexNotice.textContent = `Codex do contrato ${configured.version || "· versão indisponível"}.` +
    (configured.outdated ? ` GPT-6.2 exige ${configured.minimum_version} ou superior.` : "") +
    (differentCli ? ` Contas e agentes usa ${detected.version || "outro executável"}.` : "");
  updateCodex.hidden = !differentCli;
  updateCodex.onclick = () => {
    rows.codex.ref = detected.ref;
    rows.codex.exe.value = detected.path;
    codexNotice.textContent = `Codex ${detected.version || "detectado"} selecionado. Aprove e salve o contrato para aplicar.`;
    save.focus();
  };
  root.replaceChildren(
    status, authBox, checkAuth,
    h("fieldset", {}, h("legend", {}, "Contrato do Dev"), field("Habilitar runtime ", enabled), ...agentRows,
      codexNotice, updateCodex,
      field("Teto de custo EQUIVALENTE por execução (US$; não é cobrança, orçamento adicional = zero)", budget),
      field("Tempo limite (s)", timeout), field("Raízes liberadas para edição", editRoots),
      field("Raízes liberadas para leitura", readRoots), save),
    h("fieldset", {}, h("legend", {}, "Conversa com agente"),
      field("Agente", agent), accountField, modelField, aliasField, effortField, claudeEffortField,
      reloadAccounts, " ", h("a", { href: window.LiaV2Shell?.accountsHref || "#/config/accounts" }, "Contas e agentes"), accountStatus,
      field("Modo de permissão", mode), field("Task", task), field("Workspace", workspace),
      suggestBtn, suggestBox, field("Skills do Hub (opcional)", skills),
      field("Faixa de capacidade (T0–T2 baratas; T3+ exige motivo)", tier), field("Motivo da faixa", tierReason), field("Instrução", instruction), clearResume, start, startStatus, handoffField),
    h("fieldset", {}, h("legend", {}, "Coordenação multiagente (leitura)"), accountFieldA, stepA, accountFieldB, stepB, chainBtn, chainStatus, chainList),
    h("h4", {}, "Execuções"), replyBox, list, diffNote, diffBox);
  setAccount();
  refresh();
  refreshChains();
  await loadAccounts();
};
