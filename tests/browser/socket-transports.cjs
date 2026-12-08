// PLAYRUSH_TEST_PYTHON must have Backend/requirements.txt installed.
// NODE_PATH must resolve playwright-core; CHROMIUM_PATH points to Chromium.
const { chromium, devices } = require('playwright-core');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const net = require('node:net');
const path = require('node:path');
const { setTimeout: sleep } = require('node:timers/promises');

async function localPort() {
    const socket = net.createServer();
    await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
    const port = socket.address().port;
    await new Promise(resolve => socket.close(resolve));
    return port;
}

async function scenario(browser, base, opts, blocked) {
    const context = await browser.newContext({ ...opts, serviceWorkers: 'block' });
    try {
        const page = await context.newPage();
        if (blocked) await context.addCookies([{name: 'qa_transport_block', value: '1', url: base}]);
        await page.addInitScript(() => {
            sessionStorage.setItem('token', 'local-only-fixture-token');
            sessionStorage.setItem('selectedGameMode', 'huroof');
        });
        await context.route('**/auth/me', route => route.fulfill({
            json: { player_name: 'QA', player_id: 1, avatar: 'avatar_1.svg' },
            headers: { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*' }
        }));
        const requests = [];
        page.on('request', req => {
            if (req.url().startsWith(base) && new URL(req.url()).searchParams.get('transport') === 'polling') {
                requests.push(req.method());
            }
        });
        await page.goto(base + '/lobby.html?game=huroof', { waitUntil: 'domcontentloaded' });
        await page.waitForFunction(() => typeof socket !== 'undefined' && socket.connected, null, { timeout: 8000 });
        assert.equal(await page.evaluate(() => socket.io.engine.transport.name), blocked ? 'polling' : 'websocket');
        await page.evaluate(() => {
            window.lastQaSearch = null;
            socket.on('qa_search_received', id => { window.lastQaSearch = id; });
        });
        await page.locator('#quickPlayBtn').evaluate(el => el.click());
        await page.locator('#mmStart').evaluate(el => el.click());
        await page.waitForFunction(() => !!window.lastQaSearch);
        if (blocked) assert.ok(requests.includes('POST'));
        else assert.equal(requests.length, 0, 'WebSocket should be preferred when available');
    } finally { await context.close(); }
}

(async () => {
    const port = await localPort(), base = 'http://127.0.0.1:' + port;
    const server = spawn(process.env.PLAYRUSH_TEST_PYTHON || 'python',
        [path.join(__dirname, 'socket_fixture.py'), String(port)], { stdio: 'inherit' });
    try {
        for (let i = 0; ; i++) {
            if (await fetch(base + '/auth/me').then(response => response.ok, () => false)) break;
            assert.ok(i < 50 && server.exitCode === null, 'local fixture did not start');
            await sleep(100);
        }
        const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH,
            args: ['--no-sandbox', '--disable-dev-shm-usage'] });
        try {
            for (const [name, opts] of [
                ['desktop', { viewport: { width: 1440, height: 900 } }],
                ['mobile', devices['Pixel 7']],
            ]) {
                for (const blocked of [false, true]) {
                    await scenario(browser, base, opts, blocked);
                    console.log('PASS:', name, blocked ? 'blocked WebSocket → real polling + search event' : 'WebSocket preferred + search event');
                }
            }
        } finally { await browser.close(); }
    } finally { server.kill(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
