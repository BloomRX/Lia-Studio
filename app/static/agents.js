/* Painel de delegação supervisionada a Claude Code / Codex.
   Só DOM por textContent (nunca innerHTML com dados). Mostra estados reais, não promessas. */
window.mountAgentPanel = async function mountAgentPanel(pid, tasks, archived) {
  const root = document.getElementById("agent-panel");
  if (!root) return;
  const base = `/api/projects/${encodeURIComponent(pid)}`;
  const call = async (method, path, body) => {
    const res = await fetch(base + path, { method, headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body) });
    let data = null; try { data = await res.json(); } catch (e) { /* sem JSON */ }
    if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
    return data;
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
      const parts = Object.entries(r.agents).map(([a, v]) =>
        `${a}: ${v.mode}${v.plan ? " (" + v.plan + ")" : ""} · contrato ${v.contract_billing} · ${v.allowed ? "PERMITIDO" : "RECUSADO"}`);
      authBox.textContent = parts.length ? parts.join(" | ") : "Nenhum agente configurado.";
    } catch (e) { authBox.textContent = "Não foi possível conferir: " + e.message; }
  };

  const agentsCfg = cfg.agents || {};
  const rows = {};
  for (const name of ["claude", "codex"]) {
    const a = agentsCfg[name] || {};
    rows[name] = {
      use: h("input", { type: "checkbox", checked: Boolean(agentsCfg[name]) }),
      exe: h("input", { value: a.executable || (cfg.candidates || {})[name] || "", size: 58 }),
      billing: h("select", {}, ...BILLING.map(([v, l]) => new Option(l, v, false, (a.billing || "subscription") === v))),
      model: h("input", { value: a.model || "", size: 14, placeholder: name === "claude" ? "ex.: haiku" : "padrão" }),
    };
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
        agents[name] = { executable: r.exe.value.trim(), max_budget_usd: Number(budget.value),
          timeout_s: Number(timeout.value), billing: r.billing.value, model: r.model.value.trim() };
      }
    }
    const lines = v => v.split("\n").map(s => s.trim()).filter(Boolean);
    if (!confirm(`Aprovar contrato do Agent Runtime?\nAgentes: ${Object.keys(agents).join(", ") || "nenhum"}\n` +
      `Habilitado: ${enabled.checked ? "SIM" : "não"}\nTeto de custo EQUIVALENTE por execução (não é cobrança): US$ ${budget.value}; tempo: ${timeout.value}s.\n` +
      `Orçamento financeiro adicional: ZERO. API paga é recusada. Flags e Job Object não são sandbox.`)) return;
    try {
      cfg = { ...(await call("PUT", "/agent-runtime", { enabled: enabled.checked, agents,
        edit_roots: lines(editRoots.value), read_roots: lines(readRoots.value), confirm: true })), candidates: cfg.candidates };
      showStatus();
    } catch (e) { status.textContent = "Não foi possível salvar: " + e.message; }
  };

  const agent = h("select", {}, new Option("Claude Code", "claude"), new Option("Codex", "codex"));
  const mode = h("select", {}, new Option("Somente leitura (análise)", "read_only"),
    new Option("Edição em worktree isolado (diff para revisão)", "edit"));
  const task = h("select", {}, ...tasks.map(([key, label]) => new Option(label, key)));
  const workspace = h("input", { size: 58, placeholder: "Raiz absoluta do repositório Git (workspace)" });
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
      mode.value = s.mode;
      suggestBox.textContent = `Sugestão (${s.considered_verified_skills} Skills verificadas consideradas): ` +
        (s.skills.length ? s.skills.map(x => `${x.id} [${x.matched_terms.join(", ")}]`).join("; ") : "nenhuma Skill compatível") +
        ` · modo ${s.mode}: ${s.mode_reason}. Confirme antes de delegar.`;
    } catch (e) { suggestBox.textContent = "Sem sugestão: " + e.message; }
  };
  const instruction = h("textarea", { rows: 3, placeholder: "Instrução (contexto da Task é anexado como dado)" });
  const resumeOf = h("input", { type: "hidden", value: "" });
  const start = h("button", { type: "button", disabled: archived }, "Delegar (execução real)");
  const startStatus = h("p", { className: "muted", role: "status" });
  const target = () => { const [module_id, task_id] = task.value ? task.value.split("/") : ["", ""]; return { module_id, task_id }; };
  start.onclick = async () => {
    const { module_id, task_id } = target();
    if (!task_id) return (startStatus.textContent = "Escolha uma Task.");
    if (!confirm(`Executar ${agent.value} em modo ${mode.value}?\nWorkspace: ${workspace.value}\n` +
      `Usa o login do CLI (cobrança conforme contrato; API paga é recusada). Permissões do usuário; não é sandbox. ` +
      `${mode.value === "edit" ? "Edições ficam num worktree/branch próprio, sem merge." : "Somente leitura."}`)) return;
    start.disabled = true;
    try {
      const body = { agent: agent.value, mode: mode.value, module_id, task_id, workspace: workspace.value.trim(),
        instruction: instruction.value, revision: cfg.revision, confirm: true };
      const ids = skills.value.split(",").map(s => s.trim()).filter(Boolean);
      if (ids.length) body.skills = ids;
      body.tier = tier.value; body.tier_reason = tierReason.value.trim();
      if (resumeOf.value) body.resume_of = resumeOf.value;
      const run = await call("POST", "/agent-runs", body);
      startStatus.textContent = `Execução ${run.id} iniciada.`; resumeOf.value = "";
      refresh();
    } catch (e) { startStatus.textContent = "Não iniciou: " + e.message; }
    finally { start.disabled = archived; }
  };

  const stepA = h("input", { size: 40, placeholder: "Passo 1 (Claude, leitura): instrução" });
  const stepB = h("input", { size: 40, placeholder: "Passo 2 (Codex, leitura): instrução" });
  const chainBtn = h("button", { type: "button", className: "ghost", disabled: archived }, "Coordenar Claude → Codex");
  const chainStatus = h("p", { className: "muted", role: "status" });
  chainBtn.onclick = async () => {
    const { module_id, task_id } = target();
    if (!task_id || !stepA.value.trim() || !stepB.value.trim()) return (chainStatus.textContent = "Task e os dois passos são obrigatórios.");
    if (!confirm("Executar Claude e depois Codex em leitura, em sequência? O 2º recebe só um resumo curto do 1º.")) return;
    try {
      const c = await call("POST", "/agent-runs/coordinate", { module_id, task_id, workspace: workspace.value.trim(),
        revision: cfg.revision, confirm: true, steps: [
          { agent: "claude", mode: "read_only", instruction: stepA.value.trim() },
          { agent: "codex", mode: "read_only", instruction: stepB.value.trim() }] });
      const poll = async () => {
        const s = await call("GET", `/agent-chains/${c.id}`);
        chainStatus.textContent = `Coordenação ${s.state}: ` + s.steps.map(x => `${x.agent} ${x.state}`).join(" → ") + (s.error ? ` · ${s.error}` : "");
        refresh();
        if (s.state === "running") setTimeout(poll, 2000);
      };
      poll();
    } catch (e) { chainStatus.textContent = "Não iniciou: " + e.message; }
  };

  const chainList = h("div", { className: "agent-chains" });
  async function refreshChains() {
    try {
      const chains = (await call("GET", "/agent-chains")).chains.slice().reverse();
      chainList.replaceChildren(...chains.slice(0, 5).map(c => {
        const row = h("div", { className: "muted" }, `Coordenação ${c.id}: ${c.state} · ` +
          c.steps.map(s => `${s.agent} ${s.state}`).join(" → ") + (c.error ? ` · ${c.error}` : ""));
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
  let timer = null;
  const STATE_LABEL = { running: "em execução", cancellation_pending: "cancelando", completed: "concluída (não verificada)",
    failed: "falhou", cancelled: "cancelada", interrupted: "interrompida (Studio reiniciado)" };
  const renderRun = r => {
    const p = r.progress || {};
    const info = r.result || {};
    const bill = info.billing || {};
    const card = h("div", { className: "card" },
      h("b", {}, `${r.agent} · ${r.mode} · ${STATE_LABEL[r.status] || r.status}`),
      ` (id ${r.id}${r.branch ? ", branch " + r.branch : ""}${r.resume_of ? ", retoma " + r.resume_of : ""})`,
      h("div", { className: "muted" },
        `eventos: ${(p.events ?? info.events) ?? 0} · ferramentas: ${JSON.stringify(p.tools || info.tools || {})}` +
        (info.code ? ` · resultado: ${info.code}` : "") + " · resultado NÃO verificado pelo Studio"));
    if (bill.auth_mode) {
      card.append(h("div", { className: "muted" },
        `Cobrança — modo: ${bill.auth_mode}${bill.plan ? " (" + bill.plan + ")" : ""} · ` +
        `custo equivalente estimado pelo CLI: ${bill.equivalent_cost_estimate_usd == null ? "não informado" : "US$ " + bill.equivalent_cost_estimate_usd} · ` +
        `franquia consumida: ${bill.quota_consumption === "not_reported" ? "não informada" : bill.quota_consumption} · ` +
        `cobrança efetiva: ${bill.effective_charge_usd == null ? "não verificável pelo Studio (esperado 0 em assinatura)" : "US$ " + bill.effective_charge_usd}`));
    }
    if (r.status === "running" || r.status === "cancellation_pending") {
      const b = h("button", { type: "button", className: "ghost" }, "Cancelar");
      b.onclick = async () => { try { await call("POST", `/agent-runs/${r.id}/cancel`, { confirm: true }); refresh(); } catch (e) { notify(e.message); } };
      card.append(b);
    }
    if (r.mode === "edit" && info.diff) {
      card.append(h("div", { className: "muted" }, "Arquivos: " + info.diff.files.join(", ")));
      const view = h("button", { type: "button", className: "ghost" }, "Ver diff");
      view.onclick = async () => { try { diffBox.textContent = (await call("GET", `/agent-runs/${r.id}/diff`)).diff; diffBox.hidden = false; } catch (e) { notify(e.message); } };
      card.append(view);
      if (r.review === "pending" || r.review === "accepted") {
        for (const [action, label] of [["build", "Compilar no worktree (Unreal)"], ["test", "Testar no worktree (Unreal)"]]) {
          const b = h("button", { type: "button", className: "ghost" }, label);
          b.onclick = async () => {
            const body = { action, confirm: true };
            if (action === "build") body.target = prompt("Target Unreal (ex.: MeuJogoEditor):") || "";
            else body.test_filter = prompt("Filtro de testes (ex.: Project ou System.Core.Math):") || "";
            if (!(body.target || body.test_filter)) return;
            try { await call("POST", `/agent-runs/${r.id}/unreal`, body); notify("Execução Unreal iniciada; veja a aba Unreal."); refresh(); } catch (e) { notify(e.message); }
          };
          card.append(b);
        }
        (info.unreal_runs || []).forEach(u => card.append(h("div", { className: "muted" }, `Unreal ${u.action}: execução ${u.unreal_run_id} (veredito no adapter Unreal)`)));
      }
      if (r.review === "pending") {
        for (const [decision, label] of [["accept", "Aceitar (commit na branch, sem merge)"], ["reject", "Rejeitar (descarta worktree)"]]) {
          const b = h("button", { type: "button", className: decision === "reject" ? "ghost" : "" }, label);
          b.onclick = async () => {
            if (!confirm(label + "?")) return;
            try { await call("POST", `/agent-runs/${r.id}/review`, { decision, confirm: true }); refresh(); } catch (e) { notify(e.message); }
          };
          card.append(b);
        }
      } else card.append(h("span", { className: "muted" }, ` revisão: ${r.review}`));
    }
    if (["completed", "failed", "cancelled"].includes(r.status) && info.session_id && !(r.mode === "edit" && r.review && r.review !== "pending")) {
      const b = h("button", { type: "button", className: "ghost" }, "Retomar sessão");
      b.onclick = () => { resumeOf.value = r.id; agent.value = r.agent; mode.value = r.mode; workspace.value = r.workspace; startStatus.textContent = `Próxima delegação retoma ${r.id}.`; };
      card.append(b);
    }
    return card;
  };
  async function refresh() {
    clearTimeout(timer);
    try {
      const runs = (await call("GET", "/agent-runs")).runs.slice().reverse();
      list.replaceChildren(...(runs.length ? runs.map(renderRun) : [h("p", { className: "muted" }, "Nenhuma delegação ainda.")]));
      if (runs.some(r => r.status === "running" || r.status === "cancellation_pending")) timer = setTimeout(refresh, 2000);
    } catch (e) { list.textContent = "Histórico indisponível: " + e.message; }
  }
  const agentRows = Object.entries(rows).map(([name, r]) => h("div", {},
    h("b", {}, name), " ", r.use, " usar · ", r.exe, " · cobrança ", r.billing, " · modelo ", r.model));
  root.replaceChildren(
    status, authBox, checkAuth,
    h("fieldset", {}, h("legend", {}, "Contrato do Dev"), field("Habilitar runtime ", enabled), ...agentRows,
      field("Teto de custo EQUIVALENTE por execução (US$; não é cobrança, orçamento adicional = zero)", budget),
      field("Tempo limite (s)", timeout), field("Raízes liberadas para edição", editRoots),
      field("Raízes liberadas para leitura", readRoots), save),
    h("fieldset", {}, h("legend", {}, "Delegar Task"),
      field("Agente", agent), field("Modo", mode), field("Task", task), field("Workspace", workspace),
      suggestBtn, suggestBox, field("Skills do Hub (opcional)", skills),
      field("Faixa de capacidade (T0–T2 baratas; T3+ exige motivo)", tier), field("Motivo da faixa", tierReason), field("Instrução", instruction), resumeOf, start, startStatus),
    h("fieldset", {}, h("legend", {}, "Coordenação multiagente (leitura)"), stepA, stepB, chainBtn, chainStatus, chainList),
    h("h4", {}, "Execuções"), list, diffBox);
  refresh(); refreshChains();
};
