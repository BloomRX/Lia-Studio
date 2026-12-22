"use strict";

window.LiaConversation = (() => {
  const wait = () => new Promise(resolve => setTimeout(resolve, 1000));
  const names = {codex: "Codex", claude: "Claude Code", ollama: "Modelo local"};
  const states = {
    requested: "Aguardando permissão de leitura", starting: "Preparando", queued: "Na fila",
    working: "Trabalhando", verifying: "Verificando alterações", proposed: "Plano do Principal",
    review: "Aguardando aceite", completed: "Concluída", blocked: "Bloqueada", discarded: "Plano descartado",
    cancelling: "Cancelando", cancelled: "Cancelada"
  };
  const active = new Set(["starting", "queued", "working", "verifying", "cancelling"]);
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

  async function consent(pending, current, onPending, onNotice) {
    let result = await api("POST", "/api/consents", pending);
    const id = result.id;
    try {
      if (current() && result.state === "pending") onPending?.();
      while (current() && result.state === "pending") {
        await wait();
        if (!current()) return;
        result = await api("GET", "/api/consents/" + encodeURIComponent(id));
      }
      if (!current()) return;
    } finally {
      if (result.state === "pending" || !current()) {
        await api("POST", "/api/consents", {action: "cancel", subject_digest: pending.subject_digest});
      }
    }
    if (result.notice) onNotice?.(result.notice);
    if (result.state !== "approved" || !id) throw new Error(result.state === "denied"
      ? result.reason || "Permissão recusada. Nada foi iniciado." : "Confirmação vencida. Confira o cartão e tente novamente.");
    return id;
  }

  async function adopt(ref, name, current, onPending) {
    const path = "/api/setup/accounts/adopt";
    const check = await api("POST", path, {ref, name});
    if (!current()) return;
    if (check.state !== "preview" || check.action !== "inspect_account" || !check.subject_digest)
      throw new Error("Não foi possível preparar a consulta da conta.");
    const permission = await consent({action: check.action, subject_digest: check.subject_digest}, current, onPending);
    if (!current() || !permission) return;
    const preview = await api("POST", path, {ref, name, consent_id: permission});
    if (!current()) return;
    if (preview.state !== "preview" || preview.action !== "adopt_account" || !preview.subject_digest)
      throw new Error("Não foi possível conferir a conta. Atualize a lista e tente novamente.");
    const id = await consent({action: preview.action, subject_digest: preview.subject_digest}, current, onPending);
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

  async function create(name, project_type, start_route, folder_ref) {
    const result = await api("POST", "/api/conversation/projects", {action: "create", name, project_type, start_route,
      ...(folder_ref ? {folder_ref} : {})});
    return {...result, id: result.project_id};
  }

  const codexFirst = (a, b) => Number(b.agent === "codex") - Number(a.agent === "codex");
  const claudeWarning = "Claude por assinatura exige o terminal interativo oficial. Para pedir tarefas no Chat, use Codex.";
  function profileName(label) {
    if (/^Perfil do Studio [a-f0-9]{6}$/i.test(label)) return "Conta do Studio";
    return label === "Perfil padrão" ? "Conta deste computador" : label;
  }

  function accountCard(agent, name, action, work, busy = false) {
    const card = LiaV2.button("");
    card.className += " chat-account-choice";
    card.append(el("strong", names[agent] + " · " + profileName(name)), el("span", busy ? "Conta ocupada" : action));
    card.disabled = busy;
    card.onclick = () => work(card);
    return card;
  }

  function unavailableProfile(agent, name, reason) {
    const line = row(el("strong", profileName(name)));
    if (names[agent]) line.append(el("span", names[agent]));
    line.append(note(reason || "Conta indisponível."));
    return line;
  }

  function unavailableReason(setup, account) {
    if (account.profile_issue) return account.profile_issue;
    if (account.state === "unavailable") return account.reason || "Conta indisponível.";
    if (account.enabled === false) return "Conta desabilitada.";
    const cli = setup.clis.find(item => item.agent === account.agent);
    if (cli?.available === false) return cli.reason || "Aplicativo indisponível.";
  }

  function discovered(setup, select) {
    const taken = new Set(setup.accounts.map(a => a.name.toLowerCase()));
    return [...setup.discoverable_accounts].sort(codexFirst).map(found => {
      const reason = unavailableReason(setup, found);
      if (reason || !found.ref) return unavailableProfile(found.agent, found.label, reason || found.reason);
      const base = profileName(found.label);
      let name = base;
      for (let n = 2; taken.has(name.toLowerCase()); n++) name = base + " (" + n + ")";
      taken.add(name.toLowerCase());
      return accountCard(found.agent, name, "Usar conta existente",
        card => select(found, name, card), found.busy);
    });
  }

  // A mesma adoção por referência também está disponível antes do primeiro projeto.
  function homeAccounts() {
    const panel = el("details", "", "home-accounts");
    const summary = el("summary", "Usar conta existente");
    const status = el("p");
    status.setAttribute("role", "status");
    const options = row();
    const current = () => panel.isConnected && panel.open;
    let busy = false;
    panel.append(summary, status, options);
    panel.ontoggle = async () => {
      if (!current() || busy) return;
      busy = true;
      status.textContent = "Consultando contas…";
      options.replaceChildren();
      try {
        const setup = await api("GET", "/api/setup");
        if (!current()) return;
        const cards = discovered(setup, async (found, name, card) => {
          if (busy || !current()) return;
          busy = true;
          card.disabled = true;
          status.textContent = found.agent === "claude" ? claudeWarning : "Confira a conta na janela do Studio.";
          try {
            await adopt(found.ref, name, current, () => { status.textContent = "Aguardando confirmação do Windows."; });
            if (current()) {
              options.replaceChildren();
              status.textContent = "Conta vinculada. Escolha ou crie um projeto.";
              summary.focus();
            }
          } catch (error) { status.textContent = error.message; }
          finally {
            busy = false;
            card.disabled = false;
            if (current() && card.isConnected && document.activeElement === document.body) card.focus();
          }
        });
        status.textContent = cards.some(card => card.onclick && !card.disabled)
          ? "Escolha uma conta para vincular ao Studio."
          : cards.length ? "Nenhuma conta disponível para vincular." : "Nenhuma outra conta encontrada.";
        options.append(...cards, link("Contas e agentes", window.LiaV2Shell.accountsHref));
      } catch (error) { status.textContent = error.message; }
      finally { busy = false; }
    };
    return panel;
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
    if (input.value && document.activeElement === document.getElementById("view")) input.focus();
    const privacy = el("details");
    privacy.append(el("summary", "Sobre a conversa"),
      note("O Studio salva a conversa no projeto. O agente pode ler o projeto e recebe até duas trocas anteriores desta conta. Evite incluir segredos."));
    root.append(accounts, log, privacy);
    controls.parentElement.append(status);
    let busy = false, prefs, setup;
    const cards = new Map();
    const scroll = document.getElementById("lia-chat-scroll");
    let following = true, lastTop = scroll?.scrollTop;
    scroll?.addEventListener("scroll", () => {
      if (Math.abs(scroll.scrollTop - lastTop) > 1) {
        following = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop <= 4;
      }
      lastTop = scroll.scrollTop;
    });
    const accountLink = () => link("Contas e agentes", window.LiaV2Shell.accountsHref);

    function sync() {
      send.textContent = modes.value === "task" ? "Pedir plano" : "Enviar";
      send.disabled = busy || !modes.value || !input.value.trim();
      modes.disabled = busy || !modes.options.length;
      modes.hidden = !modes.options.length;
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
        if (trigger?.isConnected && current() && document.activeElement === document.body) trigger.focus();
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
      const label = item => setup.accounts.find(a => a.id === item.selection?.account_id && !unavailableReason(setup, a))?.name;
      const usable = item => item.available && item.selection?.agent === "codex" && label(item);
      modes.replaceChildren();
      if (usable(chat)) modes.add(new Option("Conversar · " + label(chat), "chat"));
      const executor = executors.find(usable);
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
        const card = el("div", "", "chat-account");
        card.append(el("h2", "Escolha uma conta para enviar sua mensagem.", "v2-title"), options);
        accounts.append(card);
      } else {
        more.append(options);
        accounts.append(row(el("strong", "Conversa do projeto"), accountLink()), more);
      }
      const choices = el("div", "", "chat-choices");
      options.append(choices);
      const warn = el("p", "", "chat-status");
      warn.setAttribute("role", "status");
      if (chat.selection?.agent === "claude") warn.textContent = claudeWarning;
      function explainClaude() {
        warn.textContent = claudeWarning;
        warn.scrollIntoView({block: "nearest"});
      }
      for (const account of [...setup.accounts].sort(codexFirst)) {
        const option = prefs.options.find(item => item.account_id === account.id);
        const reason = unavailableReason(setup, account);
        if (reason) {
          const line = unavailableProfile(account.agent, account.name, reason);
          if (account.profile_issue) line.append(button("Remover vínculo e localizar novamente", async () => {
            if (!confirm("Remover apenas o vínculo do Studio e procurar os perfis disponíveis?")) return;
            await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/remove", {confirm: true});
            await loadAccounts();
          }));
          choices.append(line);
          continue;
        }
        const choice = (label, work) => choices.append(accountCard(account.agent, account.name, label,
          card => perform(work, card), account.busy || account.activity === "session_in_use"));
        if (option && !option.reason && account.agent === "codex") {
          const pick = {agent: account.agent, account_id: account.id, model: "", effort: ""};
          const roles = {chat: pick};
          if (!prefs.configured.includes("coordinator")) roles.coordinator = pick;
          if (!prefs.configured.includes("executors")) roles.executors = [pick];
          const action = roles.coordinator && roles.executors ? "Conversar, planejar e executar tarefas" :
            roles.coordinator ? "Conversar e planejar tarefas" : roles.executors ?
              "Conversar e executar tarefas" : "Usar na conversa";
          choice(action, async () => {
            await api("PUT", "/api/preferences/roles", {version: 1, revision: prefs.revision, roles});
            await loadAccounts();
            input.focus();
          });
        } else if (option?.reason) {
          choice("Verificar conta · " + option.reason, async () => {
            if (account.agent === "claude") explainClaude();
            await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/status", {confirm: true});
            await loadAccounts();
            input.focus();
          });
        } else if (account.agent === "claude") {
          choice("Como usar Claude", explainClaude);
        } else {
          choice("Ver conta", () => { location.hash = window.LiaV2Shell.accountsHref; });
        }
      }
      choices.append(...discovered(setup, (found, name, card) => perform(async () => {
        if (found.agent === "claude") explainClaude();
        status.textContent = "Confira a conta na janela do Studio.";
        await adopt(found.ref, name, current);
        if (!current()) return;
        await loadAccounts();
        status.textContent = found.agent === "claude" ? claudeWarning : "Conta vinculada. Escolha como usá-la.";
        accounts.querySelector?.(".chat-account-choice:not(:disabled)")?.focus();
      }, card)));
      options.append(warn);
      const logins = row();
      const unavailable = [];
      for (const cli of [...setup.clis].sort(codexFirst)) {
        if (!cli.available) {
          unavailable.push(note(names[cli.agent] + " · " + (cli.reason || "Aplicativo indisponível.")));
          continue;
        }
        logins.append(button("Entrar com " + names[cli.agent], async () => {
          if (cli.agent === "claude") explainClaude();
          const account = await api("POST", "/api/agent-accounts", {agent: cli.agent, name: names[cli.agent]});
          await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/login", {confirm: true});
          status.textContent = "Conclua o login oficial e verifique a conta em Contas e agentes.";
          await loadAccounts();
          input.focus();
        }));
      }
      options.append(logins);
      const manage = el("details");
      manage.append(el("summary", "Mais opções"), ...unavailable,
        row(button("Atualizar contas", loadAccounts), accountLink()));
      options.append(manage, button("Buscar modelos locais", async () => {
        const result = await api("POST", "/api/providers/local-model/probe", {confirm: true});
        for (const model of result.models || []) {
          if (![...modes.options].some(o => o.value === "local:" + model)) {
            modes.add(new Option("Local · " + model, "local:" + model));
          }
        }
        if (result.models?.length) {
          modes.value = "local:" + result.models[0];
          modes.hidden = modes.disabled = false;
          modes.focus();
        } else status.textContent = "Nenhum modelo local encontrado.";
      }));
      if (ready && setup.accounts.length && (!usable(coordinator) || !executor)) {
        more.append(note("Confira a seleção do Principal e de um executor Codex em Contas e agentes."));
      }
      sync();
    }

    async function progress(turn) {
      const latest = () => current() && cards.get(turn.id)?.revision === turn.card;
      while (latest() && active.has(turn.state)) {
        await wait();
        if (!latest()) return;
        try {
          const updated = await api("POST", path, {id: turn.id, action: "refresh"});
          if (!latest()) return;
          if (updated.card !== turn.card) {
            if (!busy) status.textContent = states[updated.state];
            render(updated);
          }
          turn = updated;
        } catch (_) {
          status.textContent = "Não foi possível acompanhar a tarefa. Reabra o Chat para consultar o histórico.";
          return;
        }
      }
    }

    async function submit(body) {
      following = true;
      lastTop = scroll?.scrollTop;
      let turn = await api("POST", path, body);
      if (!current()) return;
      if (body.action === "message" && input.value === body.message) input.value = state.draft = "";
      if (body.action === "retry" && turn.id !== body.id) {
        const previous = cards.get(body.id);
        if (previous) render({...previous.turn, retry_id: turn.id}, false, true);
      }
      render(turn, body.action !== "message");
      if (turn.pending && body.action !== "adjust") {
        status.textContent = "Confirme na janela do Studio.";
        const article = cards.get(turn.id);
        let cancelling, notice, cancel, id;
        function offerCancel() {
          cancel = LiaV2.button("Cancelar tarefa");
          cancel.onclick = () => {
            if (!current() || cancelling) return;
            cancel.disabled = true;
            cancelling = api("POST", path, {action: "cancel", id: turn.id, card: turn.card})
              .then(updated => {
                if (current()) {
                  render(updated, true);
                  status.textContent = states[updated.state];
                }
              })
              .catch(error => { if (current()) status.textContent = error.message; });
          };
          article.heading.append(cancel);
        }
        try {
          id = await consent(turn.pending, current, offerCancel, text => { notice = text; });
        } finally {
          if (cancel) cancel.hidden = true;
          if (cancelling) await cancelling;
          if (notice && current()) article.heading.append(note(notice));
        }
        if (cancelling) return;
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

    function render(turn, focus = false, history = false) {
      let article = cards.get(turn.id);
      if (!article) {
        article = el("article", "", "chat-turn");
        log.append(article);
        cards.set(turn.id, article);
      }
      const title = el("h3", states[turn.state], "v2-title");
      const changed = article.turn?.state !== turn.state;
      article.revision = turn.card;
      article.turn = turn;
      title.tabIndex = -1;
      const card = el("div", "", "v2 v2-card chat-result");
      const {id, plan, executor, principal, card: revision} = turn;
      const action = (label, key, primary) => button(label, () => submit({action: key, id, card: revision}), primary);
      const heading = article.heading = el("div", "", "chat-heading");
      heading.append(title);
      card.append(heading);
      if (turn.state === "proposed" || turn.state === "requested") {
        heading.append(row(action(plan ? "Autorizar e iniciar" : "Confirmar leitura", plan ? "authorize" : "retry", true),
          action("Ajustar", "adjust")));
      }
      if (turn.state === "review") heading.append(row(action("Aceitar entrega", "accept", true)));
      if (turn.run_id && ["queued", "working"].includes(turn.state)) {
        heading.append(row(action("Cancelar tarefa", "cancel")));
      }
      if (["blocked", "cancelled"].includes(turn.state)) {
        const actions = row();
        if (!turn.retry_id && turn.kind !== "local") actions.append(action("Tentar de novo", "retry", true));
        actions.append(button("Rever pedido", () => { input.value = state.draft = turn.message; input.focus(); }));
        heading.append(actions);
        if (turn.reason) card.append(el("p", turn.reason));
        card.append(row(link("Ver histórico", "#/project/" + pid + "/runs"), accountLink()));
      }
      if (turn.state === "completed" && turn.files) {
        const target = turn.application?.branch || turn.target_branch;
        if (turn.application?.state === "applied") {
          heading.append(note("Aplicada ao projeto · " + target));
          card.append(note("Commit " + turn.application.commit));
        } else {
          heading.append(row(action(turn.application ? "Retomar aplicação" : "Aplicar ao projeto", "apply", true)));
          card.append(note(target ? "Branch de destino · " + target : "Confira a branch de destino na confirmação."),
            note("Avanço local, sem publicação. Salve os arquivos no editor antes de continuar."));
        }
      }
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
        card.append(changes);
        if (turn.state === "review") card.append(note("O aceite vale só para a branch da tarefa. A integração ao projeto é uma ação separada."));
      }
      if (turn.state === "proposed") card.append(note("A permissão vale para os próximos pedidos no mesmo escopo, sem créditos extras."));
      if (turn.run_id) {
        const details = el("details");
        details.append(el("summary", "Detalhes técnicos"), note("Execução " + turn.run_id));
        if (turn.branch) details.append(note("Branch " + turn.branch), note("SHA-256 do diff " + turn.diff_sha256));
        card.append(details);
      }
      const restore = document.activeElement !== input && (focus || article.contains(document.activeElement));
      article.replaceChildren(el("p", turn.message, "chat-question"), card);
      if (restore) title.focus({preventScroll: true});
      if (!history && following && changed) {
        const decision = ["proposed", "review", "blocked", "cancelled"].includes(turn.state) || turn.files;
        (decision ? heading : card).scrollIntoView({block: decision ? "start" : "nearest", behavior: "instant"});
        lastTop = scroll?.scrollTop;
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
        render(turn, false, true);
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
  return {mount, open, create, homeAccounts, available, consent, get desktop() { return desktop; }};
})();
