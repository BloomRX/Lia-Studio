// Contratos offline dos componentes. O DOM mínimo não mede layout nem simula WebView2.
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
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

const colors = Object.fromEntries([...css.matchAll(/--v2-(\w+): #([\da-f]{6});/g)]
  .map(([, key, hex]) => [key, hex]));
function luminance(name) {
  const [r, g, b] = colors[name].match(/../g).map(pair => {
    const v = parseInt(pair, 16) / 255;
    return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
  });
  return .2126 * r + .7152 * g + .0722 * b;
}
function contrast(fg, bg, min) {
  const ratio = (luminance(fg) + .05) / (luminance(bg) + .05);
  assert.ok(ratio >= min, [fg, bg, ratio].join(' '));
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
  replaceChildren(...nodes) { this.children = nodes; }
  removeAttribute(key) { delete this.attrs[key]; }
  contains(node) { return node === this || this.children.some(child => child.contains?.(node)); }
  append(...nodes) { this.children.push(...nodes); }
  prepend(node) { this.children.unshift(node); }
  setAttribute(key, value) { this.attrs[key] = value; }
  getAttribute(key) { return this.attrs[key]; }
  get control() { return this.children.find(node => ['input', 'select'].includes(node.tag)); }
  focus() { focused = this; }
  // Modelo do comportamento nativo de <dialog> no DOM mínimo.
  showModal() {
    this.opener = focused;
    this.open = true;
    this.children.find(child => child.autofocus)?.focus();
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
  remove() { this.removed = true; }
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
  'home', 'project', 'library', 'settings', 'animation', 'data']) {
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
assert.equal(paths.size, 13);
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

// Executa a shell junto com o roteador real. Cada caso tem um documento novo.
function studio(hash, compact = false) {
  const files = ['v2-components.js', 'v2-shell.js', 'app.js'];
  assert.deepEqual([...index.matchAll(/src="\/static\/([^"]+)"/g)].slice(-3).map(m => m[1]), files);
  assert.match(index, /<nav id="v2-sidebar"[^>]* hidden>/);
  const nodes = {};
  for (const id of ['view', 'toast', 'shell-context', 'switch-shell', 'v2-sidebar']) {
    nodes[id] = Object.assign(new Element('div'), {id});
  }
  const sidebar = nodes['v2-sidebar'];
  const button = nodes['switch-shell'];
  sidebar.hidden = button.hidden = true;
  const body = new Element('body');
  const calls = [];
  const location = {hash};
  let navigate;
  const media = Object.assign(new EventTarget(), {matches: compact});
  const window = {
    matchMedia: () => media,
    addEventListener(type, callback) { if (type === 'hashchange') navigate = callback; },
  };
  const fixtures = {
    '/api/projects': {projects: [{id: 'a', name: unsafe}, {id: 'ab', name: 'Outro', archived: true}]},
    '/api/projects/ab': {entry: {name: 'Nome atual', archived: true}, stage_gate: {stage: 'preparation', blockers: []}},
    '/api/projects/ab/agent-runtime': {enabled: false},
    '/api/skills': {skills: []},
    '/api/storage/health': {issues: []},
  };
  const context = vm.createContext({
    window, location, document: {...document, body, getElementById: id => nodes[id],
      addEventListener: (type, callback) => body.addEventListener(type, callback),
      get activeElement() { return focused; }, querySelectorAll: () => []},
    fetch: async (url, options) => {
      calls.push([options.method, url]);
      const data = await fixtures[url];
      return {ok: !!data, json: async () => data || {error: 'Indisponível'}};
    },
  });
  for (const file of files) vm.runInContext(read(file), context, {filename: file});
  return {nodes, sidebar, button, body, calls, fixtures, location,
    go(next) { location.hash = next; return navigate({type: 'hashchange'}); }};
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const click = el => el.dispatchEvent(new Event('click'));

test('V2 explícita preserva rota, rascunho, painéis e foco ao voltar', async () => {
  const {nodes, sidebar, button, body, calls, location, go} = studio('#/home');
  await settle();
  assert.ok(sidebar.hidden && !button.hidden);
  assert.deepEqual(body.classes, []);
  assert.deepEqual(calls, [['GET', '/api/projects']]);
  nodes.newproj = new Element('div');
  nodes['np-name'] = new Element('input');
  nodes['np-name'].value = 'Rascunho';
  const home = nodes.view.innerHTML;
  click(button);
  assert.ok(!sidebar.hidden && body.classes.includes('shell-v2'));
  assert.equal(focused, button);
  const [toggle, start, heading, list, skills, animation, recovery, config] = sidebar.children;
  assert.deepEqual([start, skills, animation, recovery, config].map(a => a.href),
    ['#/home', '#/skills', '/static/animation.html', '#/recovery', '#/config']);
  assert.equal(start.attrs['aria-current'], 'page');
  assert.equal(list.children[0].children[1].textContent, unsafe);
  assert.equal(list.children[1].href, '#/project/ab/stage');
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
  click(button);
  assert.equal(focused, button);
  assert.equal(location.hash, '#/home');
  assert.equal(nodes.view.innerHTML, home);
  assert.equal(nodes['np-name'].value, 'Rascunho');
  assert.deepEqual(body.classes, []);
  assert.equal(calls.length, 1);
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
  assert.deepEqual(calls.slice(1), [['GET', '/api/projects/ab'], ['GET', '/api/projects/ab/agent-runtime']]);
  click(button);
  await go('#/project/missing/stage');
  assert.ok(!list.children.some(item => item.attrs['aria-current']));
  await go('#/skills/new');
  assert.equal(skills.attrs['aria-current'], 'page');
  await go('#/recovery');
  assert.equal(recovery.attrs['aria-current'], 'page');
  assert.equal(skills.attrs['aria-current'], undefined);
  await go('#/config');
  assert.equal(config.attrs['aria-current'], 'page');
  assert.equal(recovery.attrs['aria-current'], undefined);
  click(heading.children[1]);
  await go(location.hash);
  assert.equal(location.hash, '#/home');
  assert.equal(focused, nodes['np-name']);
});

test('Link direto e janela estreita ignoram índice atrasado após retorno à Home', async () => {
  const {sidebar, button, calls, fixtures, go, nodes} = studio('#/project/ab/conversa', true);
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
