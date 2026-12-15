"use strict";

// Reconstrói apenas os controles usados pelo cadastro, a partir do HTML produzido.
const assert = require("node:assert/strict");
const decode = text => text.replaceAll("&lt;", "<").replaceAll("&gt;", ">")
  .replaceAll("&quot;", '"').replaceAll("&#39;", "'").replaceAll("&amp;", "&");
const control = (attrs = "") => Object.assign(new EventTarget(), {
  hidden: /\bhidden\b/.test(attrs), disabled: /\bdisabled\b/.test(attrs), textContent: "",
  focus() { this.focused = true; }, closest() { return null; },
});

function accountControls(html) {
  const nodes = {};
  function register(markup) {
    for (const [, attrs, id] of markup.matchAll(/<\w+([^>]*?\sid="([^"]+)"[^>]*)>/g)) {
      assert.ok(!nodes[id], "id duplicado: " + id);
      nodes[id] = Object.assign(control(attrs), {id});
    }
  }
  register(html);
  const select = nodes["account-agent"];
  select.options = [];
  Object.defineProperties(select, {
    innerHTML: {
      set(markup) {
        this.html = markup;
        this.options = [...markup.matchAll(/<option([^>]*)>([^<]*)<\/option>/g)].map(([, attrs, label]) =>
          ({value: decode(attrs.match(/\bvalue="([^"]*)"/)?.[1] ?? label.trim().replace(/\s+/g, " "))}));
        this.selectedIndex = this.options.length ? 0 : -1;
      },
      get() { return this.html; },
    },
    value: {
      set(value) { this.selectedIndex = this.options.findIndex(option => option.value === value); },
      get() { return this.options[this.selectedIndex]?.value ?? ""; },
    },
  });
  function form(editor, markup) {
    const fields = {};
    for (const [, attrs, name] of markup.matchAll(/<(?:input|select)([^>]*?\sname="([^"]+)"[^>]*)>/g)) {
      const field = nodes[attrs.match(/\bid="([^"]+)"/)?.[1]] || control(attrs);
      if (field !== select) field.value = decode(attrs.match(/\bvalue="([^"]*)"/)?.[1] ?? "");
      fields[name] = Object.assign(field, {name, form: editor, checked: /\schecked\b/.test(attrs)});
    }
    const fieldset = control(markup.match(/<fieldset([^>]*)>/)[1]);
    const progress = markup.includes("data-account-message") ? control() : null;
    return Object.assign(editor, {fields, fieldset, progress, elements: {namedItem: name => fields[name]},
      querySelector: selector => selector === "fieldset" ? fieldset : progress});
  }
  const add = form(nodes["account-add"], html.match(/<form id="account-add"[^>]*>([\s\S]*?)<\/form>/)[1]);
  const create = html.match(/<details class="account-create"([^>]*)>/);
  if (create) {
    const details = {open: /\bopen\b/.test(create[1])};
    for (const field of [add, ...Object.values(add.fields), nodes["account-add-submit"]]) {
      field.closest = selector => selector === "details" ? details : null;
    }
  }
  add.reset = () => { add.fields.name.value = ""; select.selectedIndex = 0; };
  const list = nodes["account-list"];
  list.editors = [];
  list.querySelectorAll = selector => selector === "form[data-account-id]" ? list.editors : [];
  const permanent = new Set(Object.keys(nodes));
  Object.defineProperty(list, "innerHTML", {
    set(markup) {
      this.html = markup;
      for (const id of Object.keys(nodes)) if (!permanent.has(id)) delete nodes[id];
      register(markup);
      this.editors = [...markup.matchAll(/<form[^>]*data-account-id="([^"]+)"[^>]*>([\s\S]*?)<\/form>/g)]
        .map(([, accountId, contents]) => {
          const editor = form(control(), contents);
          editor.dataset = {accountId};
          const details = contents.includes("Gerenciar conta") ? {open: /<details open>/.test(contents)} : null;
          for (const [, id, attrs] of contents.matchAll(/<button[^>]*id="([^"]+)"([^>]*)>/g)) {
            const action = attrs.match(/data-account-action="([^"]+)"/)?.[1];
            const button = nodes[id];
            button.dataset = action ? {accountAction: action} : {};
            button.closest = selector => action && selector === "[data-account-action]" ? button :
              selector === "details" ? details : selector === "form[data-account-id]" ? editor : null;
          }
          return editor;
        });
    },
    get() { return this.html; },
  });
  return nodes;
}

module.exports = accountControls;
