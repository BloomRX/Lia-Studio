"use strict";

window.LiaConversation = (() => {
  const wait = () => new Promise(resolve => setTimeout(resolve, 1000));
  const names = {codex: "Codex", claude: "Claude Code", ollama: "Modelo local"};
  const states = {
    requested: "Aguardando permissão de leitura", starting: "Preparando", queued: "Na fila",
    working: "Trabalhando", verifying: "Verificando alterações", proposed: "Plano do Principal",
    review: "Aguardando aceite", completed: "Concluída", blocked: "Bloqueada", discarded: "Plano descartado"
  };
  const active = new Set(["starting", "queued", "working", "verifying"]);
  const el = (tag, text, className = "") => Object.assign(document.createElement(tag),
    {className, textContent: text || ""});
  const note = text => el("p", text, "v2-description");
  const row = (...nodes) => {
    const box = el("div", "", "chat-actions");
    box.append(...nodes);
    return box;
  };
  const link = (text, href) => Object.assign(el("a", text), {href});

  // Único cliente do setup e das confirmações. Só a janela nativa decide.
  let desktop = false;
  async function available() {
    if (location.search === "?classic=1") return false;
    if (!desktop) {
      try {
        const setup = await api("GET", "/api/setup");
        desktop = ["ready", "needs_consent"].includes(setup.owner);
      } catch (_) { return false; }
    }
    return desktop;
  }

  async function consent(pending, current) {
    let result = await api("POST", "/api/consents", pending);
    const id = result.id;
    while (current() && result.state === "pending") {
      await wait();
      if (!current()) return;
      result = await api("GET", "/api/consents/" + encodeURIComponent(id));
    }
    if (result.state !== "approved" || !id) throw new Error(result.state === "denied"
      ? result.reason || "Permissão recusada. Nada foi iniciado." : "Confirmação vencida. Confira o cartão e tente novamente.");
    return id;
  }

  async function adopt(ref, name, current) {
    const path = "/api/setup/accounts/adopt";
    const check = await api("POST", path, {ref, name});
    if (!current()) return;
    if (check.state !== "preview" || check.action !== "inspect_account" || !check.subject_digest)
      throw new Error("Não foi possível preparar a consulta da conta.");
    const permission = await consent({action: check.action, subject_digest: check.subject_digest}, current);
    if (!current() || !permission) return;
    const preview = await api("POST", path, {ref, name, consent_id: permission});
    if (!current()) return;
    if (preview.state !== "preview" || preview.action !== "adopt_account" || !preview.subject_digest)
      throw new Error("Não foi possível conferir a conta. Atualize a lista e tente novamente.");
    const id = await consent({action: preview.action, subject_digest: preview.subject_digest}, current);
    if (!current() || !id) return;
    const account = await api("POST", path, {ref, name, consent_id: id});
    if (!account.id) throw new Error("A conta mudou. Confira a lista e tente novamente.");
  }

  async function open(button) {
    if (button.disabled) return;
    button.disabled = true;
    try {
      const result = await api("POST", "/api/conversation/projects", {action: "open"});
      if (button.isConnected && result.project_id) location.hash = projectChatLink(result.project_id);
    } catch (error) { toast(error.message); }
    finally { button.disabled = false; if (button.isConnected) button.focus(); }
  }

  async function create(name, project_type, start_route) {
    const result = await api("POST", "/api/conversation/projects", {action: "create", name, project_type, start_route});
    return {...result, id: result.project_id};
  }

  async function mount(pid, state) {
    const root = document.getElementById("project-conversation");
    const current = () => root.isConnected;
    const base = "/api/projects/" + encodeURIComponent(pid);
    const path = base + "/conversation";
    const send = document.getElementById("lia-chat-send");
    const input = document.getElementById("lia-chat-prompt");
    const accounts = el("section");
    const status = el("p", "Abrindo conversa…", "chat-status");
    status.id = "lia-chat-status";
    status.setAttribute("role", "status");
    const log = el("div", "", "chat-turns");
    log.setAttribute("role", "log");
    log.setAttribute("aria-label", "Mensagens e tarefas do projeto");
    const modes = el("select", "", "v2 v2-control");
    modes.setAttribute("aria-label", "O que fazer com a mensagem");
    const controls = row(modes, send);
    input.parentElement.append(controls);
    send.className = "v2 v2-button v2-primary";
    send.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
    input.value = state.draft;
    root.append(accounts, note("O Studio salva a conversa no projeto. O agente pode ler o projeto e recebe até duas trocas anteriores desta conta. Evite incluir segredos."), log);
    controls.parentElement.append(status);
    let busy = false, prefs, setup;
    const cards = new Map();
    const accountLink = () => link("Contas e agentes", window.LiaV2Shell.accountsHref);

    function sync() {
      send.textContent = modes.value === "task" ? "Pedir plano" : "Enviar";
      send.disabled = busy || !modes.value || !input.value.trim();
      modes.disabled = busy || !modes.options.length;
    }

    async function perform(work, trigger) {
      if (busy || !current()) return;
      busy = true;
      if (trigger) trigger.disabled = true;
      sync();
      status.textContent = "Aguarde…";
      try {
        await work();
        if (current() && status.textContent === "Aguarde…") status.textContent = "";
      } catch (error) {
        if (current()) status.textContent = error.message;
      } finally {
        busy = false;
        if (trigger) trigger.disabled = false;
        sync();
      }
    }
    function button(text, work, primary = false) {
      const control = LiaV2.button(text, {primary});
      control.onclick = () => perform(work, control);
      return control;
    }

    async function loadAccounts() {
      [setup, prefs] = await Promise.all([api("GET", "/api/setup"), api("GET", "/api/preferences/roles")]);
      if (!current()) return;
      const {chat, coordinator, executors} = prefs.roles;
      const label = item => setup.accounts.find(a => a.id === item.selection?.account_id)?.name;
      const usable = item => item.available && item.selection?.agent === "codex" && label(item);
      modes.replaceChildren();
      if (usable(chat)) modes.add(new Option("Conversar · " + label(chat), "chat"));
      const executor = executors.find(item => item.available && item.selection?.agent === "codex");
      if (usable(coordinator) && executor) {
        modes.add(new Option("Pedir tarefa · " + label(coordinator), "task"));
      }
      if (chat.selection?.agent === "ollama" && chat.selection.model) {
        modes.add(new Option("Local · " + chat.selection.model, "local:" + chat.selection.model));
        modes.value = "local:" + chat.selection.model;
      }
      const more = el("details");
      more.append(el("summary", "Outras contas e modelo local"));
      const options = el("div", "", "chat-options");
      const ready = modes.options.length > 0;
      accounts.replaceChildren();
      if (!ready) {
        const card = el("div", "", "v2 v2-card chat-account");
        card.append(el("h2", "Escolha uma conta para conversar", "v2-title"),
          note("Use uma conta já conectada ou entre pelo aplicativo oficial. O Studio usa apenas sua assinatura."), options);
        accounts.append(card);
      } else {
        more.append(options);
        accounts.append(row(el("strong", "Conversa do projeto"), accountLink()), more);
      }
      const codexFirst = (a, b) => Number(b.agent === "codex") - Number(a.agent === "codex");
      const hasClaude = [...setup.accounts, ...setup.discoverable_accounts, ...setup.clis.filter(c => c.available)]
        .some(item => item.agent === "claude");
      if (hasClaude) {
        accounts.prepend(note("Claude por assinatura exige o terminal interativo oficial. Para executar tarefas automaticamente no Chat, escolha Codex para Principal e executor. O Studio usa apenas a franquia da assinatura."));
      }
      for (const account of [...setup.accounts].sort(codexFirst)) {
        const option = prefs.options.find(item => item.account_id === account.id);
        const line = row(el("strong", account.name), el("span", names[account.agent]));
        if (account.profile_issue) {
          line.append(note(account.profile_issue), button("Remover vínculo e localizar novamente", async () => {
            if (!confirm("Remover apenas o vínculo do Studio e procurar os perfis disponíveis?")) return;
            await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/remove", {confirm: true});
            await loadAccounts();
          }));
        } else if (option && !option.reason && account.agent === "codex") {
          const pick = {agent: account.agent, account_id: account.id, model: "", effort: ""};
          const roles = {chat: pick};
          if (!prefs.configured.includes("coordinator")) roles.coordinator = pick;
          if (!prefs.configured.includes("executors")) roles.executors = [pick];
          const titles = {chat: "conversa", coordinator: "Principal", executors: "tarefas"};
          line.append(button("Usar para " + Object.keys(roles).map(k => titles[k]).join(", "), async () => {
            await api("PUT", "/api/preferences/roles", {version: 1, revision: prefs.revision, roles});
            await loadAccounts();
            input.focus();
          }));
        } else if (option?.reason) {
          line.append(note(option.reason), button("Verificar conta", async () => {
            await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/status", {confirm: true});
            await loadAccounts();
          }));
        }
        options.append(line);
      }
      for (const found of [...setup.discoverable_accounts].sort(codexFirst)) {
        if (found.state === "unavailable") {
          options.append(row(el("strong", found.label), el("span", names[found.agent]), note(found.reason)));
          continue;
        }
        const use = button(found.busy ? "Conta ocupada" : "Usar conta existente", async () => {
          status.textContent = "Confira a conta na janela do Studio.";
          const name = setup.accounts.some(a => a.name.toLowerCase() === found.label.toLowerCase())
            ? names[found.agent] + " · " + found.label : found.label;
          await adopt(found.ref, name, current);
          if (current()) await loadAccounts();
          status.textContent = "Confira a conta e escolha como usá-la.";
        }, true);
        use.disabled = found.busy;
        options.append(row(el("strong", found.label), el("span", names[found.agent]), use));
      }
      for (const cli of [...setup.clis].sort(codexFirst)) {
        if (!cli.available) {
          options.append(note(names[cli.agent] + " · " + (cli.reason || "Aplicativo indisponível.")));
          continue;
        }
        options.append(button("Entrar com " + names[cli.agent], async () => {
          const account = await api("POST", "/api/agent-accounts", {agent: cli.agent, name: names[cli.agent]});
          await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/login", {confirm: true});
          status.textContent = "Conclua o login oficial e verifique a conta em Contas e agentes.";
          await loadAccounts();
        }));
      }
      options.append(row(button("Buscar modelos locais", async () => {
        const result = await api("POST", "/api/providers/local-model/probe", {confirm: true});
        for (const model of result.models || []) {
          if (![...modes.options].some(o => o.value === "local:" + model)) {
            modes.add(new Option("Local · " + model, "local:" + model));
          }
        }
        if (result.models?.length) {
          modes.value = "local:" + result.models[0];
          modes.disabled = false;
          modes.focus();
        } else status.textContent = "Nenhum modelo local encontrado.";
      }), button("Atualizar contas", loadAccounts), accountLink()));
      if (!ready && setup.accounts.length) options.prepend(note(chat.reason || "Confira os papéis em Contas e agentes."));
      if (setup.accounts.length && (!usable(coordinator) || !executor)) {
        accounts.append(note("Confira a seleção do Principal e de um executor Codex em Contas e agentes."));
      }
      sync();
    }

    async function progress(turn) {
      while (current() && active.has(turn.state)) {
        await wait();
        if (!current()) return;
        try {
          const updated = await api("POST", path, {id: turn.id, action: "refresh"});
          if (!current()) return;
          if (updated.card !== turn.card) {
            render(updated);
            if (!busy) status.textContent = states[updated.state];
          }
          turn = updated;
        } catch (_) {
          status.textContent = "Não foi possível acompanhar a tarefa. Reabra o Chat para consultar o histórico.";
          return;
        }
      }
    }

    async function submit(body) {
      let turn = await api("POST", path, body);
      if (!current()) return;
      if (body.action === "message" && input.value === body.message) input.value = state.draft = "";
      render(turn, body.action !== "message");
      if (turn.pending && body.action !== "adjust") {
        status.textContent = "Confirme na janela do Studio.";
        const id = await consent(turn.pending, current);
        if (!current() || !id) return;
        turn = await api("POST", path, {action: "confirm", id: turn.id,
          subject_digest: turn.pending.subject_digest, consent_id: id});
        if (!current()) return;
        render(turn, true);
      }
      status.textContent = states[turn.state];
      if (turn.state === "discarded") {
        state.draft = input.value = turn.message;
        modes.value = turn.kind;
        input.focus();
      }
      progress(turn);
    }

    function render(turn, focus = false) {
      let article = cards.get(turn.id);
      if (!article) {
        article = el("article", "", "chat-turn");
        log.append(article);
        cards.set(turn.id, article);
      }
      const title = el("h3", states[turn.state], "v2-title");
      title.tabIndex = -1;
      const card = el("div", "", "v2 v2-card chat-result");
      const {id, plan, executor, principal, card: revision} = turn;
      const action = (label, key, primary) => button(label, () => submit({action: key, id, card: revision}), primary);
      card.append(title);
      if (principal) card.append(note([executor ? "Principal" : "Conversa", names[principal.agent],
        principal.name, principal.model].filter(Boolean).join(" · ")));
      if (plan) {
        const fields = el("dl");
        for (const [label, text] of [
          ["Objetivo", plan.objective], ["Acesso", plan.mode === "edit" ? "Editar somente os arquivos abaixo" : "Somente leitura do projeto"],
          ...(plan.paths.length ? [["Arquivos", plan.paths.join("\n")]] : []),
          ["Execução", [names[executor.agent], executor.name, executor.model, executor.effort].filter(Boolean).join(" · ")],
          ["Como verificar", plan.verify]
        ]) fields.append(el("dt", label), el("dd", text));
        card.append(fields);
      }
      if (turn.answer) {
        if (plan) card.append(el("strong", "Relato do agente"));
        card.append(el("p", turn.answer, "chat-copy"));
      }
      if (turn.files) {
        card.append(el("strong", "Arquivos alterados"), el("p", turn.files.join("\n"), "chat-copy"),
          el("strong", "Evidências do Git"), el("pre", turn.stat));
        const changes = el("details");
        const diff = el("pre");
        diff.tabIndex = 0;
        changes.append(el("summary", "Ver alterações (diff)"), diff);
        changes.ontoggle = async () => {
          if (!changes.open || diff.textContent) return;
          diff.textContent = "Carregando…";
          try {
            const data = await api("GET", base + "/agent-runs/" + encodeURIComponent(turn.run_id) + "/diff");
            diff.textContent = data.diff;
          } catch (_) { diff.textContent = "Alterações indisponíveis. Confira o histórico."; }
        };
        card.append(changes, note("O aceite vale só para a branch da tarefa. A integração ao projeto é uma ação separada."));
      }
      if (turn.state === "proposed" || turn.state === "requested") {
        if (plan) card.append(note("A permissão vale para os próximos pedidos no mesmo escopo, sem créditos extras."));
        card.append(row(action(plan ? "Autorizar e iniciar" : "Confirmar leitura", plan ? "authorize" : "retry", true),
          action("Ajustar", "adjust")));
      }
      if (turn.state === "review") card.append(action("Aceitar entrega", "accept", true));
      if (turn.state === "blocked") {
        card.append(el("p", turn.reason), row(link("Ver histórico", "#/project/" + pid + "/runs"), accountLink(),
          button("Rever pedido", () => { input.value = state.draft = turn.message; input.focus(); })));
      }
      if (turn.run_id) {
        const details = el("details");
        details.append(el("summary", "Detalhes técnicos"), note("Execução " + turn.run_id));
        if (turn.branch) details.append(note("Branch " + turn.branch), note("SHA-256 do diff " + turn.diff_sha256));
        card.append(details);
      }
      const restore = focus || article.contains(document.activeElement);
      article.replaceChildren(el("p", turn.message, "chat-question"), card);
      if (restore) title.focus({preventScroll: true});
      if (restore || article === log.lastElementChild && document.activeElement === input) {
        card.scrollIntoView({block: "nearest"});
      }
    }

    modes.onchange = sync;
    input.oninput = () => { state.draft = input.value; sync(); };
    input.onkeydown = event => {
      if (event.key === "Enter" && !event.isComposing && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        if (!event.repeat && !send.disabled) send.click();
      }
    };
    send.onclick = () => perform(async () => {
      const local = modes.value.startsWith("local:");
      const kind = local ? "local" : modes.value;
      const selection = local ? modes.value.slice(6) : prefs.roles[kind === "task" ? "coordinator" : "chat"].selection;
      if (local && !confirm("Enviar esta mensagem ao modelo " + selection + "? Pode usar nuvem e gerar custos.")) return;
      const body = {kind, selection, action: "message", message: input.value, confirm: true};
      const signature = JSON.stringify(body);
      if (state.pending?.signature !== signature) state.pending = {signature, id: crypto.randomUUID().replaceAll("-", "")};
      await submit({...body, id: state.pending.id});
      state.pending = null;
    });
    sync();
    try {
      const data = await api("GET", path);
      if (!current()) return;
      for (const turn of data.turns) {
        render(turn);
        progress(turn);
      }
      status.textContent = "";
      await loadAccounts();
    } catch (error) {
      if (!current()) return;
      status.textContent = error.message;
      accounts.append(row(button("Tentar novamente", () => renderProject(pid)), accountLink()));
    }
  }
  return {mount, open, create, available, consent, get desktop() { return desktop; }};
})();
