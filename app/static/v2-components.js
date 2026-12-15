"use strict";

// Fábricas locais. Só o consumidor monta os nós e conecta ações de produto.
const LiaV2 = (() => {
  let sequence = 0;
  function node(tag, kind, text) {
    const el = document.createElement(tag);
    el.className = "v2 v2-" + kind;
    if (text != null) el.textContent = text;
    return el;
  }

  // Desenhos locais em grade de 24 unidades. Nenhum atributo vem do rótulo.
  const symbols = new Map([
    ["add", "M5 12h14M12 5v14"],
    ["close", "M6 6l12 12M18 6L6 18"],
    ["check", "M4 12l5 5L20 6"],
    ["search", "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6"],
    ["back", "M20 12H4m7-7-7 7 7 7"],
    ["next", "M4 12h16m-7-7 7 7-7 7"],
    ["home", "M2 10 12 2l10 8m-2-1v12h-6v-7h-4v7H4V9"],
    ["project", "M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18"],
    ["library", "M2 7l10-5 10 5-10 5ZM2 12l10 5 10-5M2 17l10 5 10-5"],
    ["settings", "M3 7h3m6 0h9M3 17h9m6 0h3M6 7a3 3 0 1 0 6 0 3 3 0 1 0-6 0Zm6 10a3 3 0 1 0 6 0 3 3 0 1 0-6 0Z"],
    ["animation", "M9 7v10l8-5ZM22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0Z"],
    ["data", "M3 6a9 3 0 1 0 18 0 9 3 0 1 0-18 0Zm0 0v12a9 3 0 0 0 18 0V6M3 12a9 3 0 0 0 18 0"],
    ["sakura", "M9 8Q8 4 10 2l2 1 2-1q2 2 1 6 4-2 7 0l-.5 2 .5 2q-2 2-6 2 4 3 2 7l-2-.5-2 1Q12 20 12 17q0 3-2 4.5l-2-1-2 .5q-2-4 2-7-4 0-6-2l.5-2L2 8q3-2 7 0ZM14 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z"],
  ]);
  function icon(name) {
    const el = node("span", "icon", "");
    el.setAttribute("aria-hidden", "true");
    if (!symbols.has(name)) {
      el.hidden = true;
      return el;
    }
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("focusable", "false");
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", symbols.get(name));
    svg.append(path);
    el.append(svg);
    if (name === "sakura") el.classList.add("v2-sakura");
    return el;
  }

  function button(label, {primary, disabled, symbol, pressed} = {}) {
    const el = node("button", "button", label);
    el.type = "button";
    el.disabled = !!disabled;
    if (primary) el.classList.add("v2-primary");
    if (typeof pressed === "boolean") el.setAttribute("aria-pressed", String(pressed));
    if (symbol) el.prepend(icon(symbol));
    return el;
  }

  function badge(label, tone) {
    const el = node("span", "badge", label);
    if (["success", "warning", "error"].includes(tone)) el.classList.add("v2-" + tone);
    return el;
  }

  function card(title, description) {
    const el = node("article", "card");
    el.append(node("strong", "title", title));
    if (description) el.append(node("div", "description", description));
    return el;
  }

  function state(message, kind = "empty") {
    const el = node("div", "state", message);
    el.setAttribute("role", kind === "error" ? "alert" : "status");
    if (kind === "error") el.classList.add("v2-error");
    return el;
  }

  function field(label, control, disabled) {
    const el = node("label", "field", label);
    control.disabled = !!disabled;
    el.append(control);
    return el;
  }

  function filter(label, value = "", disabled = false) {
    const input = node("input", "control");
    input.type = "search";
    input.value = value;
    const row = field(label, input, disabled);
    row.append(icon("search"));
    row.classList.add("v2-search");
    return row;
  }

  function select(label, items, value, disabled = false) {
    const el = node("select", "control");
    for (const item of items) {
      const option = node("option", "option", item.label);
      option.value = item.value;
      option.disabled = !!item.disabled;
      el.append(option);
    }
    // Sem correspondência, não sugerir uma escolha que o usuário não fez.
    el.selectedIndex = items.findIndex(item => item.value === value);
    return field(label, el, disabled);
  }

  function toggle(label, checked, disabled = false) {
    const input = node("input", "switch");
    input.type = "checkbox";
    input.setAttribute("role", "switch");
    input.checked = !!checked;
    return field(label, input, disabled);
  }

  // Cada item fornece um rótulo e um nó de conteúdo já construído.
  function tabs(label, items, initial = 0) {
    const group = node("div", "tabs");
    const list = node("div", "tablist");
    list.setAttribute("role", "tablist");
    list.setAttribute("aria-label", label);
    group.append(list);
    const entries = items.map(({label, content, disabled}) => {
      const id = "lia-v2-" + ++sequence;
      const tab = button(label, {disabled});
      tab.id = id;
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", id + "-panel");
      const panel = node("div", "panel");
      panel.id = id + "-panel";
      panel.tabIndex = 0;
      panel.setAttribute("role", "tabpanel");
      panel.setAttribute("aria-labelledby", id);
      panel.append(content);
      list.append(tab);
      group.append(panel);
      return {tab, panel};
    });
    const enabled = entries.filter(entry => !entry.tab.disabled);
    function activate(current) {
      for (const entry of entries) {
        const active = entry === current;
        entry.tab.tabIndex = active ? 0 : -1;
        entry.tab.setAttribute("aria-selected", String(active));
        entry.panel.hidden = !active;
      }
    }
    enabled.forEach((entry, i) => {
      entry.tab.addEventListener("click", () => activate(entry));
      entry.tab.addEventListener("keydown", event => {
        const n = enabled.length;
        const index = {Home: 0, End: n - 1, ArrowLeft: (i + n - 1) % n, ArrowRight: (i + 1) % n}[event.key];
        if (!Number.isInteger(index) || event.altKey || event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        activate(enabled[index]);
        enabled[index].tab.focus();
      });
    });
    activate(enabled.includes(entries[initial]) ? entries[initial] : enabled[0]);
    return group;
  }

  function confirm(message, action = "Confirmar") {
    const dialog = node("dialog", "dialog");
    const title = node("strong", "title", message);
    title.id = "lia-v2-" + ++sequence;
    dialog.setAttribute("aria-labelledby", title.id);
    const cancel = button("Cancelar");
    cancel.autofocus = true;
    const accept = button(action, {primary: true});
    cancel.addEventListener("click", () => dialog.close());
    accept.addEventListener("click", () => dialog.close("accept"));
    dialog.append(title, cancel, accept);
    document.body.append(dialog);
    // showModal mantém o foco no diálogo, aceita Escape e devolve o foco ao fechar.
    return new Promise(resolve => {
      dialog.addEventListener("close", () => {
        dialog.remove();
        resolve(dialog.returnValue === "accept");
      }, {once: true});
      dialog.showModal();
    });
  }

  return Object.freeze({icon, button, badge, card, state, filter, select, toggle, tabs, confirm});
})();
