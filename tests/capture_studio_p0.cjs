// Executado por capture_studio_p0.py. Nenhum servidor, perfil real ou transporte de agente.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const bundle = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const dest = path.dirname(path.resolve(process.argv[2]));
const origin = 'https://studio.invalid';
const sha = data => createHash('sha256').update(data).digest('hex');
const sizes = [[1920,1080], [1280,850], [1280,720], [1024,600], [800,600], [760,560]];
const matrix = sizes.flatMap(([w,h]) => [100,125,150].flatMap(zoom =>
  ['dark','light'].map(theme => ({w,h,zoom,theme}))));
const index = ['# Lia Studio · P0.0 a P0.2', '',
  'Simulação de espaço útil em Chromium, com dados fictícios e sem execução. Zoom real no WebView2 pendente.',
  'Base ' + bundle.base + ' · árvore local sobre ' + bundle.head + ' · ' + new Date().toISOString(), '',
  '| Captura | PNG (px) | SHA-256 PNG | SHA-256 JSON |',
  '|---|---|---|---|'];
const entries = ['Atlas', 'Estudo de composição e referências para uma coleção muito extensa', 'Arquivo']
  .map((name,i) => ({id: 'p'+i, name, stage:'preparation', project_type:'app', status:'ativo',
    archived:i===2, revision:'a'.repeat(64), updated:'2026-12-01T12:00:00Z'}));

function scenario(theme) {
  let explicitTools = false;
  let projects = [], prefs = {theme, scale:100};
  const counts = {};
  const fixtures = {
    '/api/skills': {skills:[]}, '/api/storage/health': {issues:[]},
    '/api/agent-accounts': {accounts:[], agents:[]},
  };
  function data(method, url, body) {
    const key = method + ' ' + url.replace(/\/projects\/p\d/, '/projects/:id');
    counts[key] = (counts[key] || 0) + 1;
    if (method === 'GET') {
      if (url === '/api/preferences') return prefs;
      if (url === '/api/projects') return {projects};
      if (!explicitTools && (url === '/api/agent-accounts' || url.endsWith('/agent-runtime'))) {
        throw Error('Consulta automática de agentes');
      }
      if (fixtures[url]) return fixtures[url];
      for (const entry of projects) {
        const base = '/api/projects/' + entry.id;
        if (url === base + '/agent-runtime') return {enabled:false};
        if (url === base) return {entry, health:'healthy', docs:[], modules:[], qa:[],
          stage_gate:{stage:entry.stage, blockers:[], history:[], status:'blocked'}};
      }
    }
    if (method === 'POST' && url === '/api/projects') {
      const created = {...entries[0], id:'p3', name:'Novo', start_route:'guided'};
      projects = [...projects, created];
      return created;
    }
    if (method === 'POST' && url === '/api/example') {
      const example = {...entries[0], id:'p4', name:'Exemplo'};
      projects = [...projects, example];
      return example;
    }
    if (method === 'POST' && url === '/api/projects/p2/reopen') {
      projects = projects.map(p => p.id === 'p2' ? {...p, archived:false} : p);
      return projects.find(p => p.id === 'p2');
    }
    if (method === 'PUT' && url === '/api/preferences') {
      prefs = {theme:body.theme, scale:body.scale};
      return prefs;
    }
    throw Error('Rota fora da lista permitida');
  }
  return {allowTools() { explicitTools = true; }, populate() { projects = entries; }, data, counts};
}

// Duas amostras iguais em quadros consecutivos. Nenhum scroll para enquadrar a captura.
async function measure() {
  await document.fonts.ready;
  const selectors = {
    header:'.topbar', title:'#shell-context', sidebar:'#v2-sidebar', main:'#view',
    surface:'.v2-composer, .workspace-canvas', field:'#np-intent, #conversation-panel textarea, #b-idea, .workspace-canvas > .lia-chat #lia-chat-prompt',
    action:'.v2-composer .v2-primary, #conversation-panel button[type=submit], #b-submit button, .workspace-canvas > .lia-chat #lia-chat-send',
    form:'#newproj', dialog:'dialog[open]', dialogField:'dialog[open] input',
    log:'[role=log]', footer:'.foot', last:'[role=log] > :last-child'
  };
  function sample() {
    const elements = {};
    for (const [key,selector] of Object.entries({...selectors, body:'body'})) {
      const el = document.querySelector(selector);
      if (!el?.getClientRects().length) continue;
      const r = el.getBoundingClientRect(), css = getComputedStyle(el);
      const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
      elements[key] = {rect:r.toJSON(), scrollTop:el.scrollTop, scrollHeight:el.scrollHeight,
        bottomGap:visualViewport.height-r.bottom, centerHit:!!hit && el.contains(hit),
        visible:r.x>=0 && r.y>=0 && r.right<=innerWidth && r.bottom<=innerHeight,
        font:css.fontFamily, color:css.color, background:css.backgroundColor,
        image:css.backgroundImage, border:css.borderColor, outline:css.outline,
        focused:el.matches(':focus-visible')};
    }
    const doc = document.documentElement;
    const main = getComputedStyle(document.querySelector('#view'));
    return {elements, hash:location.hash, theme:document.body.dataset.v2Theme, scale:document.body.dataset.v2Scale,
      viewport:[innerWidth, innerHeight], dpr:devicePixelRatio, scroll:[scrollX,scrollY],
      contentWidth:parseFloat(main.width)-parseFloat(main.paddingLeft)-parseFloat(main.paddingRight),
      overflow:[doc.scrollWidth-doc.clientWidth,doc.scrollHeight-doc.clientHeight],
      focus:document.activeElement.id || document.activeElement.tagName,
      selected:document.querySelectorAll('#v2-sidebar [aria-current=location]').length,
      parallel:[...document.querySelectorAll('.topnav,.context-panel,.back-link,.context-home,#switch-shell,.launcher-grid')]
        .filter(el=>el.getClientRects().length).length};
  }
  let previous;
  for (let i=0;i<90;i++) {
    await new Promise(requestAnimationFrame);
    const current = sample();
    if (JSON.stringify(current)===JSON.stringify(previous)) return current;
    previous = current;
  }
  throw Error('Geometria instável');
}

async function run(browser, revision, options) {
  const {w,h,zoom,theme} = options;
  const before = revision==='antes', files = bundle[revision], mock = scenario(theme);
  if (before) mock.allowTools();
  const factor = zoom/100;
  const context = await browser.newContext({viewport:{width:Math.round(w/factor),height:Math.round(h/factor)},
    deviceScaleFactor:factor, locale:'pt-BR', timezoneId:'America/Sao_Paulo',
    colorScheme:'dark', reducedMotion:'reduce', serviceWorkers:'block'});
  const folder = revision+'/'+w+'x'+h+'-'+zoom+'-'+theme;
  const errors = [], issues = [];
  await context.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), name = url.pathname;
    try {
      assert.equal(url.origin, origin);
      assert.equal(url.search,'');
      if (req.method()==='GET' && Object.hasOwn(files,name)) {
        const type = name==='/' ? 'text/html' : name.endsWith('.js') ? 'text/javascript' : 'text/css';
        return await route.fulfill({contentType:type+'; charset=utf-8',body:files[name]});
      }
      const json = mock.data(req.method(),name,req.method()==='PUT' ? req.postDataJSON() : null);
      await route.fulfill({json});
    } catch {
      errors.push('Requisição inesperada');
      await route.abort();
    }
  });
  await context.routeWebSocket(/.*/, socket => { errors.push('WebSocket'); socket.close(); });
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  page.on('pageerror', () => errors.push('Exceção na página'));
  await page.clock.setFixedTime(new Date('2026-12-16T12:00:00Z'));
  const button = name => page.getByRole('button',{name,exact:typeof name==='string'});
  const link = name => page.getByRole('link',{name,exact:typeof name==='string'});
  const visible = selector => page.locator(selector).first().waitFor({state:'visible'});
  const staticHash = sha(JSON.stringify(files));
  async function snap(step) {
    const state = await page.evaluate(measure);
    assert.deepEqual(errors,[]);
    const png = await page.screenshot({fullPage:false,animations:'disabled',scale:'device'});
    const dimensions = [png.readUInt32BE(16),png.readUInt32BE(20)];
    const json = JSON.stringify({revision:before ? bundle.base : bundle.head+' + worktree', staticHash,
      source:before ? 'git show' : 'app/static', step, options, dimensions, mode:'espaço útil simulado',
      chromium:browser.version(), node:process.version, os:process.platform, counts:mock.counts, ...state}, null, 2);
    const file = folder+'/'+step;
    fs.mkdirSync(path.join(dest,folder),{recursive:true});
    fs.writeFileSync(path.join(dest,file+'.png'),png);
    fs.writeFileSync(path.join(dest,file+'.json'),json);
    index.push('| '+file+' | '+dimensions.join('×')+' | '+sha(png)+' | '+sha(json)+' |');
    if (!before) {
      if (state.parallel) issues.push(step+' com navegação paralela');
      if (state.overflow[0]>1) issues.push(step+' com estouro horizontal');
      if (!state.elements.title || !state.elements.sidebar) issues.push(step+' sem título ou lateral');
      if (state.hash.startsWith('#/project/') && state.selected!==1) issues.push(step+' sem seleção única');
      if (!step.startsWith('automatico') && state.theme!==theme) issues.push(step+' com tema divergente');
    }
    return state;
  }
  async function startup(step) {
    await visible('#newproj ~ #classic-end, #v2-home .v2-categories');
    if (before) {
      assert.ok(await page.locator('#v2-sidebar').isHidden());
      await snap(step+'-classico');
      await button('Experimentar V2').click();
    }
    await visible('#v2-home .v2-categories');
    assert.equal(await page.locator('.v2-categories button').count(),6);
    await page.waitForSelector('body[data-v2-theme="'+theme+'"]');
    return snap(step);
  }
  async function direct(hash, selector) {
    await page.evaluate(value => {location.hash=value;},hash);
    await visible(selector);
  }
  async function scroll(step) {
    await page.evaluate(() => window.scrollTo({top:0,behavior:'instant'}));
    const top = await snap(step+'-topo');
    await page.evaluate(() => {
      const log = document.getElementById('lia-chat-log');
      if (log) log.scrollTop = log.scrollHeight;
      window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'});
    });
    const bottom = await snap(step+'-fim');
    assert.ok(top.elements.field && bottom.elements.field);
    if (top.overflow[1]>1) assert.ok(bottom.scroll[1]>top.scroll[1]);
  }
  async function chat(id, archived=false) {
    await visible('#v2-sidebar [data-project-id="'+id+'"][aria-current=location]');
    await visible(archived ? '#reopen-project' : '#lia-chat-prompt');
    assert.equal(new URL(page.url()).hash, '#/project/' + id);
    assert.equal(await page.getByRole('heading',{name:'Chat',exact:true}).count(),1);
    assert.equal(await button(/^Configurar projeto /).count(),1);
    assert.equal(await page.locator('.stage-landing,.stage-pipeline,.project-support,#agent-panel,#conversation-panel,.project-tools[open]').count(),0);
    if (archived) assert.equal(await page.locator('.lia-chat').count(),0);
    else {
      assert.ok(await page.locator('#lia-chat-prompt').isEditable());
      assert.ok(await page.locator('#lia-chat-send').isDisabled());
      assert.match(await page.locator('#lia-chat-status').innerText(),/indisponível/i);
    }
  }
  async function focusField(next,step,key='Shift+Tab') {
    await page.locator(next).press(key);
    const state = await snap(step);
    const field = state.elements.field;
    assert.ok(field.focused && field.outline.includes('solid'),step);
    return field.outline;
  }
  try {
    await page.goto(origin+'/');
    await startup('inicio-vazio');
    mock.populate();
    await page.reload();
    const home = await startup('recarga');
    const focus = await focusField('.v2-composer button','teclado');
    await page.locator('#np-intent').fill('Linha fictícia\n'.repeat(7));
    await snap('ideia-multilinha');
    await page.locator('#np-intent').fill('');
    await button(/^(Expandir|Recolher) navegação$/).click();
    await snap('lateral-alternada');
    await button(/^(Expandir|Recolher) navegação$/).click();
    await button(/^Ver todos/).click();
    await scroll('todos');
    await button('Ver recentes').click();
    await button(/^Aplicativo/).click();
    await page.getByLabel('Nome do projeto',{exact:true}).fill('Novo');
    await button('Criar e abrir').click();
    await visible('#np-route-error');
    const creation = await snap('criacao-erro');
    if (before) assert.ok(creation.elements.form && !creation.elements.dialog);
    await page.getByRole('radio',{name:/Preparar o projeto comigo/}).check();
    await button('Criar e abrir').click();
    if (before) await visible('#bootstrap-fields');
    else await chat('p3');
    const project = await snap('criado');
    const projectFocus = before ? await focusField('#b-origin','teclado-projeto') :
      await focusField('.lia-chat summary','teclado-projeto','Tab');
    if (before) assert.equal(project.hash,'#/project/p3/bootstrap');
    else {
      if (focus!==projectFocus) issues.push('Foco diferente entre Início e projeto');
      for (const [key,props] of Object.entries({body:['background','color','font'],surface:['background','image'],
        field:['color','background','border','font'],action:['color','background','font']})) {
        for (const prop of props) {
          if (project.elements[key][prop]!==home.elements[key][prop]) issues.push(key+' '+prop);
        }
      }
    }
    await button('Criar projeto').click();
    await visible('#newproj');
    await snap('mais-no-projeto');
    await button('Cancelar').click();
    await link(/^Abrir Atlas,/).click();
    if (before) await visible('.stage-landing');
    else await chat('p0');
    const recent = await snap('recente');
    if (before) assert.equal(recent.hash,'#/project/p0/stage');
    else {
      await page.locator('.project-tools > summary').press('Enter');
      await visible('.project-areas');
      await snap('ferramentas');
      await page.locator('.project-tools > summary').press('Enter');
      await page.locator('#lia-chat-prompt').fill('Linha fictícia\n'.repeat(7));
      await snap('chat-multilinha');
    }
    await button(before ? 'Detalhes do projeto Atlas' : 'Configurar projeto Atlas').click();
    await visible('dialog[open]');
    const dialog = await snap('geral');
    if (!before) {
      for (const prop of ['background','color','border','font']) {
        if (dialog.elements.dialogField[prop]!==home.elements.field[prop]) issues.push('Geral '+prop);
      }
    }
    await page.keyboard.press('Escape');
    await link(/^Estudo de composição/).click();
    await page.waitForSelector('#v2-sidebar [data-project-id=p1][aria-current]');
    if (before) await visible('.stage-landing');
    else {
      await chat('p1');
      assert.equal(await page.locator('#lia-chat-prompt').inputValue(),'');
    }
    const sidebar = await snap('lateral');
    if (before) assert.equal(sidebar.hash,'#/project/p1/stage');
    await link('Arquivo (arquivado)').click();
    await page.waitForSelector('#v2-sidebar [data-project-id=p2][aria-current]');
    if (before) await visible('.stage-landing');
    else await chat('p2',true);
    await snap('arquivado');
    if (before) {
      await direct('#/project/p0/conversa/production','#conversation-panel textarea');
      await snap('conversa');
    } else {
      await button('Reabrir projeto').click();
      await chat('p2');
      await snap('reaberto');
      await link('Início').click();
      await button(/^Ver todos/).click();
      await link(/^Abrir Atlas,/).click();
      await chat('p0');
      assert.equal(await page.locator('#lia-chat-prompt').inputValue(),'Linha fictícia\n'.repeat(7));
      await snap('lista-completa');
      await page.locator('#lia-chat-prompt').fill('');
      await link('Início').click();
      await button('Carregar exemplo local').click();
      await chat('p4');
      await snap('exemplo');
      await direct('#/project/p0','#v2-sidebar [data-project-id=p0][aria-current]');
      await chat('p0');
      await snap('chat-direto');
    }
    // Somente conteúdo sintético no log real. Nenhuma mensagem enviada, nenhuma conta habilitada.
    await page.locator(before ? '#conversation-panel [role=log]' : '#lia-chat-log').evaluate(log => {
      for (let i=1;i<=100;i++) {
        const turn=document.createElement('article');
        turn.className='card';
        turn.textContent='Turno fictício '+i;
        log.append(turn);
      }
    });
    await scroll('cem-turnos');
    if (!before) {
      mock.allowTools();
      await direct('#/project/p0/conversa/production','#conversation-panel textarea');
      await snap('conversa');
    }
    await link('Biblioteca de Skills').click();
    await visible('.v2-library');
    await snap('biblioteca');
    await link('Dados locais').click();
    await visible('#view .banner');
    await snap('recuperacao');
    await link('Configurações').click();
    await visible('#v2-pref-auto');
    await snap('preferencias');
    if (w===1280 && h===720 && zoom===100) {
      const widths = [1099,1101];
      // Ajustar pelo conteúdo efetivo, inclusive se o navegador reservar largura para a barra de rolagem.
      for (const [boundary, estimate] of [[680,775],[800,900],[1100,1404]]) {
        await page.setViewportSize({width:estimate,height:h});
        const {contentWidth} = await page.evaluate(measure);
        const center = estimate+Math.round(boundary-contentWidth);
        widths.push(center-1,center+1);
      }
      widths.sort((a,b)=>a-b);
      for (const [direction,sequence] of [['ampliar',widths],['reduzir',[...widths].reverse()]]) {
        for (const width of sequence) {
          await page.setViewportSize({width,height:h});
          await snap(direction+'-'+width);
        }
      }
    }
    if (!before && w===760 && zoom===150) {
      await button('Automático').click();
      await page.locator('#v2-pref-scale').selectOption('125');
      await button('Salvar alterações').click();
      await page.getByText('Preferências salvas.',{exact:true}).waitFor();
      await direct('#/project/p0/stage/production','.stage-landing');
      await page.reload();
      await visible('.stage-landing');
      await visible('body[data-v2-scale="125"][data-v2-theme="dark"]');
      await snap('automatico-escuro');
      await page.emulateMedia({colorScheme:'light'});
      await visible('body[data-v2-theme="light"]');
      await snap('automatico-claro');
    }
    assert.deepEqual(errors,[]);
    if (issues.length) throw Error(issues.join(', '));
  } finally { await context.close(); }
}

async function main() {
  assert.equal(matrix.length,36);
  for (const files of [bundle.antes,bundle.depois]) {
    for (const file of ['app.js','conversation.js','v2-shell.js','v2-settings.js','styles.css','v2.css']) {
      assert.ok(files['/static/'+file]);
    }
    for (const [name,content] of Object.entries(files)) if (name.endsWith('.js')) new (require('node:vm').Script)(content);
  }
  const mock = scenario('light');
  mock.populate();
  assert.throws(()=>mock.data('GET','/api/agent-accounts'));
  assert.throws(()=>mock.data('GET','/api/projects/p0/agent-runtime'));
  assert.throws(()=>mock.data('GET','/api/projects/p0/export'));
  assert.throws(()=>mock.data('POST','/api/projects/p0/agent-runs'));
  assert.throws(()=>mock.data('POST','/api/providers/local-model/probe'));
  if (process.argv.includes('--check')) return console.log('Estáticos, matriz e bloqueios verificados. Sem navegador.');
  const {chromium} = require('playwright-core');
  const browser = await chromium.launch({headless:true,channel:'chrome'});
  const failures = [];
  try {
    for (const revision of ['antes','depois']) for (const options of matrix) {
      try { await run(browser,revision,options); }
      catch (error) {
        const reason = error.message.split('\n')[0];
        failures.push([revision,options.w,options.h,options.zoom,options.theme,
          /[a-z]:[\\/]|file:|https?:/i.test(reason) ? error.name : reason].join(' '));
      }
    }
  } finally {
    await browser.close();
    if (failures.length) index.push('', '## Falhas', ...failures.map(f=>'- '+f));
    fs.writeFileSync(path.join(dest,'INDICE.md'),index.join('\n')+'\n');
  }
  assert.deepEqual(failures,[]);
  console.log('Matriz concluída. Consulte o-ux-p02/INDICE.md.');
}
main().catch(error => { console.error(error.message.split('\n')[0]); process.exitCode=1; });
