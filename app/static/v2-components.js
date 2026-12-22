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
    ["more", "M5 12h.2M12 12h.2M19 12h.2"],
    ["copy", "M8 8h12v13H8zM16 5V3H4v14h1"],
    ["search", "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6"],
    ["back", "M20 12H4m7-7-7 7 7 7"],
    ["next", "M4 12h16m-7-7 7 7-7 7"],
    ["game", "M8 5h8q4 0 5 6l1 6c.5 4-3 5-5 2l-2-3H9l-2 3c-2 3-5.5 2-5-2l1-6q1-6 5-6ZM6 11h4M8 9v4m7-1h.2M18 10h.2"],
    ["app", "M4 4h16q2 0 2 2v9q0 2-2 2H4q-2 0-2-2V6q0-2 2-2ZM12 17v4m-5 0h10"],
    ["cube", "M12 2 3 7v10l9 5 9-5V7ZM3 7l9 5 9-5m-9 5v10"],
    ["palette", "M12 2a10 10 0 1 0 0 20c4 0-1-5 3-6h3c6 0 5-14-6-14ZM7 10h.3M11 6.5h.3M16 8h.3M18 12h.3M6 15h.3"],
    ["idea", "M21 11a9 8 0 0 1-12 7.5L3 21l1.8-5A9 8 0 1 1 21 11ZM8 10h8m-8 4h5"],
    ["clock", "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM12 6v6l4 3"],
    ["home", "M2 10 12 2l10 8m-2-1v12h-6v-7h-4v7H4V9"],
    ["project", "M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18"],
    ["library", "M2 7l10-5 10 5-10 5ZM2 12l10 5 10-5M2 17l10 5 10-5"],
    ["settings", "M3 7h3m6 0h9M3 17h9m6 0h3M6 7a3 3 0 1 0 6 0 3 3 0 1 0-6 0Zm6 10a3 3 0 1 0 6 0 3 3 0 1 0-6 0Z"],
    ["accounts", "M10 3a4 4 0 1 0 0 8 4 4 0 1 0 0-8ZM2 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2M17 4a4 4 0 0 1 0 7m2 3q3 1 3 6"],
    ["shield", "M12 2Q8 5 3 6v5q0 7 9 11 9-4 9-11V6q-5-1-9-4ZM8 12l3 3 5-6"],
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
  function tabs(label, items, initial = 0, {vertical = false} = {}) {
    const group = node("div", "tabs");
    const list = node("div", "tablist");
    list.setAttribute("role", "tablist");
    if (vertical) list.setAttribute("aria-orientation", "vertical");
    list.setAttribute("aria-label", label);
    group.append(list);
    const entries = items.map(({label, content, disabled, symbol, onActivate}) => {
      const id = "lia-v2-" + ++sequence;
      const tab = button(label, {disabled, symbol});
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
      return {tab, panel, onActivate};
    });
    const enabled = entries.filter(entry => !entry.tab.disabled);
    function activate(current) {
      for (const entry of entries) {
        const active = entry === current;
        entry.tab.tabIndex = active ? 0 : -1;
        entry.tab.setAttribute("aria-selected", String(active));
        entry.panel.hidden = !active;
      }
      current?.onActivate?.();
    }
    enabled.forEach((entry, i) => {
      entry.tab.addEventListener("click", () => activate(entry));
      entry.tab.addEventListener("keydown", event => {
        const n = enabled.length;
        const index = {Home: 0, End: n - 1,
          [vertical ? "ArrowUp" : "ArrowLeft"]: (i + n - 1) % n,
          [vertical ? "ArrowDown" : "ArrowRight"]: (i + 1) % n}[event.key];
        if (!Number.isInteger(index) || event.altKey || event.ctrlKey || event.metaKey) return;
        event.preventDefault();
        activate(enabled[index]);
        enabled[index].tab.focus();
      });
    });
    activate(enabled.includes(entries[initial]) ? entries[initial] : enabled[0]);
    return group;
  }

  function iconButton(symbol, label) {
    const control = button("", {symbol});
    control.classList.add("v2-icon-button");
    control.title = label;
    control.setAttribute("aria-label", label);
    control.addEventListener("keydown", event => {
      if (event.key === "Escape") control.classList.add("tip-dismissed");
    });
    control.addEventListener("blur", () => control.classList.remove("tip-dismissed"));
    return control;
  }

  function confirm(message, action = "Confirmar", consequence = "") {
    const origin = document.activeElement;
    const dialog = node("dialog", "dialog");
    const title = node("strong", "title", message);
    title.id = "lia-v2-" + ++sequence;
    dialog.setAttribute("aria-labelledby", title.id);
    const cancel = button("Cancelar");
    cancel.autofocus = true;
    const accept = button(action, {primary: true});
    cancel.addEventListener("click", () => dialog.close());
    accept.addEventListener("click", () => dialog.close("accept"));
    dialog.append(title);
    if (consequence) {
      const description = node("p", "description", consequence);
      description.id = title.id + "-description";
      dialog.setAttribute("aria-describedby", description.id);
      dialog.append(description);
    }
    dialog.append(cancel, accept);
    document.body.append(dialog);
    // showModal mantém o foco no diálogo, aceita Escape e devolve o foco ao fechar.
    return new Promise(resolve => {
      dialog.addEventListener("close", () => {
        dialog.remove();
        if (origin?.isConnected && !origin.disabled) origin.focus({preventScroll: true});
        resolve(dialog.returnValue === "accept");
      }, {once: true});
      dialog.showModal();
    });
  }

  return Object.freeze({icon, button, iconButton, badge, card, state, filter, select, toggle, tabs, confirm});
})();
