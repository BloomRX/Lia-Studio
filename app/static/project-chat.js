"use strict";

window.LiaConversation = (() => {
  const wait = () => new Promise(resolve => setTimeout(resolve, 1000));
  const names = {codex: "Codex", claude: "Claude Code", ollama: "Modelo local"};
  const states = {
    requested: "Aguardando permissão de leitura", starting: "Preparando", queued: "Na fila",
    working: "Trabalhando", verifying: "Verificando alterações", proposed: "Plano da tarefa",
    review: "Aguardando aceite", completed: "", blocked: "Bloqueada", discarded: "Plano descartado",
    cancelling: "Cancelando", cancelled: "Cancelada"
  };
  const active = new Set(["starting", "queued", "working", "verifying", "cancelling"]);
  // Invisíveis que mudam o que se lê: controles, direção, largura zero. Só a tela os troca
  // por código. Ficam como estão os de emoji composto, os seletores de variação e o fim de linha.
  const invisible = /(?!\t|\n|\r\n)[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}]/gu;
  const reveal = text => String(text).replace(invisible, (char, at, whole) => {
    if (/[\u180B-\u180F\uFE00-\uFE0F\u{E0100}-\u{E01EF}]/u.test(char)) return char;
    const before = whole.slice(Math.max(0, at - 32), at);
    if (char === "\u200D" && /\p{Extended_Pictographic}[\uFE0F\p{Emoji_Modifier}]*$/u.test(before) &&
        /^\p{Extended_Pictographic}/u.test(whole.slice(at + 1, at + 3))) return char;
    if (/[\u{E0020}-\u{E007F}]/u.test(char) && /\u{1F3F4}[\u{E0020}-\u{E007E}]*$/u.test(before)) return char;
    return "⟨U+" + char.codePointAt(0).toString(16).toUpperCase().padStart(4, "0") + "⟩";
  });
  const hides = text => reveal(text) !== String(text);
  const hiddenText = "Atenção: há caracteres invisíveis, mostrados como ⟨U+…⟩. " +
    "Eles podem fazer o texto parecer outra coisa. O arquivo e o botão Copiar mantêm o original.";
  const hiddenNote = () => note(hiddenText);

  const changedLines = turn => [...(turn.stat?.trim().split("\n").at(-1) || "")
    .matchAll(/(\d+) (?:insertions?|deletions?)\(/g)].reduce((total, [, value]) => total + Number(value), 0);
  const binaries = turn => (turn.stat?.match(/\|\s+Bin\b/g) || []).length;
  const bigChange = 2000; // Acima disso as alterações só abrem a pedido.

  function changeSummary(turn) {
    const count = turn.files.length;
    const binary = binaries(turn);
    if (binary && binary === count)
      return count === 1 ? "1 arquivo binário alterado." : count + " arquivos binários alterados.";
    const parts = [count === 1 ? "1 arquivo alterado" : count + " arquivos alterados"];
    if (binary) parts.push(binary === 1 ? "1 binário" : binary + " binários");
    const summary = turn.stat?.trim().split("\n").at(-1) || "";
    if (/^\s*\d+ files? changed\b/.test(summary)) {
      for (const [pattern, one, many] of [
        [/(\d+) insertions?\(\+\)/, "linha adicionada", "linhas adicionadas"],
        [/(\d+) deletions?\(-\)/, "linha removida", "linhas removidas"]
      ]) {
        const value = summary.match(pattern)?.[1];
        if (value && !(binary && value === "0")) parts.push(value + " " + (value === "1" ? one : many));
      }
    }
    return parts.join(", ") + ".";
  }

  function outcome(turn) {
    if (turn.state === "cancelled" && turn.files) return turn.reason;
    if (turn.application?.state === "applied") return "Alterações aplicadas. Confira os arquivos na pasta do projeto.";
    if (turn.state === "completed" && turn.files) return "Entrega aceita. Aplique as mudanças para atualizar o projeto.";
    return ({
      proposed: "Plano pronto. Confira os arquivos e autorize ou ajuste o pedido.",
      review: "Entrega pronta. Confira as alterações antes de aceitar.",
      completed: "",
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

  document.addEventListener?.("keydown", event => {
    if (event.defaultPrevented || event.isComposing || !event.altKey || event.ctrlKey || event.metaKey ||
        event.shiftKey || event.key.toLowerCase() !== "m" || document.querySelector("dialog[open]")) return;
    const field = document.getElementById("lia-chat-prompt");
    if (!field) return;
    event.preventDefault();
    field.focus();
  });

  function copyButton(text, label) {
    const button = LiaV2.iconButton("copy", label);
    button.className += " chat-copy-button";
    button.tabIndex = -1;
    button.setAttribute("aria-keyshortcuts", "ArrowUp ArrowDown");
    button.title = label + " · ↑ e ↓ para percorrer as cópias";
    button.onkeydown = event => {
      if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      const group = [...document.querySelectorAll(".chat-copy-button")];
      const index = group.indexOf(button);
      if (index < 0) return;
      event.preventDefault();
      const next = event.key === "Home" ? group[0] : event.key === "End" ? group.at(-1) :
        group[(index + (event.key === "ArrowUp" ? -1 : 1) + group.length) % group.length];
      for (const item of group) item.tabIndex = item === next ? 0 : -1;
      next.focus();
    };
    const feedback = el("span", "", "chat-feedback");
    feedback.setAttribute("role", "status");
    button.append(feedback);
    let version = 0;
    button.oncontextmenu = event => {
      event.preventDefault();
      button.click();
    };
    button.onclick = async () => {
      const current = ++version;
      feedback.textContent = "";
      let result;
      try {
        await navigator.clipboard.writeText(text);
        result = "Copiado";
      } catch (_) {
        result = "Selecione o texto e use Ctrl+C";
      }
      if (current !== version) return;
      feedback.textContent = result;
      setTimeout(() => { if (current === version) feedback.textContent = ""; }, 2200);
    };
    return button;
  }

  // Subconjunto sem HTML, imagens, atributos livres ou análise recursiva.
  function inline(parent, text) {
    const tokens = /`([^`]+)`|(?<![\p{L}\p{N}_*])(?:\*\*(?!\s)([^*]+)(?<!\s)\*\*|\*(?!\s)([^*]+)(?<!\s)\*)(?![\p{L}\p{N}_*])|\[([^\]\[]{1,300})\]\((https?:\/\/[^\s()<>\\"]{1,2048})\)/giu;
    let start = 0;
    const shown = (tag, value) => el(tag, reveal(value));
    for (const match of text.matchAll(tokens)) {
      const [raw, code, bold, italic, label, href] = match;
      if (match.index > start) parent.append(shown("span", text.slice(start, match.index)));
      if (href) {
        try {
          const url = new URL(href);
          if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) throw Error();
          parent.append(Object.assign(link(reveal(label), url.href), {title: url.href, target: "_blank", rel: "noopener noreferrer"}));
        } catch (_) { parent.append(shown("span", raw)); }
      } else {
        parent.append(shown(code ? "code" : bold ? "strong" : "em", code || bold || italic));
      }
      start = match.index + raw.length;
    }
    if (start < text.length) parent.append(shown("span", text.slice(start)));
  }

  function message(text, question = false, first = false) {
    text = text.replace(/\r\n?|[\u2028\u2029]/g, "\n");
    const box = el("div", "", "chat-markdown" + (question ? " chat-question" : ""));
    const copy = copyButton(text, question ? "Copiar pedido" : "Copiar resposta");
    if (first) copy.tabIndex = 0;
    if (hides(text)) box.append(hiddenNote());
    if (question) {
      box.append(el("p", reveal(text)), copy);
      return box;
    }
    if (text.length > 16000 || text.split("\n", 501).length > 500) {
      box.append(el("pre", reveal(text.slice(0, 8000))), note("Prévia limitada. Copiar inclui a mensagem inteira."), copy);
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
        pre.append(el("code", reveal(code)));
        const header = row(el("strong", fence[1] || "Código"), copyButton(code, "Copiar código"));
        header.className += " chat-code-header";
        box.append(header, pre);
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

  async function consent(pending, current, onPending, onNotice, signal) {
    let cancellation, result, id;
    const cancel = () => {
      cancellation ??= api("POST", "/api/consents", {action: "cancel", subject_digest: pending.subject_digest});
      cancellation.catch(() => {});
    };
    signal?.addEventListener("abort", cancel, {once: true});
    try {
      if (!current() || signal?.aborted) return;
      result = await api("POST", "/api/consents", pending);
      id = result.id;
      if (current() && result.state === "pending") onPending?.(pending.action);
      while (current() && result.state === "pending") {
        await wait();
        if (!current()) return;
        result = await api("GET", "/api/consents/" + encodeURIComponent(id));
      }
      if (!current()) return;
    } finally {
      signal?.removeEventListener("abort", cancel);
      if (!result || result.state === "pending" || !current() || signal?.aborted) {
        cancel();
        await cancellation;
      }
    }
    if (result.notice) onNotice?.(result.notice);
    if (result.state !== "approved" || !id) throw new Error(result.state === "denied"
      ? (result.reason || "Permissão recusada.") + " Confira os dados e tente novamente se quiser."
      : "Confirmação vencida. Confira o cartão e tente novamente.");
    return id;
  }

  async function createAccount(agent, name, current, status, signal, onCommit) {
    const path = "/api/setup/accounts/create";
    const preview = await api("POST", path, {agent, name});
    if (!current()) return;
    if (preview.state !== "preview" || preview.action !== "create_account" || !preview.subject_digest)
      throw Error("Não foi possível preparar a confirmação.");
    status.textContent = "Confirme a criação do perfil no Windows.";
    const id = await consent({action: preview.action, subject_digest: preview.subject_digest}, current, null, null, signal);
    if (!current() || !id) return;
    onCommit?.();
    const account = await api("POST", path, {agent, name, consent_id: id});
    if (!account.id) throw Error("Confira se o perfil aparece em Contas e agentes.");
    return account;
  }

  async function adopt(ref, name, current, status, signal, onCommit) {
    const onPending = step => {
      status.textContent = step === "inspect_account" ? "Confirme a consulta da conta no Windows." :
        "Conta verificada. Confirme o vínculo com o Studio.";
    };
    const path = "/api/setup/accounts/adopt";
    const check = await api("POST", path, {ref, name});
    if (check.state !== "preview" || check.action !== "inspect_account" || !check.subject_digest)
      throw new Error("Não foi possível preparar a consulta da conta.");
    const permission = await consent({action: check.action, subject_digest: check.subject_digest}, current, onPending, null, signal);
    if (!current() || !permission) return;
    const preview = await api("POST", path, {ref, name, consent_id: permission});
    if (preview.state !== "preview" || preview.action !== "adopt_account" || !preview.subject_digest)
      throw new Error("Não foi possível conferir a conta. Atualize a lista e tente novamente.");
    const id = await consent({action: preview.action, subject_digest: preview.subject_digest}, current, onPending, null, signal);
    if (!current() || !id) return;
    onCommit?.();
    const account = await api("POST", path, {ref, name, consent_id: id});
    if (!account.id) throw new Error("A conta mudou. Confira a lista e tente novamente.");
    return account;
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
    const announcement = el("span", "", "chat-announcement");
    announcement.setAttribute("role", "status");
    const log = el("div", "", "chat-turns");
    const clock = new Intl.DateTimeFormat("pt-BR", {hour: "2-digit", minute: "2-digit"});
    log.setAttribute("role", "log");
    log.setAttribute("aria-label", "Mensagens e tarefas do projeto");
    const more = document.getElementById("lia-chat-more");
    const choose = LiaV2.button("Conta · Modelo · Esforço");
    choose.className += " chat-choice";
    const picker = el("div", "", "v2 chat-popover chat-picker");
    picker.popover = "auto";
    picker.setAttribute("role", "group");
    picker.setAttribute("aria-label", "Conta, modelo e esforço desta conversa");
    choose.popoverTargetElement = picker;
    const chat = LiaV2.button("Conversar");
    const task = LiaV2.button("Pedir tarefa");
    const modes = row(chat, task);
    modes.className = "chat-modes";
    modes.setAttribute("role", "group");
    modes.setAttribute("aria-label", "O que fazer com a mensagem");
    const connect = LiaV2.button("Vincular conta", {primary: true});
    connect.popoverTargetElement = more;
    const empty = note("Vincule uma conta para conversar.");
    const taskAccount = link("", window.LiaV2Shell.accountsHref);
    taskAccount.className = "chat-choice";
    chat.title = "Conversar sem editar o projeto";
    const tip = el("span", "", "chat-status chat-tip");
    tip.id = "lia-chat-tip";
    for (const control of [input, chat, task, choose, send]) {
      const show = () => { tip.textContent = control.title; };
      const hide = () => { tip.textContent = ""; };
      control.addEventListener("focus", show);
      control.addEventListener("blur", hide);
      control.addEventListener("keydown", event => { if (event.key === "Escape") hide(); });
    }
    const controls = row(modes, choose, taskAccount, empty, connect, send);
    controls.className = "chat-controls";
    input.parentElement.append(controls, picker);
    send.className = "v2 v2-button v2-primary";
    let mode = "chat", choice, suspended, principal, coordinator, localModel, canTask = false, catalog = [];
    let pendingCancel;
    const efforts = {minimal: "Mínimo", low: "Baixo", medium: "Médio", high: "Alto", xhigh: "Muito alto", max: "Máximo"};
    const effortName = value => Object.hasOwn(efforts, value) ? efforts[value] : value || "Padrão";
    function summaryFor(selection) {
      if (!selection) return "Conta · Modelo · Esforço";
      const account = setup.accounts.find(a => a.id === selection.account_id);
      return [account?.name, selection.model || "Modelo padrão",
        selection.effort ? effortName(selection.effort) : "Esforço padrão"].join(" · ");
    }
    chat.onclick = () => { mode = "chat"; sync(); };
    task.onclick = () => { mode = "task"; sync(); };
    input.value = state.draft;
    input.focus({preventScroll: true});
    const privacy = el("details");
    const summary = el("summary", "Sobre a conversa");
    const sharing = button("", async () => {
      if (!share && !await confirmSharing()) return;
      if (!current()) return;
      await setSharing(!share);
    });
    sharing.hidden = true;
    privacy.append(summary,
      note("O Studio guarda o histórico no projeto. O agente pode ler o projeto e recebe o objetivo, resultados e trocas recentes, inclusive de outras contas do mesmo provedor. Evite incluir segredos."),
      sharing);
    const openFolder = (label, folder) => button(label, async () => {
      await api("POST", "/api/conversation/projects", {action: "reveal", project_id: pid, folder});
      status.textContent = "Pasta aberta no Explorador de Arquivos.";
    });
    const folders = el("details");
    folders.append(el("summary", "Pastas do projeto"),
      note("A pasta do projeto contém seus arquivos. Os dados internos guardam a conversa e as tarefas do Studio."),
      row(openFolder("Abrir pasta do projeto", "source"), openFolder("Abrir dados internos do Studio", "data")));
    const chatOptions = document.getElementById("lia-chat-options");
    const projectOptions = document.getElementById("lia-chat-project-options") || chatOptions;
    const conversationOptions = document.getElementById("lia-chat-conversation-options") || chatOptions;
    chatOptions.append(accounts);
    projectOptions.append(folders);
    conversationOptions.append(privacy);
    const start = el("p", "", "chat-start");
    start.hidden = true;
    const examples = row();
    examples.className += " chat-examples";
    const guide = note("Conversar só lê o projeto. Pedir tarefa permite editar uma cópia após autorização.");
    examples.hidden = guide.hidden = true;
    for (const text of ["Explique como este projeto funciona.", "Como posso testar as mudanças?"]) {
      const example = LiaV2.button(text);
      example.onclick = () => {
        if (input.value || state.pending || busy) return;
        input.value = text;
        input.oninput();
        input.focus();
      };
      examples.append(example);
    }
    root.append(start, guide, examples, log);
    const issue = el("p", "", "chat-status");
    issue.id = "lia-chat-choice-issue";
    issue.setAttribute("role", "alert");
    const resetChoice = button("Usar a conta padrão", () => saveChoice(null));
    const warning = row(issue, resetChoice);
    warning.hidden = true;
    controls.parentElement.append(warning, status, tip, announcement);
    let busy = false, prefs, setup, share, delay = 5000, waiting = false;
    const isReady = () => !!(choice || principal || localModel || canTask || catalog.length || pendingCancel || running());
    // Motivo que o servidor já devolve para uma conta vinculada que não pode responder agora.
    function blockedReason() {
      const linked = setup?.accounts.filter(account => account.agent === "codex") || [];
      if (!prefs || !linked.length || isReady()) return null;
      if (prefs.pressure) return prefs.roles.chat.reason || "Recursos insuficientes ou sem medição.";
      for (const account of linked) {
        const reason = unavailableReason(setup, account) ||
          prefs.options.find(option => option.account_id === account.id)?.reason ||
          (account.busy || account.activity === "session_in_use" ? "Conta em uso." : "");
        if (reason) return reason;
      }
      return "A conta vinculada não está disponível agora.";
    }
    // Relê sozinha, com intervalo que dobra até um minuto. Para quando a conta volta ou a tela sai.
    function recheck() {
      if (waiting || !current()) return;
      if (!blockedReason()) { delay = 5000; return; }
      waiting = true;
      setTimeout(async () => {
        waiting = false;
        if (!current()) return;
        if (!busy && !isReady() && !more.matches?.(":popover-open")) {
          try {
            await loadAccounts();
          } catch (_) { /* A próxima leitura tenta de novo. */ }
        }
        recheck();
      }, delay);
      delay = Math.min(delay * 2, 60000);
    }
    const limit = "Escreva uma mensagem de até 2.000 caracteres.";
    const confirmSharing = () => LiaV2.confirm("Compartilhar histórico?", "Compartilhar",
      "Permitir que os provedores compartilhem conversas e resultados neste projeto? " +
      "A escolha vale para os próximos pedidos. Cancelar mantém os históricos separados.");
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
    function followReply(reply, article) {
      let target = end();
      if (article && ["proposed", "review"].includes(article.turn.state)) {
        // Mantenha o pedido junto da decisão quando couber. Se o pedido
        // for longo, priorize o título e as ações, mesmo após redimensionar.
        const start = article.getBoundingClientRect().top;
        const heading = article.heading.getBoundingClientRect();
        const top = heading.bottom - start <= scroll.clientHeight ? start : heading.top;
        target = Math.min(target, Math.floor(scroll.scrollTop + top - scroll.getBoundingClientRect().top));
      } else if (reply) {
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

    const cancellable = new Map();
    const running = () => Array.from(cancellable.values()).at(-1);

    function sync() {
      const stop = pendingCancel || running();
      const isTask = mode === "task";
      const ready = isReady();
      const reason = blockedReason();
      start.hidden = !prefs || cards.size > 0;
      guide.hidden = start.hidden;
      examples.hidden = start.hidden || !ready || !!input.value || !!state.pending || busy;
      if (!start.hidden) {
        if (reason) start.textContent = "Sua conta está vinculada, mas não pode responder agora. Veja o motivo abaixo.";
        else if (!ready) start.textContent = "Para começar, escolha Vincular conta abaixo.";
        else if (isTask) start.textContent = "Descreva a tarefa e escolha Enviar. Você poderá conferir o plano antes de autorizar.";
        else if (!principal && !localModel) start.textContent = canTask && !catalog.length
          ? "Escolha Pedir tarefa para solicitar um plano." : "Escolha uma conta abaixo para conversar.";
        else start.textContent = input.value.trim()
          ? "Revise a mensagem abaixo e escolha Enviar para começar."
          : "Escreva o que quer fazer neste projeto e escolha Enviar.";
      }
      const tooLong = [...input.value].length > 2000;
      send.textContent = pendingCancel?.textContent || (stop ? "Cancelar tarefa" : "Enviar");
      send.title = stop ? send.textContent + " “" + [...stop.turn.message].slice(0, 60).join("") + "”" :
        "Enviar com Enter ou Ctrl+Enter · Shift+Enter para uma nova linha";
      send.setAttribute("aria-label", stop ? send.title : "Enviar");
      send.setAttribute("aria-keyshortcuts", stop ? "" : "Enter Control+Enter Meta+Enter");
      send.disabled = stop ? (pendingCancel ? pendingCancel.disabled : busy) : busy || !input.value.trim() || tooLong ||
        (isTask ? !canTask : !principal && !localModel);
      if (tooLong) status.textContent = limit;
      else if (status.textContent === limit) status.textContent = "";
      modes.hidden = send.hidden = !ready;
      choose.hidden = !ready || isTask;
      taskAccount.hidden = !ready || !isTask;
      if (isTask) taskAccount.textContent = "Coordenador · " + summaryFor(coordinator) + " · Mudar em Contas e agentes";
      empty.hidden = connect.hidden = ready || !prefs;
      empty.textContent = reason ? reason + (prefs?.pressure || reason === "Conta em uso." ? " O Studio confere de novo sozinho." : " Abra Ver contas e verifique a conta.") : "Vincule uma conta para conversar.";
      connect.textContent = reason ? "Ver contas" : "Vincular conta";
      chat.disabled = busy;
      task.disabled = busy || !canTask;
      task.title = canTask ? "Pedir um plano antes de autorizar a tarefa" : "Configure o coordenador e um executor em Contas e agentes";
      chat.setAttribute("aria-pressed", String(!isTask));
      task.setAttribute("aria-pressed", String(isTask));
      warning.hidden = isTask || !!localModel || !choice || !!principal;
      choose.setAttribute("aria-describedby", warning.hidden ? "" : issue.id);
      resetChoice.disabled = busy;
      choose.disabled = busy || isTask;
      const accountLabel = summaryFor(isTask ? coordinator : principal);
      choose.textContent = !isTask && localModel ? "Local · " + localModel + (state.localModel ? " (até fechar)" : "") :
        !isTask && !choice && principal ? "Conta padrão · " + accountLabel : accountLabel;
      choose.title = isTask ? "Coordenador definido em Contas e agentes" : "Conta · Modelo · Esforço desta conversa";
      choose.setAttribute("aria-label", choose.title + ": " + choose.textContent);
    }

    async function saveChoice(selection) {
      const saved = await api("POST", path, {action: "selection", selection, previous: choice ?? null});
      if (!current()) return;
      choice = saved.selection;
      suspended = false;
      principal = choice || defaultPrincipal();
      state.localModel = null;
      localModel = defaultLocal();
      picker.hidePopover();
      input.focus();
    }

    function buildPicker() {
      const account = el("select", "", "v2 v2-control");
      account.autofocus = true;
      const model = el("select", "", "v2 v2-control");
      const effort = el("select", "", "v2 v2-control");
      const error = el("p", "", "chat-status");
      error.setAttribute("role", "alert");
      const field = (label, select) => {
        const box = el("label", label, "v2 v2-field");
        box.append(select);
        return box;
      };
      const apply = button("Usar nesta conversa", async () => {
        const selection = account.value ? {agent: "codex", account_id: account.value,
          model: model.value, effort: effort.value} : null;
        try {
          await saveChoice(selection);
        } catch (failure) {
          error.textContent = failure.message;
        }
      }, true);
      account.add(new Option("Conta padrão", ""));
      for (const item of catalog) account.add(new Option(item.name, item.account_id));
      const selected = () => catalog.find(item => item.account_id === account.value);
      function listEfforts(value) {
        effort.replaceChildren();
        effort.add(new Option("Padrão", ""));
        const levels = selected()?.models[model.value] || [];
        error.textContent = "";
        for (const level of levels) effort.add(new Option(effortName(level), level));
        effort.disabled = !levels.length;
        if (levels.includes(value)) effort.value = value;
      }
      function listModels(selection) {
        const item = selected();
        model.replaceChildren();
        model.add(new Option("Modelo padrão", ""));
        for (const key of Object.keys(item?.models || {})) model.add(new Option(key, key));
        if (item && selection?.model && Object.hasOwn(item.models, selection.model)) model.value = selection.model;
        model.disabled = !item;
        listEfforts(selection?.effort);
        apply.disabled = !item && !choice && !defaultPrincipal() && !localModel;
      }
      account.onchange = () => listModels();
      model.onchange = () => listEfforts();
      function reset() {
        account.value = choice && principal ? choice.account_id : "";
        listModels(choice);
      }
      picker.onbeforetoggle = event => { if (event.newState === "open") reset(); };
      picker.onkeydown = event => {
        if (event.key === "Escape") {
          event.preventDefault();
          picker.hidePopover();
          choose.focus();
        }
      };
      reset();
      picker.replaceChildren(field("Conta", account), field("Modelo", model), field("Esforço", effort),
        note("Somente leitura neste projeto. As tarefas usam os papéis configurados."), error, apply);
    }

    function defaultLocal() {
      const role = prefs.roles.chat.selection;
      return !choice && role?.agent === "ollama" ? role.model : null;
    }
    function defaultPrincipal() {
      const item = prefs.roles.chat;
      return usable(item) ? item.selection : null;
    }
    function usable(item) {
      return item.available && item.selection?.agent === "codex" && setup.accounts.some(a =>
        a.id === item.selection.account_id && !unavailableReason(setup, a) && !a.busy && a.activity !== "session_in_use");
    }

    async function perform(work, trigger) {
      if (busy || !current()) return;
      const origin = trigger || document.activeElement;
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
        if (origin?.isConnected && current() && document.activeElement === document.body) origin.focus({preventScroll: true});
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
      coordinator = prefs.roles.coordinator.selection;
      canTask = usable(prefs.roles.coordinator) && prefs.roles.executors.some(usable);
      catalog = prefs.pressure ? [] : prefs.options.flatMap(item => {
        const account = setup.accounts.find(a => a.id === item.account_id && a.agent === "codex");
        if (!account || item.agent !== "codex" || item.reason || account.busy ||
            account.activity === "session_in_use" || unavailableReason(setup, account)) return [];
        return [{...item, name: account.name}];
      });
      const saved = catalog.find(item => item.account_id === choice?.account_id);
      const valid = saved && (!choice.model || Object.hasOwn(saved.models, choice.model) &&
        (!choice.effort || saved.models[choice.model].includes(choice.effort)));
      const chatRole = prefs.roles.chat.selection;
      if (choice && !valid) {
        const account = setup.accounts.find(a => a.id === choice.account_id);
        const option = prefs.options.find(a => a.account_id === choice.account_id);
        issue.textContent = !account ? "A conta escolhida foi removida." :
          unavailableReason(setup, account) || option?.reason ||
          (account.busy || account.activity === "session_in_use" ? "A conta escolhida está ocupada." :
            prefs.pressure ? "Recursos insuficientes para usar a conta." : "Modelo ou esforço indisponível.");
        if (!suspended) {
          suspended = true;
          try {
            await api("POST", path, {action: "suspend_selection", previous: choice});
          } catch (error) {
            issue.textContent += " Não foi possível salvar a suspensão. " + error.message;
          }
          if (!current()) return;
        }
      } else if (suspended) {
        issue.textContent = "A conta voltou a ficar disponível. Escolha-a novamente para usá-la.";
      }
      principal = !choice ? defaultPrincipal() : suspended ? null : choice;
      localModel = state.localModel || defaultLocal();
      buildPicker();
      const options = el("div", "", "chat-options");
      accounts.replaceChildren(options);
      const choices = el("div", "", "chat-choices");
      const globalChoices = el("div", "", "chat-choices");
      options.append(choices);
      const warn = el("p", "", "chat-status");
      warn.setAttribute("role", "status");
      if (chatRole?.agent === "claude") warn.textContent = claudeWarning;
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
            if (!await LiaV2.confirm("Remover vínculo?", "Remover e procurar",
              "Remover apenas o vínculo do Studio e procurar os perfis disponíveis?") || !current()) return;
            await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/remove", {confirm: true});
            await loadAccounts();
          }));
          choices.append(line);
          continue;
        }
        const cardFor = (label, work, target = choices) => target.append(accountCard(account.agent, account.name, label,
          card => perform(work, card), account.busy || account.activity === "session_in_use"));
        if (option && !option.reason && account.agent === "codex") {
          const pick = {agent: account.agent, account_id: account.id, model: "", effort: ""};
          const roles = {chat: pick};
          if (!prefs.configured.includes("coordinator")) roles.coordinator = pick;
          if (!prefs.configured.includes("executors")) roles.executors = [pick];
          const action = roles.coordinator && roles.executors ? "Conversar, planejar e executar tarefas" :
            roles.coordinator ? "Conversar e planejar tarefas" : roles.executors ?
              "Conversar e executar tarefas" : "Usar como conta padrão";
          cardFor(action, async () => {
            status.textContent = "Selecionando " + account.name + "…";
            const body = {version: 1, revision: prefs.revision, roles};
            const url = "/api/preferences/roles";
            const preview = await api("PUT", url, body);
            if (preview.state === "preview") {
              if (preview.action !== "role_preferences" || !preview.subject_digest) throw Error("Prévia inválida.");
              const id = await consent({action: preview.action, subject_digest: preview.subject_digest}, current,
                () => { status.textContent = "Confira os papéis no Windows."; });
              if (!current() || !id) return;
              const saved = await api("PUT", url, {...body, consent_id: id});
              if (saved.state === "preview") throw Error("Confira os papéis e tente novamente.");
            }
            if (!current()) return;
            await loadAccounts();
            if (!current()) return;
            const active = localModel ? "Modelo local · " + localModel :
              principal ? summaryFor(principal) : "Escolha uma conta disponível";
            status.textContent = "Conta padrão · " + summaryFor(prefs.roles.chat.selection) +
              ". Nesta conversa · " + active + ".";
            more.hidePopover();
            input.focus();
          }, globalChoices);
        } else if (option?.reason) {
          cardFor("Verificar conta · " + option.reason, async () => {
            if (account.agent === "claude") explainClaude();
            await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/status", {confirm: true});
            await loadAccounts();
            input.focus();
          });
        } else if (account.agent === "claude") {
          cardFor("Como usar Claude", explainClaude);
        } else {
          cardFor("Ver conta", () => { location.hash = window.LiaV2Shell.accountsHref; });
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
          let name = names[cli.agent];
          for (let i = 2; setup.accounts.some(a => a.name.toLowerCase() === name.toLowerCase()); i++)
            name = names[cli.agent] + " " + i;
          const account = await createAccount(cli.agent, name, current, status);
          if (!current() || !account) return;
          try {
            await api("POST", "/api/agent-accounts/" + encodeURIComponent(account.id) + "/login", {confirm: true});
            status.textContent = "Conclua o login oficial e verifique a conta em Contas e agentes.";
          } catch {
            status.textContent = "Perfil cadastrado. Para entrar, use Conectar em Contas e agentes.";
          }
          await loadAccounts();
          input.focus();
        }));
      }
      options.append(logins);
      const manage = el("details");
      manage.append(el("summary", "Mais opções"), ...unavailable,
        row(button("Atualizar contas", loadAccounts), accountLink()));
      if (globalChoices.children.length) {
        const global = el("details");
        global.append(el("summary", "Configurar papéis em todos os projetos"),
          note("Essas ações alteram os papéis globais. Para escolher só nesta conversa, use o seletor junto à mensagem."),
          globalChoices);
        manage.append(global);
      }
      const localOptions = row();
      options.append(button("Buscar modelos locais", async () => {
        const result = await api("POST", "/api/providers/local-model/probe", {confirm: true});
        if (!result.models?.length) {
          status.textContent = "Nenhum modelo local encontrado.";
          return;
        }
        const models = el("select", "", "v2 v2-control");
        models.setAttribute("aria-label", "Modelo local");
        for (const model of result.models) models.add(new Option(model, model));
        const use = button("Usar modelo local", () => {
          localModel = state.localModel = models.value;
          mode = "chat";
          more.hidePopover();
          input.focus();
        });
        localOptions.replaceChildren(models, use);
        models.focus();
      }), localOptions, manage);
      if (!canTask && setup.accounts.length) options.append(note("Confira a seleção do coordenador e de um executor Codex em Contas e agentes."));
      sync();
    }

    function showProgress(article) {
      const turn = article.turn;
      const working = turn.state === "working";
      article.progress.hidden = !working;
      if (!working) return;
      const step = turn.kind !== "task" ? "Respondendo" : turn.plan ? "Executando o plano" : "Preparando o plano";
      const seconds = Math.floor((Date.now() - Date.parse(turn.created_at)) / 1000);
      const elapsed = seconds >= 0 ? " · " + Math.floor(seconds / 60) + " min " +
        String(seconds % 60).padStart(2, "0") + " s desde o pedido" : "";
      article.progress.textContent = step + elapsed;
    }

    async function progress(turn) {
      const latest = () => current() && cards.get(turn.id)?.revision === turn.card;
      let conflicts = 0;
      while (latest() && active.has(turn.state)) {
        await wait();
        if (!latest()) return;
        showProgress(cards.get(turn.id));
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

    async function replaceDraft(turn, adjust = false) {
      const draft = input.value;
      if (draft && draft !== turn.message && !await LiaV2.confirm("Substituir o rascunho?", "Substituir",
        "O pedido anterior vai substituir o texto que você está escrevendo.")) return;
      if (!current() || input.value !== draft) return;
      if (adjust) {
        const result = await submit({action: "adjust", id: turn.id, card: turn.card});
        if (!current() || result?.state !== "discarded" || input.value !== draft) return;
      }
      state.pending = null;
      state.draft = input.value = turn.message;
      mode = turn.kind === "task" ? "task" : "chat";
      input.focus();
    }

    async function submit(body) {
      announcement.textContent = "";
      status.textContent = ({message: "Enviando pedido…", authorize: "Conferindo a autorização…",
        reject: "Conferindo a recusa…", cancel: "Cancelando tarefa…", accept: "Conferindo a entrega…", apply: "Conferindo a pasta do projeto…",
        retry: "Retomando o pedido…", adjust: "Recuperando o pedido…"})[body.action];
      let turn;
      try {
        turn = await api("POST", path, body);
      } catch (error) {
        if (body.action === "cancel") throw Error("Não foi possível cancelar. " + error.message);
        throw error;
      }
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
            sync();
            cancelling = api("POST", path, {action: "cancel", id: turn.id, card: turn.card})
              .then(updated => {
                if (current()) {
                  render(updated, true);
                  status.textContent = updated.state === "cancelled" ? outcome(updated) :
                    "Confirmação cancelada. " + outcome(updated);
                }
              })
              .catch(error => {
                if (pendingCancel === cancel) cancelling = null;
                cancel.disabled = false;
                if (current()) {
                  sync();
                  status.textContent = "Não foi possível cancelar. " + error.message;
                }
              });
          };
          article.heading.append(cancel);
          cancel.turn = turn;
          pendingCancel = cancel;
          sync();
        }
        try {
          id = await consent(turn.pending, current, offerCancel, text => { notice = text; });
        } catch (error) {
          if (!cancelling) throw error;
        } finally {
          if (cancel) cancel.remove();
          pendingCancel = null;
          if (cancelling) await cancelling;
          if (notice && current()) article.heading.append(note(notice));
        }
        if (cancelling) return;
        if (!current() || !id) return;
        status.textContent = "Autorização recebida. Concluindo a operação…";
        turn = await api("POST", path, {action: body.action === "reject" ? "confirm_reject" : "confirm", id: turn.id,
          subject_digest: turn.pending.subject_digest, consent_id: id});
        if (!current()) return;
        render(turn, body.action !== "message");
      }
      if (body.action === "accept" && turn.state === "completed" && turn.files)
        cards.get(turn.id).heading.scrollIntoView({block: "nearest"});
      status.textContent = outcome(turn);
      if (body.action === "accept" && turn.state === "cancelled" && turn.files)
        status.textContent = "Esta entrega já tinha sido recusada. Nada foi aplicado ao projeto.";
      if (body.action === "reject" && turn.state === "completed")
        status.textContent = "Esta entrega já tinha sido aceita. Nada foi recusado.";
      progress(turn);
      return turn;
    }

    function render(turn, focus = false, history = false) {
      const {id, plan, executor} = turn;
      const follow = !history && (!cards.size || atEnd());
      let article = cards.get(id);
      const before = article?.turn || {};
      if (!article) {
        article = el("article", "", "chat-turn");
        article.card = el("div", "", "chat-result");
        article.heading = el("div", "", "chat-heading");
        article.label = el("h3", "", "v2-title");
        article.label.tabIndex = -1;
        article.buttons = el("div");
        article.info = el("div");
        article.progress = el("span", "", "chat-progress");
        article.progress.setAttribute("aria-live", "off");
        article.heading.append(article.label, article.progress, article.buttons);
        article.card.append(article.heading, article.info);
        article.append(message(turn.message, true, !cards.size), article.card);
        log.append(article);
        cards.set(id, article);
      }
      const {card, label, buttons, info} = article;
      article.revision = turn.card;
      article.turn = turn;
      showProgress(article);
      if (turn.run_id && ["working", "queued"].includes(turn.state)) cancellable.set(id, article);
      else cancellable.delete(id);
      if (before.state !== turn.state) {
        article.heading.setAttribute("data-review", String(turn.state === "review"));
        label.textContent = turn.state === "cancelled" && turn.files ? "Entrega recusada" : states[turn.state];
        label.hidden = !label.textContent;
      }
      const action = (text, key, primary) => button(text, async () => {
        if (key === "adjust") return replaceDraft(article.turn, true);
        if (key === "retry") {
          const retryMode = turn.kind === "task" ? "task" : "chat";
          if (turn.kind === "chat" && localModel && ["blocked", "cancelled"].includes(turn.state))
            return sendMessage(turn.message);
          const selection = retryMode === "task" ? coordinator : principal;
          if (!selection || (retryMode === "chat" && localModel) || (retryMode === "task" && !canTask))
            throw Error("Escolha uma conta disponível para tentar de novo.");
          const card = article.revision;
          if (!await LiaV2.confirm("Reenviar o pedido?", "Reenviar",
            "O pedido será enviado por " + summaryFor(selection) + ". Uma autorização anterior pode permitir o início imediato.")) return;
          if (!current() || article.revision !== card) return;
          mode = retryMode;
          sync();
          return submit({action: key, id, card, selection});
        }
        return submit({action: key, id, card: article.revision});
      }, primary);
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
        if (turn.state === "review") buttons.append(row(action("Aceitar entrega", "accept", true), action("Recusar entrega", "reject")));
        if (turn.run_id && ["queued", "working"].includes(turn.state)) {
          buttons.append(row(action("Cancelar tarefa", "cancel")));
        }
        if (["blocked", "cancelled"].includes(turn.state)) {
          const actions = row();
          if (!turn.retry_id && turn.kind !== "local") actions.append(action("Tentar de novo", "retry", true));
          actions.append(button("Rever pedido", () => replaceDraft(article.turn)));
          buttons.append(actions);
          if (turn.reason) info.append(el("p", reveal(turn.reason)));
          info.append(row(link("Ver histórico", "#/project/" + pid + "/runs"), accountLink()));
        }
        if (turn.state === "completed" && turn.files) {
          if (turn.application?.state === "applied") {
            buttons.append(row(note("Alterações aplicadas ao projeto."), openFolder("Abrir pasta do projeto", "source")));
          } else {
            buttons.append(row(action(turn.application ? "Retomar aplicação" : "Aplicar ao projeto", "apply", true)));
            info.append(note("Destino: pasta do projeto."),
              note("Salve no editor os arquivos do projeto que estiverem abertos. As mudanças ficam neste computador."));
          }
        }
        if (turn.state === "review") info.append(note("Aceitar guarda a entrega para aplicar depois. Recusar mantém a cópia da tarefa sem mudar o projeto."));
        if (turn.state === "proposed") info.append(note((plan?.mode === "edit" ?
          "A tarefa usa uma cópia do projeto e não publica nada. " : "A tarefa só lê o projeto. ") +
          "Uma autorização válida pode ser reutilizada se cobrir o pedido."));
        if (restore || (focus && (!document.activeElement || document.activeElement === document.body)))
          (label.hidden ? input : label).focus({preventScroll: true});
      }
      if (plan && !before.plan) {
        const fields = el("dl");
        for (const [label, text] of [
          ["Objetivo", plan.objective], ["Acesso", plan.mode === "edit" ? "Editar somente os arquivos abaixo" : "Somente leitura do projeto"],
          ...(plan.paths.length ? [["Arquivos", plan.paths.join("\n")]] : []),
          ["Execução", [names[executor.agent], executor.name, executor.model, executor.effort && "Esforço " + effortName(executor.effort)].filter(Boolean).join(" · ")],
          ["Como verificar", plan.verify]
        ]) fields.append(el("dt", label), el("dd", reveal(text)));
        if ([...fields.children].some((field, i) => i % 2 && field.textContent.includes("⟨U+"))) card.append(hiddenNote());
        card.append(fields, row(copyButton(JSON.stringify(plan, null, 2), "Copiar plano")));
      }
      if (turn.answer && turn.answer !== before.answer) {
        const reply = message(turn.answer);
        if (article.reply) article.reply.replaceWith(reply);
        else {
          if (plan) card.append(el("strong", "Relato do agente"));
          card.append(reply);
        }
        article.reply = reply;
        if (!history && turn.state === "completed") announcement.textContent = "Resposta pronta";
      }
      if (turn.files && !before.files) {
        const names = turn.files.join("\n");
        card.append(el("strong", "Arquivos alterados"), el("p", reveal(names), "chat-copy"),
          el("strong", "Resumo das alterações"), el("p", changeSummary(turn)));
        if (hides(names)) card.append(hiddenNote());
        const size = changedLines(turn);
        if (size > bigChange) card.append(note("Alteração grande: " + size.toLocaleString("pt-BR") +
          " linhas. Ela não abre sozinha. Escolha Ver alterações para abrir."));
        const changes = el("details");
        const diff = el("pre");
        diff.tabIndex = 0;
        changes.append(el("summary", "Ver alterações"), diff);
        changes.open = turn.state === "review" && turn.files.length <= 3 && size <= bigChange && !binaries(turn);
        changes.ontoggle = async () => {
          if (!changes.open || diff.textContent) return;
          diff.textContent = "Carregando…";
          try {
            const data = await api("GET", base + "/agent-runs/" + encodeURIComponent(turn.run_id) + "/diff");
            diff.replaceChildren();
            let inHunk = false, binary = false, block = "", blockStyle = "", warned = false;
            const flush = () => { if (block) diff.append(el("span", block, blockStyle)); block = ""; };
            const add = (text, style) => {
              if (style !== blockStyle) flush();
              blockStyle = style;
              block += text;
            };
            for (const line of data.diff.split(/(?<=\n)/)) {
              if (line.startsWith("diff --git ")) inHunk = binary = false;
              if (binary) continue;
              if (line.startsWith("GIT binary patch")) {
                binary = true;
                add("Arquivo binário alterado. O conteúdo não aparece como texto.\n", "");
                continue;
              }
              if (line.startsWith("@@ ")) inHunk = true;
              const header = !inHunk && /^(?:\+\+\+|---) /.test(line);
              const style = header ? "" : line.startsWith("+") ? "diff-added" : line.startsWith("-") ? "diff-removed" : "";
              const visible = reveal(line);
              if (!warned && visible !== line) {
                warned = true;
                changes.before(hiddenNote()); // Fora do bloco: continua à vista se as alterações forem fechadas.
              }
              add(visible, style);
            }
            flush();
          } catch (_) { diff.textContent = "Alterações indisponíveis. Confira o histórico."; }
        };
        card.append(changes);
      }
      // A decisão sobre o plano fica no topo. A aplicação acompanha os arquivos da entrega aceita.
      if (turn.state === "completed" && turn.files && before.state !== "completed") {
        article.heading.remove();
        info.remove();
        card.append(info, article.heading);
      }
      if (!article.details) {
        article.footer = el("footer", "", "chat-meta");
        article.byline = el("span");
        article.details = el("details");
        article.details.append(el("summary", "Detalhes"), note("Mensagem " + id));
        article.footer.append(article.byline, article.details);
      }
      const author = turn.plan && turn.answer ? executor : turn.principal;
      const date = new Date(turn.created_at);
      const time = Number.isFinite(date.valueOf()) ? clock.format(date) : "";
      article.byline.textContent = [names[author?.agent] || (turn.kind === "local" ? names.ollama : ""),
        author?.model || turn.model || (author ? "Modelo padrão" : ""), time].filter(Boolean).join(" · ");
      if (turn.context && !before.context)
        article.details.append(note("Contexto: " + turn.context.used + " de " + turn.context.total + " trocas"));
      if (turn.principal && !before.principal) article.details.append(note([executor ? "Coordenador" : "Conversa",
        names[turn.principal.agent], turn.principal.name, turn.principal.model, effortName(turn.principal.effort)].filter(Boolean).join(" · ")));
      if (turn.run_id && turn.run_id !== before.run_id) article.details.append(note("Execução " + turn.run_id));
      if (turn.principal_run && !before.principal_run && turn.principal_run !== before.run_id)
        article.details.append(note("Planejamento " + turn.principal_run));
      if (turn.stat && !before.stat) article.details.append(el("pre", reveal(turn.stat)));
      if (executor?.effort && !before.executor) article.details.append(note("Esforço do executor · " + executor.effort));
      if (turn.branch && !before.branch)
        article.details.append(note("Branch " + turn.branch), note("SHA-256 das alterações " + turn.diff_sha256));
      const destination = turn.target_branch || turn.application?.branch;
      if (destination && !before.target_branch && !before.application?.branch)
        article.details.append(note("Branch de destino · " + destination));
      if (turn.application?.state === "applied" && before.application?.state !== "applied")
        article.details.append(note("Commit " + turn.application.commit));
      if (card.lastElementChild !== article.footer) card.append(article.footer);
      if (!history) sync();
      if (follow) followReply(turn.answer !== before.answer ? article.reply : null, article);
      else if (!history) syncJump();
    }

    input.oninput = () => { state.pending = null; state.draft = input.value; sync(); };
    input.onkeydown = event => {
      if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229 && !event.shiftKey) {
        event.preventDefault();
        if (!event.repeat && !send.disabled && !pendingCancel && !running()) send.click();
      }
    };
    send.onclick = () => {
      if (pendingCancel) return pendingCancel.click();
      const activeTurn = running();
      if (activeTurn) return perform(() => submit({action: "cancel", id: activeTurn.turn.id, card: activeTurn.revision}));
      return perform(sendMessage);
    };
    async function sendMessage(retryMessage) {
      const local = (retryMessage || mode === "chat") && !!localModel;
      const kind = local ? "local" : mode;
      const selection = local ? localModel : mode === "task" ? coordinator : principal;
      const body = {kind, selection, action: "message", message: retryMessage || input.value, confirm: true};
      const provider = local ? "ollama" : selection.agent;
      const other = [...cards.values()].some(({turn}) => turn.state === "completed" &&
        (turn.kind === "local" ? "ollama" : (turn.executor || turn.principal)?.agent) !== provider);
      if (share == null && other) {
        const allow = await confirmSharing();
        if (!current()) return;
        await setSharing(allow);
        if (!current()) return;
      }
      if (local && !await LiaV2.confirm("Enviar ao modelo local?", "Enviar mensagem",
        "Enviar esta mensagem e o contexto do projeto ao modelo " + selection + "? Pode usar nuvem e gerar custos.")) {
        status.textContent = "Envio cancelado. Você pode editar a mensagem.";
        return;
      }
      if (!current()) return;
      if (retryMessage) {
        mode = "chat";
        sync();
      }
      const signature = JSON.stringify(body);
      if (state.pending?.signature !== signature) state.pending = {signature, id: crypto.randomUUID().replaceAll("-", "")};
      const pending = state.pending;
      pending.receive = confirmDraft;
      try {
        await submit({...body, id: pending.id});
        if (current() && (!document.activeElement || document.activeElement === document.body ||
            document.activeElement === send)) input.focus({preventScroll: true});
      } finally {
        delete pending.receive;
      }
    }
    sync();
    try {
      const data = await api("GET", path);
      if (!current()) return;
      choice = data.selection;
      suspended = data.suspended;
      showSharing(data.share);
      for (const turn of data.turns) {
        confirmDraft(turn);
        render(turn, false, true);
        if (!data.warning) progress(turn);
      }
      status.textContent = data.warning || "";
      if (cards.size) followReply();
      if (data.warning) {
        busy = true;
        sharing.hidden = true;
        for (const article of cards.values()) article.buttons.hidden = true;
        if (data.recovery) {
          const recover = LiaV2.button("Recuperar mensagens válidas");
          recover.onclick = async () => {
            if (recover.disabled || !current()) return;
            recover.disabled = true;
            try {
              const accepted = await LiaV2.confirm("Recuperar a conversa?", "Recuperar",
                "O Studio guardará uma cópia do histórico original nos dados internos do projeto. " +
                "A conversa será reaberta apenas com as mensagens válidas. Mensagens ilegíveis: " + data.recovery.invalid + ".");
              if (!accepted || !current()) return;
              await api("POST", path, {action: "recover", revision: data.recovery.revision, confirm: true});
              if (current()) await renderProject(pid);
            } catch (error) {
              if (current()) status.textContent = "Não foi possível recuperar a conversa. " + error.message;
            } finally {
              recover.disabled = false;
            }
          };
          controls.parentElement.append(recover);
        }
        sync();
        return;
      }
      await loadAccounts();
      recheck();
      if (current() && cards.size && atEnd()) followReply();
      if (current() && window.ResizeObserver) {
        const observer = new window.ResizeObserver(entries => {
          if (!current()) return observer.disconnect();
          if (cards.size && atEnd() && entries.some(entry => entry.target === scroll)) followReply(null, log.lastElementChild);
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
  return {mount, open, create, homeAccounts, available, consent, createAccount, adopt, message, reveal, hides, hiddenText, get desktop() { return desktop; }};
})();
