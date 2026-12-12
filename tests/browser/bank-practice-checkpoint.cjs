// Real WebView-compatible markup and the offline engine, using only loopback.
const {chromium, devices}=require('playwright-core');
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const path=require('node:path');
const net=require('node:net');
const {setTimeout:sleep}=require('node:timers/promises');
async function localPort() {
    const listener=net.createServer();
    await new Promise(r=>listener.listen(0,'127.0.0.1',r));
    const port=listener.address().port;
    await new Promise(r=>listener.close(r));
    return port;
}
async function run(browser, base, opts, offlineReload=false) {
    const context=await browser.newContext({...opts,serviceWorkers:offlineReload?'allow':'block'});
    try {
        await context.route('**/*', r=>r.request().url().startsWith(base+'/') ? r.continue() : r.abort());
        const page=await context.newPage();
        if (offlineReload) {
            await page.goto(base+'/',{waitUntil:'domcontentloaded'});
            await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller),null,{timeout:30000});
            const cached=await page.evaluate(() => caches.match('/js/practice_slot.js').then(Boolean));
            assert.ok(cached, 'practice checkpoint helper is precached');
        }
        await page.goto(base+'/games/bank.html?solo=1&practice=1&difficulty=medium',{waitUntil:'domcontentloaded'});
        await page.waitForFunction(()=>document.querySelector('#qMeta .q-cat'),null,{timeout:14000});
        const question=await page.locator('#qText').textContent();
        await page.locator('#answerActionBtn').evaluate(el=>el.click());
        await page.locator('#answerInput').fill('مسودة أندرويد');
        await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));
        if (offlineReload) await context.setOffline(true);
        await page.reload({waitUntil:'domcontentloaded'});
        await page.locator('#answerInput').waitFor({state:'visible'});
        assert.equal(await page.locator('#answerInput').inputValue(),'مسودة أندرويد');
        assert.equal(await page.locator('#qText').textContent(),question);
        await page.locator('#surrenderBtn').evaluate(el=>el.click());
        await page.locator('#confirmSurrenderBtn').evaluate(el=>el.click());
        assert.equal(await page.evaluate(()=>localStorage.getItem(window.PlayRushPracticeSlot.keyFor('bank','medium'))), null);
        await page.locator('#winMessageOverlay').waitFor({state:'visible'});
    } finally{await context.close();}
}
(async()=>{
    const port=await localPort(), base='http://127.0.0.1:'+port;
    const server=spawn(process.env.PLAYRUSH_TEST_PYTHON || 'python',[path.join(__dirname,'socket_fixture.py'),String(port)],{stdio:'inherit'});
    try{
        for(let tries=0;!(await fetch(base+'/auth/me').then(r=>r.ok,()=>false));tries++){
            assert.ok(tries<75 && server.exitCode===null);
            await sleep(100);
        }
        const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH,args:['--no-sandbox','--disable-dev-shm-usage']});
        try{
            for(const [label,opts] of [['desktop',{}],['mobile',devices['Pixel 7']]]){
                await run(browser,base,opts);
                console.log('PASS',label,'Bank restores the same question and typed answer on reload; surrender clears the slot');
                await run(browser, base, opts, true);
                console.log('PASS',label,'Bank restores from a warmed service worker cache without a network');
            }
        }finally{await browser.close();}
    }finally{server.kill();}
})().catch(error=>{console.error(error);process.exitCode=1;});
