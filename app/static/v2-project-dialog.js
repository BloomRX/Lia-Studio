"use strict";

// Consulta sobre a tela atual. Cada abertura é dona dos seus nós e das suas leituras.
window.LiaV2ProjectDialog = (() => {
  let current;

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

  function general(entry) {
    return details([
      ["Nome do projeto", entry.name],
      ["Tipo de projeto", projectType(entry).name],
      ["Situação", entry.archived ? "Arquivado" : stateLabel(entry.status)],
      ["Fase atual", stageLabels(entry)[entry.stage]],
      ["Pasta local", entry.location],
      ["Próximo passo", entry.next_step],
    ]);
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
    dialog.setAttribute("aria-label", "Detalhes do projeto " + entry.name);
    const header = node("header");
    header.append(LiaV2.icon("project"), node("h2", entry.name), LiaV2.badge("Somente consulta"));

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
    const tabs = LiaV2.tabs("Detalhes do projeto", [
      {label: "Geral", content: general(entry)},
      {label: "Agentes", content: agents(snapshot)},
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
    const button = LiaV2.button(snapshot ? "Detalhes do projeto" : "", {symbol: "settings"});
    button.title = "Detalhes do projeto " + entry.name;
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-haspopup", "dialog");
    button.addEventListener("click", () => open(button, entry, snapshot));
    return button;
  }

  return {trigger, dismiss};
})();
