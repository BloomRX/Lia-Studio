"use strict";

window.mountConversation = async function mountConversation(pid, archived) {
  const root = document.getElementById("conversation-panel");
  if (!root) return;

  const base = "/api/projects/" + encodeURIComponent(pid);
  const labels = { minimal: "Mínimo", low: "Baixo", medium: "Médio", high: "Alto", xhigh: "Muito alto",
    max: "Máximo", ultracode: "Ultracode" };
  const guidance = new Map([
    ["resource_pressure", "Feche aplicativos pesados ou aguarde a liberação de recursos antes de tentar novamente."],
    ["account_busy", "Aguarde o término da autenticação ou da execução ativa nesta conta."],
    ["project_busy", "Aguarde o término da execução ativa neste projeto."],
    ["usage_limit", "A conta atingiu o limite de uso. Aguarde a renovação da franquia."],
    ["authentication_required", "Confira a autenticação em Contas e agentes."],
    ["timeout", "A execução excedeu o tempo disponível."],
    ["cancelled", "A execução foi cancelada."],
    ["start_error", "O agente não iniciou. Confira o executável em Conversas e agentes."],
  ]);
  const unavailableStates = new Set(["connecting", "disconnected", "expired", "limited", "unavailable", "unsupported_auth"]);
  const h = (tag, props = {}, ...children) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  };
  const field = (label, control) => h("label", {}, label, h("br"), control);

  async function request(method, url, body) {
    let response;
    try {
      response = await fetch(url, { method, cache: "no-store", headers: { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body) });
    } catch (_) {
      const check = method === "POST" && url.endsWith("/agent-runs") ? " Confira o Histórico antes de reenviar." : "";
      throw new Error("Não foi possível conectar ao Studio." + check);
    }
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
      throw new Error(data?.error || "O Studio não retornou os dados esperados.", { cause: data?.blocker });
    }
    return data;
  }
  const call = (method, path, body) => request(method, base + path, body);

  root.replaceChildren(h("p", { className: "muted" },
    "O histórico desta conversa não é salvo; ao fechar ou recarregar, ele some. As execuções continuam no Histórico."));
  if (archived) {
    root.append(h("p", { className: "banner warn", role: "status" }, "Reabra o projeto para conversar com um agente."));
    return;
  }

  const agent = h("select", {}, new Option("Codex", "codex"),
    Object.assign(new Option("Claude Code · disponível no terminal", "claude"), { disabled: true }));
  const account = h("select");
  const model = h("select");
  const effort = h("select");
  const workspace = h("input", { required: true, size: 58, autocomplete: "off",
    placeholder: "Raiz absoluta do repositório Git (workspace)" });
  const draft = h("textarea", { required: true, rows: 3, maxLength: 12000, autocomplete: "off" });
  const send = h("button", { type: "submit", disabled: true }, "Enviar");
  const status = h("p", { className: "muted", role: "status" });
  const transcript = h("div", { role: "log" });
  transcript.setAttribute("aria-label", "Turnos da conversa");
  const form = h("form", { className: "card", autocomplete: "off" },
    h("div", { className: "row" }, field("Agente", agent), field("Conta", account),
      field("Modelo", model), field("Esforço de raciocínio", effort)),
    field("Workspace", workspace), transcript, field("Mensagem", draft), send, status);
  root.append(h("p", { className: "muted" },
    "Somente leitura, com a franquia da conta selecionada. O CLI pode manter dados da sessão para permitir a retomada."),
  form);

  let accounts = [];
  let lastRun = "";
  let busy = false;
  let retryTurn = null;
  let lockedWorkspace = "";

  const selectedAccount = () => accounts.find(a => a.agent === agent.value && a.id === account.value);
  const selectedModel = () => selectedAccount()?.models?.find(item => item.id === model.value);
  function syncControls() {
    const selected = selectedAccount();
    account.disabled = agent.disabled = busy;
    draft.disabled = busy || !selected;
    model.disabled = busy || !selected?.models?.length;
    effort.disabled = busy || !selectedModel()?.efforts?.length;
    workspace.readOnly = busy || Boolean(lockedWorkspace || retryTurn?.run);
    send.disabled = draft.disabled || Boolean(retryTurn?.run);
    if (retryTurn) retryTurn.button.disabled = busy;
  }
  function fillEfforts() {
    const choice = selectedModel();
    const defaultEffort = choice?.default_effort;
    const label = defaultEffort ? "Padrão do modelo (" + (labels[defaultEffort] || defaultEffort) + ")" : "Padrão do CLI";
    effort.replaceChildren(new Option(label, ""),
      ...(choice?.efforts || []).map(id => new Option(labels[id] || id, id)));
    effort.value = "";
    syncControls();
  }
  function switchAccount() {
    transcript.replaceChildren();
    draft.value = "";
    lastRun = lockedWorkspace = "";
    retryTurn = null;
    const selected = selectedAccount();
    status.textContent = selected ? "" : "Selecione uma conta habilitada com franquia incluída.";
    if (!accounts.some(a => a.agent === agent.value)) {
      status.textContent = "Confira as contas do Codex em Contas e agentes. Nenhuma conta com franquia está disponível.";
    }
    model.replaceChildren(new Option("Padrão da conta", ""),
      ...(selected?.models || []).map(item => new Option(item.label || item.id, item.id)));
    model.value = "";
    fillEfforts();
  }
  function fillAccounts() {
    const entries = accounts.filter(a => a.agent === agent.value);
    const selected = entries.find(a => a.id === account.value)?.id || "";
    account.replaceChildren(new Option("Selecione uma conta", ""),
      ...codexAccountOptions(entries).map(({account: entry, label}) => new Option(label, entry.id)));
    account.value = selected;
    if (selected) syncControls();
    else switchAccount();
  }
  agent.onchange = fillAccounts;
  account.onchange = switchAccount;
  model.onchange = fillEfforts;

  async function findTarget() {
    const findOrCreate = async () => {
      if (!root.isConnected) return null;
      const { modules } = await call("GET", "/modules");
      if (!root.isConnected) return null;
      const module = modules.find(item => item.name === "Conversas") ||
        await call("POST", "/modules", { name: "Conversas", description: "", acceptance: [], depends_on: [] });
      if (!root.isConnected) return null;
      const task = module.tasks.find(item => item.name === "Conversa livre") ||
        await call("POST", "/modules/" + encodeURIComponent(module.id) + "/tasks", { name: "Conversa livre", objective: "" });
      return { module_id: module.id, task_id: task.id };
    };
    const locks = window.navigator?.locks;
    return locks ? locks.request(base + "/conversa", findOrCreate) : findOrCreate();
  }

  function updateTokens(turn) {
    const observation = turn.run.result?.observation || turn.run.progress?.observation;
    if (Number.isFinite(observation?.counted_tokens)) {
      turn.tokens.textContent = observation.counted_tokens.toLocaleString("pt-BR") +
        " tokens informados" + (observation.tokens_complete === false ? " (contagem parcial)" : "");
    }
  }
  async function execute(turn) {
    if (busy || !root.isConnected) return;
    busy = true;
    if (retryTurn) retryTurn.button.hidden = true;
    retryTurn = null;
    syncControls();
    status.textContent = "";
    turn.answer.className = "chat-answer";
    turn.answer.textContent = "aguardando…";
    try {
      if (!turn.run) {
        turn.tokens.textContent = "";
        const cfg = await call("GET", "/agent-runtime");
        if (!cfg.enabled) throw new Error("Habilite o runtime de agente em Conversas e agentes antes de enviar.");
        const target = await findTarget();
        if (!target || !root.isConnected) return;
        turn.run = await call("POST", "/agent-runs", { ...turn.request, ...target, revision: cfg.revision });
      }

      const path = "/agent-runs/" + encodeURIComponent(turn.run.id);
      updateTokens(turn);
      while (!turn.run.finished_at && root.isConnected) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (!root.isConnected) return;
        turn.run = await call("GET", path);
        updateTokens(turn);
        if (turn.run.status === "interrupted") {
          turn.answer.className = "banner warn";
          turn.answer.textContent = `Execução ${turn.run.id} interrompida, aguardando confirmação no painel de agentes.`;
          return;
        }
      }
      if (!root.isConnected) return;
      const run = turn.run;
      if (run.status !== "completed") {
        turn.run = null;
        throw new Error(guidance.get(run.result?.error_kind) || guidance.get(run.result?.code) ||
          "A execução terminou sem concluir. Consulte o Histórico para ver o resultado.");
      }
      lastRun = run.id;
      lockedWorkspace = turn.request.workspace;
      const { reply } = await call("GET", path + "/reply");
      turn.answer.textContent = reply || "A resposta final está indisponível na memória do Studio.";
    } catch (error) {
      const action = guidance.get(error.cause?.code);
      turn.answer.className = "banner warn";
      turn.answer.textContent = [error.message, action].filter(Boolean).join(" ");
      retryTurn = turn;
      turn.button.hidden = false;
    } finally {
      busy = false;
      syncControls();
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (send.disabled || !root.isConnected) return;
    if (!workspace.value.trim()) {
      status.textContent = "Informe a raiz absoluta do repositório Git do projeto.";
      workspace.focus();
      return;
    }
    if (!draft.value.trim()) {
      status.textContent = "Digite a mensagem para o agente.";
      draft.focus();
      return;
    }
    const request = { agent: agent.value, account_id: account.value, model: model.value, effort: effort.value,
      workspace: lockedWorkspace || workspace.value.trim(), prompt: draft.value, mode: "read_only",
      tier: "T1", tier_reason: "", skills: [], confirm: true };
    if (lastRun) request.resume_of = lastRun;
    const turn = { request, run: null, answer: h("pre", { role: "status" }),
      tokens: h("p", { className: "muted" }), button: h("button", { type: "button", className: "ghost", hidden: true }, "Tentar novamente") };
    turn.button.onclick = () => execute(turn);
    transcript.append(h("article", { className: "card" },
      h("strong", {}, "Dev"), h("pre", { className: "chat-answer", textContent: draft.value }),
      h("strong", {}, selectedAccount().name), turn.answer, turn.tokens, turn.button));
    draft.value = "";
    return execute(turn);
  };

  async function loadAccounts() {
    status.textContent = "Carregando contas…";
    reload.hidden = true;
    try {
      const result = await request("GET", "/api/agent-accounts");
      accounts = result.accounts.filter(a => a.enabled && a.subscription_only === true &&
        !a.extra_credits_reported && !unavailableStates.has(a.state));
      fillAccounts();
    } catch (error) {
      status.textContent = error.message;
      reload.hidden = false;
    }
  }
  const reload = h("button", { type: "button", className: "ghost", hidden: true }, "Tentar novamente");
  reload.onclick = loadAccounts;
  form.append(reload);
  syncControls();
  await loadAccounts();
};
