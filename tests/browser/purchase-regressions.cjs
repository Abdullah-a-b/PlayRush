// Test browser checkout using simulated acknowledgements; tests/integration covers real server persistence.
const { chromium, devices } = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');

const frontend = process.env.PLAYRUSH_FRONTEND || path.resolve(__dirname, '../../FrontEnd');
const pageHTML = `<!doctype html><html lang="ar"><meta charset="utf-8"><body>
  <span id="coins">200</span><div id="storeGrid"></div>
  <script>
    sessionStorage.setItem('token', 'token-A');
    window.messages = []; window.outgoing = []; window.handlers = {};
    const API_URL = location.origin;
    window.socket = { connected: true,
      on(name, f) { handlers[name] = f; },
      emit(name, body) { outgoing.push([name, body]); },
    };
    window.showToast = msg => messages.push(msg);
    window.premiumRequests = [];
    window.fetch = async (url, options) => {
      const token = options.headers.Authorization.split(' ').at(-1);
      if (url.endsWith('/auth/me')) {
        return {ok: true, json: async () => ({player_id: token.slice(-1)})};
      }
      const body = JSON.parse(options.body);
      premiumRequests.push({token,...body});
      if (premiumRequests.filter(r => r.token === token).length === 1) throw new Error('connection interrupted');
      return { json: async () => ({ok:true, gems_left:8, price:20}) };
    };
  </script>
  <script src="/js/store.js"></script><script src="/js/progression_api.js"></script>
  </body></html>`;

async function runCase(browser, protocol, options) {
  const context = await browser.newContext(options);
  try {
    await context.route('**/*', route => {
      const u = new URL(route.request().url());
      if (u.pathname === '/checkout-test') return route.fulfill({contentType:'text/html', body:pageHTML});
      if (['/js/store.js','/js/progression_api.js'].includes(u.pathname)) {
        return route.fulfill({contentType:'text/javascript; charset=utf-8', path:path.join(frontend,u.pathname)});
      }
      return route.fulfill({status:404});
    });
    const page = await context.newPage();
    await page.clock.install();
    await page.goto(protocol+'://playrush.test/checkout-test');
    assert.equal(await page.evaluate(() => isSecureContext), protocol === 'https');
    await page.evaluate(() => {
      window.sendCatalog = coins => handlers.store_data({level:0,wallet:{coins,gems:0},
        help_inventory:{}, owned_cosmetics:[], cosmetics:[],
        helps:[{id:'help_1',ref_id:'1',price:150,currency:'coins',category:'help',unlock_level:0,name:'مساعدة'}]});
      sendCatalog(200);
    });
    await page.locator('[data-buy="help_1"]').click();
    const lastPurchase = () => page.evaluate(() => outgoing.filter(([name])=>name==='purchase_item').at(-1)?.[1]);
    await page.waitForFunction(() => outgoing.some(([name]) => name === 'purchase_item'));
    const first = await lastPurchase();
    assert.match(first.requestId, /^[0-9a-f-]{32,36}$/i);
    await page.clock.fastForward(12100);
    assert.match(await page.locator('[data-buy="help_1"]').textContent(), /أعد التحقق/);
    // The first charge may already have lowered the balance before its ack was lost.
    await page.evaluate(() => sendCatalog(50));
    await page.locator('[data-buy="help_1"]').click();
    await page.waitForFunction(() => outgoing.filter(([name]) => name === 'purchase_item').length === 2);
    assert.equal((await lastPurchase()).requestId, first.requestId);
    await page.evaluate(() => handlers.purchase_result({ok:true,itemId:'help_1',requestId:'old',wallet:{coins:1,gems:0}}));
    assert.equal(await page.locator('#coins').textContent(),'200');
    await page.evaluate(requestId => handlers.purchase_result({ok:true,itemId:'help_1',requestId,category:'help',
      wallet:{coins:50,gems:0}}),first.requestId);
    assert.equal(await page.locator('#coins').textContent(),'50');
    assert.equal(await page.evaluate(() => sessionStorage.getItem('purchase:help_1:A')),null);

    const premium = await page.evaluate(async () => {
      const first = await ProgressionAPI.buyPremium('test-season');
      const second = await ProgressionAPI.buyPremium('test-season');
      return {first,second,requests:premiumRequests};
    });
    assert.equal(premium.first.retryable,true);
    assert.equal(premium.second.ok,true);
    assert.match(premium.requests[0].requestId,/^[0-9a-f-]{32,36}$/i);
    assert.equal(premium.requests[0].requestId,premium.requests[1].requestId);
    // A's unresolved purchase remains intact when B buys the same item.
    await page.evaluate(() => sendCatalog(200));
    await page.locator('[data-buy="help_1"]').click();
    await page.waitForFunction(() => outgoing.filter(([name]) => name === 'purchase_item').length === 3);
    const pendingA = await lastPurchase();
    await page.evaluate(() => {sessionStorage.setItem('token','token-B'); sendCatalog(200);});
    await page.locator('[data-buy="help_1"]').click();
    await page.waitForFunction(() => outgoing.filter(([name]) => name === 'purchase_item').length === 4);
    const pendingB = await lastPurchase();
    assert.equal(pendingB.token,'token-B');
    assert.notEqual(pendingB.requestId,pendingA.requestId);
    await page.evaluate(requestId => handlers.purchase_result({ok:true,itemId:'help_1',requestId,
      wallet:{coins:1,gems:0}}),pendingA.requestId);
    assert.equal(await page.locator('#coins').textContent(),'50');
    assert.deepEqual(await page.evaluate(() => ['A','B'].map(id => sessionStorage.getItem('purchase:help_1:'+id))),
      [pendingA.requestId,pendingB.requestId]);

    const switched = await page.evaluate(async () => {
      premiumRequests.length = 0;
      sessionStorage.setItem('token','token-A');
      const a = await ProgressionAPI.buyPremium('same-season');
      sessionStorage.setItem('token','token-B');
      const b = await ProgressionAPI.buyPremium('same-season');
      const bRetry = await ProgressionAPI.buyPremium('same-season');
      sessionStorage.setItem('token','token-A');
      const aRetry = await ProgressionAPI.buyPremium('same-season');
      return {a,b,bRetry,aRetry,requests:premiumRequests};
    });
    const [a,b,bRetry,aRetry] = switched.requests;
    assert.equal(switched.a.retryable,true);
    assert.equal(switched.b.retryable,true);
    assert.equal(switched.bRetry.ok,true);
    assert.equal(switched.aRetry.ok,true);
    assert.notEqual(a.requestId,b.requestId);
    assert.equal(a.requestId,aRetry.requestId);
    assert.equal(b.requestId,bRetry.requestId);
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH,args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    for (const [label,protocol,options] of [['desktop HTTPS','https',{viewport:{width:1440,height:900}}],['mobile HTTPS','https',{...devices['Pixel 7']}],['mobile LAN HTTP','http',{...devices['Pixel 7']}]]) {
      await runCase(browser,protocol,options);
      console.log('PASS checkout + Premium retry:',label);
    }
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
