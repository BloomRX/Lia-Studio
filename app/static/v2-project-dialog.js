"use strict";

// Cada abertura é dona dos seus nós. Rascunhos e envios pertencem ao projeto.
window.LiaV2ProjectDialog = (() => {
  let current;
  const drafts = new Map();

  function dismiss() {
    if (current?.open) current.close();
  }

  function node(tag, text) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    return el;
  }

  function details(rows) {
    const list = node("dl");
    for (const [label, value] of rows) {
      list.append(node("dt", label), node("dd", value || "Não informado"));
    }
    return list;
  }

  function metadata(entry) {
    return details([
      ["Tipo de projeto", projectType(entry).name],
      ["Situação", entry.archived ? "Arquivado" : stateLabel(entry.status)],
      ["Fase atual", stageLabels(entry)[entry.stage]],
      ["Pasta local do Studio", entry.location],
      ["Origem vinculada", entry.origin || (entry.source ? "Vínculo indisponível" : "Sem vínculo")],
      ["Próximo passo", entry.next_step],
    ]);
  }

  function general(entry, dialog, title, base) {
    const {id} = entry;
    const state = drafts.get(id) || {};
    const block = node("div");
    block.className = "v2-general";
    const name = node("input");
    name.type = "text";
    name.required = true;
    const description = node("textarea");
    description.rows = 3;
    function field(label, control) {
      const row = node("label", label);
      row.className = "v2 v2-field";
      control.className = "v2 v2-control";
      row.append(control);
      return row;
    }
    const status = node("div");
    status.setAttribute("role", "status");
    const comparison = node("div");
    comparison.className = "v2-general-conflict";
    const actions = node("div");
    actions.className = "v2-general-actions";
    const cancel = LiaV2.button("Cancelar");
    const save = LiaV2.button("Salvar alterações", {primary: true, symbol: "check"});
    actions.append(cancel, save);
    const info = node("div");
    block.append(field("Nome do projeto", name), field("Descrição", description),
      status, comparison, actions, info);

    function restore() {
      const values = state.draft || entry;
      name.value = values.name;
      description.value = values.description ?? "";
    }
    function refresh() {
      title.textContent = entry.name;
      dialog.setAttribute("aria-label", "Detalhes do projeto " + entry.name);
      info.replaceChildren(metadata(entry));
      if (conflict()) {
        comparison.replaceChildren(details([["Nome salvo", entry.name],
          ["Descrição salva", entry.description || "Sem descrição"]]));
      }
    }
    function conflict() {
      return state.draft && state.draft.revision !== entry.revision;
    }
    function report(message) {
      // aria-disabled mantém o botão focado na ordem de tabulação durante a escrita.
      save.setAttribute("aria-disabled", String(!!state.pending || !state.draft || !!conflict() || !entry.revision));
      cancel.setAttribute("aria-disabled", String(!!state.pending || !state.draft));
      comparison.hidden = state.pending || !conflict();
      status.textContent = state.pending ? "Salvando…" : conflict()
        ? "O projeto mudou. Seu rascunho foi mantido. Cancelar recupera a versão salva."
        : !entry.revision ? "Revisão indisponível. Reabra o projeto para salvar."
        : message || state.error || (state.draft ? "Rascunho não salvo." : "Somente o nome e a descrição podem ser alterados.");
    }
    function remember() {
      if (!dialog.open) return;
      const text = description.value;
      // O textarea expõe LF mesmo quando o índice contém CRLF.
      const original = entry.description ?? "";
      const unchanged = text === original.replace(/\r\n?/g, "\n");
      state.error = "";
      if (!state.pending && !conflict() && name.value === entry.name && unchanged) {
        state.draft = null;
        drafts.delete(id);
      } else {
        state.draft = {name: name.value, description: unchanged ? original : text,
          revision: state.draft?.revision ?? entry.revision};
        drafts.set(id, state);
      }
      report();
    }
    for (const control of [name, description]) control.addEventListener("input", remember);
    cancel.addEventListener("click", () => {
      if (!dialog.open || state.pending || !state.draft) return;
      drafts.delete(id);
      state.draft = null;
      state.error = "";
      restore();
      report("Rascunho descartado.");
    });
    save.addEventListener("click", async () => {
      if (!dialog.open || state.pending || !state.draft || conflict() || !entry.revision) return;
      const sent = state.draft;
      if (!sent.name.trim() || [...sent.name.trim()].length > 120) {
        return report("Informe um nome de até 120 caracteres.");
      }
      if ([...sent.description].length > 2000) return report("A descrição aceita até 2.000 caracteres.");
      state.pending = true;
      state.error = "";
      report();
      let result;
      try {
        result = await api("PUT", base + "/general", {...sent, name: sent.name.trim()});
        if (result?.id !== id || !result.revision || result.name !== sent.name.trim() ||
            result.description !== sent.description) throw new Error("O Studio não confirmou as alterações.");
      } catch (error) {
        result = error.current?.id === id && error.current.revision ? error.current : null;
        state.error = error.message;
      }
      state.pending = false;
      if (result) {
        Object.assign(entry, result);
        window.LiaV2Shell.projectChanged(result);
        if (!state.error) {
          // Cada input cria um novo objeto, inclusive se voltou ao texto anterior.
          if (state.draft === sent) {
            state.draft = null;
            drafts.delete(id);
          } else state.draft.revision = result.revision;
        }
      }
      state.update?.(result);
    });

    // A resposta pode chegar depois de fechar, navegar e reabrir o mesmo projeto.
    function update(result) {
      if (!dialog.open) return;
      if (result) Object.assign(entry, result);
      refresh();
      if (!state.draft) restore();
      report(state.error || (state.draft ? "Alterações salvas. Há novas edições no rascunho." : "Alterações salvas."));
    }
    state.update = update;
    dialog.addEventListener("close", () => {
      if (state.update === update) delete state.update;
    }, {once: true});
    restore();
    refresh();
    report();
    return block;
  }

  function agents(snapshot) {
    if (!snapshot) return LiaV2.state("Abra o projeto para consultar os agentes configurados.");
    if (!snapshot.agents) return LiaV2.state("Configuração de agentes indisponível.", "error");
    const {enabled, models} = snapshot.agents;
    const block = node("div");
    block.append(details([["Execução de agentes", enabled ? "Habilitada" : "Desligada"]]));
    if (!models.length) block.append(LiaV2.state("Nenhum agente configurado para este projeto."));
    else {
      block.append(node("p", "Modelos configurados no projeto. A disponibilidade das contas não foi verificada."),
        details(models.map(([agent, model]) => [agent, model || "Modelo padrão"])));
    }
    return block;
  }

  function resources({links}) {
    if (!Array.isArray(links)) return LiaV2.state("Vínculos indisponíveis.", "error");
    if (!links.length) return LiaV2.state("Nenhum recurso do catálogo vinculado a este projeto.");
    const list = node("ul");
    for (const {resource, target_ref} of links) {
      const row = node("li");
      row.append(LiaV2.card(resource.name, target_ref ? "Vínculo com " + target_ref : "Projeto"));
      list.append(row);
    }
    return list;
  }

  function permissions({project, capabilities}) {
    if (!Array.isArray(project?.deny) || !Array.isArray(project.allow) || !capabilities) {
      return LiaV2.state("Política do projeto indisponível.", "error");
    }
    const block = node("div");
    block.append(node("p", "A execução também depende das permissões e aprovações de cada tarefa."));
    const rows = Object.entries(capabilities).map(([key, label]) => [
      label, project.deny.includes(key) ? "Negada no projeto" :
        project.allow.includes(key) ? "Permitida no projeto" : "Sem autorização",
    ]);
    block.append(rows.length ? details(rows) : LiaV2.state("Nenhuma permissão listada."));
    return block;
  }

  function open(button, entry, snapshot) {
    if (current?.open || document.getElementById("v2-sidebar").hidden) return;
    const dialog = node("dialog");
    current = dialog;
    dialog.className = "v2 v2-dialog v2-project-dialog";
    const header = node("header");
    const title = node("h2");
    header.append(LiaV2.icon("project"), title);

    const base = "/api/projects/" + encodeURIComponent(entry.id);
    async function load(target, path, render) {
      target.append(LiaV2.state("Carregando…"));
      try {
        const data = await api("GET", base + path);
        if (dialog.open) target.replaceChildren(render(data));
      } catch {
        if (dialog.open) target.replaceChildren(LiaV2.state("Não foi possível consultar estes dados.", "error"));
      }
    }

    const engine = node("div");
    const links = node("div");
    const policy = node("div");
    const linked = node("div");
    linked.append(engine, node("h3", "Recursos vinculados"), links);
    const profile = data => details([["Perfil de engine", data.name]]);
    const deferAgents = snapshot?.chat || snapshot?.deferAgents;
    const agentPanel = deferAgents ? node("div") : agents(snapshot);
    const tabs = LiaV2.tabs("Detalhes do projeto", [
      {label: "Geral", content: general(entry, dialog, title, base)},
      {label: "Agentes", content: agentPanel, async onActivate() {
        if (!deferAgents || agentPanel.children.length) return;
        agentPanel.append(LiaV2.state("Carregando…"));
        const config = await projectAgentStatus(entry.id, false);
        if (dialog.open) agentPanel.replaceChildren(agents(config));
      }},
      {label: "Recursos", content: linked, onActivate() {
        if (links.children.length) return;
        if (isGame(entry)) {
          if (snapshot?.engine) engine.append(profile(snapshot.engine));
          else load(engine, "/engines", data => profile(data.profile));
        }
        load(links, "/assets/resource-catalog", resources);
      }},
      {label: "Permissões", content: policy, onActivate() {
        if (policy.children.length) return;
        if (snapshot?.policy) policy.append(permissions(snapshot.policy));
        else load(policy, "/runtime-policy", permissions);
      }},
    ], 0, {vertical: true});

    const close = LiaV2.button("Fechar", {symbol: "close"});
    close.addEventListener("click", () => dialog.close());
    dialog.append(header, tabs, close);
    dialog.addEventListener("close", () => {
      if (current === dialog) current = undefined;
      dialog.remove();
    }, {once: true});
    document.body.append(dialog);
    // O diálogo nativo trata Escape e restaura o disparador mesmo no clique por ponteiro.
    button.focus({preventScroll: true});
    dialog.showModal();
  }

  function trigger(entry, snapshot) {
    const label = snapshot?.chat ? "Configurar projeto" : "Detalhes do projeto";
    const button = snapshot?.chat ? LiaV2.iconButton("settings", label) : LiaV2.button(snapshot ? label : "", {symbol: "settings"});
    button.title = label + " " + entry.name;
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-haspopup", "dialog");
    button.addEventListener("click", () => open(button, entry, snapshot));
    return button;
  }

  return {trigger, dismiss, hasDrafts: () => drafts.size > 0};
})();
