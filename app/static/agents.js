/* Painel de delegação supervisionada a Claude Code / Codex. Só DOM por textContent (sem innerHTML com dados). */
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
  let cfg;
  try { cfg = await call("GET", "/agent-runtime"); }
  catch (e) { root.textContent = "Agent Runtime indisponível (só no Studio local): " + e.message; return; }

  const status = h("p", { className: "muted", role: "status" }, cfg.enabled
    ? "Runtime habilitado pelo Dev." : "Runtime DESLIGADO. Aprove o contrato abaixo para habilitar.");
  const enabled = h("input", { type: "checkbox", checked: cfg.enabled });
  const claudePath = h("input", { value: cfg.agents.claude?.executable || cfg.candidates.claude || "", size: 60 });
  const codexPath = h("input", { value: cfg.agents.codex?.executable || cfg.candidates.codex || "", size: 60 });
  const useCodex = h("input", { type: "checkbox", checked: Boolean(cfg.agents.codex) });
  const budget = h("input", { type: "number", min: "0.1", max: "5", step: "0.1", value: cfg.agents.claude?.max_budget_usd || 0.5 });
  const timeout = h("input", { type: "number", min: "10", max: "1800", value: cfg.agents.claude?.timeout_s || 600 });
  const roots = h("textarea", { rows: 2, value: (cfg.edit_roots || []).join("\n"),
    placeholder: "Raízes Git liberadas para EDIÇÃO (uma por linha). Vazio = só fixtures .lia-disposable" });
  const save = h("button", { type: "button", className: "ghost", disabled: archived }, "Aprovar e salvar contrato");
  save.onclick = async () => {
    const agents = {};
    if (claudePath.value.trim()) agents.claude = { executable: claudePath.value.trim(), max_budget_usd: Number(budget.value), timeout_s: Number(timeout.value) };
    if (useCodex.checked && codexPath.value.trim()) agents.codex = { executable: codexPath.value.trim(), max_budget_usd: Number(budget.value), timeout_s: Number(timeout.value) };
    if (!confirm(`Aprovar contrato do Agent Runtime?\nAgentes: ${Object.keys(agents).join(", ") || "nenhum"}\nHabilitado: ${enabled.checked ? "SIM" : "não"}\nOrçamento por execução (Claude): US$ ${budget.value}; tempo: ${timeout.value}s.\nO CLI usa sua conta e pode gerar custo. Job Object e flags do CLI não são sandbox.`)) return;
    try {
      cfg = await call("PUT", "/agent-runtime", { enabled: enabled.checked, agents,
        edit_roots: roots.value.split("\n").map(s => s.trim()).filter(Boolean), confirm: true });
      status.textContent = cfg.enabled ? "Contrato salvo; runtime habilitado." : "Contrato salvo; runtime desligado.";
    } catch (e) { status.textContent = "Não foi possível salvar: " + e.message; }
  };

  const agent = h("select", {}, new Option("Claude Code", "claude"), new Option("Codex", "codex"));
  const mode = h("select", {}, new Option("Somente leitura (análise)", "read_only"), new Option("Edição em worktree isolado (diff para revisão)", "edit"));
  const task = h("select", {}, ...tasks.map(([key, label]) => new Option(label, key)));
  const workspace = h("input", { size: 60, placeholder: "Raiz absoluta do repositório Git (workspace)" });
  const instruction = h("textarea", { rows: 3, placeholder: "Instrução (contexto da Task é anexado como dado)" });
  const resumeOf = h("input", { type: "hidden", value: "" });
  const start = h("button", { type: "button", disabled: archived }, "Delegar (execução real)");
  const startStatus = h("p", { className: "muted", role: "status" }, "");
  start.onclick = async () => {
    const [module_id, task_id] = task.value ? task.value.split("/") : ["", ""];
    if (!task_id) return (startStatus.textContent = "Escolha uma Task.");
    if (!confirm(`Executar ${agent.value} em modo ${mode.value}?\nWorkspace: ${workspace.value}\nIsto roda o CLI real com sua conta/custos e permissões de usuário. ${mode.value === "edit" ? "Edições ficam num worktree/branch próprio, sem merge." : "Somente leitura."}`)) return;
    start.disabled = true;
    try {
      const body = { agent: agent.value, mode: mode.value, module_id, task_id, workspace: workspace.value.trim(),
        instruction: instruction.value, revision: cfg.revision, confirm: true };
      if (resumeOf.value) body.resume_of = resumeOf.value;
      const run = await call("POST", "/agent-runs", body);
      startStatus.textContent = `Execução ${run.id} iniciada.`; resumeOf.value = "";
      refresh();
    } catch (e) { startStatus.textContent = "Não iniciou: " + e.message; }
    finally { start.disabled = archived; }
  };

  const list = h("div", { className: "agent-runs" });
  const diffBox = h("pre", { className: "diff", hidden: true });
  let timer = null;
  const renderRun = r => {
    const p = r.progress || {};
    const info = r.result || {};
    const line = h("div", { className: "card" },
      h("b", {}, `${r.agent} · ${r.mode} · ${r.status}`), ` (id ${r.id}${r.branch ? ", branch " + r.branch : ""})`,
      h("div", { className: "muted" },
        `eventos: ${(p.events ?? info.events) ?? 0} · ferramentas: ${JSON.stringify(p.tools || info.tools || {})}` +
        (info.reported_cost_usd != null ? ` · custo declarado pelo CLI: US$ ${info.reported_cost_usd}` : "") +
        (info.code ? ` · resultado: ${info.code}` : "") + " · NÃO verificado pelo Studio"));
    if (r.status === "running" || r.status === "cancellation_pending") {
      const b = h("button", { type: "button", className: "ghost" }, "Cancelar");
      b.onclick = async () => { try { await call("POST", `/agent-runs/${r.id}/cancel`, { confirm: true }); refresh(); } catch (e) { toast(e.message); } };
      line.append(b);
    }
    if (r.mode === "edit" && info.diff) {
      const files = h("div", { className: "muted" }, "Arquivos: " + info.diff.files.join(", "));
      const view = h("button", { type: "button", className: "ghost" }, "Ver diff");
      view.onclick = async () => { try { diffBox.textContent = (await call("GET", `/agent-runs/${r.id}/diff`)).diff; diffBox.hidden = false; } catch (e) { toast(e.message); } };
      line.append(files, view);
      if (r.review === "pending") {
        for (const [decision, label] of [["accept", "Aceitar (commit na branch, sem merge)"], ["reject", "Rejeitar (descarta worktree)"]]) {
          const b = h("button", { type: "button", className: decision === "reject" ? "ghost" : "" }, label);
          b.onclick = async () => {
            if (!confirm(label + "?")) return;
            try { await call("POST", `/agent-runs/${r.id}/review`, { decision, confirm: true }); refresh(); } catch (e) { toast(e.message); }
          };
          line.append(b);
        }
      } else line.append(h("span", { className: "muted" }, ` revisão: ${r.review}`));
    }
    if (["completed", "failed", "cancelled"].includes(r.status) && info.session_id && r.agent === "claude") {
      const b = h("button", { type: "button", className: "ghost" }, "Retomar sessão");
      b.onclick = () => { resumeOf.value = r.id; agent.value = r.agent; mode.value = r.mode; startStatus.textContent = `Próxima delegação retoma ${r.id}.`; };
      line.append(b);
    }
    return line;
  };
  async function refresh() {
    clearTimeout(timer);
    try {
      const runs = (await call("GET", "/agent-runs")).runs.slice().reverse();
      list.replaceChildren(...(runs.length ? runs.map(renderRun) : [h("p", { className: "muted" }, "Nenhuma delegação ainda.")]));
      if (runs.some(r => r.status === "running" || r.status === "cancellation_pending")) timer = setTimeout(refresh, 2000);
    } catch (e) { list.textContent = "Histórico indisponível: " + e.message; }
  }
  root.replaceChildren(
    status,
    h("fieldset", {}, h("legend", {}, "Contrato do Dev"),
      field("Habilitar runtime ", enabled), field("claude.exe", claudePath),
      field("Usar Codex ", useCodex), field("codex.exe", codexPath),
      field("Orçamento máx. por execução (US$, Claude)", budget), field("Tempo limite (s)", timeout),
      field("Raízes liberadas para edição", roots), save),
    h("fieldset", {}, h("legend", {}, "Delegar Task"),
      field("Agente", agent), field("Modo", mode), field("Task", task), field("Workspace", workspace),
      field("Instrução", instruction), resumeOf, start, startStatus),
    h("h4", {}, "Execuções"), list, diffBox);
  refresh();
};
