// Use Chromium from a local Playwright installation, or set CHROMIUM_PATH.
const { chromium, devices } = require('playwright-core');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const path = require('node:path');
const frontend = process.env.PLAYRUSH_FRONTEND || path.resolve(__dirname, '../../FrontEnd');
const mime = {'.html':'text/html; charset=utf-8','.js':'application/javascript; charset=utf-8','.css':'text/css; charset=utf-8','.svg':'image/svg+xml','.json':'application/json','.mp4':'video/mp4'};
const stub = `
window.testEmits = []; window.testListeners = {};
window.io = () => ({id:'test-socket', connected:true, on(n,f){(window.testListeners[n]??=[]).push(f);return this;},
  once(n,f){return this.on(n,f);}, off(){return this;}, onAny(){return this;}, disconnect(){}, io:{on(){},off(){}},
  emit(n,d){window.testEmits.push([n,d]);return this;}});
window.emitToPage = (n,d) => window.testListeners[n]?.forEach(f=>f(d));
`;
const formats = [
  ['desktop', 'https', {viewport:{width:1440,height:900}}],
  ['mobile', 'https', {...devices['Pixel 7']}],
  ['mobile over LAN HTTP', 'http', {...devices['Pixel 7']}],
];

async function intercept(route) {
  const u = new URL(route.request().url());
  const headers = {'access-control-allow-origin':'*','access-control-allow-headers':'*'};
  if (route.request().method() === 'OPTIONS') return route.fulfill({status:204,headers});
  if (u.pathname === '/auth/me') return route.fulfill({json:{player_name:'Tester',player_id:12,avatar:'avatar_1.svg'},headers});
  if (u.hostname !== 'playrush.test') return route.fulfill({json:{},headers});
  if (u.pathname === '/js/socket.io.min.js') return route.fulfill({contentType:'application/javascript',body:stub});
  try { return await route.fulfill({path:path.join(frontend,u.pathname)}); }
  catch { return route.fulfill({status:404}); }
}

async function lobby(browser, protocol, opts) {
  const context = await browser.newContext({...opts,serviceWorkers:'block'});
  try {
    await context.route('**/*', intercept);
    await context.addInitScript(() => {
      sessionStorage.setItem('token','isolated-test-token');
      sessionStorage.setItem('selectedGameMode','huroof');
    });
    const page = await context.newPage();
    await page.goto(protocol+'://playrush.test/lobby.html?game=huroof',{waitUntil:'domcontentloaded'});
    assert.equal(await page.evaluate(()=>isSecureContext),protocol==='https');
    await page.waitForFunction(()=>window.testListeners?.quick_play_started?.length);
    await page.locator('#quickPlayBtn').evaluate(el=>el.click());
    await page.locator('#mmStart').evaluate(el=>el.click());
    const snapshot=()=>page.evaluate(()=>window.testEmits);
    const first=(await snapshot()).find(([n])=>n==='quick_play_search')?.[1]?.requestId;
    assert.ok(first && first.length<=64,'Search must emit a valid request ID');
    await page.clock.install();
    await page.evaluate(requestId=>emitToPage('quick_play_started',{requestId,expires_at:10,server_time:10}),first);
    assert.equal(await page.locator('#mmRetry').isVisible(),true);
    await page.clock.fastForward(500);
    assert.match(await page.locator('#mmStatusDesc').textContent(), /كيف تحب أن تكمل/);
    await page.locator('#mmRetry').evaluate(el=>el.click());
    const second=(await snapshot()).filter(([n])=>n==='quick_play_search').at(-1)[1].requestId;
    assert.notEqual(first,second);
    await page.evaluate(requestId=>emitToPage('quick_play_error',{requestId,code:'expired'}),first);
    assert.match(await page.locator('#mmStatusTitle').textContent(), /البحث عن منافس/);
    await page.locator('#cancelMatchmakingBtn').evaluate(el=>el.click());
    assert.deepEqual((await snapshot()).filter(([n])=>n==='cancel_quick_play').map(([,d])=>d.requestId),[first,second]);
    assert.match(await page.locator('#mmStatusTitle').textContent(), /جارٍ إلغاء البحث/);
    await page.evaluate(requestId=>emitToPage('quick_play_cancelled',{requestId}),first);
    assert.equal(await page.locator('#matchmakingScreen').isVisible(),true);
    await page.evaluate(requestId=>emitToPage('quick_play_cancelled',{requestId}),second);
    assert.equal(await page.locator('#matchmakingScreen').isVisible(),false);
    await page.evaluate(requestId=>emitToPage('match_found',{requestId,room_code:'STALE1'}),second);
    assert.equal(await page.locator('#matchmakingScreen').isVisible(),false);
    await page.locator('#quickPlayBtn').evaluate(el=>el.click());
    await page.locator('#mmStart').evaluate(el=>el.click());
    const third=(await snapshot()).filter(([n])=>n==='quick_play_search').at(-1)[1].requestId;
    await page.locator('#cancelMatchmakingBtn').evaluate(el=>el.click());
    await page.evaluate(requestId=>emitToPage('match_found',{requestId,room_code:'COMMIT',rewardPreviewPct:0}),third);
    assert.match(await page.locator('#mmStatusTitle').textContent(), /تم إيجاد منافس/);
    assert.match(await page.locator('#mmStatusDesc').textContent(), /لا مكافآت أو تقدم/);
    await page.evaluate(requestId=>emitToPage('quick_play_cancelled',{requestId}),third);
    assert.equal(await page.locator('#matchmakingScreen').isVisible(),true);

  } finally {await context.close();}
}

async function passwords(browser,opts) {
  const context = await browser.newContext({...opts,serviceWorkers:'block'});
  try {
    await context.route('**/*', intercept);
    await context.addInitScript(()=>{sessionStorage.setItem('verifyEmail','audit@example.invalid');sessionStorage.setItem('resetCode','123456');});
    const page=await context.newPage();
    for (const route of ['login','register','reset-password']) {
      await page.goto('https://playrush.test/'+route+'.html',{waitUntil:'load'});
      for(const id of route==='login'?['password']:['password','confirmPassword']){
        const field=page.locator('#'+id); const toggle=page.locator('[aria-controls="'+id+'"]');
        await field.focus(); await page.keyboard.press('Tab');
        assert.equal(await toggle.evaluate(el=>el===document.activeElement),true,route+' keyboard focus');
        assert.equal(await toggle.getAttribute('type'),'button');
        await page.keyboard.press('Space');
        assert.equal(await field.getAttribute('type'),'text');
        assert.equal(await toggle.getAttribute('aria-pressed'),'true');
        await page.keyboard.press('Enter');
        assert.equal(await field.getAttribute('type'),'password');
        assert.equal(await toggle.getAttribute('aria-pressed'),'false');
      }
    }
  } finally {await context.close();}
}

async function offline(browser,opts) {
  const server=http.createServer(async(req,res)=>{
    const route=new URL(req.url,'http://localhost').pathname;
    const file=path.join(frontend,route==='/'?'index.html':route);
    try {const bytes=await fs.readFile(file); res.writeHead(200,{'content-type':mime[path.extname(file)]||'application/octet-stream'});res.end(bytes);}
    catch {res.writeHead(404);res.end();}
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const base=`http://127.0.0.1:${server.address().port}`;
  const context=await browser.newContext(opts);
  try {
    await context.route('**/*',r=>r.request().url().startsWith(base)?r.continue():r.fulfill({status:204}));
    const page=await context.newPage();
    await page.goto(base+'/index.html',{waitUntil:'domcontentloaded'});
    await page.waitForFunction(()=>!!navigator.serviceWorker.controller);
    await context.setOffline(true);
    const actual = await page.evaluate(async()=>{
      const records=[];
      for (const resource of ['/css/warmup.css','/js/warmup.js']) {
        try { const res=await fetch(resource); records.push([resource,res.status]); }
        catch { records.push([resource,0]); }
      }
      return records;
    });
    assert.deepEqual(actual,[['/css/warmup.css',200],['/js/warmup.js',200]]);
  } finally {await context.close(); server.close();}
}

(async()=>{
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH,args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    for (const [label,protocol,opts] of formats){
      await lobby(browser,protocol,opts); console.log('PASS lobby:',label);
      if(protocol==='https'){
        await passwords(browser,opts); console.log('PASS keyboard:',label);
        await offline(browser,opts); console.log('PASS offline warmup:',label);
      }
    }
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
