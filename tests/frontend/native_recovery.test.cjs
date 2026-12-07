'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function load(script, context) {
    const file = path.resolve(__dirname, '../../FrontEnd/js', script);
    vm.runInNewContext(fs.readFileSync(file, 'utf-8'), context, { filename: file });
}

function virtualTime() {
    const timers = new Map();
    let nextId = 0;
    return {
        timers,
        setTimeout(fn, delay) {
            const id = ++nextId;
            timers.set(id, { fn, delay });
            return id;
        },
        clearTimeout: id => timers.delete(id),
        async runOne(delay) {
            const entry = [...timers].find(([, timer]) => timer.delay === delay);
            assert.ok(entry, 'expected a pending timer at ' + delay + ' ms');
            const [id, timer] = entry;
            timers.delete(id);
            await timer.fn();
        },
    };
}

function sourceEvents() {
    const listeners = new Map();
    return {
        on(event, callback) {
            const handlers = listeners.get(event) || [];
            handlers.push(callback);
            listeners.set(event, handlers);
        },
        emit(event, data) {
            for (const callback of listeners.get(event) || []) callback(data);
        },
    };
}

function networkHarness({ withSocket = true, online = true, onLossResult } = {}) {
    const clock = virtualTime();
    const windowEvents = sourceEvents();
    const pageEvents = sourceEvents();
    const socketEvents = sourceEvents();
    const window = { addEventListener: windowEvents.on };
    const document = { hidden: false, addEventListener: pageEvents.on };
    const navigator = { onLine: online };
    const calls = { losses: 0, connects: 0, probes: 0 };
    const socket = { connected: false, connect() { calls.connects++; }, on: socketEvents.on };
    load('network_recovery.js', {
        window, document, navigator, AbortController, ...clock,
        CONFIG: { API_URL: 'https://test.invalid' },
        fetch: async () => { calls.probes++; return { ok: true }; },
    });
    window.watchNetworkLoss(() => { calls.losses++; return onLossResult; }, withSocket ? socket : undefined);
    return { clock, windowEvents, pageEvents, socketEvents, document, navigator, socket, calls };
}

test('foreground resume does not mistake healthy HTTP for an established socket', async () => {
    const rig = networkHarness();
    rig.document.hidden = true;
    rig.pageEvents.emit('visibilitychange');
    rig.socketEvents.emit('disconnect');
    assert.equal(rig.clock.timers.size, 0);
    rig.document.hidden = false;
    rig.windowEvents.emit('pr-native-resume');
    assert.equal(rig.calls.connects, 1);
    await rig.clock.runOne(5500);
    assert.equal(rig.calls.losses, 0);
    await rig.clock.runOne(5500);
    assert.equal(rig.calls.losses, 1);
    assert.equal(rig.calls.probes, 0);
});

test('native online events reconnect a socket; its connect event cancels fallback', async () => {
    const rig = networkHarness({ online: false });
    rig.windowEvents.emit('pr-native-offline');
    await rig.clock.runOne(1200);
    rig.navigator.onLine = true;
    rig.windowEvents.emit('pr-native-online');
    assert.equal(rig.calls.connects, 1);
    rig.socket.connected = true;
    rig.socketEvents.emit('connect');
    assert.equal(rig.clock.timers.size, 0);
    assert.equal(rig.calls.losses, 0);
});

test('HTTP-only pages still cancel fallback when the health probe succeeds', async () => {
    const rig = networkHarness({ withSocket: false });
    rig.windowEvents.emit('pr-native-offline');
    await rig.clock.runOne(5500);
    assert.deepEqual(rig.calls, { losses: 0, connects: 0, probes: 1 });
    assert.equal(rig.clock.timers.size, 0);
});

test('ranked caller can decline local fallback and keep observing socket loss', async () => {
    const rig = networkHarness({ onLossResult: false });
    rig.socketEvents.emit('disconnect');
    await rig.clock.runOne(5500);
    await rig.clock.runOne(5500);
    rig.windowEvents.emit('pr-native-resume');
    assert.equal(rig.calls.connects, 1);
    assert.equal(rig.clock.timers.size, 1);
});

function storage(initial) {
    const values = new Map(Object.entries(initial));
    return {
        getItem: key => values.get(key) ?? null,
        setItem: (key, value) => values.set(key, value),
        removeItem: key => values.delete(key),
    };
}

function startHarness(fetch, initial = { token: 'access' }) {
    const clock = virtualTime();
    const pageEvents = sourceEvents();
    const localStorage = storage(initial);
    const sessionStorage = storage({});
    const simulatedWindow = { Capacitor: { isNativePlatform: () => true } };
    const document = {
        hidden: false,
        currentScript: { dataset: {} },
        documentElement: { classList: { add() {} } },
        addEventListener: pageEvents.on,
        getElementById: () => null,
    };
    load('app_startup.js', {
        window: simulatedWindow, document, navigator: { onLine: true }, ...clock,
        localStorage, sessionStorage, URLSearchParams, AbortController,
        location: { search: '?resume=1' },
        CONFIG: { API_URL: 'https://test.invalid' }, fetch,
    });
    return { clock, localStorage, startup: simulatedWindow.PRAppStartup };
}

test('valid app session resolves before enrollment; background enrollment times out', async () => {
    const calls = [];
    const rig = startHarness((url, options) => {
        calls.push({ url, options });
        if (url.endsWith('/auth/me')) {
            return Promise.resolve({ status: 200, ok: true, json: async () => ({ player_name: 'Player' }) });
        }
        return new Promise((_, reject) => {
            options.signal?.addEventListener('abort', () => reject(new Error('timeout')), { once: true });
        });
    });
    const outcome = await Promise.race([
        rig.startup.account,
        new Promise(resolve => setImmediate(() => resolve(null))),
    ]);
    assert.ok(outcome, 'account resolution must not wait for enrollment');
    assert.equal(outcome.user.player_name, 'Player');
    assert.deepEqual(calls.map(({ url }) => new URL(url).pathname), ['/auth/me', '/auth/mobile-enroll']);
    assert.equal(calls[1].options.signal.aborted, false);
    await rig.clock.runOne(4000);
    assert.equal(calls[1].options.signal.aborted, true);
    assert.equal(rig.localStorage.getItem('token'), 'access');
});

test('successful late enrollment cannot attach a resume credential to a changed session', async () => {
    let resolveEnroll;
    const rig = startHarness(url => {
        if (url.endsWith('/auth/me')) return { status: 200, ok: true, json: async () => ({ player_name: 'Player' }) };
        return new Promise(resolve => { resolveEnroll = resolve; });
    });
    const outcome = await Promise.race([
        rig.startup.account,
        new Promise(resolve => setImmediate(() => resolve(null))),
    ]);
    assert.ok(outcome?.user, 'account resolution must not wait for enrollment');
    rig.localStorage.setItem('token', 'other-account');
    resolveEnroll({ ok: true, json: async () => ({ credential: 'old-session-resume' }) });
    // Allow both the fetch response and its JSON microtask to settle.
    await new Promise(setImmediate);
    assert.equal(rig.localStorage.getItem('pr_mobile_resume'), null);
});

test('temporary mobile-resume server failure retains both saved credentials', async () => {
    const rig = startHarness(async () => ({ status: 503, ok: false }), {
        token: 'access', pr_mobile_resume: 'resume',
    });
    assert.equal((await rig.startup.account).status, 0);
    assert.equal(rig.localStorage.getItem('token'), 'access');
    assert.equal(rig.localStorage.getItem('pr_mobile_resume'), 'resume');
});

async function updateHarness(getInfo, native = true, overrides = {}, browser = {}) {
    const clock = virtualTime();
    const dialogs = [];
    const probes = [];
    function element() {
        return { style: {}, children: [], appendChild(child) { this.children.push(child); } };
    }
    load('app_update.js', {
        window: native ? { Capacitor: { Plugins: { App: { getInfo }, Browser: browser.bridge } }, ...browser.window } : {},
        URL,
        document: {
            readyState: 'complete', getElementById: () => null, createElement: element,
            body: { appendChild: dialog => dialogs.push(dialog) },
        },
        ...clock,
        localStorage: storage({}),
        CONFIG: { API_URL: 'https://test.invalid' },
        fetch: async url => {
            probes.push(new URL(url).pathname);
            return { ok: true, json: async () => ({
                min_supported: '1.1.0', latest: '1.3.0', url: 'https://test.invalid/download', ...overrides,
            }) };
        },
    });
    await clock.runOne(1500);
    return { probes, dialogs };
}

test('rejected Capacitor app info offers a download but never blocks entry', async () => {
    const { probes, dialogs } = await updateHarness(async () => { throw new Error('bridge rejected'); });
    assert.deepEqual(probes, ['/app-version']);
    const box = dialogs[0].children[0];
    assert.match(box.innerHTML, /تعذّر التحقق من إصدارك/);
    assert.ok(box.children.some(x => x.textContent === 'لاحقاً'));
});

test('latest native version and ordinary web do not show Android update dialog', async () => {
    const app = await updateHarness(async () => ({ version: '1.3.0' }));
    assert.equal(app.dialogs.length, 0);
    const web = await updateHarness(null, false);
    assert.equal(web.probes.length, 0);
    assert.equal(web.dialogs.length, 0);
});

test('published optional update can be postponed but a known unsupported version is blocked', async () => {
    const optional = await updateHarness(async () => ({ version: '1.2.0' }));
    assert.ok(optional.dialogs[0].children[0].children.some(x => x.textContent === 'لاحقاً'));
    const mandatory = await updateHarness(async () => ({ version: '1.0.5' }));
    assert.match(mandatory.dialogs[0].children[0].innerHTML, /تحديث ضروري/);
    assert.ok(!mandatory.dialogs[0].children[0].children.some(x => x.textContent === 'لاحقاً'));
});

test('notes display as plain text and rejected native browser falls back once', async () => {
    const opens = [];
    const { dialogs } = await updateHarness(async () => ({ version: '1.2.0' }), true, {
        notes: 'تم تحسين <المطابقة>، وحفظ النقاط.'
    }, {
        bridge: { open: async () => { throw new Error('browser bridge failed'); } },
        window: { open: (url, target) => { opens.push([url, target]); return {}; } },
    });
    const box = dialogs[0].children[0];
    assert.ok(!box.innerHTML.includes('<المطابقة>'));
    assert.equal(box.children[0].textContent, 'تم تحسين <المطابقة>، وحفظ النقاط.');
    await box.children.find(x => x.textContent.includes('تحميل التحديث')).onclick();
    assert.deepEqual(opens, [['https://test.invalid/download', '_system']]);
});

test('invalid download URL does not produce a broken blocking dialog', async () => {
    const app = await updateHarness(async () => ({ version: '1.0.0' }), true, { url: 'about:blank' });
    assert.equal(app.dialogs.length, 0);
});
