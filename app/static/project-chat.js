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
  function outcome(turn) {
    if (turn.application?.state === "applied") return "Alterações aplicadas. Confira os arquivos na pasta do projeto.";
    if (turn.state === "completed" && turn.files) return "Entrega aceita. Aplique as mudanças para atualizar o projeto.";
    return ({
      proposed: "Plano pronto. Confira os arquivos e autorize ou ajuste o pedido.",
      review: "Entrega pronta. Confira as alterações antes de aceitar.",
      completed: "Resposta pronta. Você pode continuar a conversa.",
      blocked: "Tarefa interrompida. Confira o motivo e reveja o pedido.",
      discarded: "Pedido devolvido ao editor. Ajuste e envie novamente.",
      cancelled: "Tarefa cancelada. Você pode rever ou repetir o pedido.",
      working: "Pedido em andamento. Acompanhe a resposta ou cancele a tarefa.",
      queued: "Pedido na fila. Aguarde ou cancele a tarefa."
    })[turn.state] || states[turn.state];
  }
  const el = (tag, text, className = "") => Object.assign(document.createElement(tag),
    {className, textContent: text || ""});
  const note = text => el("p", text, "v2-description");
  const row = (...nodes) => {
    const box = el("div", "", "chat-actions");
    box.append(...nodes);
    return box;
  };
  const link = (text, href) => Object.assign(el("a", text), {href});

  function copyButton(text, label) {
    const button = LiaV2.button("Copiar");
    button.title = label;
    button.setAttribute("aria-label", label);
    button.setAttribute("aria-live", "polite");
    let version = 0;
    button.onclick = async () => {
      const current = ++version;
      try {
        await navigator.clipboard.writeText(text);
        button.textContent = "Copiado";
      } catch (_) {
        button.textContent = "Selecione o texto e use Ctrl+C";
      }
      setTimeout(() => { if (current === version) button.textContent = "Copiar"; }, 2200);
    };
    return button;
  }

  // Subconjunto sem HTML, imagens, atributos livres ou análise recursiva.
  function inline(parent, text) {
    const tokens = /`([^`]+)`|(?<![\p{L}\p{N}_*])(?:\*\*(?!\s)([^*]+)(?<!\s)\*\*|\*(?!\s)([^*]+)(?<!\s)\*)(?![\p{L}\p{N}_*])|\[([^\]\[]{1,300})\]\((https?:\/\/[^\s()<>\\"]{1,2048})\)/giu;
    let start = 0;
    for (const match of text.matchAll(tokens)) {
      const [raw, code, bold, italic, label, href] = match;
      if (match.index > start) parent.append(el("span", text.slice(start, match.index)));
      if (href) {
        try {
          const url = new URL(href);
          if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) throw Error();
          parent.append(Object.assign(link(label, url.href), {title: url.href, target: "_blank", rel: "noopener noreferrer"}));
        } catch (_) { parent.append(el("span", raw)); }
      } else {
        parent.append(el(code ? "code" : bold ? "strong" : "em", code || bold || italic));
      }
      start = match.index + raw.length;
    }
    if (start < text.length) parent.append(el("span", text.slice(start)));
  }

  function message(text, question = false) {
    text = text.replace(/\r\n?|[\u2028\u2029]/g, "\n");
    const box = el("div", "", "chat-markdown" + (question ? " chat-question" : ""));
    const copy = copyButton(text, question ? "Copiar pedido" : "Copiar resposta");
    if (question) {
      box.append(el("p", text), copy);
      return box;
    }
    if (text.length > 16000 || text.split("\n", 501).length > 500) {
      box.append(el("pre", text.slice(0, 8000)), note("Prévia limitada. Copiar inclui a mensagem inteira."), copy);
      return box;
    }
    const lines = text.split("\n");
    const cells = line => line.trim().replace(/^\||\|$/g, "").split("|").map(s => s.trim());
    const lists = [];
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const trimmed = line.trim();
      if (!trimmed) continue;
      const item = /^([ \t]*)([-+*]|\d+\.)[ \t]+(\S.*)/.exec(line);
      const number = item?.[2].endsWith(".") ? parseInt(item[2], 10) : null;
      // Acima do limite de ol.start e li.value, preserve o marcador como texto.
      if (item && (number === null || number <= 2147483647)) {
        const indent = item[1].replace(/\t/g, "    ").length;
        const tag = number === null ? "ul" : "ol";
        while (lists.length && lists.at(-1).indent > indent) lists.pop();
        if (lists.at(-1)?.indent === indent && lists.at(-1).tag !== tag) lists.pop();
        let list = lists.at(-1);
        if (list?.indent !== indent) {
          const node = el(tag);
          if (tag === "ol") node.start = number;
          (list?.last || box).append(node);
          list = {indent, tag, node};
          lists.push(list);
        }
        const li = el("li");
        if (tag === "ol") li.value = number;
        inline(li, item[3]);
        list.node.append(li);
        list.last = li;
        continue;
      }
      lists.length = 0;
      const fence = /^```\s*([\w.+#-]*)$/.exec(trimmed);
      if (fence) {
        const start = ++i;
        while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) i++;
        const code = lines.slice(start, i).join("\n");
        const pre = el("pre");
        pre.tabIndex = 0;
        pre.setAttribute("aria-label", fence[1] || "Código");
        pre.append(el("code", code));
        box.append(row(el("strong", fence[1] || "Código"), copyButton(code, "Copiar código")), pre);
        continue;
      }
      if (line.includes("|") && lines[i+1]?.includes("|")) {
        const header = cells(line), divider = cells(lines[i+1]);
        if (header.length <= 32 && header.length === divider.length && divider.every(s => /^:?-{3,}:?$/.test(s))) {
          const table = el("table");
          function addRow(tag, values) {
            const tr = el("tr");
            for (const value of values) {
              const cell = el(tag);
              inline(cell, value);
              tr.append(cell);
            }
            table.append(tr);
          }
          addRow("th", header);
          i++;
          while (lines[i+1]?.includes("|") && cells(lines[i+1]).length === header.length)
            addRow("td", cells(lines[++i]));
          box.append(table);
          continue;
        }
      }
      const heading = /^(#{1,6})\s+/.exec(line);
      const block = el(heading ? "h" + heading[1].length : line.startsWith(">") ? "blockquote" : "p");
      inline(block, heading ? line.slice(heading[0].length) : line.replace(/^> ?/, ""));
      box.append(block);
    }
    box.append(copy);
    return box;
  }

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
      if (current() && result.state === "pending") onPending?.(pending.action);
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
      ? (result.reason || "Permissão recusada.") + " Confira os dados e tente novamente se quiser."
      : "Confirmação vencida. Confira o cartão e tente novamente.");
    return id;
  }

  async function adopt(ref, name, current, status) {
    const onPending = step => {
      status.textContent = step === "inspect_account" ? "Confirme a consulta da conta no Windows." :
        "Conta verificada. Confirme o vínculo com o Studio.";
    };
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
            await adopt(found.ref, name, current, status);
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
    const scroll = document.getElementById("lia-chat-scroll");
    const jump = LiaV2.button("Ir para o fim");
    jump.className += " chat-jump";
    jump.hidden = true;
    input.parentElement.prepend(jump);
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
    const summary = el("summary", "Sobre a conversa");
    const sharing = button("", async () => {
      if (!share && !confirm("Permitir que os provedores compartilhem conversas e resultados neste projeto?")) return;
      await setSharing(!share);
    });
    sharing.hidden = true;
    privacy.append(summary,
      note("O Studio guarda o histórico no projeto. O agente pode ler o projeto e recebe o objetivo, resultados e trocas recentes, inclusive de outras contas do mesmo provedor. Evite incluir segredos."),
      sharing);
    const folders = el("details");
    folders.append(el("summary", "Pastas do projeto"),
      note("A pasta do projeto contém seus arquivos. Os dados internos guardam a conversa e as tarefas do Studio."),
      row(...[["Abrir pasta do projeto", "source"], ["Abrir dados internos do Studio", "data"]].map(([label, folder]) =>
        button(label, async () => {
          await api("POST", "/api/conversation/projects", {action: "reveal", project_id: pid, folder});
          status.textContent = "Pasta aberta no Explorador de Arquivos.";
        }))));
    root.append(accounts, folders, log, privacy);
    controls.parentElement.append(status);
    let busy = false, prefs, setup, share;
    const limit = "Escreva uma mensagem de até 2.000 caracteres.";
    function showSharing(value) {
      share = value;
      summary.textContent = "Sobre a conversa · " + (share ? "Histórico compartilhado" : "Históricos separados");
      sharing.textContent = share ? "Separar históricos" : "Compartilhar histórico";
      sharing.hidden = false;
    }
    async function setSharing(value) {
      const body = {action: "context", share: value};
      if (share != null) body.previous = share;
      const result = await api("POST", path, body);
      if (current()) showSharing(result.share);
    }
    const cards = new Map();
    const accountLink = () => link("Contas e agentes", window.LiaV2Shell.accountsHref);

    // Compare com o fim anterior à atualização, mesmo antes de chegar o evento scroll.
    const end = () => Math.max(0, scroll.scrollHeight - scroll.clientHeight);
    let lastEnd = 0;
    const atEnd = () => scroll.scrollTop >= lastEnd - 1;
    function syncJump() {
      lastEnd = end();
      jump.hidden = !cards.size || atEnd();
    }
    function followReply(reply) {
      let target = end();
      if (reply) {
        // Uma resposta maior que a área visível deve parar na primeira linha.
        const offset = reply.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
        target = Math.min(target, scroll.scrollTop + Math.max(0, offset));
      }
      scroll.scrollTop = target;
      syncJump();
    }
    scroll.addEventListener("scroll", syncJump);
    jump.onclick = () => {
      followReply();
      input.focus({preventScroll: true});
    };

    function sync() {
      send.textContent = modes.value === "task" ? "Pedir plano" : "Enviar";
      const tooLong = [...input.value].length > 2000;
      send.disabled = busy || !modes.value || !input.value.trim() || tooLong;
      if (tooLong) status.textContent = limit;
      else if (status.textContent === limit) status.textContent = "";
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
            status.textContent = "Selecionando " + account.name + "…";
            await api("PUT", "/api/preferences/roles", {version: 1, revision: prefs.revision, roles});
            await loadAccounts();
            status.textContent = "Conta selecionada para conversar · " + account.name + ". Escreva sua mensagem.";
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
        await adopt(found.ref, name, current, status);
        if (!current()) return;
        await loadAccounts();
        status.textContent = "Conta vinculada. " + (found.agent === "claude" ? claudeWarning : "Escolha como usá-la.");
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
      let conflicts = 0;
      while (latest() && active.has(turn.state)) {
        await wait();
        if (!latest()) return;
        try {
          const updated = await api("POST", path, {id: turn.id, action: "refresh"});
          if (!latest()) return;
          conflicts = 0;
          if (updated.card !== turn.card) {
            if (!busy) status.textContent = outcome(updated);
            render(updated);
          }
          turn = updated;
        } catch (error) {
          if (!latest()) return;
          if (turn.kind === "local" && error.status === 409 && (!error.code || error.code === "submission_in_progress")) {
            if (++conflicts < 60) continue;
            cards.get(turn.id).label.textContent = "Consulta interrompida";
            status.textContent = "O modelo local ainda não respondeu. Reabra o Chat para consultar o resultado sem reenviar.";
            return;
          }
          status.textContent = "Não foi possível acompanhar a tarefa. Reabra o Chat para consultar o histórico.";
          return;
        }
      }
    }

    function confirmDraft(turn) {
      if (!state.pending || state.pending.id !== turn.id) return;
      state.pending = null;
      if (state.draft !== turn.message) return;
      state.draft = "";
      if (current() && input.value === turn.message) {
        input.value = "";
        sync();
      }
    }

    // Uma nova montagem pode consultar o histórico antes de o POST registrar o pedido.
    if (state.pending?.receive) state.pending.receive = turn => {
      confirmDraft(turn);
      if (!current() || cards.has(turn.id)) return;
      render(turn);
      progress(turn);
    };

    async function submit(body) {
      status.textContent = ({message: "Enviando pedido…", authorize: "Conferindo a autorização…",
        cancel: "Cancelando tarefa…", accept: "Conferindo a entrega…", apply: "Conferindo a pasta do projeto…",
        retry: "Retomando o pedido…", adjust: "Recuperando o pedido…"})[body.action];
      let turn = await api("POST", path, body);
      if (body.action === "message" && state.pending?.id === turn.id) (state.pending.receive || confirmDraft)(turn);
      if (!current()) return;
      if (body.action === "retry" && turn.id !== body.id) {
        const previous = cards.get(body.id);
        if (previous) render({...previous.turn, retry_id: turn.id}, false, true);
      }
      render(turn, body.action !== "message");
      if (turn.pending && body.action !== "adjust") {
        status.textContent = "Confira a operação na janela do Studio. Você pode confirmar ou recusar.";
        const article = cards.get(turn.id);
        let cancelling, notice, cancel, id;
        function offerCancel() {
          cancel = LiaV2.button(["review", "completed"].includes(turn.state) ? "Cancelar confirmação" : "Cancelar tarefa");
          cancel.onclick = () => {
            if (!current() || cancelling) return;
            cancel.disabled = true;
            cancelling = api("POST", path, {action: "cancel", id: turn.id, card: turn.card})
              .then(updated => {
                if (current()) {
                  render(updated, true);
                  status.textContent = updated.state === "cancelled" ? outcome(updated) :
                    "Confirmação cancelada. " + outcome(updated);
                }
              })
              .catch(error => { if (current()) status.textContent = error.message; });
          };
          article.heading.append(cancel);
        }
        try {
          id = await consent(turn.pending, current, offerCancel, text => { notice = text; });
        } catch (error) {
          if (!cancelling) throw error;
        } finally {
          if (cancel) cancel.hidden = true;
          if (cancelling) await cancelling;
          if (notice && current()) article.heading.append(note(notice));
        }
        if (cancelling) return;
        if (!current() || !id) return;
        status.textContent = "Autorização recebida. Concluindo a operação…";
        turn = await api("POST", path, {action: "confirm", id: turn.id,
          subject_digest: turn.pending.subject_digest, consent_id: id});
        if (!current()) return;
        render(turn, true);
      }
      status.textContent = outcome(turn);
      if (turn.state === "discarded") {
        state.draft = input.value = turn.message;
        modes.value = turn.kind;
        input.focus();
      }
      progress(turn);
    }

    function render(turn, focus = false, history = false) {
      const {id, plan, executor, principal} = turn;
      const follow = !history && (!cards.size || atEnd());
      let article = cards.get(id);
      const before = article?.turn || {};
      if (!article) {
        article = el("article", "", "chat-turn");
        article.card = el("div", "", "v2 v2-card chat-result");
        article.heading = el("div", "", "chat-heading");
        article.label = el("h3", "", "v2-title");
        article.label.tabIndex = -1;
        article.buttons = el("div");
        article.info = el("div");
        article.heading.append(article.label, article.buttons);
        article.card.append(article.heading, article.info);
        article.append(message(turn.message, true), article.card);
        log.append(article);
        cards.set(id, article);
      }
      const {card, label, buttons, info} = article;
      article.revision = turn.card;
      article.turn = turn;
      if (before.state !== turn.state) label.textContent = states[turn.state];
      const action = (text, key, primary) => button(text, () =>
        submit({action: key, id, card: article.revision}), primary);
      // A fila e a execução têm os mesmos controles. Preserve inclusive o foco em Cancelar.
      const controls = item => [item.run_id && ["working", "queued"].includes(item.state) ? "running" : item.state,
        item.retry_id, item.application?.state, item.reason].join("/");
      if (controls(turn) !== controls(before)) {
        const restore = buttons.contains(document.activeElement);
        buttons.replaceChildren();
        info.replaceChildren();
        if (turn.state === "proposed" || turn.state === "requested") {
          buttons.append(row(action(plan ? "Autorizar e iniciar" : "Confirmar leitura", plan ? "authorize" : "retry", true),
            action("Ajustar", "adjust")));
        }
        if (turn.state === "review") buttons.append(row(action("Aceitar entrega", "accept", true)));
        if (turn.run_id && ["queued", "working"].includes(turn.state)) {
          buttons.append(row(action("Cancelar tarefa", "cancel")));
        }
        if (["blocked", "cancelled"].includes(turn.state)) {
          const actions = row();
          if (!turn.retry_id && turn.kind !== "local") actions.append(action("Tentar de novo", "retry", true));
          actions.append(button("Rever pedido", () => { input.value = state.draft = turn.message; input.focus(); }));
          buttons.append(actions);
          if (turn.reason) info.append(el("p", turn.reason));
          info.append(row(link("Ver histórico", "#/project/" + pid + "/runs"), accountLink()));
        }
        if (turn.state === "completed" && turn.files) {
          const target = turn.application?.branch || turn.target_branch;
          if (turn.application?.state === "applied") {
            buttons.append(note("Aplicada ao projeto · " + target));
            info.append(note("Commit " + turn.application.commit));
          } else {
            buttons.append(row(action(turn.application ? "Retomar aplicação" : "Aplicar ao projeto", "apply", true)));
            info.append(note(target ? "Branch de destino · " + target : "Confira a branch de destino na confirmação."),
              note("Avanço local, sem publicação. Salve os arquivos no editor antes de continuar."));
          }
        }
        if (turn.state === "review") info.append(note("Aceitar guarda a entrega da tarefa. Depois você decide se quer aplicá-la ao projeto."));
        if (turn.state === "proposed") info.append(note("O Studio reutiliza a permissão enquanto ela for válida e cobrir o pedido."));
        if (restore || (focus && (!document.activeElement || document.activeElement === document.body)))
          label.focus({preventScroll: true});
      }
      if (turn.context && !before.context)
        card.append(note("Contexto: " + turn.context.used + " de " + turn.context.total + " trocas"));
      if (principal && !before.principal) card.append(note([executor ? "Principal" : "Conversa", names[principal.agent],
        principal.name, principal.model].filter(Boolean).join(" · ")));
      if (plan && !before.plan) {
        const fields = el("dl");
        for (const [label, text] of [
          ["Objetivo", plan.objective], ["Acesso", plan.mode === "edit" ? "Editar somente os arquivos abaixo" : "Somente leitura do projeto"],
          ...(plan.paths.length ? [["Arquivos", plan.paths.join("\n")]] : []),
          ["Execução", [names[executor.agent], executor.name, executor.model, executor.effort].filter(Boolean).join(" · ")],
          ["Como verificar", plan.verify]
        ]) fields.append(el("dt", label), el("dd", text));
        card.append(fields, copyButton(JSON.stringify(plan, null, 2), "Copiar plano"));
      }
      if (turn.answer && turn.answer !== before.answer) {
        const reply = message(turn.answer);
        if (article.reply) article.reply.replaceWith(reply);
        else {
          if (plan) card.append(el("strong", "Relato do agente"));
          card.append(reply);
        }
        article.reply = reply;
      }
      if (turn.files && !before.files) {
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
      }
      if (turn.run_id && turn.run_id !== before.run_id) {
        const details = el("details");
        details.append(el("summary", "Detalhes técnicos"), note("Execução " + turn.run_id));
        if (article.details) article.details.replaceWith(details);
        else card.append(details);
        article.details = details;
      }
      if (turn.branch && !before.branch)
        article.details.append(note("Branch " + turn.branch), note("SHA-256 do diff " + turn.diff_sha256));
      if (follow) followReply(turn.answer !== before.answer ? article.reply : null);
      else if (!history) syncJump();
    }

    modes.onchange = () => {
      sync();
      status.textContent = "Seleção atual · " + modes.options[modes.selectedIndex].textContent + ". Escreva seu pedido.";
    };
    input.oninput = () => { state.pending = null; state.draft = input.value; sync(); };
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
      const body = {kind, selection, action: "message", message: input.value, confirm: true};
      const provider = local ? "ollama" : selection.agent;
      const other = [...cards.values()].some(({turn}) => turn.state === "completed" &&
        (turn.kind === "local" ? "ollama" : (turn.executor || turn.principal)?.agent) !== provider);
      if (share == null && other) {
        const allow = confirm("Permitir que os provedores compartilhem conversas e resultados neste projeto? " +
          "A escolha vale para os próximos pedidos. Cancelar mantém os históricos separados.");
        await setSharing(allow);
        if (!current()) return;
      }
      if (local && !confirm("Enviar esta mensagem e o contexto do projeto ao modelo " + selection + "? Pode usar nuvem e gerar custos.")) {
        status.textContent = "Envio cancelado. Você pode editar a mensagem.";
        return;
      }
      const signature = JSON.stringify(body);
      if (state.pending?.signature !== signature) state.pending = {signature, id: crypto.randomUUID().replaceAll("-", "")};
      const pending = state.pending;
      pending.receive = confirmDraft;
      try {
        await submit({...body, id: pending.id});
      } finally {
        delete pending.receive;
      }
    });
    sync();
    try {
      const data = await api("GET", path);
      if (!current()) return;
      showSharing(data.share);
      for (const turn of data.turns) {
        confirmDraft(turn);
        render(turn, false, true);
        progress(turn);
      }
      status.textContent = "";
      if (cards.size) followReply();
      await loadAccounts();
      if (current() && cards.size && atEnd()) followReply();
      if (current() && window.ResizeObserver) {
        const observer = new window.ResizeObserver(entries => {
          if (!current()) return observer.disconnect();
          if (cards.size && atEnd() && entries.some(entry => entry.target === scroll)) followReply();
          else syncJump();
        });
        observer.observe(scroll);
        observer.observe(root);
      }
    } catch (error) {
      if (!current()) return;
      status.textContent = error.message;
      accounts.append(row(button("Tentar novamente", () => renderProject(pid)), accountLink()));
    }
  }
  return {mount, open, create, homeAccounts, available, consent, message, get desktop() { return desktop; }};
})();
