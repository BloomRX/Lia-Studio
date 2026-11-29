import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../app/static/forge-animation.js", import.meta.url), "utf8");
const original = Buffer.from('{\r\n  "id": "modelo", "version": "1.0.0", "label": "Olá"\r\n}\r\n');

function createElement() {
  const listeners = new Map();
  return {
    value: "",
    textContent: "",
    addEventListener(type, listener) { listeners.set(type, listener); },
    trigger(type) { return listeners.get(type)({ isTrusted: true }); },
    replaceChildren() {},
    append() {},
    focus() {},
  };
}

function editor(showSaveFilePicker) {
  const input = createElement();
  const source = createElement();
  const status = createElement();
  const check = createElement();
  const save = createElement();
  const fields = {
    "forge-file": input,
    "forge-source": source,
    "forge-status": status,
    "forge-details": createElement(),
    "forge-check": check,
    "forge-export": save,
  };

  input.files = [{ size: original.length, async arrayBuffer() { return Uint8Array.from(original).buffer; } }];
  runInNewContext(script, {
    window: { chrome: { webview: {} }, showSaveFilePicker },
    document: {
      getElementById: id => fields[id],
      createElement,
      createTextNode: text => text,
    },
    TextEncoder,
    TextDecoder,
    AbortController,
    requestAnimationFrame: callback => callback(),
    async fetch(url, { body }) {
      assert.equal(url, "/api/animation/forge-v1/inspect");
      return { ok: true, async json() { return JSON.parse(new TextDecoder().decode(body)); } };
    },
  });

  return {
    input, source, status, check, save,
    async open() {
      await input.trigger("change");
      await check.trigger("click");
      assert.equal(save.disabled, false);
    },
    async revise(label) {
      source.value = JSON.stringify({ id: "modelo", version: "2.0.0", label });
      source.trigger("input");
      assert.equal(save.disabled, true);
      await check.trigger("click");
    },
  };
}

test("preserva os bytes originais e anuncia sucesso só após fechar o arquivo", async () => {
  let enteredClose;
  let finishClose;
  const closing = new Promise(resolve => { enteredClose = resolve; });
  const committed = new Promise(resolve => { finishClose = resolve; });
  let bytes;
  let picks = 0;
  const app = editor(async () => {
    picks++;
    return {
      async createWritable() {
        return {
          async write(data) { bytes = Buffer.from(data); },
          async close() { enteredClose(); await committed; },
        };
      },
    };
  });

  await app.open();
  app.source.value = original.toString("utf8").replaceAll("\r\n", "\n");
  app.source.trigger("input");
  await app.check.trigger("click");
  const saving = app.save.trigger("click");
  await closing;
  try {
    assert.deepEqual(bytes, original);
    assert.equal(app.input.disabled, true);
    assert.equal(app.source.readOnly, true);
    assert.doesNotMatch(app.status.textContent, /exportado/);
    await app.save.trigger("click");
    assert.equal(picks, 1);
  } finally {
    finishClose();
    await saving;
  }
  assert.match(app.status.textContent, /exportado com os mesmos bytes/);
  assert.equal(app.save.disabled, false);
});

test("cancelar o seletor mantém a revisão anterior", async () => {
  const app = editor(async () => { throw new DOMException("Diálogo cancelado", "AbortError"); });
  await app.open();
  await app.revise("primeira edição");
  await app.save.trigger("click");
  assert.match(app.status.textContent, /Exportação cancelada/);
  await app.revise("outra edição com a mesma versão");
  assert.equal(app.save.disabled, false);
});

test("uma falha em fechar o arquivo não anuncia sucesso nem promove a revisão", async () => {
  let aborts = 0;
  const app = editor(async () => ({
    async createWritable() {
      return {
        async write() {},
        async close() { throw new DOMException("Falha após a gravação", "AbortError"); },
        async abort() { aborts++; },
      };
    },
  }));
  await app.open();
  await app.revise("primeira edição");
  await app.save.trigger("click");
  assert.match(app.status.textContent, /Não foi possível gravar/);
  assert.equal(aborts, 1);
  await app.revise("outra edição com a mesma versão");
  assert.equal(app.save.disabled, false);
});
