"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class Element {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.style = {};
    this.disabled = false;
    this._value = "";
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  get options() { return this.tagName === "select" ? this.children : []; }
  get value() { return this._value || (this.tagName === "select" ? this.options[0]?.value || "" : ""); }
  set value(value) { this._value = value; }
  focus() { this.focused = true; }
}
function descendants(element) {
  return [element, ...element.children.filter(child => child instanceof Element).flatMap(descendants)];
}
function text(element) {
  return (element.textContent || "") + element.children.map(child => child instanceof Element ? text(child) : child).join("");
}

async function fixture({disposable = true, archived = false} = {}) {
  const host = new Element("section");
  let runStarted = false;
  const calls = [];
  const context = {
    window: {},
    document: {getElementById: id => id === "unreal-workspace" ? host : null, createElement: tag => new Element(tag)},
    confirm: () => true,
    historyLink: (pid, stage, mode, id) => "#/project/" + pid + "/runs/" + stage + "/" + mode + "/" + id,
    api: async (method, url, body) => {
      calls.push({method, url, body});
      if (url.endsWith("/workspace")) return {binding:{revision:"rev-1", executable:"UnrealEditor.exe", project_path:"J:/Fixture/Test.uproject"},
        project:{disposable, engine_found:true, targets:["TestEditor"], engine:{root:"J:/UE", version:"5.9.0"}}};
      if (url.endsWith("/runs")) return {runs: runStarted ? [{id:"run-1", action:"build", status:"running", started_at:"2026-12-06"}] : []};
      if (url.endsWith("/run")) { runStarted = true; return {id:"run-1"}; }
      if (url.endsWith("/runs/run-1")) return {id:"run-1", action:"build", status:"running", started_at:"2026-12-06",
        live:{stdout:"<script>bad()</script>",stderr:"",truncated:false}};
      if (url.endsWith("/cancel/run-1")) return {id:"run-1"};
      throw new Error("Unexpected endpoint " + url);
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/static/unreal.js"), "utf8"), context);
  await context.window.mountUnrealPanel("project-1", [["module/task", "Minha Task"]], archived, "mvp");
  return {context, host, calls};
}

(async () => {
  const readonly = await fixture({disposable:false});
  const r0Controls = descendants(readonly.host).find(node => node.tagName === "fieldset");
  assert.equal(r0Controls.disabled, true);
  assert.match(text(readonly.host), /R0.*Somente leitura/);
  await descendants(readonly.host).find(node => text(node) === "Compilar target (UBT)").onclick();
  assert.ok(readonly.calls.every(call => call.method === "GET"));
  const archived = await fixture({archived:true});
  assert.equal(descendants(archived.host).find(node => node.tagName === "fieldset").disabled, true);

  const active = await fixture();
  const build = descendants(active.host).find(node => text(node) === "Compilar target (UBT)");
  active.context.confirm = () => false;
  await build.onclick();
  assert.ok(active.calls.every(call => call.method === "GET"));
  active.context.confirm = () => true;
  descendants(active.host).find(node => node.tagName === "select").value = "module/task";
  await build.onclick();
  const post = active.calls.find(call => call.method === "POST");
  assert.equal(post.url, "/api/projects/project-1/unreal/run");
  assert.deepEqual(JSON.parse(JSON.stringify(post.body)), {
    revision:"rev-1", confirm:true, action:"build", module_id:"module", task_id:"task", target:"TestEditor",
  });
  const output = descendants(active.host).find(node => node.tagName === "pre");
  assert.equal(text(output), "<script>bad()</script>");
  assert.ok(descendants(active.host).every(node => node.tagName !== "script"));
  const stop = descendants(active.host).find(node => text(node) === "Solicitar encerramento");
  await stop.onclick();
  assert.ok(active.calls.some(call => call.method === "POST" && call.url.endsWith("/cancel/run-1")));
  assert.ok(descendants(active.host).some(node => node.tagName === "a" && node.href.endsWith("/run/run-1")));
  console.log("Unreal UI regression: OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
