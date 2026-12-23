// Duas entradas de UI; sugestão não cria projeto nem aciona agente.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const elements = {
  view: {innerHTML: '', focus() {}},
  toast: {textContent: '', hidden: true},
  newproj: {dataset:{}, showModal(){this.open=true;}, close(){this.open=false;}},
  'np-type': {add() {}},
  'np-name': {value: 'Ilhas', focus() {}},
  'np-loc': {value: ''},
  'np-idea': {value: 'preciso de um prompt para executor'},
  'np-suggestion': {textContent: ''},
  'np-route-error': {hidden: true, scrollIntoView() {}},
  'np-error': {}, 'np-body': {}, 'np-close': {}, 'np-cancel': {}, 'np-suggest': {},
  'np-submit': {setAttribute() {}}, 'np-link': {},
};
let focused = null;
const radios = [{value:'guided', checked:false}, {value:'brief', checked:false}].map(r => ({...r, focus() { focused = r.value; }}));
const calls = [];
for (const el of [...Object.values(elements), ...radios]) el.addEventListener = () => {};
const context = {
  Option: function() {},
  document: {
    documentElement: {clientWidth:800},
    body: {dataset:{}},
    getElementById: id => elements[id],
    querySelectorAll: () => radios,
    querySelector: selector => selector.endsWith(':checked') ? radios.find(r => r.checked) : radios[0],
  },
  window: {addEventListener() {}},
  location: {hash:'#/home'},
  fetch: async (url, opts) => {
    calls.push([url,opts]);
    if (url === '/api/projects' && opts.method === 'GET')
      return {ok:true, json:async()=>({projects:[]})};
    if (url === '/api/start-routes/recommend')
      return {ok:true, json:async()=>({suggested:'brief',reason:'Texto para executor',runtime_connected:false})};
    if (url === '/api/projects' && opts.method === 'POST')
      return {ok:true, json:async()=>({id:'project-1',start_route:JSON.parse(opts.body).start_route})};
    throw new Error(url);
  },
  clearTimeout, setTimeout:()=>1,
};
const source=fs.readFileSync(path.join(__dirname,'../app/static/app.js'),'utf8');
vm.runInNewContext(source.replace(/navigate\(\);\s*$/, ''),context);
(async()=>{
  await context.renderHome();
  context.showNewProject();
  const index=fs.readFileSync(path.join(__dirname,'../app/static/index.html'),'utf8');
  assert.match(index,/value="guided"/);
  assert.doesNotMatch(index,/value="guided" checked/);
  assert.match(index,/value="brief"/);
  await context.createProject();
  assert.equal(calls.filter(([url,opts])=>url==='/api/projects'&&opts.method==='POST').length,0);
  assert.equal(elements['np-route-error'].hidden,false); // o que falta aparece junto das opções
  assert.equal(focused,'guided');
  assert.match(context.projectBootstrap('project-1',{docs:[],entry:{start_route:'brief'}}),/id="b-delivery"/);
  assert.doesNotMatch(context.projectBootstrap('project-1',{docs:[],entry:{start_route:'guided'}}),/id="b-delivery"/);
  await context.suggestStartRoute();
  assert.equal(calls.at(-1)[0],'/api/start-routes/recommend');
  assert.equal(calls.filter(([url,opts])=>url==='/api/projects'&&opts.method==='POST').length,0);
  assert.equal(radios[0].checked,false); // sugestão não troca a escolha
  assert.equal(radios[1].checked,false);
  assert.match(elements['np-suggestion'].textContent,/Sugestão: instruções para quem vai executar/);
  // Uma resposta atrasada, inclusive de erro, não pode substituir a intenção atual.
  const fetch = context.fetch;
  for (const ok of [false, true]) {
    let resolve;
    context.fetch = () => new Promise(done => { resolve = done; });
    const pending = context.suggestStartRoute();
    elements['np-idea'].value = 'Organizar meu jogo';
    elements['np-suggestion'].textContent = 'Texto atual';
    radios[0].checked = true;
    resolve({ok, json: async () => ({suggested:'brief',reason:'Antiga',error:'Antigo'})});
    await pending;
    assert.equal(elements['np-suggestion'].textContent, 'Texto atual');
    assert.ok(radios[0].checked && !radios[1].checked);
    elements['np-idea'].value = 'Outro texto';
  }
  context.fetch = fetch;
  radios[0].checked=false; radios[1].checked=true; // escolha consciente do Dev
  await context.createProject();
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body), {name:'Ilhas',start_route:'brief',project_type:'game'});
  assert.equal(context.location.hash,'#/project/project-1');
  // Manual selection remains possible even after a suggestion.
  context.showNewProject();
  elements['np-name'].value = 'Ilhas';
  radios[1].checked=false;radios[0].checked=true;
  elements['np-loc'].value = '  pasta-do-jogo  ';
  await context.createProject();
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body),
    {name:'Ilhas',location:'pasta-do-jogo',start_route:'guided',project_type:'game'});
  const inputs={
    'b-idea':'Explorar ilhas','b-origin':'','b-exp':'Curiosidade','b-aud':'','b-plat':'',
    'b-pillars':'','b-rest':'','b-ref':'','b-vs':'','b-eng':'','b-delivery':'Protótipo',
    'b-req':'Sem combate','b-examples':'Um farol','b-delegated':'Escolher movimento'
  };
  context.document.getElementById=id=>({value:inputs[id]});
  context.fetch=async(url,opts)=>{calls.push([url,opts]);return {ok:true,json:async()=>({})};};
  await context.runBootstrap('project-1','brief');
  const [url,request]=calls.at(-1);
  assert.equal(url,'/api/projects/project-1/bootstrap');
  const answers=JSON.parse(request.body).answers;
  assert.equal(answers.delivery,'Protótipo');
  assert.equal(answers.requirements[0],'Sem combate');
  assert.equal(answers.examples[0],'Um farol');
  assert.equal(answers.delegated[0],'Escolher movimento');
  assert.equal(request.body.includes('game-prompt-architect'),false);
  console.log('UI rotas: escolha, sugestão sem escrita e brief opcional OK');
})().catch(e=>{console.error(e);process.exitCode=1;});
