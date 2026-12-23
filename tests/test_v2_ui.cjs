// Contratos offline dos componentes. O DOM mínimo não mede layout nem simula WebView2.
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {getEventListeners} = require('node:events');
const accountControls = require('./agent_accounts_dom.cjs');
const read = file => fs.readFileSync(path.join(__dirname, '../app/static', file), 'utf8');
const index = read('index.html');
const css = read('v2.css');
const source = read('v2-components.js');
assert.match(index, /href="\/static\/v2\.css"/);
assert.match(index, /src="\/static\/v2-components\.js"/);
assert.doesNotMatch(css, /@import|url\s*\(/i);
assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML|fetch\(|XMLHttpRequest/);
assert.match(css, /\.v2:focus-visible\s*\{\s*outline: 3px solid var\(--v2-focus\)/);
assert.match(css, /prefers-reduced-motion: reduce/);
assert.match(css, /\.v2\[hidden\]\s*\{\s*display: none/);
for (const percent of [90, 110, 125]) {
  const selector = `:root:has(.shell-v2[data-v2-scale="${percent}"])`;
  assert.ok(css.includes(`${selector} { font-size: ${percent}%; }`), selector);
}

function palette(selector) {
  const block = css.split(selector + ' {')[1].split('}')[0];
  const tokens = Object.fromEntries([...(read('lia-foundation-tokens.css') + css).matchAll(/(--[\w-]+): #([\da-f]{6});/g)]
    .map(([, key, hex]) => [key, hex]));
  return Object.fromEntries([...block.matchAll(/--v2-(\w+): (?:#([\da-f]{6})|var\((--[\w-]+)\));/g)]
    .map(([, key, hex, token]) => [key, hex || tokens[token]]));
}
function luminance(colors, name) {
  const [r, g, b] = colors[name].match(/../g).map(pair => {
    const v = parseInt(pair, 16) / 255;
    return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
  });
  return .2126 * r + .7152 * g + .0722 * b;
}
for (const colors of [palette(':root'), palette('.shell-v2[data-v2-theme="light"]')]) {
  function contrast(fg, bg, min) {
    const ratio = (luminance(colors, fg) + .05) / (luminance(colors, bg) + .05);
    assert.ok(Math.max(ratio, 1 / ratio) >= min, [fg, bg, ratio].join(' '));
  }
  contrast('sakura', 'action', 4.5);
  contrast('sakura', 'active', 3);
  for (const bg of ['bg', 'panel', 'field', 'hover', 'active']) {
    contrast('ink', bg, 4.5);
    contrast('focus', bg, 3);
    if (bg !== 'active') {
      contrast('edge', bg, 3);
      for (const fg of ['sakura', 'muted', 'error', 'warning', 'success']) contrast(fg, bg, 4.5);
    }
  }
}

let focused;
class Element extends EventTarget {
  constructor(tag) {
    super();
    this.tag = tag;
    this.children = [];
    this.attrs = {};
    this.classes = [];
    this.dataset = {};
    this.classList = {
      add: name => this.classes.push(name),
      toggle: (name, on) => {
        this.classes = this.classes.filter(value => value !== name);
        if (on) this.classes.push(name);
      },
    };
  }
  add(option) { this.append(option); }
  replaceChildren(...nodes) {
    if (focused !== this && this.contains(focused)) focused = null;
    for (const child of this.children) if (child instanceof Element) child.parent = null;
    this.children = [];
    this.accountNodes = null;
    this.append(...nodes);
  }
  hasChildNodes() { return this.children.length > 0 || !!this.accountNodes; }
  set innerHTML(html) {
    this.html = html;
    if (this.id === 'v2-accounts') this.accountNodes = accountControls(html);
  }
  get innerHTML() { return this.html; }
  removeAttribute(key) { delete this.attrs[key]; }
  contains(node) { return node === this || this.children.some(child => child?.contains?.(node)); }
  append(...nodes) {
    for (const node of nodes) {
      if (node instanceof Element) {
        if (node.parent) node.parent.children = node.parent.children.filter(child => child !== node);
        node.parent = this;
      }
      this.children.push(node);
    }
  }
  prepend(node) {
    this.append(node);
    this.children.unshift(this.children.pop());
  }
  setAttribute(key, value) { this.attrs[key] = value; }
  getAttribute(key) { return this.attrs[key]; }
  querySelector(selector) {
    if (selector === '.project-tools' || selector === '.project-support')
      return this.children.find(el => el.tag === 'details' && el.classes.includes(selector.slice(1))) || null;
    assert.equal(selector, '[role="tab"][aria-selected="true"]');
    return descendants(this).find(el => el.attrs.role === 'tab' && el.attrs['aria-selected'] === 'true');
  }
  get control() { return this.children.find(node => ['input', 'select'].includes(node.tag)); }
  get value() {
    return this.tag === 'select' ? this.children[this.selectedIndex]?.value ?? '' : this._value;
  }
  set value(value) {
    if (this.tag === 'select') this.selectedIndex = this.children.findIndex(o => o.value === String(value));
    else if (this.tag === 'textarea') this._value = String(value).replace(/\r\n?/g, '\n');
    else if (this.tag === 'input' && this.type === 'text') this._value = String(value).replace(/[\r\n]/g, '');
    else this._value = String(value);
  }
  focus() {
    for (let el = this; el; el = el.parent) if (el.hidden || el.disabled) return;
    focused = this;
  }
  get disabled() { return this._disabled; }
  set disabled(value) {
    this._disabled = value;
    if (value && this.contains(focused)) focused = null;
  }
  get hidden() { return this._hidden; }
  set hidden(value) {
    this._hidden = value;
    if (value && this.contains(focused)) focused = null;
  }
  scrollIntoView(options) { this.scrolled = options.block; }
  // Modelo do comportamento nativo de <dialog> no DOM mínimo.
  showModal() {
    this.opener = focused;
    this.open = true;
    const firstTab = node => node.attrs?.role === 'tab' && node.tabIndex === 0 ? node :
      node.children?.map(firstTab).find(Boolean);
    (this.children.find(child => child.autofocus) || firstTab(this))?.focus();
  }
  requestClose() {
    if (this.dispatchEvent(new Event('cancel', {cancelable: true}))) this.close();
  }
  close(value) {
    this.open = false;
    this.returnValue = value;
    this.opener?.focus();
    queueMicrotask(() => this.dispatchEvent(new Event('close')));
  }
  remove() {
    this.removed = true;
    if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this);
  }
}
const document = {
  createElement: tag => new Element(tag),
  createElementNS(ns, tag) {
    assert.equal(ns, 'http://www.w3.org/2000/svg');
    return new Element(tag);
  },
  body: new Element('body'),
};
const ui = vm.runInNewContext(source + '\nLiaV2', {document});
assert.equal(document.body.children.length, 0);
const unsafe = '<img src=x onerror="alert(1)"> & \'';
const btn = ui.button(unsafe, {symbol: 'add', disabled: true, pressed: false});
assert.equal(btn.type, 'button');
assert.equal(btn.disabled, true);
assert.equal(btn.attrs['aria-pressed'], 'false');
assert.equal(btn.children[0].attrs['aria-hidden'], 'true');
assert.equal(ui.icon(unsafe).textContent, '');
assert.equal(ui.icon(unsafe).hidden, true);
const paths = new Set();
for (const name of ['add', 'close', 'check', 'search', 'sakura', 'back', 'next',
  'home', 'project', 'library', 'settings', 'accounts', 'shield', 'animation', 'data',
  'game', 'app', 'cube', 'palette', 'idea', 'clock']) {
  const icon = ui.icon(name);
  assert.equal(icon.attrs['aria-hidden'], 'true');
  const [svg] = icon.children;
  assert.equal(svg.tag, 'svg');
  assert.equal(svg.attrs.viewBox, '0 0 24 24');
  assert.equal(svg.attrs.focusable, 'false');
  const [path] = svg.children;
  assert.equal(path.tag, 'path');
  assert.match(path.attrs.d, /^M/);
  paths.add(path.attrs.d);
}
assert.equal(paths.size, 21);
assert.deepEqual(ui.badge(unsafe, unsafe).classes, []);
assert.deepEqual(ui.badge('OK', 'success').classes, ['v2-success']);
assert.equal(ui.state(unsafe).attrs.role, 'status');
assert.equal(ui.state(unsafe, 'error').attrs.role, 'alert');
const search = ui.filter(unsafe, unsafe);
assert.equal(search.children[0].type, 'search');
assert.equal(search.children[0].value, unsafe);
assert.equal(search.children[1].attrs['aria-hidden'], 'true');
const choices = [{value: 'a', label: unsafe, disabled: true}, {value: 'b', label: 'B'}];
const select = ui.select(unsafe, choices, 'b').children[0];
assert.equal(select.selectedIndex, 1);
assert.equal(select.children[0].disabled, true);
assert.equal(ui.select('Escolha', choices, 'missing').children[0].selectedIndex, -1);
const toggle = ui.toggle(unsafe, true, true);
const [input] = toggle.children;
assert.equal(toggle.tag, 'label');
assert.equal(input.type, 'checkbox');
assert.equal(input.attrs.role, 'switch');
assert.ok(input.checked && input.disabled);
for (const el of [btn, search, toggle, select.children[0], ...ui.card(unsafe, unsafe).children,
  ui.state(unsafe, 'error'), ui.badge(unsafe)]) assert.equal(el.textContent, unsafe);

const items = [{label: unsafe, content: unsafe}, {label: 'B', disabled: true}, {label: 'C', content: 'C'}];
const [list, ...panels] = ui.tabs(unsafe, items, 1).children;
assert.equal(list.attrs.role, 'tablist');
assert.equal(list.attrs['aria-label'], unsafe);
assert.equal(list.children[0].textContent, unsafe);
assert.equal(panels[0].children[0], unsafe);
assert.notEqual(ui.tabs('Outra', items).children[1].id, panels[0].id);
function selected(index) {
  list.children.forEach((tab, i) => {
    assert.equal(tab.attrs.role, 'tab');
    assert.equal(tab.attrs['aria-controls'], panels[i].id);
    assert.equal(panels[i].attrs['aria-labelledby'], tab.id);
    assert.equal(tab.tabIndex, i === index ? 0 : -1);
    assert.equal(tab.attrs['aria-selected'], String(i === index));
    assert.equal(panels[i].hidden, i !== index);
  });
}
selected(0);
for (const [from, key, to] of [[0, 'ArrowRight', 2], [2, 'ArrowRight', 0],
  [0, 'ArrowLeft', 2], [2, 'Home', 0], [0, 'End', 2]]) {
  const event = Object.assign(new Event('keydown', {cancelable: true}), {key});
  assert.equal(list.children[from].dispatchEvent(event), false);
  selected(to);
  assert.equal(focused, list.children[to]);
}
for (const props of [{key: 'Tab'}, {key: 'ArrowLeft', altKey: true}]) {
  const event = Object.assign(new Event('keydown', {cancelable: true}), props);
  assert.equal(list.children[2].dispatchEvent(event), true);
}
selected(2);
list.children[0].dispatchEvent(new Event('click'));
selected(0);

test('Confirmação, cancelamento e retorno de foco', {timeout: 2000}, async () => {
  const opener = ui.button('Restaurar');
  for (const action of ['cancel', 'escape', 'accept']) {
    opener.focus();
    const result = ui.confirm(unsafe);
    const dialog = document.body.children.at(-1);
    const [title, cancel, accept] = dialog.children;
    assert.equal(dialog.tag, 'dialog');
    assert.equal(dialog.attrs['aria-labelledby'], title.id);
    assert.equal(title.textContent, unsafe);
    assert.ok(dialog.open && cancel.autofocus);
    assert.equal(focused, cancel);
    const events = [];
    for (const type of ['cancel', 'close']) dialog.addEventListener(type, () => events.push(type));
    // Escape solicita o fechamento nativo, que dispara cancel antes de close.
    if (action === 'escape') dialog.requestClose();
    else (action === 'accept' ? accept : cancel).dispatchEvent(new Event('click'));
    assert.equal(await result, action === 'accept');
    assert.deepEqual(events, action === 'escape' ? ['cancel', 'close'] : ['close']);
    assert.ok(!dialog.open && dialog.removed);
    assert.equal(focused, opener);
  }
});

test('Filtros, fixação e restauração da demonstração', {timeout: 2000}, async () => {
  // Monta a página de captura com a mesma biblioteca, sem carregar a shell.
  const demo = fs.readFileSync(path.join(__dirname, 'v2-demo.html'), 'utf8');
  const mounts = new Map(['header', '.brand', '#preview'].map(key => [key, new Element('div')]));
  const page = {...document, querySelector: key => mounts.get(key)};
  const script = demo.match(/<script>([\s\S]*?)<\/script>/)[1];
  const view = vm.runInNewContext(script + '\n({search, statusFilter, pinned, entries, filters, empty, reset})',
    {LiaV2: ui, document: page});
  assert.equal(mounts.get('#preview').children.length, 1);
  function checkPins(expected) {
    view.entries.forEach(({pin}, i) => {
      assert.equal(pin.getAttribute('aria-pressed'), String(expected[i]));
      assert.equal(pin.children[0].hidden, !expected[i]);
    });
  }
  checkPins([true, false, false]);
  view.entries[1].pin.onclick();
  checkPins([true, true, false]);
  view.statusFilter.control.value = '';
  view.search.control.value = 'ATLAS';
  view.filters.oninput();
  assert.equal(view.entries.filter(entry => !entry.card.hidden).length, 1);
  view.pinned.control.checked = true;
  view.filters.oninput();
  assert.equal(view.empty.hidden, false);
  const restore = view.reset.onclick();
  document.body.children.at(-1).children[2].dispatchEvent(new Event('click'));
  await restore;
  checkPins([true, false, false]);
  assert.ok(view.empty.hidden && view.entries.every(entry => !entry.card.hidden));
  view.pinned.control.checked = true;
  view.filters.oninput();
  view.entries[0].pin.onclick();
  checkPins([false, false, false]);
  assert.equal(focused, view.pinned.control);
  assert.equal(view.empty.hidden, false);
});

test('A V2 não expõe nem habilita a exportação da árvore de projeto', () => {
  for (const [, file] of index.matchAll(/src="\/static\/(v2-[^"]+\.js)"/g)) {
    assert.doesNotMatch(read(file), /exportProject\b|\/export\b|LIA_ENABLE_TREE_EXPORT/, file);
  }
  assert.doesNotMatch(read('app.js'), /exportProject\b|\/export\b|LIA_ENABLE_TREE_EXPORT/);
});

// A interface pode tratar erros de fetch. Confira também chamadas que ela absorveu.
const treeExports = [];
test.afterEach(() => {
  assert.deepEqual(treeExports.splice(0), [], 'Os fluxos V2 devem funcionar sem exportar a árvore');
});

// Executa a shell junto com o roteador real. Cada caso tem um documento novo.
const classicStudio = (hash, compact) => studio(hash, compact, '?classic=1');
function studio(hash, compact = false, search = '', preferences = {theme:'dark', scale:100}, storage) {
  const files = ['v2-components.js', 'v2-composer.js', 'v2-project-dialog.js', 'v2-settings.js', 'v2-library.js', 'v2-shell.js', 'app.js'];
  assert.deepEqual([...index.matchAll(/src="\/static\/([^"]+)"/g)].slice(-files.length).map(m => m[1]), files);
  assert.match(index, /<body class="shell-v2"/);
  assert.match(index, /<nav id="v2-sidebar"[^>]* hidden>/);
  const nodes = {};
  for (const id of ['view', 'toast', 'shell-context', 'switch-shell', 'v2-sidebar']) {
    nodes[id] = Object.assign(new Element('div'), {id});
  }
  const sidebar = nodes['v2-sidebar'];
  sidebar.hidden = true;
  const button = nodes['switch-shell'];
  button.hidden = true;
  const body = new Element('body');
  const calls = [];
  const payloads = [];
  const location = {hash, search};
  // A troca de innerHTML invalida os controles antigos, como no navegador.
  const mounted = new Set();
  let radios = [];
  let projectLabels = [];
  const markup = {
    get() { return this.html; },
    set(html) {
      this.replaceChildren();
      this.html = html;
      projectLabels = [...html.matchAll(/<(\w+)[^>]* data-project-name="([^"]+)">([^<]*)</g)]
        .map(([, tag, id, text]) => {
          const label = new Element(tag);
          label.dataset.projectName = id;
          label.textContent = text;
          return label;
        });
      for (const id of mounted) delete nodes[id];
      mounted.clear();
      for (const [, name, attrs] of html.matchAll(/<details class="(project-tools|project-support)"([^>]*)>/g)) {
        const panel = new Element('details');
        panel.classList.add(name);
        panel.open = /\bopen\b/.test(attrs);
        this.append(panel);
      }
      for (const [, tag, id, attrs] of html.matchAll(/<(\w+)[^>]*?\sid="([^"]+)"([^>]*)>/g)) {
        if (!/^(v2-home|v2-project-details|v2-settings|classic-|np-|newproj|bootstrap-fields|b-|doc-|dec-select|lia-chat-|reopen-project|mode-sel|combo-json|gateway-|skill-|handoff-|history-task)/.test(id)) continue;
        assert.ok(!mounted.has(id), 'id duplicado: ' + id);
        mounted.add(id);
        nodes[id] = Object.assign(new Element(tag), {id, hidden: /\bhidden\b/.test(attrs), value: ''});
        if (id === 'handoff-preview') nodes[id].style = {};
        const parent = id.startsWith('np-') && id !== 'np-intent' ? nodes.newproj :
          id.startsWith('b-') ? nodes['bootstrap-fields'] : null;
        (parent || this).append(nodes[id]);
        if (id === 'skill-content') nodes[id].value = html.match(/id="skill-content"[^>]*>([^<]*)<\/textarea>/)[1];
        if (id.startsWith('gateway-')) nodes[id].value = attrs.match(/value="([^"]*)"/)?.[1] ?? '';
        if (tag === 'select') {
          const options = html.split('id="' + id + '"')[1].split('</select>')[0];
          for (const [, attrs, text] of options.matchAll(/<option([^>]*)>([^<]*)<\/option>/g)) {
            const value = attrs.match(/value="([^"]*)"/)?.[1] ?? text;
            nodes[id].append(Object.assign(new Element('option'), {value, textContent: text}));
            if (nodes[id].children.length === 1 || attrs.includes('selected')) nodes[id].value = value;
          }
        }
      }
      for (const [, i] of html.matchAll(/class="recover-btn" data-i="(\d+)"/g)) {
        const restore = new Element('button');
        restore.classList.add('recover-btn');
        restore.dataset.i = i;
        this.append(restore);
      }
      if (!html.includes('name="np-route"')) return;
      radios = [...html.matchAll(/name="np-route" value="(\w+)"([^>]*)>/g)].map(([, value, attrs]) => {
        const radio = Object.assign(new Element('input'), {value, checked: /\bchecked\b/.test(attrs)});
        radio.addEventListener('click', () => {
          for (const other of radios) other.checked = other === radio;
        });
        nodes.newproj.append(radio);
        return radio;
      });
    }
  };
  Object.defineProperty(nodes.view, 'innerHTML', markup);
  // O diálogo estático do index não pertence ao ciclo de vida de #view.
  const dialogHTML = index.match(/<dialog id="newproj"[\s\S]*?<\/dialog>/)[0];
  markup.set.call(new Element('body'), dialogHTML);
  mounted.clear();
  const find = (node, id) => node?.id === id ? node :
    node?.children?.map(child => find(child, id)).find(Boolean);
  const media = Object.assign(new EventTarget(), {matches: compact});
  const light = Object.assign(new EventTarget(), {matches: false});
  const window = Object.assign(new EventTarget(), {matchMedia: query => {
    if (query === '(prefers-color-scheme: light)') return light;
    assert.equal(query, '(max-width: 1100px)');
    return media;
  }});
  for (const store of ['localStorage', 'sessionStorage']) {
    window[store] = {
      getItem: () => null,
      setItem: () => calls.push(['setItem', store]),
      removeItem: () => calls.push(['removeItem', store]),
      clear: () => calls.push(['clear', store]),
    };
  }
  if (storage) window.localStorage = storage;
  const fixtures = {
    '/api/preferences': preferences,
    '/api/agent-accounts': {accounts: [], agents: []},
    '/api/projects': {projects: [{id: 'a', name: unsafe}, {id: 'ab', name: 'Outro', archived: true}]},
    '/api/projects/ab': {entry: {name: 'Nome atual', archived: true}, stage_gate: {stage: 'preparation', blockers: []}},
    '/api/projects/ab/agent-runtime': {enabled: false},
    '/api/skills': {skills: []},
    '/api/storage/health': {issues: []},
  };
  const context = vm.createContext({
    Option: function(textContent, value) { return Object.assign(new Element('option'), {textContent, value}); },
    window, location, localStorage: window.localStorage, sessionStorage: window.sessionStorage,
    AbortController, clearTimeout, setTimeout: () => 1, confirm: () => false,
    document: {...document, body, documentElement:{clientWidth:800}, getElementById: id => nodes[id] || find(nodes['v2-home'], id) ||
      find(nodes['v2-settings'], id) || find(nodes['v2-settings'], 'v2-accounts')?.accountNodes?.[id],
      addEventListener: (type, callback) => body.addEventListener(type, callback),
      get activeElement() { return focused; },
      querySelector(selector) {
        if (selector === 'input[name="np-route"]:checked') return radios.find(r => r.checked) || null;
        if (selector === 'input[name="np-route"]') return radios[0] || null;
        return null;
      },
      querySelectorAll(selector) {
        if (selector === '#view .recover-btn') return nodes.view.children.filter(el => el.classes.includes('recover-btn'));
        if (selector === '[data-project-name]') return projectLabels;
        if (selector === 'input[name="np-route"]') return radios;
        if (selector === '#bootstrap-fields input, #bootstrap-fields textarea')
          return nodes['bootstrap-fields']?.children.filter(el => ['input','textarea'].includes(el.tag)) || [];
        return [];
      }},
    fetch: async (url, options = {}) => {
      if (/^\/api\/projects\/[^/]+\/export(?:[/?#]|$)/.test(url)) treeExports.push(url);
      calls.push([options.method || 'GET', url]);
      payloads.push(options.body && JSON.parse(options.body));
      const data = await fixtures[url];
      if (data instanceof Response) return data;
      return {ok: !!data, json: async () => data ? structuredClone(data) : {error: 'Indisponível'}};
    },
  });
  for (const file of ['agent-accounts.js', ...files]) vm.runInContext(read(file), context, {filename: file});
  return {nodes, sidebar, button, body, calls, payloads, fixtures, location, window, media, light, context,
    canLeave() {
      assert.equal(getEventListeners(window, 'beforeunload').length, 1);
      return window.dispatchEvent(new Event('beforeunload', {cancelable: true}));
    },
    async go(next) {
      location.hash = next;
      window.dispatchEvent(new Event('hashchange'));
      await settle();
    }};
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const click = el => el.dispatchEvent(new Event('click'));
async function localConfirmation(context, accept = true) {
  const dialog = context.document.body.children.at(-1);
  assert.equal(dialog.tag, 'dialog');
  assert.match(dialog.children[1].textContent, /nuvem e gerar custos/);
  if (accept) click(dialog.children.at(-1));
  else dialog.requestClose();
  await settle();
}
const readPreferences = ['GET', '/api/preferences'];

function descendants(node) {
  return [node, ...node.children.flatMap(descendants)];
}
const visibleText = node => node.hidden ? '' : [node.textContent, ...node.children.map(visibleText)].join(' ');

test('A lateral começa oculta no HTML e só aparece ao iniciar a V2', async () => {
  const v2 = studio('#/home');
  await settle();
  assert.equal(v2.sidebar.hidden, false);

  const classic = classicStudio('#/home');
  await settle();
  assert.equal(classic.sidebar.hidden, true);
});

test('P0 • percurso pela raiz, criação e retomada com o roteador real', async t => {
  const app = studio('');
  await settle();
  const {nodes, sidebar, button, context, fixtures, location, go} = app;
  const manual = sidebar.hidden;
  if (manual) click(button);
  const home = nodes['v2-home'];
  assert.equal(home.children[1].children.length, 6);
  const recent = home.children[2].children[1].children[0].children[0];
  const lateral = sidebar.children[3].children[0];
  click(context.document.getElementById('v2-app'));
  assert.equal(nodes.newproj.open, true);
  const inline = nodes.view.contains(nodes.newproj);
  assert.equal(inline, false);
  nodes['np-name'].value = 'Atlas';
  context.document.querySelectorAll('input[name="np-route"]')[0].checked = true;
  fixtures['/api/projects'] = {id: 'novo'};
  await context.createProject();
  t.diagnostic(JSON.stringify({manual, inline, criar: location.hash, recente: recent.href, lateral: lateral.href}));
  assert.equal(location.hash, '#/project/novo', 'Destino da criação');
  assert.equal(recent.href, '#/project/a', 'Destino dos recentes');
  assert.equal(lateral.href, '#/project/a', 'Destino da lateral');
  assert.equal(manual, false, 'A raiz precisa abrir o Início sem ativação manual');
  assert.ok(button.hidden && nodes['classic-start'].hidden && nodes['classic-end'].hidden);
  assert.equal(nodes['shell-context'].textContent, 'Início');
  const reloaded = studio('');
  await settle();
  assert.ok(!reloaded.sidebar.hidden && !reloaded.nodes['v2-home'].hidden);
  fixtures['/api/projects/novo'] = {entry: {name: 'Atlas', project_type: 'app'}, docs: [],
    stage_gate: {stage: 'preparation', blockers: []}};
  fixtures['/api/projects/novo/agent-runtime'] = {enabled: false};
  fixtures['/api/projects/a'] = {entry: {name: 'Aurora', project_type: 'app'}, docs: [],
    stage_gate: {stage: 'mvp', blockers: []}};
  fixtures['/api/projects/a/agent-runtime'] = {enabled: false};
  for (const [route, id, name, marker] of [
    [location.hash, 'novo', 'Atlas', /<h1 data-project-name="[^"]+">/],
    ['#/project/novo/bootstrap', 'novo', 'Atlas', /bootstrap-fields/],
    [recent.href, 'a', 'Aurora', /lia-chat-prompt/],
    ['#/project/novo/stage/production', 'novo', 'Atlas', /O que falta produzir/],
    [lateral.href, 'a', 'Aurora', /lia-chat-prompt/],
    ['#/project/novo/conversa/production', 'novo', 'Atlas', /conversation-panel/],
  ]) {
    await go(route);
    assert.equal(location.hash, route);
    assert.equal(nodes['shell-context'].textContent, name);
    assert.deepEqual(sidebar.children[3].children.filter(a => a.attrs['aria-current']).map(a => a.dataset.projectId), [id]);
    assert.match(nodes.view.innerHTML, marker);
    if (route.includes('/conversa/')) assert.ok(!nodes['lia-chat-prompt'], 'envio ao agente separado do Chat');
    assert.doesNotMatch(nodes.view.innerHTML, /context-panel|context-home|back-link|TODAS AS ÁREAS|NESTA FASE/);
    assert.match(nodes.view.innerHTML, /Ferramentas do projeto/);
    assert.equal(nodes.view.querySelector('.project-tools').open, false);
    if (route === '#/project/' + id) assert.equal(nodes.view.querySelector('.project-support'), null);
    else {
      assert.equal(nodes.view.querySelector('.project-support').open, false);
      assert.ok(nodes.view.innerHTML.includes('href="#/project/' + id + '">Voltar ao Chat'));
    }
    assert.ok(nodes.view.innerHTML.includes('#/project/' + id + '/docs/'));
    assert.doesNotMatch(nodes.view.innerHTML, /#\/project\/(?:novo|a)\/(?:godot|gameplay-loop|export)/);
  }
});

function chatFixture(id, project_type) {
  return {entry:{id, name:'Estudo ' + id, ...(project_type && {project_type})},
    stage_gate:{stage:'production', blockers:['revisão'], history:['preparation']},
    modules:[{name:'Conversas', tasks:[{name:'Conversa livre'}]}], runs:[{status:'running'}]};
}

async function parityStudio() {
  const app = studio('');
  await settle();
  for (const id of ['a', 'b']) {
    const path = '/api/projects/' + id;
    const data = chatFixture(id, id === 'a' ? 'app' : 'research');
    data.entry.revision = 'r1';
    data.docs = ['SCOPE.md', 'DECISIONS.md'];
    data.modules = [{id:'m', name:'M', tasks:[{id:'t', name:'T'}]}];
    app.fixtures[path] = data;
    app.fixtures[path + '/agent-runtime'] = {enabled:false};
    app.fixtures[path + '/handoff'] = {exists:false};
    app.fixtures[path + '/runs'] = {runs:[{id:'r', module_id:'m', task_id:'t', status:'completed'}]};
    for (const doc of data.docs) app.fixtures[path + '/docs/' + doc] = {content:id + doc};
  }
  app.fixtures['/api/projects'] = {projects:['a','b'].map(id => app.fixtures['/api/projects/' + id].entry)};
  app.fixtures['/api/storage/health'] = {issues:[{name:'qa.json', project_id:'a', backup_available:true}]};
  await app.go('#/home');
  return app;
}

test('P0.6 • atalhos equivalentes, links salvos, conflito e retorno ao Chat do mesmo projeto', async () => {
  const {nodes, sidebar, body, fixtures, calls, go, canLeave} = await parityStudio();
  assert.deepEqual(sidebar.children.filter(el => el.tag === 'a').map(el => el.href),
    ['#/home', '#/skills', '#/config/v2/general']);
  await go(sidebar.children.find(el => el.href === '#/skills').href);
  await go(descendants(nodes.view).find(el => el.href === '#/skills/new').href);
  assert.ok(descendants(nodes.view).some(el => el.tag === 'textarea'));
  const settings = sidebar.children.find(el => el.href === '#/config/v2/general');
  assert.equal(settings.attrs['aria-label'], 'Configurações');
  await go(settings.href);
  assert.equal(checkSettings(nodes, 0).links[0].href, '#/config');
  click(checkSettings(nodes, 0).tabs[4]);
  const recovery = checkSettings(nodes, 4).links[0];
  assert.equal(recovery.textContent, 'Verificar integridade e recuperação');
  await go(recovery.href);
  assert.match(nodes.view.innerHTML, /Restaurar backup/);

  await go('#/project/a/runs/mvp/task/m/t');
  assert.equal(nodes['history-task'].value, 'm/t');
  assert.match(nodes.view.innerHTML, /href="#\/project\/a\/runs\/mvp\/run\/r"/);
  const back = () => go(nodes.view.innerHTML.match(/href="([^"]+)">Voltar ao Chat/)[1]);
  const tool = key => go(nodes.view.innerHTML.match(new RegExp('href="(#/project/a/' + key + '/production)"'))[1]);
  await back();
  assert.equal(nodes['shell-context'].textContent, 'Estudo a');
  editGeneral(nodes['lia-chat-prompt'], 'Mensagem de A');
  await tool('docs');
  assert.doesNotMatch(nodes.view.innerHTML, /lia-chat-(prompt|probe|send)/);
  nodes['doc-sel'].value = 'DECISIONS.md';
  await nodes['doc-sel'].onchange();
  const editor = nodes['doc-content'];
  editor.value = 'Documento em edição';
  editor.oninput();
  const open = () => inspectProject(body, nodes['v2-project-details'].children[0]);
  const form = open();
  editGeneral(form.description, 'Minha descrição');
  const current = {...fixtures['/api/projects/a'].entry, name:'Alteração externa', revision:'r2'};
  fixtures['/api/projects/a/general'] = Response.json({current}, {status:409});
  activateControl(form.save);
  await settle();
  assert.match(form.status.textContent, /projeto mudou/);
  assert.equal(form.description.value, 'Minha descrição');
  fixtures['/api/projects/a'].entry = current;
  pressEscape(form.dialog);
  assert.equal(nodes['doc-content'], editor);
  await back();
  assert.equal(nodes['lia-chat-prompt'].value, 'Mensagem de A');
  await tool('bootstrap');
  nodes['b-idea'].value = 'Ideia de A';
  await back();
  assert.equal(nodes['lia-chat-prompt'].value, 'Mensagem de A');
  await tool('agents');
  assert.equal(nodes.view.innerHTML.match(/href="#\/project\/a\/conversa\/production"/g).length, 1);
  await go('#/project/b/docs/mvp');
  assert.equal(nodes['doc-content'].value, 'bSCOPE.md');
  await back();
  assert.equal(nodes['lia-chat-prompt'].value, '');
  // O índice pode passar a listar só os documentos já gravados.
  fixtures['/api/projects/a'].docs = ['SCOPE.md'];
  await go('#/project/a/docs/production');
  assert.equal(nodes['doc-sel'].value, 'DECISIONS.md');
  assert.equal(nodes['doc-content'].value, 'Documento em edição');
  const resumed = open();
  assert.equal(resumed.description.value, 'Minha descrição');
  assert.match(resumed.status.textContent, /projeto mudou/);
  pressEscape(resumed.dialog);
  await tool('bootstrap');
  assert.equal(nodes['b-idea'].value, 'Ideia de A');
  await back();
  assert.equal(nodes['lia-chat-prompt'].value, 'Mensagem de A');
  assert.equal(canLeave(), false);
  assert.deepEqual(calls.filter(([method]) => method !== 'GET'), [['PUT','/api/projects/a/general']]);
});

test('P0.6 • links de leitura não descobrem CLIs nem reconciliam execuções', async () => {
  const {fixtures, nodes, go, calls, body, context} = await parityStudio();
  const path = '/api/projects/a';
  delete fixtures[path].entry.project_type; // índice antigo, sem tipo
  fixtures[path + '/agent-runtime'] = {enabled:true, agents:{codex:{model:'Fictício'}}};
  // Os três links usam o mesmo GET cuja paridade em disco é verificada em test_project_journey_parity.
  for (const [route, heading] of [
    ['stage/production', 'Como evoluir sem perder o rumo?'],
    ['overview', 'Visão geral'],
    ['plan', 'Plano — módulos e tarefas'],
  ]) {
    const start = calls.length;
    await go('#/project/a/' + route);
    assert.ok(nodes.view.innerHTML.includes('<h1>' + heading + '</h1>'), route);
    assert.deepEqual(calls.slice(start), [['GET', path]], route);
  }
  fixtures[path + '/gameplay-loop'] = {observations:[]};
  fixtures[path + '/godot'] = {};
  fixtures[path + '/vertical-slice'] = {tasks:[]};
  fixtures[path + '/assets'] = {assets:[]};
  fixtures[path + '/evidence'] = {evidence:[]};
  for (const [section] of vm.runInContext('SECTIONS', context)) {
    if (['agents', 'conversa'].includes(section)) continue;
    const start = calls.length;
    await go('#/project/a/' + section + '/delivery');
    assert.ok(calls.slice(start).every(([method, url]) => method === 'GET' && !url.includes('agent-')), section);
    assert.ok(nodes.view.innerHTML.includes('/' + section + '/delivery" aria-current="page"'), section);
    assert.match(nodes.view.innerHTML, /Voltar ao Chat/);
    assert.doesNotMatch(nodes.view.innerHTML, /lia-chat-prompt/);
  }
  const {tabs, dialog} = inspectProject(body, nodes['v2-project-details'].children[0]);
  assert.ok(calls.every(([method, url]) => method === 'GET' && !url.includes('agent-')));
  click(tabs[1]);
  await settle();
  assert.match(visibleText(dialog), /Fictício/);
  assert.deepEqual(calls.filter(([,url]) => url.includes('agent-')), [['GET',path + '/agent-runtime']]);
});

test('P0.6 • sair do painel antes da resposta do runtime impede a reconciliação tardia', async () => {
  const {fixtures, go, calls} = await parityStudio();
  const path = '/api/projects/a';
  delete fixtures[path].entry.project_type;
  let finish;
  fixtures[path + '/agent-runtime'] = new Promise(resolve => { finish = resolve; });
  await go('#/project/a/agents');
  assert.deepEqual(calls.at(-1), ['GET', path + '/agent-runtime']);
  await go('#/project/a/plan');
  finish({enabled:true});
  await settle();
  assert.ok(!calls.some(([,url]) => url.endsWith('/agent-runs')));
});

test('P0.6 • arquivar pela lista e reabrir pelo Chat conserva a edição e o projeto selecionado', async () => {
  const {nodes, fixtures, go, calls, sidebar} = await parityStudio();
  const project = fixtures['/api/projects/a'].entry;
  await go('#/project/a');
  editGeneral(nodes['lia-chat-prompt'], 'Rascunho antes de arquivar');
  await go('#/home');
  const [heading, , list] = nodes['v2-home'].children[2].children;
  click(heading.children[1]);
  const [, archive] = list.children[0].children;
  assert.equal(archive.textContent, 'Arquivar');
  fixtures['/api/projects/a/archive'] = Object.assign(project, {archived:true});
  click(archive);
  await settle();
  const archived = sidebar.children[3].children.find(el => el.dataset.projectId === 'a');
  assert.match(archived.title, /arquivado/);
  await go(archived.href);
  assert.ok(!nodes['lia-chat-prompt']);
  fixtures['/api/projects/a/reopen'] = Object.assign(project, {archived:false});
  click(nodes['reopen-project']);
  await settle();
  assert.equal(nodes['lia-chat-prompt'].value, 'Rascunho antes de arquivar');
  assert.deepEqual(sidebar.children[3].children.filter(el => el.attrs['aria-current']).map(el => el.dataset.projectId), ['a']);
  assert.deepEqual(calls.filter(([method]) => method !== 'GET'), [
    ['POST','/api/projects/a/archive'], ['POST','/api/projects/a/reopen'],
  ]);
});

for (const action of ['preview', 'save', 'recover']) {
  test('P0.6 • resposta tardia de ' + action + ' em A não altera a tela de B', async () => {
    const {nodes, context, window, fixtures, go, location} = await parityStudio();
    let finish;
    const delayed = new Promise(resolve => { finish = resolve; });
    context.confirm = () => true;
    let request;
    if (action === 'recover') {
      await go('#/recovery');
      fixtures['/api/storage/recover'] = delayed;
      request = context.document.querySelectorAll('#view .recover-btn')[0].onclick();
    } else {
      await go('#/project/a/handoff/mvp');
      const path = '/api/projects/a/handoff';
      fixtures[path + '/preview'] = action === 'preview' ? delayed : {digest:'a', content:'Prévia A'};
      request = window.previewHandoff();
      if (action === 'save') {
        await request;
        fixtures[path] = delayed;
        request = window.saveHandoff();
      }
    }
    await go('#/project/b/handoff/delivery');
    const preview = nodes['handoff-preview'];
    const notice = nodes.toast.textContent;
    finish({digest:'a', content:'Prévia A'});
    await request;
    await settle();
    assert.equal(location.hash, '#/project/b/handoff/delivery');
    assert.equal(nodes['shell-context'].textContent, 'Estudo b');
    assert.ok(preview === nodes['handoff-preview']);
    assert.notEqual(preview.textContent, 'Prévia A');
    assert.equal(nodes.toast.textContent, notice);
  });
}

test('P0.3 • Ver todos e a criação mantêm a entrada do Início fora do conteúdo rolável', async () => {
  const {nodes, fixtures, context} = studio('');
  await settle();
  const field = nodes['np-intent'];
  const strip = field.parent;
  assert.equal(strip.parent, nodes.view, 'faixa irmã do conteúdo central');
  assert.match(strip.className, /v2-composer/);
  const all = nodes['v2-home'].children[2].children[0].children[1];
  field.value = 'Uma linha\n'.repeat(24);
  click(all);
  assert.equal(all.attrs['aria-expanded'], 'true');
  fixtures['/api/start-routes/recommend'] = new Response(JSON.stringify({error:'Erro '.repeat(100)}), {status:400});
  click(strip.children.at(-1));
  await settle();
  assert.match(nodes['np-suggestion'].textContent, /Não foi possível/);
  assert.ok(!strip.contains(nodes['np-suggestion']));
  assert.ok(nodes.newproj.open && nodes.newproj.contains(nodes['np-suggestion']));
  context.hideNewProject();
  assert.equal(field.parent, strip);
  assert.equal(field.value, 'Uma linha\n'.repeat(24));
});

test('P0.3 • Chat separa a entrada do histórico, avisos e ferramentas ao retomar o projeto', async () => {
  const {nodes, fixtures, context, go} = studio('');
  await settle();
  fixtures['/api/projects/a'] = chatFixture('a', 'app');
  const chat = context.projectChat('a');
  chat.turns = Array.from({length:100}, (_,i) => 'Turno ' + i);
  chat.draft = 'Texto\n'.repeat(20);
  await go('#/project/a');
  const [middle, strip] = nodes.view.innerHTML.split('<section class="v2-composer"');
  assert.ok(strip, 'faixa do Chat');
  for (const token of ['project-tools', 'lia-chat-log', 'lia-chat-status']) assert.ok(middle.includes(token));
  assert.match(strip, /id="lia-chat-prompt"[\s\S]*id="lia-chat-send"/);
  assert.equal(nodes['lia-chat-prompt'].value, chat.draft);
  assert.match(nodes['lia-chat-log'].textContent, /Turno 99$/);
  assert.ok(nodes['lia-chat-send'].disabled);
  await go('#/project/ab');
  assert.doesNotMatch(nodes.view.innerHTML, /v2-composer/);
});

test('P0.2 • Chat passivo nos seis tipos e no legado, mesmo com painéis salvos abertos', async () => {
  const {nodes, sidebar, calls, fixtures, go, context, location} = studio('', false, '', undefined,
    {getItem: () => 'false', setItem: assert.fail});
  await settle();
  const ids = ['game','app','sdk','research','art','other',undefined];
  for (const kind of ids) {
    const id = kind || 'legado', path = '/api/projects/' + id;
    fixtures[path] = chatFixture(id, kind);
    fixtures[path + '/agent-runtime'] = {enabled:true};
    const start = calls.length;
    await go('#/project/' + id);
    assert.equal(nodes['shell-context'].textContent, 'Estudo ' + id);
    assert.equal(sidebar.children[3].children.find(a => a.attrs['aria-current']).dataset.projectId, id);
    const html = nodes.view.innerHTML;
    assert.match(html, /<h1 data-project-name="[^"]+">/);
    assert.match(nodes['v2-project-details'].children[0].attrs['aria-label'], /Configurar.*Estudo/);
    assert.doesNotMatch(html, /stage-landing|stage-pipeline|agent-panel|conversation-panel|project-support|exec-task/);
    assert.equal(nodes.view.querySelector('.project-tools').open, false);
    for (const tool of ['stage','bootstrap','docs','plan','execute','agents','conversa','runs','config']) {
      assert.ok(html.includes('href="#/project/' + id + '/' + tool + '/production"'), tool);
    }
    assert.equal(html.includes('/godot/'), !kind || kind === 'game');
    assert.match(nodes['lia-chat-status'].textContent, /indisponível/i);
    assert.ok(nodes['lia-chat-send'].disabled && !nodes['lia-chat-prompt'].disabled);
    assert.deepEqual(calls.slice(start), [['GET',path]]);
  }
  await go('#/home');
  fixtures['/api/example'] = {id:'exemplo'};
  fixtures['/api/projects/exemplo'] = chatFixture('exemplo');
  await context.loadExample();
  assert.equal(location.hash, '#/project/exemplo');
  await go(location.hash);
  assert.equal(nodes['shell-context'].textContent, 'Estudo exemplo');
  assert.ok(nodes['lia-chat-prompt']);
});

test('A consulta de conversa preserva o status e a causa do conflito', async () => {
  const {fixtures, context} = studio('');
  await settle();
  const url = '/api/projects/a/conversation';
  fixtures[url] = new Response('{"blocker":{"code":"submission_in_progress"}}', {status:409});
  await assert.rejects(context.api('POST', url, {action:'refresh'}), {status:409, code:'submission_in_progress'});
});

test('Chat local acompanha a resposta apenas se a leitura estava no fim', async () => {
  for (const [up, height, expected] of [[false, 490, 290], [true, 490, 60], [false, 950, 400], [true, 950, 60]]) {
    const {nodes, fixtures, context, go} = studio('');
    await settle();
    fixtures['/api/projects/a'] = chatFixture('a', 'app');
    await go('#/project/a');
    const scroll = nodes['lia-chat-scroll'];
    const log = nodes['lia-chat-log'];
    scroll.clientHeight = 200;
    scroll.scrollTop = 0;
    scroll.getBoundingClientRect = () => ({top:40});
    context.window.LiaConversation = {message: text => Object.assign(new Element('div'), {
      textContent:text, getBoundingClientRect: () => ({top:440 - scroll.scrollTop})
    })};
    Object.defineProperty(scroll, 'scrollHeight', {get: () =>
      visibleText(log).includes('Resposta') ? height : visibleText(log).includes('Pedido') ? 400 : 200});
    nodes['lia-chat-model'].add(new context.Option('Local', 'Local'));
    nodes['lia-chat-model'].value = 'Local';
    editGeneral(nodes['lia-chat-prompt'], 'Pedido');
    let finish;
    fixtures['/api/providers/local-model/chat'] = new Promise(done => { finish = done; });
    click(nodes['lia-chat-send']);
    await localConfirmation(context);
    scroll.scrollTop = up ? 60 : 200;
    finish({answer:'Resposta'});
    await settle();
    assert.equal(scroll.scrollTop, expected);
  }
});

test('Chat local conta pontos de código sem truncar emojis', async () => {
  const {nodes, fixtures, go, context} = studio('');
  await settle();
  fixtures['/api/projects/a'] = chatFixture('a', 'app');
  await go('#/project/a');
  assert.doesNotMatch(nodes.view.innerHTML, /id="lia-chat-prompt"[^>]*maxlength/);
  nodes['lia-chat-model'].add(new context.Option('Local', 'Local'));
  nodes['lia-chat-model'].value = 'Local';
  const text = '😀'.repeat(1001) + 'a'.repeat(999);
  editGeneral(nodes['lia-chat-prompt'], text);
  assert.equal(nodes['lia-chat-send'].disabled, false);
  editGeneral(nodes['lia-chat-prompt'], text + '😀');
  assert.equal(nodes['lia-chat-send'].disabled, true);
  assert.match(nodes['lia-chat-status'].textContent, /2\.000/);
});

test('P0.2 • rascunhos, discussão e respostas tardias ficam no ID de origem, sem efeitos no plano', async () => {
  const {nodes, fixtures, context, calls, payloads, go, canLeave} = studio('');
  await settle();
  const a = '/api/projects/a', b = '/api/projects/b';
  fixtures[a] = chatFixture('a', 'game');
  fixtures[b] = chatFixture('b', 'app');
  const local = '/api/providers/local-model/';
  const start = calls.length;
  const write = text => {
    const field = nodes['lia-chat-prompt'];
    field.value = text;
    field.dispatchEvent(new Event('input'));
  };
  await go('#/project/a');
  write('Texto de A');
  await go('#/project/b');
  assert.equal(nodes['lia-chat-prompt'].value, '');
  assert.equal(canLeave(), false);
  write('Texto de B');
  await go('#/project/a');
  assert.equal(nodes['lia-chat-prompt'].value, 'Texto de A');
  assert.deepEqual(calls.slice(start), [['GET',a],['GET',b],['GET',a]]);
  fixtures[local + 'probe'] = {models:['Fictício'], message:'Disponível'};
  click(nodes['lia-chat-probe']);
  await settle();
  nodes['lia-chat-model'].value = 'Fictício';
  nodes['lia-chat-model'].dispatchEvent(new Event('change'));
  let finish;
  fixtures[local + 'chat'] = new Promise(resolve => { finish = resolve; });
  assert.equal(nodes['lia-chat-send'].disabled, false);
  click(nodes['lia-chat-send']);
  await localConfirmation(context, false);
  assert.equal(calls.at(-1)[1], local + 'probe');
  click(nodes['lia-chat-send']);
  assert.match(context.document.body.children.at(-1).children[1].textContent, /Fictício/);
  await localConfirmation(context);
  assert.deepEqual(payloads.at(-1), {prompt:'Texto de A',model:'Fictício',confirm:true});
  write('Próximo texto de A');
  await go('#/project/b');
  const draftB = nodes['lia-chat-prompt'];
  assert.equal(draftB.value, 'Texto de B');
  finish({answer:'Resposta de A <img>', warning:'Simulação'});
  await settle();
  assert.equal(nodes['lia-chat-prompt'], draftB);
  assert.equal(draftB.value, 'Texto de B');
  assert.ok(nodes['lia-chat-send'].disabled);
  assert.doesNotMatch(visibleText(nodes['lia-chat-log']), /Resposta de A|Texto de A/);
  await go('#/project/a');
  assert.equal(nodes['lia-chat-prompt'].value, 'Próximo texto de A');
  assert.match(visibleText(nodes['lia-chat-log']), /Texto de A.*Resposta de A <img>/s);
  assert.deepEqual(calls.slice(start+3), [['POST',local+'probe'],['POST',local+'chat'],['GET',b],['GET',a]]);
});

test('P0.2 • voltar a A antes da resposta preserva a edição e o erro fica em A', async () => {
  const {nodes, fixtures, context, go, calls} = studio('');
  await settle();
  fixtures['/api/projects/a'] = chatFixture('a', 'sdk');
  fixtures['/api/projects/b'] = chatFixture('b', 'other');
  const local = '/api/providers/local-model/';
  fixtures[local + 'probe'] = {models:['Fictício']};
  let finish;
  fixtures[local + 'chat'] = new Promise(resolve => { finish = resolve; });
  await go('#/project/a');
  click(nodes['lia-chat-probe']);
  await settle();
  nodes['lia-chat-model'].value = 'Fictício';
  nodes['lia-chat-model'].dispatchEvent(new Event('change'));
  nodes['lia-chat-prompt'].value = 'Primeira';
  nodes['lia-chat-prompt'].dispatchEvent(new Event('input'));
  click(nodes['lia-chat-send']);
  await localConfirmation(context);
  await go('#/project/b');
  await go('#/project/a');
  assert.match(nodes['lia-chat-status'].textContent, /Aguardando/);
  const draft = nodes['lia-chat-prompt'];
  draft.value = 'Revisão';
  draft.dispatchEvent(new Event('input'));
  finish(null);
  await settle();
  assert.equal(nodes['lia-chat-prompt'], draft);
  assert.equal(draft.value, 'Revisão');
  assert.match(nodes['lia-chat-status'].textContent, /Resposta indisponível/);
  await go('#/project/b');
  assert.doesNotMatch(nodes['lia-chat-status'].textContent, /Resposta indisponível/);
  assert.equal(nodes['lia-chat-prompt'].value, '');
  assert.deepEqual(calls.filter(([m]) => m !== 'GET'), [['POST',local+'probe'],['POST',local+'chat']]);
});

test('P0.2 • leitura atrasada não toma a seleção, e Geral não consulta agentes', async () => {
  const {nodes, body, fixtures, calls, go} = studio('');
  await settle();
  let finish;
  fixtures['/api/projects/a'] = new Promise(resolve => { finish = resolve; });
  fixtures['/api/projects/b'] = chatFixture('b', 'research');
  fixtures['/api/projects/b/agent-runtime'] = {enabled:true, agents:{codex:{model:'Fictício'}}};
  const start = calls.length;
  await go('#/project/a');
  await go('#/project/b');
  const draft = nodes['lia-chat-prompt'];
  finish(chatFixture('a', 'game'));
  await settle();
  assert.equal(nodes['lia-chat-prompt'], draft);
  assert.equal(nodes['shell-context'].textContent, 'Estudo b');
  const {dialog, tabs} = inspectProject(body, nodes['v2-project-details'].children[0]);
  assert.match(visibleText(dialog), /Estudo b/);
  assert.deepEqual(calls.slice(start), [['GET','/api/projects/a'],['GET','/api/projects/b']]);
  click(tabs[1]);
  await settle();
  assert.match(visibleText(dialog), /Fictício/);
  assert.deepEqual(calls.slice(start+2), [['GET','/api/projects/b/agent-runtime']]);
});

test('P0.2 • arquivado só permite reabrir, sem envio nem consulta ao provedor', async () => {
  const {nodes, fixtures, location, calls, go} = studio('');
  await settle();
  const path = '/api/projects/ab';
  const start = calls.length;
  await go('#/project/ab');
  assert.match(nodes.view.innerHTML, /Reabrir projeto/);
  assert.ok(!nodes['lia-chat-prompt'] && !nodes['lia-chat-send'] && !nodes['lia-chat-probe']);
  assert.deepEqual(calls.slice(start), [['GET',path]]);
  fixtures[path + '/reopen'] = {id:'ab'};
  fixtures[path].entry.archived = false;
  click(nodes['reopen-project']);
  await settle();
  assert.equal(location.hash, '#/project/ab');
  assert.ok(nodes['lia-chat-prompt'] && !nodes['reopen-project']);
  assert.deepEqual(calls.slice(start+1), [['POST',path+'/reopen'],['GET',path]]);
});

test('P0 • Ferramentas e Acompanhamento restauram as escolhas independentes após navegar e recarregar', async () => {
  const left = 'lia-ui-left-collapsed';
  const right = 'lia-ui-right-collapsed';
  const saved = new Map([[left, 'false'], [right, 'true']]);
  const writes = [];
  const storage = {
    getItem: key => saved.get(key) ?? null,
    setItem(key, value) { writes.push([key, value]); saved.set(key, value); },
  };
  const load = async () => {
    const app = studio('#/project/ab/stage', false, '', undefined, storage);
    await settle();
    return app;
  };
  const panels = app => ['.project-tools', '.project-support'].map(s => app.nodes.view.querySelector(s));
  const state = app => panels(app).map(panel => panel.open);
  const app = await load();
  assert.deepEqual(state(app), [true, false]);
  const [tools, support] = panels(app);
  tools.dispatchEvent(new Event('toggle')); // evento nativo da restauração de open
  assert.deepEqual(writes, []);
  tools.open = false;
  tools.dispatchEvent(new Event('toggle'));
  assert.deepEqual(writes, [[left, 'true']]);
  support.open = true;
  support.dispatchEvent(new Event('toggle'));
  assert.deepEqual(writes, [[left, 'true'], [right, 'false']]);
  await app.go('#/project/ab/stage/production');
  assert.deepEqual(state(app), [false, true]);
  tools.open = true;
  tools.dispatchEvent(new Event('toggle')); // painel da tela anterior já desmontado
  assert.deepEqual(state(await load()), [false, true]);
  assert.equal(writes.length, 2);
});

test('P0 • sem armazenamento os painéis começam fechados e mantêm escolhas na sessão', async () => {
  const blocked = () => { throw new Error('Armazenamento bloqueado'); };
  const {nodes, go} = studio('#/project/ab/stage', false, '', undefined, {getItem: blocked, setItem: blocked});
  await settle();
  const tools = nodes.view.querySelector('.project-tools');
  assert.equal(tools.open, false);
  assert.equal(nodes.view.querySelector('.project-support').open, false);
  tools.open = true;
  tools.dispatchEvent(new Event('toggle'));
  await go('#/project/ab/stage/mvp');
  assert.equal(nodes.view.querySelector('.project-tools').open, true);
  assert.equal(nodes.view.querySelector('.project-support').open, false);
});

async function library() {
  const app = classicStudio('#/home');
  await settle();
  const mine = {id: 'lia-user-123456abcdef', title: 'Revisão', origin: 'user',
    content: '# Revisão\nOriginal', revision: 'a'.repeat(64)};
  const hub = {id: 'lia-exemplo', title: unsafe, description: 'Análise de cenas', origin: 'hub',
    content: '---\ndescription: Análise de cenas\n---\n# ' + unsafe, revision: 'b'.repeat(64)};
  const list = {skills: [hub, mine].map(({content, revision, ...meta}) => meta)};
  const api = '/api/skills';
  const path = api + '/' + mine.id;
  const edit = '#/skills/' + mine.id + '/edit';
  Object.assign(app.fixtures, {[api]: list, [path]: mine, [api + '/' + hub.id]: hub});
  click(app.button);
  const all = () => descendants(app.nodes.view);
  const get = (tag, name) => {
    const matches = all().filter(el => el.tag === tag && (!name || el.textContent === name));
    assert.equal(matches.length, 1, tag + ' ' + (name || ''));
    return matches[0];
  };
  const search = () => all().find(el => el.type === 'search');
  const writes = () => app.calls.filter(([method]) => method !== 'GET');
  return {...app, list, mine, hub, api, path, edit, all, get, search, writes};
}
function typeSkill(input, value) {
  assert.ok(!input.disabled && !input.readOnly);
  assert.equal(getEventListeners(input, 'input').length, 1);
  input.value = value;
  input.dispatchEvent(new Event('input', {bubbles: true}));
}

test('Biblioteca V2 filtra metadados sem ler corpos e protege até o link /edit do Hub', async () => {
  const {calls, go, get, all, search, hub, api, fixtures, location, payloads, writes} = await library();
  await go('#/skills');
  const cards = () => all().filter(el => el.className?.split(' ').includes('v2-skill') && !el.hidden);
  assert.equal(cards().length, 2);
  typeSkill(search(), 'analise');
  assert.deepEqual(cards().map(el => el.href), ['#/skills/' + hub.id]);
  click(get('button', 'Minhas Skills · 1'));
  assert.equal(cards().length, 0);
  assert.equal(get('div', 'Nenhuma Skill corresponde à busca e à origem escolhida.').hidden, false);
  typeSkill(search(), 'REVISAO');
  assert.equal(cards().length, 1);
  click(get('button', 'Todas · 2'));
  typeSkill(search(), hub.id);
  assert.deepEqual(calls, [['GET', '/api/projects'], readPreferences, ['GET', api]]);
  await go(cards()[0].href + '/edit');
  assert.deepEqual(calls.slice(3), [['GET', api], ['GET', api + '/' + hub.id]]);
  assert.equal(search().value, hub.id);
  assert.equal(get('pre').textContent, hub.content);
  assert.ok(!all().some(el => ['img', 'textarea'].includes(el.tag) || el.href?.endsWith('/edit')));
  assert.equal(cards()[0].attrs['aria-current'], 'page');
  assert.deepEqual(writes(), []);
  fixtures[api] = {id: 'lia-user-000000000001'};
  const copy = get('button', 'Duplicar para editar');
  assert.equal(getEventListeners(copy, 'click').length, 1);
  copy.focus();
  click(copy);
  click(copy);
  await settle();
  assert.deepEqual(writes(), [['POST', api]]);
  assert.deepEqual(payloads.at(-1), {content: hub.content});
  assert.equal(location.hash, '#/skills/lia-user-000000000001/edit');
});

test('Biblioteca distingue vazio, ausência no índice e detalhe incompatível sem liberar ações', async () => {
  const {go, api, path, edit, fixtures, list, mine, hub, all, get, calls, writes} = await library();
  fixtures[api] = {skills: []};
  await go('#/skills');
  assert.ok(!get('div', 'Nenhuma Skill local ou verificada do Hub. Crie uma Skill para começar.').hidden);
  await go(edit);
  assert.ok(all().some(el => el.attrs.role === 'alert'));
  assert.ok(!calls.some(([, url]) => url === path));
  fixtures[api] = list;
  for (const data of [null, hub, {...mine, revision: ''}, {...mine, origin: 'hub'}]) {
    fixtures[path] = data;
    await go(edit);
    assert.ok(all().some(el => el.attrs.role === 'alert'));
    assert.ok(!all().some(el => ['textarea', 'pre'].includes(el.tag) || el.textContent === 'Duplicar para editar'));
    assert.equal(get('a', 'Fechar').href, '#/skills');
  }
  assert.deepEqual(writes(), []);
});

test('Rascunhos independentes sobrevivem à troca de shell, saída durante carga e resposta fora de ordem', async () => {
  const {go, fixtures, nodes, button, path, edit, api, list, mine, search, get, all, writes, window, context} = await library();
  await go('#/skills/new');
  const title = () => all().find(el => el.tag === 'input' && el.type !== 'search');
  typeSkill(title(), 'Título');
  typeSkill(get('textarea'), 'Instruções');
  click(button);
  await settle();
  assert.equal(nodes['skill-title'].value, 'Título');
  assert.equal(nodes['skill-content'].value, 'Instruções');
  typeSkill(nodes['skill-content'], 'Alterado na clássica');
  click(button);
  await settle();
  assert.equal(get('textarea').value, 'Alterado na clássica');
  await go(edit);
  typeSkill(get('textarea'), '# Rascunho local');
  await go('#/home');
  let resolveList;
  fixtures[api] = new Promise(resolve => { resolveList = resolve; });
  await go('#/skills/new');
  assert.ok(!all().some(el => el.tag === 'textarea'));
  await go('#/home');
  resolveList(list);
  await settle();
  assert.ok(nodes['v2-home']);
  await go('#/skills/new');
  assert.equal(title().value, 'Título');
  assert.equal(get('textarea').value, 'Alterado na clássica');
  let resolveOld;
  fixtures[path] = new Promise(resolve => { resolveOld = resolve; });
  await go(edit);
  const oldPanel = get('div', 'Carregando Skill…').parent;
  await go('#/skills');
  assert.ok(!nodes.view.contains(oldPanel));
  let resolveNew;
  fixtures[path] = new Promise(resolve => { resolveNew = resolve; });
  await go(edit);
  const input = search();
  input.focus();
  typeSkill(input, 'busca durante carga');
  resolveNew(mine);
  await settle();
  assert.equal(focused, input);
  assert.equal(search(), input);
  const field = get('textarea');
  assert.equal(field.value, '# Rascunho local');
  field.focus();
  typeSkill(field, '# Última edição');
  resolveOld({...mine, revision: 'c'.repeat(64)});
  await settle();
  assert.ok(!descendants(oldPanel).some(el => el.tag === 'textarea'), 'resposta obsoleta não monta editor');
  assert.equal(get('textarea'), field);
  assert.equal(focused, field);
  assert.equal(field.value, '# Última edição');
  assert.equal(getEventListeners(get('button', 'Salvar alterações'), 'click').length, 1);
  assert.equal(getEventListeners(button, 'click').length, 1);
  assert.equal(getEventListeners(window, 'hashchange').length, 1);
  fixtures[path] = {...mine, revision: 'c'.repeat(64)};
  await go('#/skills');
  await go(edit);
  assert.equal(get('textarea').value, '# Última edição');
  assert.ok(get('button', 'Salvar alterações').disabled);
  click(get('button', 'Salvar alterações')); // Nem o evento sintético pode ignorar a revisão.
  click(get('button', 'Descartar rascunho')); // Cancelar preserva o rascunho.
  await go(edit);
  assert.equal(get('textarea').value, '# Última edição');
  context.confirm = () => true;
  click(get('button', 'Descartar rascunho'));
  await go(edit);
  assert.equal(get('textarea').value, mine.content);
  assert.deepEqual(writes(), []);
});

test('PUT exige clique, conserva o texto em erro e não navega nem rouba foco após a resposta', async () => {
  const {go, edit, path, mine, fixtures, get, writes, payloads, search, location, window} = await library();
  const leave = () => window.dispatchEvent(new Event('beforeunload', {cancelable: true}));
  await go(edit);
  const save = get('button', 'Salvar alterações');
  const field = get('textarea');
  typeSkill(field, '# Novo texto');
  assert.equal(leave(), false);
  assert.deepEqual(writes(), []);
  fixtures[path] = null;
  save.focus();
  click(save);
  await settle();
  assert.equal(field.value, '# Novo texto');
  assert.equal(field.readOnly, false);
  assert.equal(location.hash, edit);
  let finish;
  fixtures[path] = new Promise(resolve => { finish = resolve; });
  click(save);
  click(save);
  assert.deepEqual(writes(), [['PUT', path], ['PUT', path]]);
  assert.deepEqual(payloads.at(-1), {revision: mine.revision, content: '# Novo texto'});
  search().focus();
  finish({...mine, content: '# Novo texto', revision: 'd'.repeat(64)});
  await settle();
  assert.equal(focused, search());
  assert.equal(location.hash, edit);
  assert.equal(get('a', 'Ver Skill salva').href, '#/skills/' + mine.id);
  assert.equal(leave(), true);
  await go('#/skills');
  await go(edit);
  assert.equal(get('textarea').value, '# Novo texto');
  assert.ok(!get('button', 'Salvar alterações').disabled);
});

test('Criação explícita enviada uma vez mesmo ao navegar e voltar durante o POST', async () => {
  const {go, api, list, get, fixtures, all, payloads, writes, location} = await library();
  await go('#/skills/new');
  typeSkill(all().find(el => el.tag === 'input' && el.type !== 'search'), 'Nome');
  typeSkill(get('textarea'), 'Texto');
  const save = get('button', 'Salvar Skill');
  assert.deepEqual(writes(), []);
  let finish;
  fixtures[api] = new Promise(resolve => { finish = resolve; });
  save.focus();
  click(save);
  click(save);
  assert.deepEqual(payloads.at(-1), {content: '# Nome\n\nTexto\n'});
  await go('#/home');
  await go('#/skills/new');
  assert.ok(!all().some(el => el.tag === 'textarea'));
  fixtures[api] = list;
  finish({id: 'lia-user-aaaaaaaaaaaa'});
  await settle();
  assert.equal(location.hash, '#/skills/new');
  assert.equal(get('textarea').value, '');
  assert.deepEqual(writes(), [['POST', api]]);
});

function pressEscape(dialog) {
  if (dialog) assert.ok(dialog.open && dialog.contains(focused));
  const event = Object.assign(new Event('keydown', {bubbles: true, cancelable: true}), {key: 'Escape'});
  // EventTarget do Node não propaga o evento pelos ancestrais do DOM mínimo.
  for (let node = focused; node; node = node.parent) {
    assert.ok(node.dispatchEvent(event), 'keydown não deve bloquear Escape');
    if (event.cancelBubble) break;
  }
  if (dialog?.open) dialog.requestClose();
}

function inspectProject(body, trigger) {
  assert.equal(trigger.attrs['aria-haspopup'], 'dialog');
  assert.equal(getEventListeners(trigger, 'click').length, 1, 'o disparador deve ter um único listener de clique');
  click(trigger);
  const dialogs = body.children.filter(el => el.tag === 'dialog' && el.open);
  assert.equal(dialogs.length, 1);
  const [dialog] = dialogs;
  const all = descendants(dialog);
  const tabs = all.filter(el => el.attrs.role === 'tab');
  const panels = all.filter(el => el.attrs.role === 'tabpanel');
  const close = all.find(el => el.tag === 'button' && el.textContent === 'Fechar');
  const save = all.find(el => el.tag === 'button' && el.textContent === 'Salvar alterações');
  const cancel = all.find(el => el.tag === 'button' && el.textContent === 'Cancelar');
  const name = all.find(el => el.tag === 'input');
  const description = all.find(el => el.tag === 'textarea');
  const status = descendants(panels[0]).find(el => el.attrs.role === 'status');
  assert.equal(name.parent.textContent, 'Nome do projeto');
  assert.equal(description.parent.textContent, 'Descrição');
  for (const control of [name, description, cancel, save, status]) assert.ok(panels[0].contains(control));
  assert.equal(all.find(el => el.attrs.role === 'tablist').attrs['aria-orientation'], 'vertical');
  assert.deepEqual(tabs.map(el => el.textContent), ['Geral', 'Agentes', 'Recursos', 'Permissões']);
  assert.equal(focused, tabs[0]);
  function check(active) {
    assert.deepEqual(panels.filter(p => !p.hidden).map(p => p.id), [tabs[active].attrs['aria-controls']]);
    assert.deepEqual(tabs.map(tab => tab.attrs['aria-selected']), tabs.map((_, i) => String(i === active)));
    assert.deepEqual(descendants(dialog).filter(el => ['button', 'input', 'textarea', 'select', 'a'].includes(el.tag)),
      [...tabs, name, description, cancel, save, close]);
  }
  check(0);
  return {dialog, tabs, close, check, name, description, cancel, save, status};
}

async function generalEditor() {
  const app = classicStudio('#/home');
  await settle();
  const {nodes, fixtures, button, body, calls} = app;
  const original = {id: 'a', name: 'Inicial', revision: 'r1', description: 'Um\r\nDois',
    location: 'pasta-do-studio', origin: 'origem/project.godot'};
  fixtures['/api/projects'] = {projects: [{...original}, {id: 'b', name: 'Segundo', revision: 'b1'}]};
  await app.go('#/home');
  click(button);
  const tile = (i = 0) => nodes['v2-home'].children[2].children[1].children[i];
  const open = i => inspectProject(body, tile(i).children.at(-1));
  const writes = () => calls.filter(([method]) => method !== 'GET');
  return {...app, original, open, tile, writes, path: '/api/projects/a/general'};
}

// O clique do ponteiro foca antes do evento. Um controle oculto ou desabilitado
// não recebe a ação. Um teclado também pode ativar botões com aria-disabled.
function activateControl(el) {
  el.focus();
  assert.equal(focused, el);
  assert.ok(!el.disabled);
  click(el);
}
function editGeneral(el, value) {
  el.focus();
  assert.equal(focused, el);
  assert.ok(!el.readOnly);
  el.value = value;
  el.dispatchEvent(new Event('input', {bubbles: true}));
  assert.equal(focused, el);
}

test('Saída aguarda todos os envios, inclusive após erro, e ignora leituras', async () => {
  const {context, fixtures, canLeave} = await generalEditor();
  let finish, fail;
  fixtures['/one'] = new Promise(resolve => { finish = resolve; });
  fixtures['/two'] = new Promise(resolve => { fail = resolve; });
  const read = context.api('GET', '/one');
  assert.equal(canLeave(), true);
  const first = context.api('PUT', '/one', {});
  const second = context.api('POST', '/two', {});
  fail(null);
  await assert.rejects(second, /Indisponível/);
  assert.equal(canLeave(), false);
  finish({});
  await Promise.all([read, first]);
  assert.equal(canLeave(), true);
});

test('Saída protege Geral durante o PUT e a edição posterior mesmo fora do projeto', async () => {
  const {open, original, fixtures, path, go, canLeave} = await generalEditor();
  const a = open();
  assert.equal(canLeave(), true);
  let finish;
  fixtures[path] = new Promise(resolve => { finish = resolve; });
  editGeneral(a.name, 'Enviado');
  activateControl(a.save);
  editGeneral(a.name, original.name);
  assert.equal(canLeave(), false);
  await go('#/skills');
  const saved = {...original, name: 'Enviado', revision: 'r2'};
  finish(saved);
  await settle();
  assert.equal(canLeave(), false);
  fixtures['/api/projects'] = {projects: [saved]};
  await go('#/home');
  const resumed = open();
  assert.equal(resumed.name.value, original.name);
  activateControl(resumed.cancel);
  assert.equal(canLeave(), true);
});

test('Saída protege a ideia na Home e o rascunho guardado em outra rota', async () => {
  const {nodes, canLeave, go} = await generalEditor();
  nodes['np-intent'].value = 'Ideia';
  assert.equal(canLeave(), false);
  await go('#/skills');
  assert.equal(canLeave(), false);
  await go('#/home');
  nodes['np-intent'].value = '';
  nodes['np-intent'].dispatchEvent(new Event('input'));
  assert.equal(canLeave(), true);
});

test('Geral separa a origem, mantém rascunhos por projeto e só descarta ao cancelar', async () => {
  const {open, writes, go, button, tile} = await generalEditor();
  const a = open();
  assert.match(visibleText(a.dialog), /Pasta local do Studio.*pasta-do-studio.*Origem vinculada.*origem\/project.godot/);
  assert.equal(a.description.value, 'Um\nDois');
  activateControl(a.save);
  editGeneral(a.name, '  ');
  activateControl(a.save);
  assert.match(a.status.textContent, /nome/);
  editGeneral(a.name, 'Primeiro');
  editGeneral(a.description, 'x'.repeat(2001));
  activateControl(a.save);
  assert.match(a.status.textContent, /2\.000/);
  editGeneral(a.description, unsafe);
  activateControl(a.tabs[1]);
  a.check(1);
  activateControl(a.tabs[0]);
  assert.equal(a.description.value, unsafe);
  pressEscape(a.dialog);
  await settle();
  assert.equal(focused, tile().children.at(-1));
  const b = open(1);
  assert.equal(b.name.value, 'Segundo');
  assert.equal(b.description.value, '');
  editGeneral(b.name, 'Segundo em edição');
  await go('#/skills');
  await go('#/home');
  const resumed = open();
  assert.equal(resumed.name.value, 'Primeiro');
  assert.equal(resumed.description.value, unsafe);
  activateControl(resumed.cancel);
  assert.equal(focused, resumed.cancel);
  assert.equal(resumed.name.value, 'Inicial');
  assert.equal(resumed.description.value, 'Um\nDois');
  activateControl(resumed.close);
  await settle();
  click(button);
  click(button);
  const other = open(1);
  assert.equal(other.name.value, 'Segundo em edição');
  activateControl(other.close);
  await settle();
  assert.equal(open().name.value, 'Inicial');
  assert.deepEqual(writes(), []);
});

test('Geral salva só a versão enviada, sem perder foco, seleção ou edições durante o envio', async () => {
  const {open, path, original, writes, fixtures, payloads, tile, sidebar, location} = await generalEditor();
  let finish;
  fixtures[path] = new Promise(resolve => { finish = resolve; });
  const a = open();
  editGeneral(a.name, '  Novo  ');
  activateControl(a.save);
  assert.equal(focused, a.save);
  assert.equal(a.save.attrs['aria-disabled'], 'true');
  assert.deepEqual(payloads.at(-1), {name: 'Novo', description: original.description, revision: 'r1'});
  activateControl(a.save);
  editGeneral(a.description, 'Durante\n🌸');
  activateControl(a.cancel);
  assert.equal(a.description.value, 'Durante\n🌸');
  activateControl(a.close);
  await settle();
  const next = open();
  assert.equal(next.description.value, 'Durante\n🌸');
  activateControl(next.save);
  assert.deepEqual(writes(), [['PUT', path]]);
  editGeneral(next.name, unsafe);
  next.name.selectionStart = 4;
  finish({...original, name: 'Novo', revision: 'r2'});
  await settle();
  assert.equal(location.hash, '#/home');
  assert.ok(next.dialog.open);
  assert.equal(focused, next.name);
  assert.equal(next.name.selectionStart, 4);
  assert.equal(next.name.value, unsafe);
  assert.equal(next.description.value, 'Durante\n🌸');
  assert.match(next.status.textContent, /rascunho/);
  assert.equal(tile().children[0].title, 'Novo');
  assert.equal(sidebar.children[3].children[0].title, 'Novo');
  fixtures[path] = {...original, name: unsafe, description: 'Durante\n🌸', revision: 'r3'};
  activateControl(next.save);
  await settle();
  assert.deepEqual(payloads.at(-1), {name: unsafe, description: 'Durante\n🌸', revision: 'r2'});
  assert.equal(focused, next.save);
  assert.equal(next.save.attrs['aria-disabled'], 'true');
  activateControl(next.save);
  assert.deepEqual(writes(), [['PUT', path], ['PUT', path]]);
  assert.equal(tile().children[0].children[1].children[0].textContent, unsafe);
  activateControl(next.close);
  await settle();
  assert.equal(focused, tile().children.at(-1));
  assert.equal(open().description.value, 'Durante\n🌸');
});

test('Geral conserva a edição que voltou ao valor inicial durante PUT e não interfere na nova rota', async () => {
  const {open, path, original, go, fixtures, location, nodes, payloads, writes, sidebar} = await generalEditor();
  let finish;
  fixtures[path] = new Promise(resolve => { finish = resolve; });
  const a = open();
  editGeneral(a.name, 'Enviado');
  activateControl(a.save);
  editGeneral(a.name, original.name);
  await go('#/skills');
  sidebar.children[3].children[0].focus();
  const before = focused;
  const view = nodes.view.innerHTML;
  const saved = {...original, name: 'Enviado', revision: 'r2'};
  finish(saved);
  await settle();
  assert.equal(focused, before);
  assert.equal(before.title, 'Enviado');
  assert.equal(location.hash, '#/skills');
  assert.equal(nodes.view.innerHTML, view);
  fixtures['/api/projects'] = {projects: [saved]};
  await go('#/home');
  const resumed = open();
  assert.equal(resumed.name.value, original.name);
  fixtures[path] = null;
  activateControl(resumed.save);
  await settle();
  assert.equal(payloads.at(-1).revision, 'r2');
  assert.match(resumed.status.textContent, /Indisponível/);
  assert.equal(resumed.name.value, original.name);
  assert.equal(focused, resumed.save);
  assert.deepEqual(writes(), [['PUT', path], ['PUT', path]]);
});

test('Geral no workspace atualiza os títulos sem remontar o editor e mantém a aba e o foco', async () => {
  const {nodes, body, button, fixtures, go, location, context, calls, canLeave} = studio('#/home');
  await settle();
  const route = '#/project/ab/docs/production';
  const project = fixtures['/api/projects/ab'];
  const entry = {...project.entry, id: 'ab', revision: 'r1', description: '', archived: false};
  project.entry = entry;
  project.docs = ['GDD.md'];
  fixtures['/api/projects/ab/docs/GDD.md'] = {content: 'Original'};
  await go(route);
  const editor = nodes['doc-content'];
  assert.equal(canLeave(), true);
  editor.value = 'Rascunho no editor';
  editor.oninput();
  assert.equal(canLeave(), false);
  const trigger = nodes['v2-project-details'].children[0];
  const a = inspectProject(body, trigger);
  const labels = context.document.querySelectorAll('[data-project-name]');
  assert.equal(labels.length, 0);
  const baseline = calls.length;
  fixtures['/api/projects/ab/general'] = {...entry, name: unsafe, revision: 'r2'};
  editGeneral(a.name, unsafe);
  activateControl(a.save);
  assert.deepEqual(calls.slice(baseline), [['PUT', '/api/projects/ab/general']]);
  activateControl(a.tabs[1]);
  await settle();
  assert.equal(focused, a.tabs[1]);
  a.check(1);
  assert.equal(location.hash, route);
  assert.equal(nodes['shell-context'].textContent, unsafe);
  assert.equal(context.document.title, unsafe + ' · Lia Studio');
  assert.equal(trigger.attrs['aria-label'], 'Detalhes do projeto ' + unsafe);
  pressEscape(a.dialog);
  await settle();
  assert.equal(focused, trigger);
  assert.equal(nodes['doc-content'], editor);
  assert.equal(editor.value, 'Rascunho no editor');
  assert.deepEqual(calls.slice(baseline + 1), [['GET', '/api/projects/ab/agent-runtime']]);
});

test('Geral rejeita conflito sem trocar a revisão do rascunho nem regravar', async () => {
  const {open, original, path, fixtures, writes, payloads, go} = await generalEditor();
  const current = {...original, name: 'Outra alteração', description: 'Externa', revision: 'r2'};
  fixtures[path] = Response.json({error: 'Conflito', current}, {status: 409});
  const a = open();
  editGeneral(a.description, 'Minha versão');
  activateControl(a.save);
  editGeneral(a.name, 'Ainda editando');
  await settle();
  assert.equal(focused, a.name);
  assert.equal(a.name.value, 'Ainda editando');
  assert.equal(a.description.value, 'Minha versão');
  assert.match(a.status.textContent, /projeto mudou/);
  assert.match(visibleText(a.dialog), /Nome salvo.*Outra alteração.*Descrição salva.*Externa/);
  activateControl(a.save);
  fixtures['/api/projects'] = {projects: [current]};
  await go('#/home');
  const resumed = open();
  assert.equal(resumed.description.value, 'Minha versão');
  editGeneral(resumed.description, 'Mantida');
  activateControl(resumed.save);
  assert.deepEqual(writes(), [['PUT', path]]);
  activateControl(resumed.cancel);
  assert.equal(resumed.name.value, current.name);
  assert.equal(resumed.description.value, current.description);
  assert.doesNotMatch(visibleText(resumed.dialog), /Descrição salva/);
  assert.deepEqual(writes(), [['PUT', path]]);
  editGeneral(resumed.description, '');
  fixtures[path] = {...current, description: '', revision: 'r3'};
  activateControl(resumed.save);
  await settle();
  assert.deepEqual(payloads.at(-1), {name: current.name, description: '', revision: 'r2'});
});

test('Consulta na Home mantém o formulário e o composer ao trocar de projeto com leitura pendente', async () => {
  const {nodes, button, body, fixtures, location, calls, context} = studio('#/home');
  await settle();
  click(context.document.getElementById('v2-game'));
  const drafts = {'np-name': 'Ilhas', 'np-loc': 'projetos/ilhas', 'np-intent': 'Ideia\nsem salvar'};
  const before = {...nodes};
  for (const [id, value] of Object.entries(drafts)) nodes[id].value = value;
  nodes['np-intent'].selectionStart = 3;
  context.hideNewProject();
  const [bar, grid, list] = nodes['v2-home'].children[2].children;
  let finish;
  fixtures['/api/projects/a/engines'] = {profile: {name: 'Genérico'}};
  fixtures['/api/projects/a/assets/resource-catalog'] = new Promise(resolve => { finish = resolve; });
  const first = grid.children[0].children.at(-1);
  const a = inspectProject(body, first);
  assert.ok(visibleText(a.dialog).includes(unsafe));
  click(a.tabs[1]);
  a.check(1);
  assert.match(visibleText(a.dialog), /Abra o projeto/);
  assert.deepEqual(calls, [readPreferences, ['GET', '/api/projects']]);
  click(a.tabs[2]);
  await settle();
  assert.match(visibleText(a.dialog), /Genérico.*Carregando/);
  pressEscape(a.dialog);
  await settle();
  assert.ok(a.dialog.removed && !a.dialog.open);
  assert.equal(focused, first);

  click(bar.children[1]);
  const second = list.children[1].children.at(-1);
  fixtures['/api/projects/ab/assets/resource-catalog'] = {links: []};
  const b = inspectProject(body, second);
  assert.match(visibleText(b.dialog), /Outro.*Arquivado/);
  click(b.tabs[2]);
  finish({links: [{resource: {name: 'Resposta antiga'}}]});
  await settle();
  assert.doesNotMatch(visibleText(b.dialog), /Resposta antiga|Genérico/);
  assert.match(visibleText(b.dialog), /Não foi possível.*Nenhum recurso/);
  click(b.tabs[3]);
  await settle();
  assert.match(visibleText(b.dialog), /Não foi possível/);
  click(b.close);
  await settle();
  assert.equal(focused, second);
  assert.equal(body.children.length, 0);
  assert.equal(location.hash, '#/home');
  assert.equal(list.hidden, false);
  click(context.document.getElementById('v2-game'));
  assert.equal(nodes.newproj.open, true);
  for (const [id, value] of Object.entries(drafts)) {
    assert.equal(nodes[id], before[id]);
    assert.equal(nodes[id].value, value);
  }
  assert.equal(nodes['np-intent'].selectionStart, 3);
  assert.deepEqual(calls, [readPreferences, ['GET', '/api/projects'],
    ...['/a/engines','/a/assets/resource-catalog','/ab/engines',
    '/ab/assets/resource-catalog','/ab/runtime-policy'].map(suffix => ['GET', '/api/projects' + suffix])]);
});

test('Consulta no projeto usa dados locais e preserva documentos, mensagem, fase e foco', async () => {
  const {nodes, button, body, fixtures, location, calls, go} = classicStudio('#/home');
  await settle();
  const route = '#/project/ab/docs/production';
  const project = fixtures['/api/projects/ab'];
  project.docs = ['GDD.md'];
  project.entry.archived = false;
  project.engine = {name: 'Perfil salvo'};
  project.runtime_policy = {project: {deny: ['a'], allow: ['a', 'b']},
    capabilities: {a: 'Ler', b: 'Escrever', c: 'Analisar'}};
  fixtures['/api/projects/ab/docs/GDD.md'] = {content: 'Original'};
  fixtures['/api/projects/ab/agent-runtime'] = {enabled: false, agents: {codex: {model: 'Modelo salvo'}}};
  fixtures['/api/projects/ab/assets/resource-catalog'] = {links: [{resource: {name: unsafe}, target_ref: 'M1'}]};
  await go(route);
  const trigger = nodes['v2-project-details'].children[0];
  click(trigger);
  assert.equal(body.children.length, 0, 'a interface clássica não abre o modal');
  const editor = nodes['doc-content'];
  assert.equal(editor.value, 'Original');
  editor.value = 'Texto ainda não salvo';
  editor.oninput();
  nodes['lia-chat-prompt'].value = 'Mensagem em edição';
  click(button);
  const baseline = calls.length;
  const {dialog, tabs, check} = inspectProject(body, trigger);
  assert.match(visibleText(dialog), /Nome atual.*Preparação/);
  for (const [i, key, label] of [[1, 'ArrowDown', /Desligada.*Modelo salvo/],
    [2, 'ArrowDown', /Perfil salvo/], [3, 'End', /Ler *Negada.*Escrever *Permitida.*Analisar *Sem autorização/],
    [2, 'ArrowUp', /M1/]]) {
    const event = Object.assign(new Event('keydown', {cancelable: true}), {key});
    assert.equal(focused.dispatchEvent(event), false);
    await settle();
    check(i);
    assert.equal(focused, tabs[i]);
    assert.match(visibleText(dialog), label);
  }
  assert.ok(visibleText(dialog).includes(unsafe));
  pressEscape(dialog);
  await settle();
  assert.ok(dialog.removed && !dialog.open);
  assert.equal(focused, trigger);
  assert.equal(nodes['doc-content'], editor);
  assert.equal(editor.value, 'Texto ainda não salvo');
  assert.equal(nodes['doc-status'].textContent, 'Rascunho não salvo.');
  assert.equal(nodes['doc-save'].disabled, false);
  assert.equal(nodes['lia-chat-prompt'].value, 'Mensagem em edição');
  assert.equal(location.hash, route);
  assert.deepEqual(calls.slice(baseline), [
    ['GET', '/api/projects/ab/agent-runtime'], ['GET', '/api/projects/ab/assets/resource-catalog'],
  ]);

  const beforeSwitch = calls.length;
  const old = inspectProject(body, trigger);
  fixtures['/api/projects/a'] = {entry: {name: 'Projeto seguinte'}, stage_gate: project.stage_gate, docs: project.docs};
  fixtures['/api/projects/a/docs/GDD.md'] = {content: 'Outro documento'};
  await go('#/project/a/docs/mvp');
  assert.ok(old.dialog.removed && !old.dialog.open);
  assert.equal(focused, nodes.view);
  assert.equal(nodes['doc-content'].value, 'Outro documento');
  const beforeNext = calls.length;
  const next = inspectProject(body, nodes['v2-project-details'].children[0]);
  assert.match(visibleText(next.dialog), /Projeto seguinte/);
  click(next.tabs[1]);
  await settle();
  assert.doesNotMatch(visibleText(next.dialog), /Modelo salvo|Nome atual/);
  assert.deepEqual(calls.slice(beforeNext), [['GET', '/api/projects/a/agent-runtime']]);
  await go(route);
  assert.deepEqual(calls.slice(beforeSwitch).filter(([method]) => method !== 'GET'), [],
    'a troca de projeto com o diálogo aberto não deve escrever');
  assert.equal(nodes['doc-content'].value, 'Texto ainda não salvo');
});

test('Compatibilidade ?classic=1 preserva rota, rascunho, painéis e foco ao voltar', async () => {
  const {nodes, sidebar, button, body, calls, location, go} = classicStudio('#/home');
  await settle();
  assert.ok(sidebar.hidden && !button.hidden);
  assert.deepEqual(body.classes, []);
  assert.deepEqual(calls, [['GET', '/api/projects']]);
  assert.ok(!nodes.newproj.open);
  nodes['np-name'].value = 'Rascunho';
  const home = nodes.view.innerHTML;
  click(button);
  assert.ok(!sidebar.hidden && body.classes.includes('shell-v2'));
  assert.equal(focused, button);
  const [toggle, start, heading, list, skills, , config] = sidebar.children;
  assert.deepEqual([start, skills, config].map(a => a.href),
    ['#/home', '#/skills', '#/config/v2/general']);
  assert.equal(start.attrs['aria-current'], 'page');
  assert.equal(list.children[0].children[1].textContent, unsafe);
  assert.equal(list.children[1].href, '#/project/ab');
  assert.equal(toggle.attrs['aria-expanded'], 'true');
  click(toggle);
  assert.equal(toggle.attrs['aria-expanded'], 'false');
  click(toggle);
  start.focus();
  sidebar.dispatchEvent(Object.assign(new Event('keydown'), {key: 'Escape'}));
  assert.equal(focused, toggle);
  assert.equal(sidebar.dataset.expanded, 'false');
  click(heading.children[1]);
  assert.equal(focused, nodes['np-name']);
  pressEscape(nodes.newproj);
  click(button);
  assert.equal(focused, button);
  assert.equal(location.hash, '#/home');
  assert.equal(nodes.view.innerHTML, home);
  assert.equal(nodes['np-name'].value, 'Rascunho');
  assert.deepEqual(body.classes, []);
  assert.deepEqual(calls, [['GET', '/api/projects'], readPreferences]);
  click(button);
  await go('#/project/ab/conversa/production');
  assert.equal(focused, nodes.view);
  assert.equal(start.attrs['aria-current'], undefined);
  assert.equal(list.children[0].attrs['aria-current'], undefined);
  assert.equal(list.children[1].attrs['aria-current'], 'location');
  assert.equal(list.children[1].title, 'Nome atual (arquivado)');
  assert.match(nodes.view.innerHTML, /conversation-panel/);
  const workspace = nodes.view.innerHTML;
  click(button);
  assert.equal(location.hash, '#/project/ab/conversa/production');
  assert.equal(nodes.view.innerHTML, workspace);
  assert.ok(sidebar.hidden);
  assert.deepEqual(calls.slice(2), [['GET', '/api/projects/ab'], ['GET', '/api/projects/ab/agent-runtime']]);
  click(button);
  await go('#/project/missing/stage');
  assert.ok(!list.children.some(item => item.attrs['aria-current']));
  await go('#/skills/new');
  assert.equal(skills.attrs['aria-current'], 'page');
  await go('#/recovery');
  assert.equal(config.attrs['aria-current'], 'page');
  assert.equal(skills.attrs['aria-current'], undefined);
  await go(config.href);
  assert.equal(config.attrs['aria-current'], 'page');
  click(heading.children[1]);
  assert.equal(location.hash, config.href);
  assert.equal(focused, nodes['np-name']);
});

const settingsTabs = [
  ['general', 'Geral', ['#/config', '#/config/engines']],
  ['accounts', 'Contas e agentes', []],
  ['execution', 'Execução', []],
  ['permissions', 'Permissões', ['#/home']],
  ['storage', 'Armazenamento', ['#/recovery']],
];

function checkSettings(nodes, active, repair = false) {
  const root = nodes['v2-settings'];
  assert.equal(root.hidden, false);
  assert.equal(nodes['classic-settings'].hidden, true);
  const elements = descendants(root);
  const tabs = elements.filter(el => el.attrs.role === 'tab');
  const panels = elements.filter(el => el.attrs.role === 'tabpanel');
  assert.deepEqual(tabs.map(el => el.textContent), settingsTabs.map(([, label]) => label));
  assert.equal(panels.length, 5);
  tabs.forEach((tab, i) => {
    assert.equal(tab.attrs['aria-selected'], String(i === active));
    assert.equal(tab.tabIndex, i === active ? 0 : -1);
    assert.equal(tab.attrs['aria-controls'], panels[i].id);
    assert.equal(panels[i].attrs['aria-labelledby'], tab.id);
    assert.equal(panels[i].hidden, i !== active);
    assert.equal(getEventListeners(tab, 'click').length, 1);
    assert.equal(getEventListeners(tab, 'keydown').length, 1);
  });
  assert.equal(getEventListeners(root, 'keydown').length, 1);
  assert.equal(descendants(panels[active]).find(el => el.tag === 'h2').textContent, settingsTabs[active][1]);
  assert.deepEqual(descendants(panels[active]).filter(el => ['input', 'textarea', 'select'].includes(el.tag))
    .map(el => el.id), active === 0 ? ['v2-pref-scale'] : [],
    'Novo campo na aba requer cobertura de rascunho: ' + settingsTabs[active][1]);
  const accountPanel = elements.find(el => el.id === 'v2-accounts');
  assert.equal(accountPanel.hasChildNodes(), settingsTabs[active][0] === 'accounts');
  if (accountPanel.hasChildNodes()) {
    const controls = accountPanel.accountNodes;
    assert.deepEqual(Object.keys(controls['account-add'].fields), ['agent', 'name']);
    for (const editor of controls['account-list'].editors) {
      assert.deepEqual(Object.keys(editor.fields), ['name', 'enabled', 'default', 'subscription_only']);
    }
  }
  const links = descendants(panels[active]).filter(el => el.tag === 'a' && !el.hidden);
  assert.deepEqual(links.map(el => el.href), [...(repair ? ['#/recovery'] : []), ...settingsTabs[active][2]]);
  return {tabs, panel: panels[active], links};
}

const general = '#/config/v2/general';
function generalControls(app, repair = false) {
  const panel = checkSettings(app.nodes, 0, repair).panel;
  const elements = descendants(panel);
  function control(id) {
    const found = elements.filter(el => el.id === 'v2-pref-' + id);
    assert.equal(found.length, 1, id);
    const el = found[0];
    assert.equal(el, app.context.document.getElementById(el.id));
    if (el.tag === 'button') assert.equal(getEventListeners(el, 'click').length, 1, id);
    return el;
  }
  const scale = control('scale');
  assert.equal(scale.parent.control, scale);
  assert.equal(scale.parent.tag, 'label');
  assert.deepEqual(scale.children.map(o => o.value), ['90', '100', '110', '125']);
  assert.equal(getEventListeners(scale, 'change').length, 1);
  return {
    control, scale,
    press(id) {
      const button = control(id);
      assert.equal(button.tag, 'button');
      assert.ok(!button.hidden && !button.disabled, id);
      button.focus();
      click(button);
    },
    choose(value) {
      assert.ok(!scale.disabled);
      scale.focus();
      scale.value = value;
      assert.notEqual(scale.selectedIndex, -1);
      scale.dispatchEvent(new Event('change', {bubbles: true}));
    },
    check(theme, size, dirty) {
      const buttons = ['light', 'dark', 'auto'].map(control);
      assert.deepEqual(buttons.filter(b => b.attrs['aria-pressed'] === 'true').map(b => b.id),
        ['v2-pref-' + theme]);
      assert.equal(scale.value, String(size));
      assert.equal(app.body.dataset.v2Scale, String(size));
      assert.equal(app.body.dataset.v2Theme, theme === 'auto' ? (app.light.matches ? 'light' : 'dark') : theme);
      assert.equal(control('save').disabled, !dirty);
    },
  };
}

test('Troca rápida preserva escala, serializa cliques e mantém a última escolha ao sair', async () => {
  const app = studio('#/home', false, '', {theme:'auto', scale:110});
  await settle();
  const quick = app.sidebar.children.find(n => n.attrs['aria-label'] === 'Usar tema claro');
  let finish;
  app.fixtures['/api/preferences'] = new Promise(resolve => { finish = resolve; });
  click(quick);
  assert.equal(app.body.dataset.v2Theme, 'light');
  assert.equal(quick.attrs['aria-label'], 'Usar tema escuro');
  assert.deepEqual(app.payloads.at(-1), {theme:'light', scale:110});
  click(quick);
  assert.equal(app.body.dataset.v2Theme, 'dark');
  assert.equal(app.canLeave(), false);
  assert.equal(app.calls.filter(([method]) => method === 'PUT').length, 1);
  app.fixtures['/api/preferences'] = {theme:'dark', scale:110};
  finish({theme:'light', scale:110});
  await settle();
  assert.deepEqual(app.payloads.at(-1), {theme:'dark', scale:110});
  await app.go(general);
  generalControls(app).check('dark', 110, false);
  assert.equal(app.canLeave(), true);
});

test('Falha ao gravar o tema pela lateral avisa na tela', async () => {
  const app = studio('#/home', false, '', {theme:'dark', scale:100});
  await settle();
  const quick = app.sidebar.children.find(n => n.attrs['aria-label'] === 'Usar tema claro');
  app.fixtures['/api/preferences'] = null;
  click(quick);
  await settle();
  assert.match(app.nodes.toast.textContent, /Não foi possível salvar/);
  assert.equal(app.nodes.toast.hidden, false);
});

test('Chat fora da janela do aplicativo diz como voltar a conversar', async () => {
  const {nodes, fixtures, go} = studio('');
  await settle();
  fixtures['/api/projects/a'] = chatFixture('a', 'app');
  await go('#/project/a');
  assert.equal(nodes['lia-chat-status'].textContent,
    'Conversa com contas indisponível aqui. Abra o Studio pela janela do aplicativo ou escolha um modelo local em Mais.');
});

test('P0.1 • A escolha persiste o tema no início, links diretos, diálogo e troca de sistema', async () => {
  for (const theme of ['dark', 'light', 'auto']) {
    const previous = {theme:theme === 'dark' ? 'light' : 'dark', scale:100};
    const app = studio(general, false, '', previous);
    await settle();
    const form = generalControls(app);
    app.fixtures['/api/preferences'] = {theme, scale:100};
    form.press(theme);
    assert.equal(app.body.dataset.v2Theme, theme === 'auto' ? 'dark' : theme);
    await settle();
    form.check(theme, 100, false);
    assert.deepEqual(app.payloads.at(-1), {theme, scale:100});
    form.choose('125');
    const saved = {theme, scale:125};
    app.fixtures['/api/preferences'] = saved;
    form.press('save');
    await settle();
    form.check(theme, 125, false);
    assert.deepEqual(app.calls.filter(([method]) => method !== 'GET'), Array(2).fill(['PUT','/api/preferences']));
    assert.deepEqual(app.payloads.at(-1), saved);
    for (const route of ['', '#/home', '#/project/ab', '#/skills', '#/recovery', general]) {
      const page = studio(route, true, '', app.payloads.at(-1));
      await settle();
      const {sidebar, nodes, body, button, light, calls, context} = page;
      assert.ok(button.hidden && !sidebar.hidden && body.classes.includes('shell-v2'));
      assert.equal(sidebar.dataset.expanded, 'false');
      assert.equal(body.dataset.v2Scale, '125');
      assert.equal(body.dataset.v2Theme, theme === 'auto' ? 'dark' : theme);
      if (route.startsWith('#/project')) {
        assert.equal(nodes['shell-context'].textContent, 'Nome atual');
        assert.equal(context.document.title, 'Nome atual · Lia Studio');
        assert.equal(sidebar.children[3].children.filter(a => a.attrs['aria-current']).length, 1);
        click(nodes['v2-project-details'].children[0]);
        assert.ok(body.children.some(el => el.tag === 'dialog' && el.open));
      } else {
        assert.equal(sidebar.children.filter(a => a.attrs['aria-current']).length, 1);
      }
      light.matches = true;
      light.dispatchEvent(new Event('change'));
      assert.equal(body.dataset.v2Theme, theme === 'auto' ? 'light' : theme);
      assert.deepEqual(calls.filter(([,url]) => url === '/api/preferences'), [readPreferences]);
      assert.ok(calls.every(([method]) => method === 'GET'));
    }
  }
});

test('Geral mescla a leitura tardia com edições de campo, mesmo saindo durante a carga', async () => {
  for (const field of ['theme', 'scale']) {
    const app = classicStudio(general);
    let finish;
    app.fixtures['/api/preferences'] = new Promise(resolve => { finish = resolve; });
    click(app.button);
    const first = generalControls(app);
    if (field === 'theme') first.press('dark'); // inclusive a escolha explícita do padrão
    else first.choose('90');
    assert.ok(first.control('save').disabled);
    await app.go('#/home');
    await app.go(general);
    const next = generalControls(app);
    assert.notEqual(next.scale, first.scale);
    next.scale.focus();
    app.fixtures['/api/preferences'] = {theme: 'dark', scale: 125};
    finish({theme: 'light', scale: 125});
    await settle();
    assert.equal(focused, next.scale);
    const theme = field === 'theme' ? 'dark' : 'light';
    next.check(theme, field === 'scale' ? 90 : 125, field === 'scale');
    if (field === 'scale') next.press('discard');
    next.check(theme, 125, false);
    assert.deepEqual(app.calls, [['GET', '/api/projects'], readPreferences, ['GET', '/api/projects'],
      ...(field === 'theme' ? [['PUT', '/api/preferences']] : [])]);
  }
});

test('Geral inicia na Home, acompanha o sistema e restaura só a aba mediante Salvar', async () => {
  const app = classicStudio('#/home');
  await settle();
  app.fixtures['/api/preferences'] = {theme: 'auto', scale: 110};
  click(app.button);
  await settle();
  assert.equal(app.body.dataset.v2Scale, '110');
  assert.equal(app.body.dataset.v2Theme, 'dark');
  app.light.matches = true;
  app.light.dispatchEvent(new Event('change'));
  assert.equal(app.body.dataset.v2Theme, 'light');
  await app.go(general);
  generalControls(app).check('auto', 110, false);
  assert.match(visibleText(app.nodes['v2-settings']), /Português \(Brasil\)/);
  generalControls(app).press('reset');
  for (const [tab] of settingsTabs.slice(1)) {
    await app.go('#/config/v2/' + tab);
    await app.go(general);
    click(app.button);
    assert.equal(app.body.dataset.v2Theme, undefined);
    assert.equal(app.body.dataset.v2Scale, undefined);
    click(app.button);
    generalControls(app).check('dark', 100, true);
  }
  assert.equal(getEventListeners(app.light, 'change').length, 1);
  assert.ok(app.calls.every(([method]) => method === 'GET'));
  app.fixtures['/api/preferences'] = {theme: 'dark', scale: 100};
  const form = generalControls(app);
  form.press('save');
  await settle();
  form.check('dark', 100, false);
  assert.deepEqual(app.calls.filter(([method]) => method !== 'GET'), [['PUT', '/api/preferences']]);
  assert.deepEqual(app.payloads.at(-1), {theme: 'dark', scale: 100});
});

for (const action of ['save', 'discard', 'retry', 'recover']) {
  test('Geral preserva foco e Escape ao retirar a ação ' + action, async () => {
    const app = classicStudio(general);
    const repair = action === 'retry' || action === 'recover';
    if (repair) app.fixtures['/api/preferences'] = null;
    click(app.button);
    await settle();
    const form = generalControls(app, repair);
    const tab = checkSettings(app.nodes, 0, repair).tabs[0];
    if (!repair) form.choose('125');
    app.context.confirm = () => true;
    form.press(action);
    assert.ok(form.control(action)[repair ? 'hidden' : 'disabled']);
    assert.ok(app.context.document.activeElement === form.scale, 'Foco deve passar para a escala');
    pressEscape();
    assert.ok(app.context.document.activeElement === tab, 'Escape deve voltar à aba Geral');
    await settle();
    assert.ok(app.context.document.activeElement === tab);
  });
}

test('Saída protege preferências em envio mesmo quando a prévia volta ao valor salvo', async () => {
  const app = studio(general);
  await settle();
  const form = generalControls(app);
  assert.equal(app.canLeave(), true);
  form.choose('125');
  assert.equal(app.canLeave(), false);
  let finish;
  app.fixtures['/api/preferences'] = new Promise(resolve => { finish = resolve; });
  form.press('save');
  form.choose('100');
  await app.go('#/skills');
  assert.equal(app.canLeave(), false);
  finish({theme: 'dark', scale: 125});
  await settle();
  assert.equal(app.canLeave(), false);
  await app.go(general);
  generalControls(app).press('discard');
  assert.equal(app.canLeave(), true);
});

test('Geral conserva edições e foco durante gravação, erro e nova tentativa', async () => {
  const app = classicStudio(general);
  click(app.button);
  await settle();
  const form = generalControls(app);
  form.check('dark', 100, false);
  form.choose('125');
  app.fixtures['/api/preferences'] = {theme:'light', scale:100};
  form.press('light');
  assert.deepEqual(app.payloads.at(-1), {theme:'light', scale:100});
  await settle();
  form.check('light', 125, true);
  assert.deepEqual(app.calls, [['GET', '/api/projects'], readPreferences, ['PUT', '/api/preferences']]);
  let finish;
  app.fixtures['/api/preferences'] = new Promise(resolve => { finish = resolve; });
  form.press('save');
  assert.deepEqual(app.payloads.at(-1), {theme: 'light', scale: 125});
  await app.go('#/skills');
  await app.go(general);
  const next = generalControls(app);
  assert.ok(next.control('save').disabled);
  next.choose('110');
  finish({theme: 'light', scale: 125});
  await settle();
  assert.equal(focused, next.scale);
  next.check('light', 110, true);
  app.fixtures['/api/preferences'] = null;
  next.press('save');
  app.button.focus();
  await settle();
  assert.equal(focused, app.button);
  assert.match(next.control('status').textContent, /rascunho/);
  next.check('light', 110, true);
  app.fixtures['/api/preferences'] = {theme: 'light', scale: 110};
  next.press('save');
  await settle();
  next.check('light', 110, false);
  assert.deepEqual(app.calls.filter(([method]) => method !== 'GET'), Array(4).fill(['PUT', '/api/preferences']));
});

test('Leitura inválida mantém Geral recuperável sem escrita nem reativação da V2', async () => {
  const app = classicStudio(general);
  app.fixtures['/api/preferences'] = {theme: unsafe, scale: '100'};
  click(app.button);
  await settle();
  const form = generalControls(app, true);
  form.choose('125');
  assert.ok(form.control('save').disabled);
  assert.equal(form.control('repair').href, '#/recovery');
  assert.equal(form.control('repair').hidden, false);
  app.fixtures['/api/preferences'] = {theme: 'light', scale: 100};
  form.press('retry');
  click(app.button);
  await settle();
  assert.equal(focused, app.button);
  assert.equal(app.body.dataset.v2Theme, undefined);
  click(app.button);
  form.check('light', 125, true);
  assert.deepEqual(app.calls, [['GET', '/api/projects'], readPreferences, readPreferences]);
});

test('Recuperar Geral confirma antes do POST e conserva a prévia não salva', async () => {
  const app = classicStudio(general);
  app.fixtures['/api/preferences'] = null;
  click(app.button);
  await settle();
  const form = generalControls(app, true);
  form.choose('110');
  form.press('recover');
  assert.deepEqual(app.calls, [['GET', '/api/projects'], readPreferences]);
  app.context.confirm = () => true;
  app.fixtures['/api/preferences/recover'] = {theme: 'light', scale: 125};
  form.press('recover');
  app.button.focus();
  await settle();
  assert.deepEqual(app.calls.slice(2), [['POST', '/api/preferences/recover']]);
  assert.deepEqual(app.payloads.at(-1), {confirm: true});
  assert.equal(focused, app.button);
  form.check('light', 110, true);
  form.press('discard');
  form.check('light', 125, false);
});

test('Links diretos de Configurações preservam a opção pela V2 e não iniciam diagnósticos', async () => {
  for (const [i, [key, label]] of settingsTabs.entries()) {
    const hash = '#/config/v2/' + key;
    const {nodes, sidebar, button, body, location, calls} = classicStudio(hash);
    await settle();
    assert.ok(sidebar.hidden && nodes['v2-settings'].hidden && !nodes['classic-settings'].hidden);
    assert.equal(nodes['classic-settings-tab'].textContent, label);
    for (const href of ['#/config', '#/config/accounts', '#/config/engines', '#/recovery']) {
      assert.ok(nodes.view.innerHTML.includes('href="' + href + '"'));
    }
    assert.deepEqual(calls, []);
    click(button);
    await settle();
    assert.equal(body.dataset.space, 'config');
    assert.equal(sidebar.children.at(-1).attrs['aria-current'], 'page');
    assert.equal(location.hash, hash);
    checkSettings(nodes, i);
    assert.deepEqual(calls, [...(key === 'accounts' ? [['GET', '/api/agent-accounts']] : []),
      ['GET', '/api/projects'], readPreferences]);
  }
});

test('Configurações mantém foco, Escape e um listener por ação entre abas e remontagens', async () => {
  const {nodes, sidebar, button, window, body, calls, go, location} = classicStudio('#/home');
  await settle();
  click(button);
  for (let round = 0; round < 3; round++) {
    await go(sidebar.children.at(-1).href);
    const {tabs} = checkSettings(nodes, 0);
    for (let i = 1; i < tabs.length; i++) {
      const key = Object.assign(new Event('keydown', {cancelable: true}), {key: 'ArrowRight'});
      assert.equal(tabs[i - 1].dispatchEvent(key), false);
      assert.equal(location.hash, '#/config/v2/' + settingsTabs[i][0]);
      await go(location.hash);
      const {panel, links} = checkSettings(nodes, i);
      assert.equal(focused, tabs[i]);
      (links[0] || panel).focus();
      pressEscape();
      assert.equal(focused, tabs[i], 'Escape deve voltar à aba ativa');
      assert.equal(location.hash, '#/config/v2/' + settingsTabs[i][0]);
    }
    click(tabs[1]);
    assert.equal(location.hash, '#/config/v2/accounts');
    await go(location.hash);
    click(button);
    assert.ok(nodes['v2-settings'].hidden && !nodes['classic-settings'].hidden);
    assert.equal(nodes['classic-settings-tab'].textContent, 'Contas e agentes');
    click(button);
    assert.equal(checkSettings(nodes, 1).tabs[1], tabs[1]);
    await go('#/config/v2/storage'); // histórico do navegador
    checkSettings(nodes, 4);
    await go('#/config/v2/unknown');
    checkSettings(nodes, 0);
    await go('#/recovery');
    assert.equal(nodes['v2-settings'], undefined);
  }
  assert.equal(getEventListeners(window, 'hashchange').length, 1);
  assert.equal(getEventListeners(button, 'click').length, 1);
  assert.equal(getEventListeners(body, 'keydown').length, 0);
  assert.equal(getEventListeners(window, 'keydown').length, 0);
  assert.deepEqual(calls, [['GET', '/api/projects'], readPreferences, ...Array(3).fill([
    ['GET', '/api/agent-accounts'], ['GET', '/api/agent-accounts'], ['GET', '/api/storage/health']]).flat()]);
});

test('Contas preserva os dois formulários entre abas, lateral, erro e resposta tardia', async () => {
  const {nodes, button, sidebar, context, calls, payloads, go, fixtures, location, canLeave} = classicStudio('#/config/v2/general');
  const path = '/api/agent-accounts';
  const route = '#/config/v2/accounts';
  const data = {
    agents: [{id: 'codex', label: 'Codex', provider: 'openai', available: true},
      {id: 'claude', label: 'Claude Code', provider: 'anthropic', available: false}],
    accounts: [{id: 'a', agent: 'codex', name: 'Original', state: 'unchecked',
      enabled: false, default: false, subscription_only: false}],
  };
  fixtures[path] = data;
  fixtures['/api/setup'] = {discoverable_accounts: []};
  const get = id => context.document.getElementById(id);
  const fields = () => get('account-list').editors[0].fields;
  click(button);
  click(checkSettings(nodes, 0).tabs[1]);
  await go(location.hash);
  const add = get('account-add');
  assert.equal(get('account-dialog').open, false);
  assert.equal(canLeave(), true);
  await get('account-open').onclick();
  add.fields.agent.value = 'claude';
  add.fields.name.value = ' Nova ';
  assert.equal(canLeave(), false);
  fields().name.value = unsafe;
  fields().enabled.checked = fields().default.checked = fields().subscription_only.checked = true;
  const check = () => {
    assert.ok(get('account-dialog').open);
    assert.equal(get('account-agent').value, 'claude');
    assert.equal(get('account-add-name').value, ' Nova ');
    assert.equal(fields().name.value, unsafe);
    for (const key of ['enabled', 'default', 'subscription_only']) assert.equal(fields()[key].checked, true);
    assert.match(get('account-list').innerHTML, /<details class="account-more" open>\s*<summary[^>]*>Mais ações/);
    assert.doesNotMatch(get('account-list').innerHTML, /<img/);
  };
  click(button);
  click(button);
  assert.equal(get('account-add'), add);
  click(checkSettings(nodes, 1).tabs[2]);
  await go(location.hash);
  assert.equal(get('account-add'), undefined);
  assert.equal(canLeave(), false);
  click(checkSettings(nodes, 2).tabs[1]);
  await go(location.hash);
  assert.notEqual(get('account-add'), add);
  check();
  const [, home, , projects, skills, , config] = sidebar.children;
  for (const link of [config, skills, {href:'#/recovery'}, projects.children[1], home]) {
    await go(link.href);
    assert.equal(get('account-add'), undefined);
    let release;
    fixtures[path] = new Promise(resolve => { release = resolve; });
    await go(route);
    const pending = get('account-add');
    assert.ok(pending.fieldset.disabled);
    assert.equal(pending.fields.agent.value, '');
    await go(link.href);
    fixtures[path] = null;
    await go(route);
    assert.equal(get('account-list-retry').hidden, false);
    fixtures[path] = data;
    await get('account-list-retry').onclick();
    check();
    release({accounts: [], agents: data.agents});
    await settle();
    assert.ok(pending.fieldset.disabled, 'A resposta tardia não pode habilitar a montagem anterior');
    assert.equal(pending.fields.agent.options.length, 0);
    assert.equal(pending.fields.name.value, '');
    check();
  }
  assert.ok(calls.every(([method, url]) => method === 'GET' && !url.includes('hygiene')));
  for (const [id, type] of [['executor-verify', 'click'], ['hygiene-refresh', 'click'], ['account-list', 'click'],
    ['account-list', 'submit'], ['account-list', 'change'], ['account-add', 'submit'], ['account-list-retry', 'click']]) {
    const control = get(id);
    assert.equal(getEventListeners(control, type).length + Number(typeof control['on' + type] === 'function'), 1, id);
  }
  const before = calls.length;
  fixtures[path + '/versions'] = {agents: data.agents};
  await get('executor-verify').onclick();
  check();
  const list = get('account-list');
  fixtures[path + '/a/status'] = {state: 'unchecked'};
  await list.onclick({target: get('account-status-a')});
  check();
  assert.deepEqual(calls.slice(before), [['POST', path + '/versions'], ['POST', path + '/a/status'], ['GET', path]]);
  assert.deepEqual(payloads.slice(before), [{confirm: true}, {confirm: true}, undefined]);
});

test('Provedores mantém rascunho e modo sem salvar ao alternar a interface', async () => {
  const {nodes, button, calls, fixtures, go, location} = classicStudio('#/config/v2/general');
  click(button);
  Object.assign(fixtures, {
    '/api/providers/settings': {mode: 'offline'}, '/api/providers': {catalog: []},
    '/api/combos/declarations': {combos: []}, '/api/gateway/connection': {},
  });
  await go(checkSettings(nodes, 0).links[0].href);
  const draft = nodes['combo-json'];
  draft.value = '{\n  "mode": "fallback"';
  nodes['mode-sel'].value = 'local';
  for (let i = 0; i < 4; i++) {
    click(button);
    await settle();
    assert.equal(location.hash, '#/config');
    assert.equal(nodes['combo-json'], draft);
    assert.equal(nodes['combo-json'].value, '{\n  "mode": "fallback"');
    assert.equal(nodes['mode-sel'].value, 'local');
  }
  assert.deepEqual(calls, ['/api/projects', '/api/preferences', '/api/providers/settings', '/api/providers',
    '/api/combos/declarations', '/api/gateway/connection'].map(url => ['GET', url]));
});

test('Provedores recupera endereço, JSON incompleto e modo pelas cinco abas e lateral, sem chave', async () => {
  const {nodes, sidebar, button, calls, fixtures, go, window} = studio('#/config/v2/general');
  Object.assign(fixtures, {
    '/api/providers/settings': {mode: 'offline'}, '/api/providers': {catalog: []},
    '/api/combos/declarations': {combos: []}, '/api/gateway/connection': {},
  });
  const saved = 'https://salvo.example';
  fixtures['/api/gateway/connection'] = {address: saved};
  const providers = checkSettings(nodes, 0).links[0].href;
  await go(providers);
  assert.match(nodes.view.innerHTML, /href="#\/config\/v2\/accounts"/);
  assert.doesNotMatch(nodes.view.innerHTML, /href="#\/config\/accounts"/);
  assert.equal(nodes['gateway-address'].value, saved);
  assert.deepEqual([...nodes.view.innerHTML.matchAll(/<(?:input|textarea|select)\b[^>]*\bid="([^"]+)"/g)]
    .map(match => match[1]), ['mode-sel', 'gateway-address', 'gateway-key', 'combo-json']);
  const address = 'https://rascunho.example/v1';
  nodes['gateway-address'].value = address;
  Object.defineProperty(nodes['gateway-key'], 'value', {
    get() { assert.fail('A captura não pode ler a chave'); },
    set(value) { assert.equal(value, ''); },
  });
  const [, home, , projects, skills, , config] = sidebar.children;
  const json = '{\n  "mode": "fallback"';
  nodes['combo-json'].value = json;
  nodes['mode-sel'].value = 'local';
  await go(config.href);
  let finishProviders;
  fixtures['/api/providers/settings'] = new Promise(resolve => { finishProviders = resolve; });
  await go(providers);
  assert.equal(nodes['combo-json'], undefined);
  await go(config.href);
  finishProviders({mode: 'offline'});
  await settle();
  await go(checkSettings(nodes, 0).links[0].href);
  assert.equal(nodes['gateway-address'].value, address);
  assert.equal(nodes['gateway-key'].value, '');
  assert.equal(nodes['combo-json'].value, json);
  assert.equal(nodes['mode-sel'].value, 'local');
  for (const route of [...settingsTabs.map(([key]) => '#/config/v2/' + key),
    home.href, skills.href, '#/recovery', projects.children[1].href]) {
    await go(route);
    assert.equal(nodes['combo-json'], undefined);
    await go(providers);
    assert.equal(nodes['combo-json'].value, json, route);
    assert.equal(nodes['mode-sel'].value, 'local', route);
    assert.equal(nodes['gateway-address'].value, address, route);
  }
  assert.ok(calls.every(([method]) => method === 'GET'));
  const leave = () => window.dispatchEvent(new Event('beforeunload', {cancelable: true}));
  assert.equal(leave(), false);
  nodes['combo-json'].value = '';
  nodes['mode-sel'].value = 'offline';
  nodes['gateway-address'].value = '';
  await go(config.href);
  assert.equal(leave(), false);
  await go(providers);
  assert.equal(nodes['gateway-address'].value, '');
  nodes['gateway-address'].value = saved;
  await go(config.href);
  assert.equal(leave(), true);
  await go(providers);
  assert.equal(nodes['combo-json'].value, '');
});

test('Somente os links explícitos abrem o cadastro, engines e recuperação', async () => {
  const {nodes, button, context, calls, go} = studio('#/home');
  const opened = [];
  const renderAccounts = context.renderAgentAccounts;
  context.renderAgentAccounts = panel => panel ? renderAccounts(panel) : opened.push('accounts');
  context.renderEngineSettings = project => opened.push(['engines', project]);
  await settle();
  await go('#/config/v2/general');
  const engines = checkSettings(nodes, 0).links[1].href;
  await go('#/config/v2/accounts');
  assert.deepEqual(opened, []);
  checkSettings(nodes, 1);
  await go('#/config/accounts'); // link salvo do cadastro clássico
  await go(engines);
  await go(engines + '/ab');
  assert.deepEqual(opened, ['accounts', ['engines', undefined], ['engines', 'ab']]);
  await go('#/config/v2/storage');
  assert.deepEqual(calls, [readPreferences, ['GET', '/api/projects'], ['GET', '/api/agent-accounts']]);
  await go(checkSettings(nodes, 4).links[0].href);
  assert.match(nodes.view.innerHTML, /Integridade dos dados/);
  assert.deepEqual(calls, [readPreferences, ['GET', '/api/projects'], ['GET', '/api/agent-accounts'], ['GET', '/api/storage/health']]);
});

test('Link direto e janela estreita ignoram índice atrasado após retorno à Home', async () => {
  const {sidebar, button, calls, fixtures, go, nodes} = classicStudio('#/project/ab/conversa', true);
  await settle();
  assert.ok(!calls.some(([, url]) => url === '/api/projects'));
  let resolve;
  fixtures['/api/projects'] = new Promise(done => { resolve = done; });
  click(button);
  const [toggle, , , list] = sidebar.children;
  assert.equal(toggle.attrs['aria-expanded'], 'false');
  assert.equal(list.children[0].attrs['aria-current'], 'location');
  click(toggle);
  sidebar.dispatchEvent(Object.assign(new Event('focusout'), {relatedTarget: nodes.view}));
  assert.equal(toggle.attrs['aria-expanded'], 'false');
  fixtures['/api/projects'] = {projects: []};
  await go('#/home');
  resolve({projects: [{id: 'antigo', name: 'Ignorar'}]});
  await settle();
  assert.equal(list.children[0].textContent, 'Nenhum projeto');
  fixtures['/api/projects'] = null;
  await go('#/home');
  assert.equal(list.children[0].textContent, 'Lista indisponível');
  assert.match(nodes.view.innerHTML, /#\/recovery/);
  click(button);
  assert.ok(sidebar.hidden);
});

test('Home V2 usa o índice atual, ícones locais e ações explícitas da lista completa', async () => {
  const {nodes, button, fixtures, calls, go, context} = studio('#/home');
  await settle();
  const entries = [
    {id: 'old', archived: true, name: 'Guardado'},
    {id: 'first', name: unsafe, updated: '2026-12-12T12:00:00+00:00'},
    {id: 'second', name: 'Outro', updated: 'sem data', stage: 'mvp'},
    ...['a', 'b', 'c'].map(id => ({id, name: id})),
  ];
  fixtures['/api/projects'] = {projects: entries};
  await go('#/home');
  const root = nodes['v2-home'];
  assert.ok(!root.hidden && nodes['classic-start'].hidden && nodes['classic-end'].hidden);
  const [, categories, recent, links] = root.children;
  assert.deepEqual(categories.children.map(item => item.children[1].children[0].textContent),
    ['Projeto de jogo', 'Aplicativo', 'SDK / Ferramenta', 'Pesquisa e investigação', 'Arte e design', 'Outro projeto']);
  assert.deepEqual(categories.children.map(item => item.disabled), Array(6).fill(false));
  const [heading, grid, full] = recent.children;
  const all = heading.children[1];
  const iconPath = item => item.children[0].children[0].children[0].attrs.d;
  assert.equal(new Set(categories.children.map(iconPath)).size, 6);
  assert.deepEqual(grid.children.map(tile => tile.children[0].href),
    ['first', 'second', 'a', 'b'].map(id => '#/project/' + id));
  const [first, second] = grid.children.map(tile => tile.children[0]);
  assert.equal(iconPath(first), iconPath(categories.children[0]));
  assert.equal(first.children[1].children[0].textContent, unsafe);
  assert.match(first.children[1].children[1].textContent, /Atualizado em .*2026/);
  assert.equal(second.children[1].children[1].textContent, 'MVP jogável');
  assert.equal(links.attrs['aria-label'], 'Ferramentas');
  assert.deepEqual(links.children.slice(1).map(a => a.href), ['/static/animation.html']);
  assert.ok(full.hidden);
  click(all);
  assert.ok(grid.hidden && !full.hidden);
  assert.equal(all.attrs['aria-expanded'], 'true');
  assert.equal(full.children.length, entries.length);
  const [open, reopen, remove] = full.children[0].children;
  assert.equal(open.href, '#/project/old');
  assert.equal(reopen.textContent, 'Reabrir');
  click(remove); // confirmação negada
  click(all);
  click(all);
  assert.equal(full.children.length, entries.length);
  assert.deepEqual(calls, [readPreferences, ['GET', '/api/projects'], ['GET', '/api/projects']]);
  fixtures['/api/projects/old/reopen'] = {};
  entries[0].archived = false;
  click(reopen);
  await settle();
  assert.deepEqual(calls.slice(3), [['POST', '/api/projects/old/reopen'], ['GET', '/api/projects']]);
  assert.equal(nodes['v2-home'].children[2].children[1].children[0].children[0].href, open.href);
  context.confirm = () => true;
  fixtures['/api/projects/old?confirm=true'] = {};
  const [bar, , list] = nodes['v2-home'].children[2].children;
  click(bar.children[1]);
  click(list.children[0].children[2]);
  await settle();
  assert.deepEqual(calls.slice(5), [['DELETE', '/api/projects/old?confirm=true'], ['GET', '/api/projects']]);
});

test('Arquivar em Ver todos preserva o formulário aberto e o rascunho', async () => {
  const {nodes, button, fixtures, calls, context} = studio('#/home');
  await settle();
  click(context.document.getElementById('v2-game'));
  nodes['np-name'].value = 'Ilhas';
  nodes['np-loc'].value = 'projetos/ilhas';
  nodes['np-intent'].value = 'Explorar o mar';
  context.hideNewProject();
  const [bar, , list] = nodes['v2-home'].children[2].children;
  click(bar.children[1]);
  fixtures['/api/projects/a/archive'] = {};
  fixtures['/api/projects'] = {projects: [{id: 'a', name: 'Outro', archived: true}]};
  click(list.children[0].children[1]);
  await settle();
  assert.deepEqual(calls.slice(2), [['POST', '/api/projects/a/archive'], ['GET', '/api/projects']]);
  click(context.document.getElementById('v2-game'));
  assert.equal(nodes.newproj.open, true);
  assert.equal(nodes['np-name'].value, 'Ilhas');
  assert.equal(nodes['np-loc'].value, 'projetos/ilhas');
  assert.equal(nodes['np-intent'].value, 'Explorar o mar');
  assert.match(nodes['v2-home'].children[2].children[1].children[0].textContent, /arquivados/);
});

test('Editar a ideia na interface clássica invalida a sugestão antes de ativar a V2', async () => {
  const {nodes, button, fixtures, context} = classicStudio('#/home');
  await settle();
  context.showNewProject();
  const input = nodes['np-idea'];
  input.value = 'Quero um brief';
  fixtures['/api/start-routes/recommend'] = {suggested: 'brief', reason: 'Pedido inicial'};
  await context.suggestStartRoute();
  assert.match(nodes['np-suggestion'].textContent, /Pedido inicial/);
  input.value = 'Quero preparação guiada';
  input.dispatchEvent(new Event('input'));
  context.hideNewProject();
  click(button);
  assert.match(nodes['np-suggestion'].textContent, /regras locais/);
});

test('Alternar e remontar a Home não acumula listeners nem duplica sugestões', async () => {
  const {nodes, body, button, sidebar, media, window, calls, payloads, fixtures, go, context} = classicStudio('#/home');
  await settle();
  click(button);
  for (let i = 0; i < 3; i++) {
    await go('#/skills');
    await go('#/home');
    click(button);
    click(button);
  }
  const input = nodes['np-intent'];
  const [, categories, recent] = nodes['v2-home'].children;
  const composer = input.parent;
  const game = categories.children[0];
  const suggest = composer.children.at(-1);
  const key = props => input.dispatchEvent(Object.assign(new Event('keydown', {cancelable: true}),
    {key: 'Enter'}, props));
  click(game);
  assert.ok(nodes.newproj.open && focused === nodes['np-name']);
  nodes['np-name'].value = 'Ilhas';
  context.hideNewProject();
  assert.ok(!nodes.newproj.open && focused === game);
  input.value = 'Brief\npara executor';
  for (let i = 0; i < 4; i++) {
    click(button);
    assert.ok(nodes['v2-home'].hidden && composer.hidden);
    assert.equal(key({ctrlKey: true}), true);
    click(button);
    assert.ok(composer.contains(input) && !composer.hidden);
  }
  assert.equal(nodes['np-name'].value, 'Ilhas');
  assert.equal(input.value, 'Brief\npara executor');
  for (const [target, type] of [
    [window, 'hashchange'], [window, 'pywebviewready'], [body, 'pointerdown'], [media, 'change'],
    [sidebar, 'keydown'], [sidebar, 'focusout'], [sidebar.children[0], 'click'],
    [sidebar.children[2].children[1], 'click'], [button, 'click'], [game, 'click'],
    [input, 'keydown'], [input, 'input'], [suggest, 'click'], [recent.children[0].children[1], 'click'],
  ]) assert.equal(getEventListeners(target, type).length, 1, type + ' deve ter um único listener');
  assert.equal(key({}), true);
  assert.equal(key({ctrlKey: true, isComposing: true}), true);
  assert.equal(key({metaKey: true, repeat: true}), false);
  assert.deepEqual(calls, [['GET', '/api/projects'], readPreferences, ...Array(3).fill([
    ['GET', '/api/skills'], ['GET', '/api/projects']]).flat()]);

  fixtures['/api/start-routes/recommend'] = {suggested: 'brief', reason: unsafe};
  assert.equal(key({ctrlKey: true}), false);
  await settle();
  assert.ok(nodes.newproj.open && nodes.newproj.contains(nodes['np-suggestion']));
  assert.ok(nodes['np-suggestion'].textContent.startsWith(unsafe));
  assert.deepEqual(payloads.at(-1), {intent: input.value});
  pressEscape(nodes.newproj);
  assert.equal(focused, input);
  input.value = 'Nova ideia';
  input.dispatchEvent(new Event('input'));
  assert.match(nodes['np-suggestion'].textContent, /regras locais/);
  click(suggest);
  await settle();
  assert.deepEqual(calls.slice(8), Array(2).fill(['POST', '/api/start-routes/recommend']));
  assert.deepEqual(payloads.at(-1), {intent: 'Nova ideia'});
});

test('Home V2 distingue vazio, arquivados, erro, nova tentativa e recuperação', async () => {
  const {nodes, button, sidebar, fixtures, go, context, calls} = studio('#/home');
  await settle();
  const add = sidebar.children[2].children[1];
  const empty = () => nodes['v2-home'].children[2].children[1].children[0];
  fixtures['/api/projects'] = {projects: []};
  await go('#/home');
  assert.equal(empty().attrs.role, 'status');
  assert.match(empty().textContent, /Ainda não há projetos/);
  fixtures['/api/projects'] = {projects: [{id: 'a', name: 'Exemplo', archived: true}]};
  await go('#/home');
  assert.match(empty().textContent, /arquivados/);
  for (const invalid of [null, {}, {projects: [null]}]) {
    fixtures['/api/projects'] = invalid;
    await go('#/home');
    assert.ok(!add.disabled && !nodes.newproj.open && !nodes['v2-home']);
    assert.match(nodes.view.innerHTML, /role="alert".*não foram recriados/);
    assert.match(nodes.view.innerHTML, /href="#\/recovery"/);
  }
  fixtures['/api/projects'] = {projects: []};
  const retry = nodes.view.innerHTML.match(/onclick="([^"]+)">Tentar novamente/)[1];
  context.event = new Event('click');
  await vm.runInContext(retry, context);
  assert.ok(!add.disabled && !nodes['v2-home'].hidden);
  assert.match(empty().textContent, /Ainda não há projetos/);
  await go('#/recovery');
  assert.deepEqual(calls.at(-1), ['GET', '/api/storage/health']);
  assert.ok(calls.every(([method]) => method === 'GET'));
});

test('Cada categoria escolhe um tipo sem escrever nem alterar a rota, inclusive após remontagem', async () => {
  const types = ['game', 'app', 'sdk', 'research', 'art', 'other'];
  for (const [index, kind] of types.entries()) {
    const {nodes, button, fixtures, calls, payloads, context, go, location} = classicStudio('#/home');
    await settle();
    click(button);
    const category = nodes['v2-home'].children[1].children[index];
    const fields = {'np-name': 'Atlas', 'np-loc': 'local', 'np-intent': 'Um\nrascunho'};
    const radios = () => context.document.querySelectorAll('input[name="np-route"]');
    click(category);
    assert.equal(nodes['np-type'].value, kind);
    assert.equal(focused, nodes['np-name']);
    nodes['np-type'].focus();
    context.hideNewProject();
    assert.equal(focused, category);
    assert.ok(!nodes.newproj.open);
    click(category);
    for (const [id, value] of Object.entries(fields)) nodes[id].value = value;
    click(radios()[1]);
    context.hideNewProject();
    click(nodes['v2-home'].children[1].children[(index + 1) % types.length]);
    assert.equal(radios()[1].checked, true);
    nodes['np-type'].value = kind;
    nodes['np-type'].dispatchEvent(new Event('change'));
    const old = nodes['np-type'];
    await go('#/recovery');
    assert.equal(nodes['np-type'], old);
    assert.ok(!nodes.newproj.open);
    await go('#/home');
    assert.equal(focused, nodes.view);
    click(context.document.getElementById('v2-' + kind));
    assert.equal(nodes.newproj.open, true);
    assert.equal(nodes['np-type'].value, kind);
    assert.deepEqual(radios().map(r => r.checked), [false, true, false]);
    for (const [id, value] of Object.entries(fields)) assert.equal(nodes[id].value, value);
    context.hideNewProject();
    click(button);
    assert.equal(focused, button);
    context.showNewProject();
    assert.equal(nodes['np-type'].value, kind);
    assert.ok(calls.every(([method]) => method === 'GET'));
    fixtures['/api/projects'] = {id: 'novo'};
    click(nodes['np-submit']);
    await settle();
    assert.deepEqual(calls.filter(([m]) => m === 'POST'), [['POST','/api/projects']]);
    assert.deepEqual(payloads.at(-1), {name:'Atlas', location:'local', start_route:'brief', project_type:kind});
    assert.equal(location.hash, '#/project/novo');
    await go(location.hash);
    fixtures['/api/projects'] = {projects: []};
    await go('#/home');
    assert.equal(nodes['np-name'].value, '');
    assert.ok(!nodes.newproj.open);
  }
});

test('Tipo salvo aparece nos recentes e em Geral sem consulta de engine para projeto genérico', async () => {
  const {nodes, button, fixtures, calls, body, go} = studio('#/recovery');
  await settle();
  fixtures['/api/projects'] = {projects: [{id: 'a', name: 'Atlas', project_type: 'sdk', stage: 'mvp'}]};
  fixtures['/api/projects/a/assets/resource-catalog'] = {links: []};
  await go('#/home');
  const tile = nodes['v2-home'].children[2].children[1].children[0];
  assert.match(tile.children[0].attrs['aria-label'], /SDK \/ Ferramenta.*Primeira versão/);
  const project = inspectProject(body, tile.children.at(-1));
  assert.match(visibleText(project.dialog), /Tipo de projeto.*SDK \/ Ferramenta.*Primeira versão/);
  click(project.tabs[2]);
  await settle();
  assert.ok(calls.every(([method, url]) => method === 'GET' && !url.endsWith('/engines')));
});

test('P0.4 • + abre o mesmo diálogo sobre cada rota e devolve foco e rolagem sem remontar', async () => {
  const {nodes, sidebar, context, fixtures, go, location, calls} = studio('', true);
  await settle();
  const add = sidebar.children[2].children[1];
  const dialog = nodes.newproj;
  assert.equal(dialog.tag, 'dialog');
  assert.match(index, /<dialog id="newproj"[^>]*aria-labelledby="np-title"/);
  assert.match(index, /<h2 id="np-title">Criar projeto<\/h2>/);
  fixtures['/api/projects/a'] = {entry:{id:'a', name:'Atlas'}, stage_gate:{stage:'preparation'}};
  for (const route of ['#/project/a','#/skills','#/recovery','#/config/v2/general','#/home']) {
    await go(route);
    const before = calls.length;
    const field = nodes['lia-chat-prompt'] || nodes['np-intent'];
    if (field) field.value = 'Rascunho de fundo';
    const content = nodes.view.children[0];
    nodes.view.scrollTop = 127;
    add.focus();
    click(add);
    assert.equal(location.hash, route);
    assert.ok(dialog.open && !nodes.view.contains(dialog));
    assert.equal(focused, nodes['np-name']);
    const tab = shiftKey => dialog.dispatchEvent(Object.assign(new Event('keydown', {cancelable:true}),
      {key:'Tab', shiftKey}));
    nodes['np-close'].focus();
    assert.equal(tab(true), false);
    assert.equal(focused, nodes['np-submit']);
    assert.equal(tab(false), false);
    assert.equal(focused, nodes['np-close']);
    nodes['np-name'].value = 'Novo';
    pressEscape(dialog);
    assert.ok(!dialog.open && focused === add);
    click(add);
    assert.ok(dialog.open && focused === nodes['np-name']);
    assert.equal(nodes['np-name'].value, 'Novo');
    click(nodes['np-cancel']);
    await settle();
    assert.ok(!dialog.open && focused === add);
    assert.equal(location.hash, route);
    assert.equal(nodes.view.scrollTop, 127);
    assert.equal(nodes.view.children[0], content);
    if (field) assert.equal(field.value, 'Rascunho de fundo');
    assert.equal(calls.length, before);
  }
});

test('Vínculo local usa a origem sem enviar dados do formulário de criação', async () => {
  const {context, nodes, fixtures, calls, payloads, location} = studio('');
  await settle();
  context.showNewProject('sdk');
  nodes['np-name'].value = 'Rascunho';
  nodes['np-loc'].value = 'armazenamento';
  const path = nodes['np-source'];
  const link = nodes['np-link'];
  const route = '/api/headless/projects';
  path.value = 'D:/projetos/sdk';
  fixtures[route] = new Response(JSON.stringify({error: 'Pasta ambígua'}), {status: 400});
  click(link);
  await settle();
  assert.match(nodes['np-error'].textContent, /Pasta ambígua/);
  assert.ok(nodes.newproj.open);
  fixtures[route] = {project_id: 'abc123', created: false, archived: false};
  click(link);
  click(link);
  await settle();
  assert.deepEqual(calls.filter(([, url]) => url === route), [['POST', route], ['POST', route]]);
  assert.deepEqual(payloads.at(-1), {path: 'D:/projetos/sdk'});
  assert.equal(location.hash, '#/project/abc123');
  assert.equal(nodes.newproj.open, false);
  assert.equal(nodes['np-name'].value, 'Rascunho');
  assert.equal(nodes['np-loc'].value, 'armazenamento');
});

test('P0.4 • sugestão no diálogo, rota explícita, erro recuperável e duplo clique', async () => {
  const {nodes, fixtures, context, calls, payloads, location} = studio('');
  await settle();
  const home = nodes['np-intent'];
  const action = home.parent.children.at(-1);
  home.value = 'Criar um aplicativo';
  home.dispatchEvent(new Event('input'));
  fixtures['/api/start-routes/recommend'] = {suggested:'brief', reason:'Texto para executor'};
  click(action);
  await settle();
  const dialog = nodes.newproj;
  assert.ok(dialog.open && dialog.contains(nodes['np-suggestion']));
  assert.equal(focused, nodes['np-name']);
  assert.match(nodes['np-suggestion'].textContent, /instruções para quem vai executar/);
  assert.ok(!context.document.querySelector('input[name="np-route"]:checked'));
  const submit = nodes['np-submit'];
  const posts = () => calls.filter(([m,p]) => m==='POST' && p==='/api/projects').length;
  nodes['np-name'].value = '  ';
  click(submit);
  assert.equal(focused, nodes['np-name']);
  nodes['np-name'].value = '  Atlas  ';
  nodes['np-loc'].value = '  pasta  ';
  click(submit);
  assert.equal(posts(), 0);
  assert.equal(focused, context.document.querySelector('input[name="np-route"]'));
  click(focused);
  nodes['np-type'].value = 'app';
  fixtures['/api/projects'] = new Response(JSON.stringify({error:'Pasta inválida'}), {status:400});
  click(submit);
  click(submit);
  await settle();
  assert.equal(posts(), 1);
  assert.match(nodes['np-error'].textContent, /Pasta inválida/);
  assert.deepEqual(payloads.at(-1), {name:'Atlas', location:'pasta', start_route:'guided', project_type:'app'});
  assert.equal(nodes['np-name'].value, '  Atlas  ');
  assert.equal(nodes['np-loc'].value, '  pasta  ');
  assert.equal(nodes['np-idea'].value, home.value);
  assert.ok(dialog.open && !location.hash);
  nodes['np-idea'].value = 'Ideia descartada';
  nodes['np-idea'].dispatchEvent(new Event('input'));
  click(nodes['np-cancel']);
  assert.equal(focused, action);
  assert.equal(home.value, 'Criar um aplicativo');
  assert.equal(posts(), 1);
  click(action);
  await settle();
  assert.deepEqual(calls.at(-1), ['POST','/api/start-routes/recommend']);
  assert.deepEqual(payloads.at(-1), {intent:'Criar um aplicativo'});
  assert.equal(nodes['np-idea'].value, home.value);
  assert.equal(context.document.querySelector('input[name="np-route"]:checked').value, 'guided');
  fixtures['/api/projects'] = {id:'atlas'};
  nodes['np-loc'].value = '';
  click(submit);
  click(submit);
  await settle();
  assert.equal(posts(), 2, 'uma única criação na nova tentativa');
  assert.equal(location.hash, '#/project/atlas');
  assert.ok(!dialog.open);
  fixtures['/api/projects/atlas'] = {entry:{id:'atlas', name:'Atlas', project_type:'app', start_route:'guided'},
    stage_gate:{stage:'preparation'}, docs:[]};
  await context.navigate();
  assert.equal(nodes['lia-chat-prompt'].value, 'Criar um aplicativo');
  assert.match(nodes.view.innerHTML, /href="#\/project\/atlas\/bootstrap\/preparation">Etapa 0/);
  assert.deepEqual(calls.at(-1), ['GET','/api/projects/atlas']);
});

test('P0.4 • Cancelar, fechar e Escape aguardam o resultado da criação', async () => {
  for (const result of [{id:'antigo'}, new Response('{"error":"antigo"}', {status:400})]) {
    const {nodes, fixtures, context, location} = studio('');
    await settle();
    const category = context.document.getElementById('v2-app');
    click(category);
    nodes['np-name'].value = 'Atlas';
    click(context.document.querySelector('input[name="np-route"]'));
    let finish;
    fixtures['/api/projects'] = new Promise(resolve => { finish = resolve; });
    const pending = context.createProject();
    click(nodes['np-cancel']);
    click(nodes['np-close']);
    nodes.newproj.dispatchEvent(new Event('cancel', {cancelable:true}));
    assert.ok(nodes.newproj.open);
    finish(result);
    await pending;
    if (result.id) {
      assert.equal(location.hash, '#/project/antigo');
      assert.ok(!nodes.newproj.open);
    } else {
      assert.equal(location.hash, '');
      assert.equal(nodes['np-name'].value, 'Atlas');
      assert.match(nodes['np-error'].textContent, /antigo/);
      click(nodes['np-cancel']);
      assert.ok(!nodes.newproj.open);
    }
  }
});

test('Resposta de criação atrasada não navega, duplica POST nem toma o foco do novo rascunho', async () => {
  const {nodes, button, fixtures, calls, context, go, location} = studio('#/home');
  await settle();
  click(context.document.getElementById('v2-research'));
  nodes['np-name'].value = 'Atlas';
  click(context.document.querySelector('input[name="np-route"]'));
  let finish;
  fixtures['/api/projects'] = new Promise(resolve => { finish = resolve; });
  const creating = context.createProject();
  await go('#/recovery');
  fixtures['/api/projects'] = {projects: []};
  await go('#/home');
  context.showNewProject();
  nodes['np-name'].value = 'Outro';
  nodes['np-name'].focus();
  await context.createProject();
  finish({id: 'primeiro'});
  await creating;
  assert.equal(location.hash, '#/home');
  assert.equal(focused, nodes['np-name']);
  assert.equal(nodes['np-name'].value, 'Outro');
  assert.equal(nodes['np-type'].value, 'research');
  assert.deepEqual(calls.filter(([m]) => m === 'POST'), [['POST','/api/projects']]);
});

test('Criar projeto e carregar exemplo mantêm a edição feita durante o envio na Home', async () => {
  for (const action of ['createProject', 'loadExample']) {
    const {nodes, button, fixtures, context, location} = studio('#/home');
    await settle();
    click(context.document.getElementById('v2-research'));
    nodes['np-name'].value = 'Atlas';
    click(context.document.querySelector('input[name="np-route"]'));
    let finish;
    fixtures[action === 'createProject' ? '/api/projects' : '/api/example'] =
      new Promise(resolve => { finish = resolve; });
    const pending = context[action]();
    nodes['np-name'].value = 'Outro';
    finish({id:'atlas'});
    await pending;
    assert.equal(location.hash, '#/home');
    assert.equal(nodes['np-name'].value, 'Outro');
    assert.match((action === 'createProject' ? nodes['np-error'] : nodes.toast).textContent, /rascunho/i);
  }
});

test('Etapa 0 preserva edições durante o POST, inclusive ao voltar após a geração', async () => {
  for (const route of ['guided', 'brief']) {
    const {nodes, fixtures, context, go, location, payloads, calls} = studio('#/home');
    await settle();
    const base = '/api/projects/a';
    const hash = '#/project/a/bootstrap';
    fixtures[base] = {entry: {id:'a', name:'Atlas', project_type:'art', start_route:route},
      stage_gate: {stage:'preparation', blockers:[], history:[]}, docs:[], modules:[]};
    fixtures[base + '/agent-runtime'] = {enabled:false};
    await go(hash);
    nodes['b-idea'].value = 'A';
    if (route === 'brief') nodes['b-delivery'].value = 'Catálogo';
    let finish;
    fixtures[base + '/bootstrap'] = new Promise(resolve => { finish = resolve; });
    const pending = context.runBootstrap('a', route);
    const field = route === 'guided' ? 'b-idea' : 'b-req';
    const edited = route === 'guided' ? 'B' : 'Digital\n';
    nodes[field].value = edited;
    nodes[field].focus();
    await context.runBootstrap('a', route);
    assert.equal(calls.filter(([m]) => m === 'POST').length, 1);
    assert.equal(payloads.at(-1).answers.idea, 'A');
    if (route === 'brief') await go('#/home');
    fixtures[base].docs.push('PROJECT_BRIEF.md');
    finish({});
    await pending;
    if (route === 'guided') {
      assert.equal(location.hash, hash);
      assert.equal(focused, nodes[field]);
      assert.match(nodes.toast.textContent, /rascunho/i);
      await go('#/home');
    }
    assert.equal(location.hash, '#/home');
    await go(hash);
    assert.equal(nodes[field].value, edited);
    assert.match(nodes.view.innerHTML, /rascunho/i);
    assert.doesNotMatch(nodes.view.innerHTML, /onclick="runBootstrap/);
  }
});

test('Projeto genérico mantém Etapa 0 por projeto e não consulta engine, loop ou fatia jogável', async () => {
  const {nodes, fixtures, calls, payloads, context, go, location, button, canLeave} = studio('#/home');
  await settle();
  const gate = {stage: 'preparation', next_stage: 'mvp', status: 'ready', blockers: [], history: []};
  for (const id of ['a', 'b']) {
    fixtures['/api/projects/' + id] = {entry: {id, name: 'Atlas', project_type: 'art', start_route:'brief'},
      stage_gate: gate, docs: [], modules: []};
    fixtures['/api/projects/' + id + '/agent-runtime'] = {enabled: true};
  }
  const generic = () => {
    assert.match(nodes.view.innerHTML, /Arte e design/);
    assert.match(nodes.view.innerHTML, /Primeira versão/);
    assert.doesNotMatch(nodes.view.innerHTML, /GDD|engine|gameplay|Godot|jogador|jogo|jogável|playtest/i);
  };
  await go('#/project/a/bootstrap');
  generic();
  assert.equal(canLeave(), true);
  const fields = {'b-idea': 'Exposição', 'b-delivery': 'Catálogo', 'b-req': 'Digital\nImpresso'};
  for (const [id, value] of Object.entries(fields)) nodes[id].value = value;
  assert.equal(canLeave(), false);
  await go('#/project/b/bootstrap');
  assert.equal(canLeave(), false);
  for (const id of Object.keys(fields)) assert.equal(nodes[id].value, '');
  nodes['b-idea'].value = 'Outro';
  for (const section of ['stage', 'stage/mvp', 'stage/production', 'stage/delivery', 'overview', 'config', 'qa']) {
    await go('#/project/a/' + section);
    generic();
  }
  await go('#/project/a/bootstrap');
  assert.equal(focused, nodes.view);
  for (const [id, value] of Object.entries(fields)) assert.equal(nodes[id].value, value);
  assert.ok(calls.every(([method, url]) => method === 'GET' && !/engine|vertical-slice|gameplay|agent-runs/.test(url)));
  fixtures['/api/projects/a/bootstrap'] = {};
  const submit = nodes.view.innerHTML.match(/onclick="(runBootstrap[^"]+)"/)[1];
  await vm.runInContext(submit, context);
  assert.deepEqual(calls.filter(([m]) => m === 'POST'), [['POST','/api/projects/a/bootstrap']]);
  assert.equal(location.hash, '#/project/a/docs');
  assert.equal(payloads.at(-1).answers.idea, 'Exposição');
  assert.deepEqual(payloads.at(-1).answers.requirements, ['Digital', 'Impresso']);
  assert.ok(!Object.hasOwn(payloads.at(-1).answers, 'engine'));
});

async function desktopHome() {
  const app = studio('#/home');
  app.fixtures['/api/setup'] = {owner: 'ready'};
  vm.runInContext(read('project-chat.js'), app.context);
  await settle();
  return app;
}

test('Janela cria só com nome, mostra pasta e mantém as rotas em Opções', async () => {
  const url = '/api/conversation/projects';
  for (const route of ['chat', 'guided', 'brief']) {
    const {nodes, fixtures, context, calls, location, payloads} = await desktopHome();
    fixtures[url] = {folder: 'Documentos/Projetos Lia'};
    click(context.document.getElementById('v2-app'));
    await settle();
    assert.deepEqual(payloads.at(-1), {action:'default_folder'});
    assert.equal(nodes['np-parent'].textContent, 'Documentos/Projetos Lia');
    assert.equal(nodes['np-options'].open, false);
    assert.equal(nodes['np-submit'].textContent, 'Criar e conversar');
    assert.equal(context.creationFields().route, 'chat');
    assert.equal(focused, nodes['np-name']);
    nodes['np-name'].value = 'Notas';
    if (route !== 'chat') {
      nodes['np-options'].open = true;
      click(context.document.querySelectorAll('input[name="np-route"]').find(r => r.value === route));
      fixtures[url] = {folder: 'Outra pasta', folder_ref: 'opaca'};
      click(nodes['np-choose']);
      await settle();
      assert.deepEqual(payloads.at(-1), {action:'choose_folder'});
      assert.equal(nodes['np-parent'].textContent, 'Outra pasta/Notas');
    }
    fixtures[url] = {project_id:'novo'};
    nodes['np-name'].dispatchEvent(Object.assign(new Event('keydown'), {key:'Enter'}));
    click(nodes['np-submit']);
    await settle();
    assert.equal(location.hash, '#/project/novo');
    assert.deepEqual(payloads.at(-1), {action:'create', name:'Notas', project_type:'app', start_route:route,
      ...(route === 'chat' ? {} : {folder_ref:'opaca'})});
    assert.equal(calls.filter(([m]) => m === 'POST').length, route === 'chat' ? 2 : 3);
    assert.ok(!nodes.newproj.open);
  }
});

test('Ideia no Início cria uma vez e vira rascunho sem enviar nem sugerir rota', async () => {
  const {nodes, fixtures, context, calls, location, payloads} = await desktopHome();
  const input = nodes['np-intent'];
  input.isConnected = true;
  input.value = 'Uma ideia\ncom / e ?';
  input.dispatchEvent(new Event('input'));
  fixtures['/api/conversation/projects'] = {folder: 'Destino'};
  input.dispatchEvent(Object.assign(new Event('keydown'), {key:'Enter', ctrlKey:true}));
  click(input.parent.children.at(-1));
  await settle();
  assert.ok(nodes.newproj.open);
  assert.deepEqual(payloads.at(-1), {action: 'default_folder'});
  assert.equal(nodes['np-name'].value, 'Uma ideia');
  assert.equal(nodes['np-parent'].textContent, 'Destino/Uma ideia');
  nodes['np-name'].value = 'Atlas';
  nodes['np-name'].dispatchEvent(new Event('input'));
  assert.equal(nodes['np-parent'].textContent, 'Destino/Atlas');
  fixtures['/api/conversation/projects'] = {project_id: 'ideia'};
  click(nodes['np-submit']);
  await settle();
  assert.equal(location.hash, '#/project/ideia');
  assert.equal(context.projectChat('ideia').draft, 'Uma ideia\ncom / e ?');
  assert.equal(input.value, '');
  assert.equal(calls.filter(([m]) => m === 'POST').length, 2);
  assert.deepEqual(payloads.at(-1), {action:'create', name:'Atlas', project_type:'other', start_route:'chat'});
});

test('A sugestão usa os nomes reservados enviados pelo servidor, inclusive sobrescritos', async () => {
  const {nodes, fixtures, context} = await desktopHome();
  fixtures['/api/conversation/projects'] = {folder:'Destino', reserved_names:['com¹','com²','com³','lpt²','nul']};
  click(context.document.getElementById('v2-app'));
  await settle();
  for (const name of ['COM¹','Com²','com³','LPT²','NuL','COM0','LPT0','COM10']) {
    editGeneral(nodes['np-idea'], name);
    assert.equal(nodes['np-name'].value, /0$/.test(name) ? name : '');
  }
});

test('A sugestão remove caracteres inválidos e respeita o nome editado', async () => {
  const {nodes, fixtures, context} = await desktopHome();
  fixtures['/api/conversation/projects'] = {folder:'Destino'};
  click(context.document.getElementById('v2-app'));
  await settle();
  const idea = nodes['np-idea'];
  idea.value = 'Quero criar um calendário: aulas / provas?';
  idea.dispatchEvent(new Event('input'));
  assert.equal(nodes['np-parent'].textContent, 'Destino/Calendário aulas provas');
  nodes['np-name'].value = 'Agenda';
  idea.value += ' Mais detalhes';
  idea.dispatchEvent(new Event('input'));
  assert.equal(nodes['np-name'].value, 'Agenda');
});

test('O seletor cancelado não troca a pasta e o erro de criação preserva nome e ideia', async () => {
  const {nodes, fixtures, context, calls} = await desktopHome();
  const url = '/api/conversation/projects';
  fixtures[url] = {folder:'Documentos/Projetos Lia'};
  click(context.document.getElementById('v2-app'));
  await settle();
  nodes['np-name'].value = 'Notas';
  nodes['np-idea'].value = 'Ideia temporária';
  fixtures[url] = {cancelled:true};
  click(nodes['np-choose']);
  await settle();
  assert.equal(nodes['np-parent'].textContent, 'Documentos/Projetos Lia');
  delete fixtures[url];
  click(nodes['np-submit']);
  await settle();
  assert.ok(nodes.newproj.open && !nodes['np-error'].hidden);
  assert.equal(nodes['np-name'].value, 'Notas');
  assert.equal(nodes['np-idea'].value, 'Ideia temporária');
  assert.equal(calls.filter(([m]) => m === 'POST').length, 3);
});

test('Criar e abrir sem a sessão desktop exige uma rota e mantém o contrato de jogo', async () => {
  for (const route of ['brief', 'guided']) {
    const {nodes, button, fixtures, calls, payloads, location, context} = studio('#/home');
    await settle();
    const game = context.document.getElementById('v2-game');
    click(game);
    assert.ok(nodes.newproj.open && focused === nodes['np-name']);
    const radios = context.document.querySelectorAll('input[name="np-route"]');
    assert.deepEqual(radios.map(r => r.value), ['guided', 'brief', 'chat']);
    assert.ok(nodes['np-chat'].hidden);
    nodes['np-name'].value = 'Ilhas';
    nodes['np-idea'].value = 'Ideia ainda em revisão';
    click(nodes['np-submit']);
    await settle();
    assert.ok(!nodes['np-route-error'].hidden && focused === radios[0]);
    assert.deepEqual(calls, [readPreferences, ['GET', '/api/projects']]);
    radios.find(r => r.value === route).checked = true;
    fixtures['/api/projects'] = {id: 'criado'};
    click(nodes['np-submit']);
    await settle();
    assert.deepEqual(calls.slice(2), [['POST', '/api/projects']]);
    assert.deepEqual(payloads.at(-1), {name: 'Ilhas', start_route: route, project_type: 'game'});
    assert.equal(location.hash, '#/project/criado');
    fixtures['/api/projects/criado'] = {entry:{id:'criado', name:'Ilhas', start_route:route},
      stage_gate:{stage:'preparation', blockers:[]}, docs:[]};
    await context.navigate();
    assert.equal(nodes['lia-chat-prompt'].value, 'Ideia ainda em revisão');
    assert.deepEqual(calls.slice(3), [['GET','/api/projects/criado']]);
    const bootstrap = nodes.view.innerHTML.match(/href="(#\/project\/criado\/bootstrap\/preparation)">Etapa 0/)[1];
    fixtures['/api/projects/criado/agent-runtime'] = {enabled:false};
    location.hash = bootstrap;
    await context.navigate();
    assert.ok(nodes['bootstrap-fields']);
    assert.equal(!!nodes['b-delivery'], route === 'brief');
  }
});

test('A sugestão de início tem o mesmo nome na página e no diálogo', () => {
  assert.match(index, /id="np-suggest"[^>]*>Sugerir como começar</);
  assert.match(read('v2-composer.js'), /"Sugerir como começar"/);
  assert.doesNotMatch(index + read('v2-composer.js') + read('app.js'), /sugerir (?:a )?rota/i);
  assert.match(index, /id="np-close"[^>]*title="Fechar/);
  assert.match(index, /name="np-route" value="chat" aria-describedby="route-help"/);
});

test('Superfícies escuras e foco seguem a Foundation inclusive na interface de compatibilidade', () => {
  const styles = read('styles.css');
  const dark = palette(':root');
  assert.deepEqual([dark.bg, dark.panel, dark.field, dark.hover, dark.active, dark.ink, dark.focus],
    ['141122', '1c192b', '201d2f', '2b283a', '363245', 'e6dff8', 'ffb1c5']);
  // As páginas independentes não carregam v2.css. No Studio os dois níveis
  // precisam resolver os aliases, inclusive com a barra lateral desativada.
  assert.ok(index.indexOf('/styles.css') < index.indexOf('/v2.css'));
  assert.match(css, /:root, body\s*\{\s*--bg: var\(--v2-bg\);\s*--panel: var\(--v2-panel\);\s*--panel-2: var\(--v2-field\);/);
  assert.doesNotMatch(styles.slice(styles.indexOf('* { box-sizing:')), /#[0-9a-f]{6}/i);
  assert.doesNotMatch(css + styles, /outline-offset:\s*-/);
  assert.match(css, /outline-offset: var\(--lia-color-focus-offset\)/);
  assert.match(css, /\.shell-v2 :is\(pre, code\)\s*\{\s*font-family: var\(--lia-font-family-mono\)/);
  assert.match(styles, /textarea \{[^}]*font-family: var\(--lia-font-family-mono,/);
});

test('Conversa mantém alvos de 44 px e leitura de 14 px', () => {
  assert.match(css, /\.chat-menu-heading\s*\{[^}]*font-size: max\(14px, \.875rem\)/);
  assert.match(css, /#project-conversation summary\s*\{[^}]*min-height: 44px;[^}]*padding-inline:/);
  assert.match(css, /\.v2-button, \.v2-control\s*\{[^}]*min-height: max\(44px, 2\.75rem\)/);
  assert.match(css, /\.v2-composer #lia-chat-prompt\s*\{[^}]*min-height: max\(44px,/);
  assert.match(css, /\.chat-markdown table\s*\{[^}]*table-layout: fixed/);
  assert.match(css, /\.chat-markdown :is\(th,td\)\s*\{[^}]*overflow-wrap: anywhere/);
  assert.match(css, /\.chat-markdown pre > code\s*\{[^}]*white-space: pre-wrap;[^}]*overflow-wrap: anywhere/);
  assert.match(css, /pre\.diff\s*\{[^}]*white-space: pre-wrap;[^}]*overflow-wrap: anywhere/);
  assert.doesNotMatch(css, /#lia-chat-prompt\s*\{[^}]*outline: none/);
});

test('Conversa larga limita a leitura e o Início compacto deixa a página rolar', () => {
  assert.match(css, /@media \(min-width: 1921px\)[\s\S]*?\.chat-column,[^{]*\{[^}]*1040px/);
  assert.match(css, /\.chat-markdown :is\(p,ul,ol,blockquote\)[^{]*\{[^}]*max-width: 75ch/);
  const compact = css.split('@media (max-height: 820px) and (min-width: 1200px)')[1];
  assert.match(compact, /\.home-shell:has\([^{]*\{[^}]*overflow: visible/);
  assert.match(compact, /\.v2-categories \{ grid-template-columns: repeat\(6,/);
  assert.match(read('agent-accounts.js'), /principal conversa.*coordenador planeja.*executores realizam/);
});

test('P1 • Fundação, uma única rolagem vertical e faixa independente', () => {
  assert.ok(index.indexOf('lia-foundation-tokens.css') >= 0 &&
    index.indexOf('lia-foundation-tokens.css') < index.indexOf('v2.css'));
  assert.doesNotMatch(css + read('styles.css'), /#(?:14010b|260b1a|351324)/i);
  assert.equal(palette(':root').bg, '141122');
  assert.match(css, /--v2-bg: var\(--lia-color-canvas\)/);
  assert.match(css, /#lia-chat-scroll\s*\{[^}]*max-width: none;[^}]*overflow: hidden auto;/);
  assert.match(css, /\.chat-column, #lia-chat-scroll \+ \.v2-composer\s*\{[^}]*min\(820px,/);
  assert.doesNotMatch(css, /(?:\.chat-result pre|#lia-chat-scroll \+ \.v2-composer)\s*\{[^}]*overflow(?:-y)?: auto/);
  assert.match(css, /#lia-chat-prompt\s*\{[^}]*8lh/);
  assert.doesNotMatch(read('app.js'), /<h1>Chat<\/h1>/);
});
test('P1 • confirmações de conversa e contas ficam no diálogo do aplicativo', () => {
  const app = read('app.js');
  for (const code of [read('agent-accounts.js'), read('project-chat.js'),
    app.slice(app.indexOf('function wireChat('), app.indexOf('function renderStagePipeline('))]) {
    assert.doesNotMatch(code, /(?<!LiaV2\.)\b(?:confirm|alert)\s*\(/);
    assert.match(code, /await LiaV2\.confirm\(/);
  }
});
