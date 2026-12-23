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
const revisions = Object.keys(bundle.revisions);
const index = ['# Lia Studio · P0.6', '',
  'Simulação de espaço útil em Chromium, com dados fictícios e sem execução. Zoom real no WebView2 pendente.',
  'Antes ' + bundle.revisions.antes + ' · base P0.6 ' + bundle.revisions['base-p06'] +
  ' · árvore local sobre ' + bundle.head + ' · ' + new Date().toISOString(), '',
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
    if (method === 'POST' && url === '/api/start-routes/recommend') {
      assert.deepEqual(body, {intent:'Quero um brief'});
      return {suggested:'brief', reason:'Pedido de brief.'};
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
    header:'.topbar', title:'#shell-context', toast:'#toast:not([hidden])', sidebar:'#v2-sidebar', main:'#view',
    surface:document.querySelector('.v2-composer') ? '.v2-composer' : '.workspace-canvas',
    middle:'#view > .v2-scroll',
    field:'#np-intent, #conversation-panel textarea, #b-idea, #lia-chat-prompt',
    action:'.v2-composer .v2-primary, #conversation-panel button[type=submit], #b-submit button, #lia-chat-send',
    form:'#newproj', dialog:'dialog[open]', dialogField:'dialog[open] input',
    createTitle:'#np-title', close:'#np-close', cancel:'#np-cancel', create:'#np-submit', formBody:'#np-body',
    folder:'#np-loc', ideaLabel:'#np-body label[for="np-idea"]', idea:'#np-idea', suggest:'#np-suggest',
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
        clientHeight:el.clientHeight, overflowY:css.overflowY,
        bottomGap:visualViewport.height-r.bottom, centerHit:!!hit && el.contains(hit),
        visible:r.x>=0 && r.y>=0 && r.right<=innerWidth && r.bottom<=innerHeight,
        font:css.fontFamily, color:css.color, background:css.backgroundColor, opacity:css.opacity,
        image:css.backgroundImage, border:css.borderColor, outline:css.outline,
        focused:el.matches(':focus-visible')};
    }
    function overlap(first, second) {
      if (!first || !second) return null;
      const a = first.rect, b = second.rect;
      return Math.max(0, Math.min(a.right,b.right)-Math.max(a.left,b.left)) *
        Math.max(0, Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
    }
    const doc = document.documentElement;
    const main = getComputedStyle(document.querySelector('#view'));
    return {elements, hash:location.hash, theme:document.body.dataset.v2Theme, scale:document.body.dataset.v2Scale,
      toastOverlapPx2:{title:overlap(elements.toast,elements.title), surface:overlap(elements.toast,elements.surface)},
      formOverlapPx2:{folderIdeaLabel:overlap(elements.folder,elements.ideaLabel),
        ideaSuggest:overlap(elements.idea,elements.suggest)},
      strips:document.querySelectorAll('#view > .v2-composer:not([hidden])').length,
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

// A ação desabilitada usa o painel e o texto secundário da V2, ambos opacos.
function actionContrast(action) {
  if (action.opacity!=='1' || action.image!=='none') return 0;
  function luminance(color) {
    const rgb = /^rgb\((\d+), (\d+), (\d+)\)$/.exec(color);
    if (!rgb) return NaN;
    const [r,g,b] = rgb.slice(1).map(channel => {
      const c = Number(channel)/255;
      return c<=.04045 ? c/12.92 : ((c+.055)/1.055)**2.4;
    });
    return .2126*r + .7152*g + .0722*b;
  }
  const fg = luminance(action.color), bg = luminance(action.background);
  return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
}

function checkGeometry(state, step, issues) {
  const {header, title, toast, middle, surface, field, action, sidebar, footer, last} = state.elements;
  const fail = reason => issues.push(step+' '+reason);
  if (step==='lateral' && (!toast?.visible || !toast.centerHit || !title?.centerHit))
    fail('aviso ou título ausente ou encoberto');
  if (state.toastOverlapPx2.title>0) fail('aviso sobre o título');
  if (state.toastOverlapPx2.surface>0) fail('aviso sobre a faixa de entrada');
  if (!middle || !surface || !field || !action || state.strips!==1) return fail('sem miolo, faixa única, campo ou ação');
  if (!(actionContrast(action)>=4.5)) fail('ação sem contraste opaco de 4,5:1');
  if (state.overflow[1]>1 || state.scroll[1]!==0) fail('com rolagem da página');
  if (surface.bottomGap<0 || surface.bottomGap>24 || !surface.visible) fail('faixa fora da base');
  if (middle.rect.height<=0 || middle.rect.bottom>surface.rect.top || middle.rect.top<header.rect.bottom ||
      middle.overflowY!=='auto')
    fail('miolo sem espaço próprio');
  for (const control of [field,action]) {
    if (!control.centerHit || !control.visible || control.rect.left<sidebar.rect.right ||
        control.rect.top<surface.rect.top || control.rect.bottom>surface.rect.bottom ||
        (footer && control.rect.bottom>footer.rect.top)) fail('controle encoberto');
  }
  if (step.includes('multilinha') && (field.scrollHeight<=field.clientHeight ||
      !['auto','scroll'].includes(field.overflowY))) fail('sem rolagem interna');
  if (step==='cem-turnos-fim' && (!last || last.rect.bottom>middle.rect.bottom+1 ||
      last.rect.bottom<=middle.rect.top)) fail('último turno inacessível');
}

async function run(browser, revision, options) {
  const {w,h,zoom,theme} = options;
  const files = bundle.files[revision], mock = scenario(theme);
  const reference = bundle.revisions[revision];
  // A base P0.6 já tem o modal de criação da P0.4 e ainda tem Dados locais na lateral.
  const preModal = revision==='antes';
  const before = preModal && bundle.legacy;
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
      const body = req.method()==='GET' ? null : req.postDataJSON();
      if (!preModal && req.method()==='POST' && name==='/api/projects') {
        assert.deepEqual(body, {name:'Novo', start_route:'guided', project_type:'app'});
      }
      const json = mock.data(req.method(),name,body);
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
    const json = JSON.stringify({revision:reference || bundle.head+' + worktree', staticHash,
      source:reference ? 'git show' : 'app/static', step, options, dimensions, mode:'espaço útil simulado',
      chromium:browser.version(), node:process.version, os:process.platform, counts:mock.counts, ...state}, null, 2);
    const file = folder+'/'+step;
    fs.mkdirSync(path.join(dest,folder),{recursive:true});
    fs.writeFileSync(path.join(dest,file+'.png'),png);
    fs.writeFileSync(path.join(dest,file+'.json'),json);
    index.push('| '+file+' | '+dimensions.join('×')+' | '+sha(png)+' | '+sha(json)+' |');
    if (!preModal) {
      const editable = !state.hash || state.hash==='#/home' || /^#\/project\/[^/]+$/.test(state.hash);
      if (editable && step!=='arquivado' && !state.elements.dialog) checkGeometry(state,step,issues);
      if (state.elements.form) {
        const {dialog,createTitle,close,cancel,create,formBody} = state.elements;
        const r = dialog.rect, [width,height] = state.viewport;
        if (Math.abs(r.x+r.width/2-width/2)>4 || Math.abs(r.y+r.height/2-height/2)>4 ||
            Math.min(r.top,r.left,width-r.right,height-r.bottom)<8) issues.push(step+' modal fora do centro ou da margem');
        if (dialog.scrollHeight>dialog.clientHeight+1 || formBody.overflowY!=='auto' ||
            [createTitle,close,cancel,create].some(el=>!el.visible || !el.centerHit))
          issues.push(step+' modal com ações encobertas ou rolagem externa');
      }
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
  async function scroll(step, initial) {
    await page.evaluate(() => {
      const middle = document.querySelector('#view > .v2-scroll');
      if (middle) middle.scrollTop = 0;
      else window.scrollTo({top:0,behavior:'instant'});
    });
    const top = await snap(step+'-topo');
    await page.evaluate(() => {
      const middle = document.querySelector('#view > .v2-scroll');
      if (middle) {
        middle.scrollTop = middle.scrollHeight;
        return;
      }
      const log = document.getElementById('lia-chat-log');
      if (log) log.scrollTop = log.scrollHeight;
      window.scrollTo({top:document.documentElement.scrollHeight,behavior:'instant'});
    });
    const bottom = await snap(step+'-fim');
    if (!preModal) {
      const start = top.elements.middle, end = bottom.elements.middle;
      if (end.scrollHeight>end.clientHeight) assert.ok(end.scrollTop>start.scrollTop);
      const gaps = [initial,top,bottom].map(state => state.elements.surface.bottomGap);
      assert.ok(Math.max(...gaps)-Math.min(...gaps)<=2,step+' deslocou a entrada');
    }
    assert.ok(top.elements.field && bottom.elements.field);
    if (top.overflow[1]>1) assert.ok(bottom.scroll[1]>top.scroll[1]);
  }
  async function resize(area) {
    if (w!==1280 || h!==720 || zoom!==100) return;
    const widths = [1099,1101];
    // Medir a largura útil do contêiner após a mudança da lateral e do padding.
    for (const [boundary, estimate] of [[680,775],[800,900],[1100,1404]]) {
      let width = estimate;
      for (let i=0;i<4;i++) {
        await page.setViewportSize({width,height:h});
        const {contentWidth} = await page.evaluate(measure);
        if (Math.abs(boundary-contentWidth)<0.5) break;
        width += Math.round(boundary-contentWidth);
      }
      widths.push(width-1,width+1);
    }
    widths.sort((a,b)=>a-b);
    for (const [direction,sequence] of [['ampliar',widths],['reduzir',[...widths].reverse()]]) {
      for (const width of sequence) {
        await page.setViewportSize({width,height:h});
        await snap(area+'-'+direction+'-'+width);
      }
    }
    await page.setViewportSize({width:w,height:h});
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
    if (!before) await resize('inicio');
    await page.locator('#np-intent').fill(preModal ? '' : 'Quero um brief');
    await button(/^(Expandir|Recolher) navegação$/).click();
    await snap('lateral-alternada');
    await button(/^(Expandir|Recolher) navegação$/).click();
    await button(/^Ver todos/).click();
    await scroll('todos',home);
    if (!preModal) {
      const readScroll = () => page.locator('.v2-scroll').evaluate(el=>el.scrollTop);
      const position = await readScroll();
      await button('Sugerir como começar').click();
      assert.equal(await page.getByRole('dialog',{name:'Criar projeto',exact:true}).count(),1);
      await page.locator('#np-suggestion').filter({hasText:'Pedido de brief'}).waitFor();
      assert.equal(await page.locator('dialog[open]').count(),1);
      assert.equal(await page.locator('input[name=np-route]:checked').count(),0);
      assert.equal((await snap('sugestao')).focus,'np-name');
      for (const [key,id] of [['Shift+Tab','np-close'],['Shift+Tab','np-submit'],['Tab','np-close']]) {
        await page.keyboard.press(key);
        assert.equal(await page.evaluate(()=>document.activeElement.id),id);
      }
      await page.keyboard.press('Escape');
      assert.ok(await page.locator('.v2-composer button:focus').count());
      assert.equal(await readScroll(),position);
      assert.equal(await page.locator('#np-intent').inputValue(),'Quero um brief');
      assert.ok(!mock.counts['POST /api/projects']);
    }
    await button('Ver recentes').click();
    await button(/^Aplicativo/).click();
    await page.getByLabel('Nome do projeto',{exact:true}).fill('Novo');
    await button('Criar e abrir').click();
    await visible('#np-route-error');
    const creation = await snap('criacao-erro');
    if (before) assert.ok(creation.elements.form && !creation.elements.dialog);
    if (!preModal) {
      assert.ok(!mock.counts['POST /api/projects']);
      for (const [pair,area] of Object.entries(creation.formOverlapPx2)) {
        if (area!==0) issues.push('criacao-erro '+pair+': '+(area===null ? 'controle ausente' : area+' px² de sobreposição'));
      }
    }
    await page.getByRole('radio',{name:/Preparar o projeto comigo/}).check();
    await button('Criar e abrir').click();
    if (before) await visible('#bootstrap-fields');
    else await chat('p3');
    if (!preModal) {
      assert.equal(mock.counts['POST /api/projects'],1);
      assert.equal(await page.locator('#lia-chat-prompt').inputValue(),'Quero um brief');
    }
    // Mantenha o aviso real de criação até a troca pela lateral, mesmo em máquinas lentas.
    if (!before) await page.locator('#toast:not([hidden])').evaluate(el => clearTimeout(el._t));
    const project = await snap('criado');
    const projectFocus = before ? await focusField('#b-origin','teclado-projeto') :
      await focusField('.lia-chat summary','teclado-projeto','Tab');
    if (before) assert.equal(project.hash,'#/project/p3/bootstrap');
    else {
      if (focus!==projectFocus) issues.push('Foco diferente entre Início e projeto');
      for (const [key,props] of Object.entries({body:['background','color','font'],surface:['background','image'],
        field:['color','background','border','font'],action:['font']})) {
        for (const prop of props) {
          if (project.elements[key][prop]!==home.elements[key][prop]) issues.push(key+' '+prop);
        }
      }
    }
    await button('Criar projeto').click();
    await visible('#newproj');
    const overChat = await snap('mais-no-projeto');
    await button('Cancelar').click();
    if (!preModal) {
      assert.equal(overChat.hash,project.hash);
      assert.equal(overChat.focus,'np-name');
      assert.ok(await page.locator('#v2-sidebar button[aria-label="Criar projeto"]:focus').count());
      await chat('p3');
      assert.equal(await page.locator('#lia-chat-prompt').inputValue(),'Quero um brief');
      await link('Início').click();
    }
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
    if (!before) await page.locator('#toast').evaluate(el => { el.hidden = true; });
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
    await scroll('cem-turnos',recent);
    if (!before) {
      await page.locator('#lia-chat-status').evaluate(el => { el.textContent='Erro fictício. '.repeat(40); });
      await page.locator('#lia-chat-prompt').fill('Texto longo\n'.repeat(30));
      await snap('historico-erro-multilinha');
      await resize('chat');
      mock.allowTools();
      await direct('#/project/p0/conversa/production','#conversation-panel textarea');
      await snap('conversa');
    }
    await link('Biblioteca de Skills').click();
    await visible('.v2-library');
    await snap('biblioteca');
    if (reference) {
      await link('Dados locais').click();
    } else {
      await link('Configurações').click();
      await page.getByRole('tab',{name:'Armazenamento',exact:true}).click();
      await link('Verificar integridade e recuperação').click();
    }
    await visible('#view .banner.ok');
    assert.equal((await snap('recuperacao')).hash,'#/recovery');
    await link('Configurações').click();
    await visible('#v2-pref-auto');
    await snap('preferencias');
    await resize('preferencias');
    if (!before && w===760 && zoom===150) {
      await button('Automático').click();
      await page.locator('#v2-pref-scale').selectOption('125');
      await button('Salvar alterações').click();
      await page.getByText('Preferências salvas.',{exact:true}).waitFor();
      await direct('#/project/p0','#lia-chat-prompt');
      await page.reload();
      await visible('#lia-chat-prompt');
      await visible('body[data-v2-scale="125"][data-v2-theme="dark"]');
      for (const [area,field] of [['chat','#lia-chat-prompt'],['inicio','#np-intent']]) {
        if (area==='inicio') await link('Início').click();
        await page.locator(field).fill('Texto fictício\n'.repeat(12));
        for (const scheme of ['dark','light']) {
          await page.emulateMedia({colorScheme:scheme});
          await visible('body[data-v2-theme="'+scheme+'"]');
          await snap('automatico-'+area+'-'+scheme+'-multilinha');
        }
      }
    }
    assert.deepEqual(errors,[]);
    if (issues.length) throw Error(issues.join(', '));
  } finally { await context.close(); }
}

async function main() {
  assert.equal(matrix.length,36);
  assert.deepEqual(revisions,['antes','base-p06','depois']);
  for (const revision of revisions) {
    const files = bundle.files[revision];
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
  const [, , , nodePath, browsers] = process.argv;
  if (browsers) process.env.PLAYWRIGHT_BROWSERS_PATH = browsers;
  const modules = nodePath ? nodePath.split(path.delimiter).filter(Boolean) : [];
  module.paths.push(...modules);
  const {chromium} = require('playwright-core');
  const browser = await chromium.launch({headless:true,channel:'chrome'});
  const failures = [];
  try {
    for (const revision of revisions) for (const options of matrix) {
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
  console.log('Matriz concluída. Consulte INDICE.md na pasta de saída.');
}
main().catch(error => { console.error(error.message.split('\n')[0]); process.exitCode=1; });
