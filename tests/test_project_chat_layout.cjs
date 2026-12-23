"use strict";

// Medidas reais: a página de verdade num Chrome ou Edge sem janela, com perfil
// temporário e uma API de mentira. Só o que um DOM simulado não mede.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const zlib = require("node:zlib");

const STATIC = path.join(__dirname, "../app/static");
const browser = [process.env.PROGRAMFILES, process.env["PROGRAMFILES(X86)"], process.env.LOCALAPPDATA,
  "C:/Program Files", "C:/Program Files (x86)"].filter(Boolean).flatMap(base => [
  path.join(base, "Google/Chrome/Application/chrome.exe"), path.join(base, "Microsoft/Edge/Application/msedge.exe")])
  .concat("/usr/bin/google-chrome", "/usr/bin/chromium").find(file => fs.existsSync(file));
const skip = browser ? false : "Chrome ou Edge não encontrado: as medidas reais não foram feitas.";
// A frase de estado que a tela mostra depois de um pedido, a situação do defeito.
const PHRASE = "Plano pronto. Confira os arquivos e autorize ou ajuste o pedido.";
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

const pick = {agent: "codex", account_id: "a".repeat(32), model: "", effort: ""};
const role = {selection: pick, available: true};
const plan = {objective: "Criar guia", paths: ["guia.md"], verify: "Conferir o título", mode: "edit"};
const turn = state => ({id: "1".repeat(32), message: "Escreva o guia", kind: "task", state, card: "c",
  principal: {...pick, name: "Oficina"}, executor: {...pick, name: "Oficina"}, plan,
  created_at: "2026-12-23T12:00:00+00:00",
  ...(state === "review" ? {answer: "Guia criado.", files: ["guia.md"], run_id: "run",
    stat: "guia.md | 1 +\n 1 file changed, 1 insertion(+)"} : {})});
// Uma resposta anterior longa: a conversa precisa rolar, com a decisão visível no fim.
const earlier = {id: "0".repeat(32), message: "Explique", kind: "chat", state: "completed", card: "e",
  principal: {...pick, name: "Oficina"}, created_at: "2026-12-23T11:00:00+00:00",
  answer: Array.from({length: 30}, (_, i) => "Linha " + i + " do relato.").join("\n\n")};

function server(scene, posts) {
  const types = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"};
  return http.createServer((request, response) => {
    const url = new URL(request.url, "http://localhost").pathname;
    const reply = (body, type = "application/json") => {
      response.writeHead(200, {"Content-Type": type + "; charset=utf-8"});
      response.end(type === "application/json" ? JSON.stringify(body) : body);
    };
    if (url === "/" || url.startsWith("/static/")) {
      const name = url === "/" ? "index.html" : path.basename(url);
      return reply(fs.readFileSync(path.join(STATIC, name)), types[path.extname(name)]);
    }
    if (request.method === "POST") {
      let body = "";
      request.on("data", chunk => { body += chunk; });
      return request.on("end", () => {
        const data = JSON.parse(body || "{}");
        posts.push(data);
        reply(turn(scene.state));
      });
    }
    const project = {id: "p", name: "Atlas", project_type: "game", status: "active", source: null};
    if (url === "/api/projects") return reply({projects: [project]});
    if (url === "/api/projects/p") return reply({entry: project, stage_gate: {stage: "concept", blockers: []},
      health: "ok", modules: [], decisions: [], docs: [], recent_sessions: []});
    if (url === "/api/projects/p/conversation") return reply({turns: [earlier, turn(scene.state)], share: false,
      selection: null, suspended: false});
    if (url.endsWith("/diff")) return reply({diff: "--- a/guia.md\n+++ b/guia.md\n@@ -0,0 +1 @@\n+# Atlas\n"});
    if (url === "/api/setup") return reply({owner: "ready", next: "ready", clis: [{agent: "codex", available: true}],
      accounts: [{agent: "codex", id: pick.account_id, name: "Oficina"}], discoverable_accounts: []});
    if (url === "/api/preferences/roles") return reply({roles: {chat: role, coordinator: role, executors: [role]},
      revision: "r", configured: ["chat"], pressure: false,
      options: [{agent: "codex", account_id: pick.account_id, models: {}, reason: null}]});
    if (url === "/api/preferences") return reply({theme: "dark", scale: 100});
    reply({});
  });
}

async function connect(address) {
  const socket = new WebSocket(address);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let last = 0;
  const waiting = new Map();
  socket.onmessage = event => {
    const data = JSON.parse(event.data);
    if (!data.id) return;
    const [resolve, reject] = waiting.get(data.id);
    waiting.delete(data.id);
    if (data.error) reject(Error(data.error.message));
    else resolve(data.result);
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    waiting.set(++last, [resolve, reject]);
    socket.send(JSON.stringify({id: last, method, params}));
  });
  return {send, close: () => socket.close()};
}

// PNG de 8 bits sem entrelaçamento, como o Chrome grava. Devolve as cores distintas.
function colors(png) {
  let offset = 8, width, channels;
  const data = [];
  while (offset < png.length) {
    const size = png.readUInt32BE(offset), name = png.toString("ascii", offset + 4, offset + 8);
    const body = png.subarray(offset + 8, offset + 8 + size);
    if (name === "IHDR") { width = body.readUInt32BE(0); channels = body[9] === 6 ? 4 : 3; }
    if (name === "IDAT") data.push(body);
    offset += size + 12;
  }
  const raw = zlib.inflateSync(Buffer.concat(data)), stride = width * channels, found = new Set();
  let previous = Buffer.alloc(stride);
  for (let at = 0; at < raw.length; at += stride + 1) {
    const filter = raw[at], line = Buffer.from(raw.subarray(at + 1, at + 1 + stride));
    for (let i = 0; i < stride; i++) {
      const a = i >= channels ? line[i - channels] : 0, b = previous[i], c = i >= channels ? previous[i - channels] : 0;
      const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
      const paeth = pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
      line[i] = (line[i] + [0, a, b, (a + b) >> 1, paeth][filter]) & 255;
    }
    for (let i = 0; i < stride; i += channels) found.add(line.readUIntBE(i, 3));
    previous = line;
  }
  return found.size;
}

async function open(run) {
  const scene = {state: "proposed"}, posts = [];
  const site = server(scene, posts);
  await new Promise(resolve => site.listen(0, "127.0.0.1", resolve));
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "lia-layout-"));
  // O Chrome recusa a depuração se o perfil do usuário não tiver AppData/Local.
  const local = path.join(profile, "AppData/Local"), data = path.join(profile, "nav");
  fs.mkdirSync(local, {recursive: true});
  const child = spawn(browser, ["--headless=new", "--remote-debugging-port=0", "--user-data-dir=" + data,
    "--no-first-run", "--no-default-browser-check", "--disable-background-networking", "--disable-component-update",
    "--disable-gpu", "--hide-scrollbars", "about:blank"], {stdio: "ignore",
    env: {...process.env, USERPROFILE: profile, LOCALAPPDATA: local, APPDATA: profile, TEMP: profile, TMP: profile}});
  const exited = new Promise(resolve => child.once("exit", resolve));
  let page, root;
  try {
    const marker = path.join(data, "DevToolsActivePort");
    for (let i = 0; i < 200 && !(fs.existsSync(marker) && fs.readFileSync(marker, "utf8").includes("\n")); i++)
      await sleep(100);
    const [port, socket] = fs.readFileSync(marker, "utf8").split("\n");
    root = await connect("ws://127.0.0.1:" + port + socket);
    const target = (await (await fetch("http://127.0.0.1:" + port + "/json/list")).json())
      .find(item => item.type === "page");
    page = await connect(target.webSocketDebuggerUrl);
    // Sem isso a janela sem tela não dispara focus e blur.
    await page.send("Emulation.setFocusEmulationEnabled", {enabled: true});
    const js = async expression => {
      const result = await page.send("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
      if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description);
      return result.result.value;
    };
    const until = async expression => {
      for (let i = 0; i < 150; i++) {
        if (await js(expression)) return;
        await sleep(100);
      }
      throw Error("não aconteceu: " + expression);
    };
    const show = async (state, width, height) => {
      scene.state = state;
      await page.send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor: 1, mobile: false});
      await page.send("Page.navigate", {url: "about:blank"});
      await page.send("Page.navigate", {url: "http://127.0.0.1:" + site.address().port + "/#/project/p"});
      await until("!!document.querySelector('.chat-turn .chat-heading button') && " +
        "!!document.querySelector('.chat-controls .chat-choice')?.textContent.includes('Oficina')");
      if (state === "review") await until("!!document.querySelector('.diff-added')");
      await js("const s = document.getElementById('lia-chat-scroll'); s.scrollTop = s.scrollHeight");
      await sleep(150);
    };
    await run({js, show, posts, page});
  } finally {
    page?.close();
    if (root) {
      await root.send("Browser.close").catch(() => {});
      root.close();
    }
    const stop = setTimeout(() => child.kill(), 5000);
    await exited;
    clearTimeout(stop);
    site.closeAllConnections();
    site.close();
    fs.rmSync(profile, {recursive: true, force: true, maxRetries: 20, retryDelay: 250});
  }
}

const button = label => `[...document.querySelectorAll('.chat-turn button, .chat-controls button, #v2-sidebar button')]` +
  `.find(b => b.getClientRects().length && b.textContent.trim() === ${JSON.stringify(label)})`;
const spot = expression => `(() => { const e = ${expression};
  const r = e.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
  return {x, y, free: e.contains(document.elementFromPoint(x, y))}; })()`;

test("A caixa de mensagem não muda de altura quando o cursor entra ou sai dos controles", {skip}, async () => {
  await open(async ({js, show}) => {
    for (const [width, height] of [[1920, 1080], [1366, 768], [1264, 811], [760, 700], [420, 700]]) {
      for (const state of ["proposed", "review"]) {
        await show(state, width, height);
        const heights = await js(`(() => {
          const box = document.querySelector('#lia-chat-scroll + .v2-composer');
          const status = document.getElementById('lia-chat-status');
          const controls = [document.getElementById('lia-chat-prompt'),
            ...document.querySelectorAll('.chat-controls button:not([hidden]):not(:disabled)')];
          const result = [];
          for (const text of [${JSON.stringify(PHRASE)}, ""]) {
            status.textContent = text;
            document.activeElement.blur();
            const seen = [box.offsetHeight];
            for (const control of controls) {
              control.focus(); seen.push(box.offsetHeight);
              control.blur(); seen.push(box.offsetHeight);
            }
            result.push(seen);
          }
          return result;
        })()`);
        for (const seen of heights)
          assert.equal(new Set(seen).size, 1, `${width}x${height} ${state}: ${seen.join(" ")}`);
      }
    }
  });
});

test("O primeiro clique do mouse vale com o cursor no campo e a conversa no fim", {skip}, async () => {
  await open(async ({js, show, posts, page}) => {
    for (const [width, height] of [[1366, 768], [1920, 1080], [760, 700]]) {
      for (const [state, label, action] of [["proposed", "Autorizar e iniciar", "authorize"],
        ["review", "Aceitar entrega", "accept"], ["review", "Recusar entrega", "reject"]]) {
        await show(state, width, height);
        await js(`document.getElementById('lia-chat-status').textContent = ${JSON.stringify(PHRASE)};
          document.getElementById('lia-chat-prompt').blur(); document.getElementById('lia-chat-prompt').focus();
          document.getElementById('lia-chat-scroll').scrollTop = 1e7`);
        await sleep(100);
        // Sem rolar: o defeito só aparece com a conversa parada no fim.
        const {x, y, free} = await js(spot(button(label)));
        assert.ok(free, label + " coberto");
        posts.length = 0;
        const mouse = type => page.send("Input.dispatchMouseEvent", {type, x, y, button: "left", clickCount: 1});
        await page.send("Input.dispatchMouseEvent", {type: "mouseMoved", x, y});
        await mouse("mousePressed");
        await sleep(60);
        await mouse("mouseReleased");
        for (let i = 0; i < 20 && !posts.length; i++) await sleep(50);
        assert.equal(posts[0]?.action, action, `${width}x${height}: o clique em ${label} se perdeu`);
      }
    }
  });
});

test("A barra da entrega continua à vista ao rolar as alterações", {skip}, async () => {
  await open(async ({js, show}) => {
    await show("review", 1366, 768);
    const seen = await js(`(() => {
      const scroll = document.getElementById('lia-chat-scroll');
      const heading = document.querySelector('.chat-heading[data-review="true"]');
      const article = heading.closest('.chat-turn');
      const top = () => scroll.getBoundingClientRect().top;
      // Metade do cartão já passou para cima: a barra fica presa no topo.
      scroll.scrollTop += heading.getBoundingClientRect().top - top() + 200;
      return {position: getComputedStyle(heading).position, offset: heading.getBoundingClientRect().top - top(),
        longer: article.getBoundingClientRect().bottom - top() > 300};
    })()`);
    assert.ok(seen.longer && seen.position === "sticky" && Math.abs(seen.offset) <= 1, JSON.stringify(seen));
  });
});

test("No tema claro o texto continua visível com o mouse em cima do botão", {skip}, async () => {
  await open(async ({js, show, page}) => {
    await show("proposed", 1366, 768);
    await js(`${button("Usar tema claro")}.click()`);
    for (const label of ["Usar tema escuro", "Conta padrão · Oficina · Modelo padrão · Esforço padrão"]) {
      const {x, y} = await js(spot(button(label)));
      await page.send("Input.dispatchMouseEvent", {type: "mouseMoved", x, y});
      await sleep(400);
      const shot = await page.send("Page.captureScreenshot", {format: "png",
        clip: {x: x - 40, y: y - 8, width: 80, height: 16, scale: 1}});
      assert.ok(colors(Buffer.from(shot.data, "base64")) > 8, label + ": o texto sumiu");
    }
  });
});

test("O texto secundário usa o tom principal da Foundation nos dois temas", {skip}, async () => {
  await open(async ({js, show}) => {
    await show("proposed", 1366, 768);
    const same = `(() => { const s = document.getElementById('lia-chat-status');
      return getComputedStyle(s).color === getComputedStyle(document.getElementById('lia-chat-prompt')).color; })()`;
    assert.ok(await js(same), "escuro");
  });
});

test("O roteiro da janela acha o centro livre do botão e percebe quando há algo por cima", {skip}, async () => {
  const dom = fs.readFileSync(path.join(__dirname, "../tools/homologa_janela.py"), "utf8")
    .match(/^DOM = """([\s\S]*?)"""/m)[1];
  await open(async ({js, show}) => {
    await show("review", 1280, 850);
    const spot = `(() => {${dom}\nreturn spot(action('Aceitar entrega'));})()`;
    assert.equal((await js(spot)).free, true);
    await js(`document.body.append(Object.assign(document.createElement('div'),
      {style: 'position:fixed;inset:0;z-index:99'}))`);
    assert.equal((await js(spot)).free, false);
  });
});
