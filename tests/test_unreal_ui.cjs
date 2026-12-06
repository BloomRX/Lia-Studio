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

async function fixture({disposable = true, archived = false, packageAvailable = true, packageTargets = ["Test"],
  initialRuns = [], detailById = {}, projectOverrides = {}, bindingOverrides = {}, mcpReply = () => ({
    editor_run_id:"editor-fixture",protocol:"2025-03-26",tools:[],toolsets:null,tools_truncated:false,
  }), tagReply = () => ({id:"tag-read-1",result:{tag_read:{tags:[],count:0,truncated:false,parent_tag:"",editor_run_id:"editor-1"}}}),
  pluginReply = () => { throw Error("Observação indisponível"); }} = {}) {
  const host = new Element("section");
  let runStarted = false;
  let action = "build";
  const calls = [];
  const context = {
    window: {},
    document: {getElementById: id => id === "unreal-workspace" ? host : null, createElement: tag => new Element(tag)},
    confirm: () => true,
    historyLink: (pid, stage, mode, id) => "#/project/" + pid + "/runs/" + stage + "/" + mode + "/" + id,
    api: async (method, url, body) => {
      calls.push({method, url, body});
      if (url.endsWith("/workspace")) return {binding:{revision:"rev-1", executable:"UnrealEditor.exe", project_path:"J:/Fixture/Test.uproject",...bindingOverrides},
        project:{disposable, engine_found:true, targets:["TestEditor"], package_targets:packageTargets,
          engine:{root:"J:/UE", version:"5.9.0",package_available:packageAvailable}, ...projectOverrides}};
      if (url.endsWith("/runs")) return {runs: [...initialRuns, ...(runStarted ? [{id:"run-1", action, status:action === "package" ? "completed" : "running", started_at:"2026-12-06"}] : [])]};
      if (url.endsWith("/run")) { runStarted = true; action = body.action; return {id:"run-1"}; }
      if (url.endsWith("/mcp/discover")) return mcpReply(body);
      if (url.endsWith("/mcp/tags")) return tagReply(body);
      if (url.endsWith("/mcp/plugins")) return pluginReply(body);
      const id = url.split("/").at(-1);
      if (method === "GET" && url.includes("/runs/") && detailById[id]) return detailById[id];
      if (url.endsWith("/runs/run-1")) return {id:"run-1", action, status:action === "package" ? "completed" : "running", started_at:"2026-12-06",
        live:{stdout:"<script>bad()</script>",stderr:"",truncated:false},
        result:action === "package" ? {code:"exit_zero",exit_code:0,package:{path:"Saved/<Game>.exe",platform:"Win64",
          sha256:"a".repeat(64),bytes:128,cooked_containers:["Game.pak"]}} : null};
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
  assert.match(text(readonly.host), /pacote e playtest exigem/);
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

  const findPackage = host => descendants(host).find(node => text(node) === "Gerar pacote Win64");
  for (const settings of [{disposable:false}, {archived:true}, {packageAvailable:false}, {packageTargets:[]}]) {
    const blocked = await fixture(settings);
    await findPackage(blocked.host).onclick();
    assert.ok(blocked.calls.every(call => call.method === "GET"));
  }
  const packaged = await fixture();
  assert.ok(packaged.calls.every(call => call.method === "GET"));
  packaged.context.confirm = () => false;
  await findPackage(packaged.host).onclick();
  assert.ok(packaged.calls.every(call => call.method === "GET"));
  let packageConsent;
  packaged.context.confirm = message => {packageConsent = message; return true;};
  await findPackage(packaged.host).onclick();
  assert.match(packageConsent, /Pacote Win64 Development/);
  const packagePost = packaged.calls.find(call => call.method === "POST");
  assert.deepEqual(JSON.parse(JSON.stringify(packagePost.body)), {
    revision:"rev-1",confirm:true,action:"package",module_id:"",task_id:"",target:"Test",configuration:"Development",
  });
  assert.match(text(packaged.host), /Pacote Win64 Development.*Artefato do pacote/);
  assert.match(text(packaged.host), /Saved\/<Game>\.exe/);
  assert.match(text(packaged.host), /SHA-256/);
  assert.match(text(packaged.host), /Game\.pak/);
  assert.ok(descendants(packaged.host).every(node => node.tagName !== "Game"));
  assert.equal(packaged.calls.filter(call => call.method === "POST").length,1);
  assert.match(text(packaged.host), /Gere outro pacote para registrar o manifesto/);
  const shipping = await fixture({projectOverrides:{package_configurations:["Development","Shipping"]}});
  const packageConfiguration = descendants(shipping.host).find(node => node.tagName === "label" &&
    text(node).startsWith("Configuração do pacote")).children.at(-1);
  packageConfiguration.value = "Shipping";
  let shippingConsent;
  shipping.context.confirm = message => {shippingConsent = message; return true;};
  await findPackage(shipping.host).onclick();
  assert.match(shippingConsent,/Pacote Win64 Shipping/);
  assert.equal(shipping.calls.find(call => call.method === "POST").body.configuration,"Shipping");

  const packageRun = {id:"package-1",action:"package",status:"completed",module_id:"module",task_id:"task",
    uproject:"J:/Fixture/Test.uproject",engine_version:"5.9.0",started_at:"2026-12-06",finished_at:"2026-12-06T12:00:00Z",
    result:{exit_code:0,code:"exit_zero",package:{path:"Saved/Test.exe",manifest:{sha256:"b".repeat(64),files:4,bytes:512}}}};
  async function packageDetails(settings = {}, run = packageRun) {
    const f = await fixture({...settings,initialRuns:settings.initialRuns || [run],detailById:{"package-1":run,...settings.detailById}});
    await descendants(f.host).find(node => text(node) === "Abrir detalhes").onclick();
    return f;
  }
  const playButton = f => descendants(f.host).find(node => text(node) === "Abrir pacote para playtest");
  for (const [settings, run] of [
    [{disposable:false},packageRun], [{archived:true},packageRun],
    [{projectOverrides:{engine_found:false}},packageRun],
    [{}, {...packageRun,uproject:"J:/Other/Other.uproject"}],
    [{}, {...packageRun,engine_version:"5.8.0"}],
    [{}, {...packageRun,status:"failed"}],
    [{}, {...packageRun,result:{...packageRun.result,exit_code:1}}],
    [{}, {...packageRun,result:{...packageRun.result,package:{path:"Saved/Old.exe"}}}],
    [{initialRuns:[packageRun,{id:"active",action:"build",status:"running",started_at:"2026-12-05"}]},packageRun],
  ]) {
    assert.equal(playButton(await packageDetails(settings,run)),undefined);
  }
  const projectState = {};
  const activePlaytest = {id:"run-1",action:"playtest",status:"running",started_at:"2026-12-06",finished_at:null,
    result:{package_prerequisite:{id:"package-1",sha256:"a".repeat(64),manifest_sha256:"b".repeat(64)}},
    live:{stdout:"Live <playtest>",stderr:"",truncated:false}};
  const play = await packageDetails({projectOverrides:projectState,detailById:{"run-1":activePlaytest}});
  const packagePanel = descendants(play.host).find(node => node.tagName === "section" && node.className === "card" && text(node).includes("Artefato do pacote"));
  assert.equal(packagePanel.style.overflowWrap,"anywhere");
  assert.equal(play.calls.filter(call => call.method === "POST").length,0);
  play.context.confirm = () => false;
  await playButton(play).onclick();
  assert.equal(play.calls.filter(call => call.method === "POST").length,0);
  let playConsent;
  play.context.confirm = message => {playConsent = message;return true;};
  await playButton(play).onclick();
  assert.match(playConsent,/Saved\/Test\.exe/);
  assert.match(playConsent,/Task herdada: Minha Task/);
  assert.match(playConsent,/permissões locais/);
  assert.deepEqual(JSON.parse(JSON.stringify(play.calls.find(call => call.method === "POST").body)), {
    action:"playtest",revision:"rev-1",package_run_id:"package-1",confirm:true,
  });
  assert.match(text(play.host),/Playtest do pacote Win64/);
  assert.match(text(play.host),/Pacote de origem/);
  assert.match(text(play.host),/Saída padrão · parcial/);
  assert.match(text(play.host),/Live <playtest>/);
  assert.doesNotMatch(text(play.host),/Resultado undefined/);
  projectState.disposable = false;
  await descendants(play.host).find(node => text(node) === "Atualizar workspace e execuções").onclick();
  const stopPlay = descendants(play.host).find(node => text(node) === "Solicitar encerramento");
  assert.ok(stopPlay);
  await stopPlay.onclick();
  assert.ok(play.calls.some(call => call.method === "POST" && call.url.endsWith("/cancel/run-1")));

  const terminalPlay = {...activePlaytest,status:"completed",finished_at:"2026-12-06T13:00:00Z",
    result:{...activePlaytest.result,code:"exit_zero",exit_code:0,validation_status:"not_run",
      log:{sha256:"c".repeat(64),bytes:99,path:"PRIVATE_LOG_PATH",content:"PRIVATE_LOG_CONTENT"}}};
  const terminal = await fixture({initialRuns:[terminalPlay],detailById:{"run-1":terminalPlay}});
  await descendants(terminal.host).find(node => text(node) === "Abrir detalhes").onclick();
  assert.match(text(terminal.host),/Log registrado.*99 bytes/);
  assert.match(text(terminal.host),/revisão humana/);
  assert.doesNotMatch(text(terminal.host),/PRIVATE_LOG|Live <playtest>/);
  assert.equal(descendants(terminal.host).find(node => text(node) === "Solicitar encerramento"),undefined);

  const mcpButton = f => descendants(f.host).find(node => text(node) === "Confirmar e consultar MCP");
  assert.equal(mcpButton(readonly),undefined);
  assert.equal(mcpButton(archived),undefined);
  let reply = {editor_run_id:"editor-1",protocol:"fixture-protocol",tools:["<img src=x>","FixtureTool"],
    toolsets:["FixtureToolset"],tools_truncated:true};
  const mcp = await fixture({mcpReply:() => reply});
  assert.ok(mcp.calls.every(call => call.method === "GET"));
  const port = descendants(mcp.host).find(node => node.type === "number");
  assert.equal(port.value,"8000");
  for (const invalid of ["1023","65536","8000.5",""]) {
    port.value=invalid;
    await mcpButton(mcp).onclick();
  }
  assert.ok(mcp.calls.every(call => call.method === "GET"));
  port.value="8000";
  mcp.context.confirm=() => false;
  await mcpButton(mcp).onclick();
  assert.ok(mcp.calls.every(call => call.method === "GET"));
  mcp.context.confirm=() => true;
  await mcpButton(mcp).onclick();
  assert.deepEqual(JSON.parse(JSON.stringify(mcp.calls.at(-1))),{
    method:"POST",url:"/api/projects/project-1/unreal/mcp/discover",body:{revision:"rev-1",port:8000,confirm:true},
  });
  assert.match(text(mcp.host),/FixtureToolset/);
  assert.match(text(mcp.host),/<img src=x>/);
  assert.ok(descendants(mcp.host).every(node => node.tagName !== "img"));
  assert.match(text(mcp.host),/atingiu o limite/);
  reply={...reply,tools:[],toolsets:null,tools_truncated:false};
  await mcpButton(mcp).onclick();
  assert.match(text(mcp.host),/Nenhuma ferramenta anunciada/);
  assert.match(text(mcp.host),/Toolsets não informados/);
  assert.doesNotMatch(text(mcp.host),/FixtureToolset/);
  const failedMcp=await fixture({mcpReply:()=>{throw Error("Editor indisponível");}});
  await mcpButton(failedMcp).onclick();
  assert.match(text(failedMcp.host),/Não foi possível consultar o MCP.*Editor indisponível/);
  assert.equal(mcpButton(failedMcp).disabled,false);
  let resolveMcp;
  const changedBinding={};
  const pendingMcp=await fixture({bindingOverrides:changedBinding,mcpReply:()=>new Promise(resolve=>{resolveMcp=resolve;})});
  const discovery=mcpButton(pendingMcp).onclick();
  changedBinding.revision="rev-2";
  await descendants(pendingMcp.host).find(node=>text(node)==="Atualizar workspace e execuções").onclick();
  resolveMcp({...reply,tools:["STALE_TOOL"]});
  await discovery;
  assert.doesNotMatch(text(pendingMcp.host),/STALE_TOOL/);

  const readButton = f => descendants(f.host).find(node=>text(node)==="Consultar Gameplay Tags (ListTags)");
  const fieldControl = (f,label) => descendants(f.host).find(node=>node.tagName==="label" && text(node).startsWith(label)).children.at(-1);
  let tagResponse = {id:"tag-read-1",action:"mcp-tags",status:"completed",started_at:"2026-12-06T03:00:00Z",
    result:{tag_read:{tags:["Gameplay.<untrusted>","Gameplay.Ability"],count:2,
    truncated:true,parent_tag:"Gameplay",editor_run_id:"editor-1"}}};
  const discoveredTags = {...reply,toolsets:["GameplayTagsToolset.GameplayTagsToolset"]};
  const tags = await fixture({mcpReply:()=>discoveredTags,tagReply:()=>tagResponse});
  assert.equal(readButton(tags).disabled,true);
  const tagTask = fieldControl(tags,"Task que solicita");
  tagTask.value="module/task";
  tagTask.onchange();
  assert.equal(readButton(tags).disabled,true);
  await mcpButton(tags).onclick();
  assert.equal(readButton(tags).disabled,false);
  const parent = fieldControl(tags,"Tag pai");
  for (const invalid of ["Gameplay..Ability","Gameplay/Ability","X".repeat(129)]) {
    parent.value=invalid;
    await readButton(tags).onclick();
  }
  assert.equal(tags.calls.filter(call=>call.url.endsWith("/mcp/tags")).length,0);
  parent.value="Gameplay";
  tags.context.confirm=()=>false;
  await readButton(tags).onclick();
  assert.equal(tags.calls.filter(call=>call.url.endsWith("/mcp/tags")).length,0);
  let tagConsent;
  tags.context.confirm=message=>{tagConsent=message;return true;};
  await readButton(tags).onclick();
  assert.match(tagConsent,/ListTags.*\nTask: Minha Task/);
  assert.deepEqual(JSON.parse(JSON.stringify(tags.calls.at(-1))),{method:"POST",url:"/api/projects/project-1/unreal/mcp/tags",
    body:{revision:"rev-1",port:8000,confirm:true,editor_run_id:discoveredTags.editor_run_id,module_id:"module",task_id:"task",parent_tag:"Gameplay"}});
  assert.match(text(tags.host),/Gameplay\.<untrusted>/);
  assert.ok(descendants(tags.host).some(node=>node.tagName==="a" && node.href.endsWith("/run/tag-read-1")));
  assert.match(text(tags.host),/Gameplay Tags foi truncada/);
  assert.doesNotMatch(text(tags.host),/Nenhuma execução Unreal registrada/);
  tagResponse={...tagResponse,result:{tag_read:{...tagResponse.result.tag_read,tags:[],count:0,truncated:false}}};
  await readButton(tags).onclick();
  assert.match(text(tags.host),/Nenhuma Gameplay Tag encontrada/);
  assert.doesNotMatch(text(tags.host),/Gameplay\.<untrusted>/);
  const tagPort=descendants(tags.host).find(node=>node.type==="number");
  tagPort.value="8002";tagPort.oninput();
  assert.equal(readButton(tags).disabled,true);
  assert.doesNotMatch(text(tags.host),/Abrir histórico desta leitura/);
  const missingToolset=await fixture();
  await mcpButton(missingToolset).onclick();
  fieldControl(missingToolset,"Task que solicita").value="module/task";
  fieldControl(missingToolset,"Task que solicita").onchange();
  assert.equal(readButton(missingToolset).disabled,true);
  const failedTags=await fixture({mcpReply:()=>discoveredTags,tagReply:()=>{throw Error("Listener ocupado");}});
  await mcpButton(failedTags).onclick();
  fieldControl(failedTags,"Task que solicita").value="module/task";
  fieldControl(failedTags,"Task que solicita").onchange();
  await readButton(failedTags).onclick();
  assert.match(text(failedTags.host),/Não foi possível consultar Gameplay Tags.*Listener ocupado/);
  let finishTags;
  const tagBinding={};
  const pendingTags=await fixture({bindingOverrides:tagBinding,mcpReply:()=>discoveredTags,tagReply:()=>new Promise(resolve=>{finishTags=resolve;})});
  await mcpButton(pendingTags).onclick();
  fieldControl(pendingTags,"Task que solicita").value="module/task";
  fieldControl(pendingTags,"Task que solicita").onchange();
  const reading=readButton(pendingTags).onclick();
  tagBinding.revision="rev-tags-2";
  await descendants(pendingTags.host).find(node=>text(node)==="Atualizar workspace e execuções").onclick();
  finishTags({...tagResponse,id:"STALE_TAG_READ"});
  await reading;
  assert.ok(descendants(pendingTags.host).every(node=>!String(node.href).includes("STALE_TAG_READ")));

  const pluginButton = f => descendants(f.host).find(node => text(node) === "Observar plugins habilitados");
  assert.equal(pluginButton(tags).disabled, true);
  const observed = {id:"plugin-read-1",action:"mcp-plugins",status:"completed",started_at:"2026-12-06T03:00:00Z",
    result:{plugin_observation:{enabled:["PluginToolset", ...Array.from({length:13}, (_,i)=>"Plugin"+i)],
      count:14,editor_run_id:"editor-1",inventory_revision:"inventory-1",
      comparison:{observed_only:["Plugin1"],estimated_only:["Estimated"],indeterminate:[]}}}};
  const observedFixture = await fixture({mcpReply:()=>({...reply,toolsets:["PluginToolset.PluginToolset"]}),
    pluginReply:()=>observed});
  await mcpButton(observedFixture).onclick();
  assert.equal(pluginButton(observedFixture).disabled,true);
  const pluginTask = fieldControl(observedFixture,"Task que solicita");
  pluginTask.value="module/task";
  pluginTask.onchange();
  observedFixture.context.confirm=()=>false;
  await pluginButton(observedFixture).onclick();
  assert.equal(observedFixture.calls.some(call=>call.url.endsWith("/mcp/plugins")),false);
  observedFixture.context.confirm=()=>true;
  await pluginButton(observedFixture).onclick();
  assert.deepEqual(JSON.parse(JSON.stringify(observedFixture.calls.at(-1))),{method:"POST",
    url:"/api/projects/project-1/unreal/mcp/plugins",body:{revision:"rev-1",port:8000,confirm:true,
      editor_run_id:reply.editor_run_id,module_id:"module",task_id:"task"}});
  assert.match(text(observedFixture.host),/14 plugins habilitados observados/);
  assert.match(text(observedFixture.host),/Só na estimativa do inventário \(1\)/);
  assert.match(text(observedFixture.host),/Exibindo 12 dos 14/);
  assert.ok(descendants(observedFixture.host).some(node=>node.tagName==="a" && node.href.endsWith("/run/plugin-read-1")));
  console.log("Unreal UI regression: OK");
})().catch(error => { console.error(error); process.exitCode = 1; });
