'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function load(file, context) {
    vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../FrontEnd/js', file), 'utf8'), context);
}

function events() {
    const byType = new Map();
    return {
        addEventListener(type, callback) {
            (byType.get(type) || (byType.set(type, []), byType.get(type))).push(callback);
        },
        async emit(type, detail) {
            await Promise.all((byType.get(type) || []).map(callback => callback(detail)));
        },
    };
}

function element() {
    return {
        ...events(), children: [], style: {}, classList: { add() {}, remove() {}, contains: () => false },
        appendChild(child) { this.children.push(child); },
        querySelector: () => ({ textContent: '' }),
    };
}

function storage(initial = {}) {
    const map = new Map(Object.entries(initial));
    return {
        getItem: key => map.get(key) ?? null,
        removeItem: key => map.delete(key),
    };
}

function entryHarness({ search = '?practice=1', attributes = [], online = true, native = true, fetch, token } = {}) {
    const navigations = [], prompts = [], notices = [], clocks = new Map();
    let timerId = 0;
    const addTimeout = (fn, ms) => { clocks.set(++timerId, { fn, ms }); return timerId; };
    const heading = { textContent: '', insertAdjacentElement(_position, elem) { this.button = elem; } };
    const card = { ...element(), querySelector: () => ({ dataset: { solo: 'huroof' } }) };
    const lobby = { inert: true, style: {}, querySelectorAll: () => [heading], querySelector: () => heading };
    const window = {
        ...events(),
        Capacitor: { isNativePlatform: () => native },
        openSoloLevelPicker: mode => prompts.push(mode),
        showToast: notice => notices.push(notice),
    };
    const document = {
        ...events(), hidden: false, currentScript: { hasAttribute: key => attributes.includes(key) },
        documentElement: { classList: { remove() {} } },
        getElementById(id) { return { mainLobbyContainer: lobby, appResume: {} }[id] || null; },
        createElement: element, querySelector: () => null, querySelectorAll: () => [card],
    };
    const navigator = { onLine: online };
    const context = {
        window, document, navigator, URLSearchParams, AbortSignal, AbortController,
        location: { search, replace: to => navigations.push(to) },
        localStorage: storage(token ? { token } : {}), sessionStorage: storage(),
        CONFIG: { API_URL: 'https://playrush.test' }, fetch: fetch || (async () => ({ ok: true })),
        setTimeout: addTimeout, clearTimeout: id => clocks.delete(id),
    };
    load('network_recovery.js', context);
    load('emergency_entry.js', context);
    return {
        navigations, prompts, notices, window, document, heading, card, navigator, clocks,
        async runTimer() {
            const next = clocks.entries().next();
            assert.equal(next.done, false);
            const [id, { fn }] = next.value;
            clocks.delete(id);
            await fn();
        },
    };
}

test('explicit offline choice survives native resume, but player can manually return online', async () => {
    let probes = 0;
    const rig = entryHarness({ fetch: async () => { probes++; return { ok: true }; } });
    await rig.document.emit('DOMContentLoaded');
    await rig.window.emit('pr-native-resume');
    assert.deepEqual(rig.navigations, []);
    assert.equal(probes, 0);
    assert.equal(rig.heading.button.textContent, 'العودة إلى اللعب عبر الإنترنت');
    await rig.heading.button.emit('click');
    assert.deepEqual(rig.navigations, ['index.html']);
    assert.equal(probes, 1);
});

test('automatic outage recovery waits for health and coalesces native and browser events', async () => {
    let resolve;
    let probes = 0;
    const rig = entryHarness({ search: '?practice=1&outage=1', fetch: () => {
        probes++;
        return new Promise(done => { resolve = done; });
    } });
    await rig.document.emit('DOMContentLoaded');
    const resume = rig.window.emit('pr-native-resume');
    const online = rig.window.emit('online');
    assert.equal(probes, 1);
    resolve({ ok: true });
    await Promise.all([resume, online]);
    assert.deepEqual(rig.navigations, ['index.html']);
});

test('automatic reconnect cannot redirect after player selects practice during health check', async () => {
    let resolve;
    const rig = entryHarness({ search: '?practice=1&outage=1', fetch: () => new Promise(done => { resolve = done; }) });
    await rig.document.emit('DOMContentLoaded');
    const resume = rig.window.emit('pr-native-resume');
    await rig.card.emit('click', { preventDefault() {}, stopImmediatePropagation() {} });
    resolve({ ok: true });
    await resume;
    assert.deepEqual(rig.prompts, ['huroof']);
    assert.deepEqual(rig.navigations, []);
});

test('native startup with Wi-Fi but unreachable backend enters practice only after two failed probes', async () => {
    const rig = entryHarness({ search: '', attributes: ['data-entry'], fetch: async () => ({ ok: false }) });
    await rig.document.emit('DOMContentLoaded');
    await rig.runTimer();
    assert.deepEqual(rig.navigations, []);
    await rig.runTimer();
    assert.deepEqual(rig.navigations, ['categories.html?practice=1&outage=1']);
});

test('HTTP health cannot cause a loop back to online after a socket-only outage', async () => {
    const rig = entryHarness({ search: '' });
    const socket = { ...events(), on(type, callback) { this.addEventListener(type, callback); }, connected: false };
    rig.window.watchPracticeLobbySocket(socket);
    await socket.emit('disconnect');
    await rig.runTimer();
    await rig.runTimer();
    assert.deepEqual(rig.navigations, ['categories.html?practice=1']);
});

function pickerHarness(game, initial, confirm) {
    const roots = [];
    const prompts = [];
    const localStorage = storage(initial);
    const window = {
        confirm(text) { prompts.push(text); return confirm; },
        matchMedia: () => ({ matches: true }),
        location: {},
    };
    load('solo_mode.js', {
        window, navigator: { onLine: true }, localStorage, URLSearchParams,
        document: { createElement: element, getElementById: () => null, querySelectorAll: () => [], body: { appendChild: node => roots.push(node) } },
    });
    window.openSoloLevelPicker(game);
    const shortcut = roots[0].children[0].children.find(child => child.textContent === 'تدريب دون اتصال');
    return { localStorage, window, prompts, shortcut };
}

test('force-offline shortcut asks before resuming Huroof and can start fresh without deleting another difficulty', async () => {
    const key = 'pr.match.local.2.huroof.medium';
    const otherKey = 'pr.match.local.2.huroof.hard';
    const legacyKey = 'pr.practice.v1.huroof';
    const rig = pickerHarness('huroof', {
        [key]: '{"phase":"play"}', [otherKey]: '{"phase":"play"}', [legacyKey]: '{"level":"hard","done":false}',
    }, false);
    await rig.shortcut.emit('click', { preventDefault() {} });
    assert.equal(rig.prompts.length, 1);
    assert.equal(rig.localStorage.getItem(key), null);
    assert.ok(rig.localStorage.getItem(otherKey));
    assert.ok(rig.localStorage.getItem(legacyKey));
    assert.match(rig.window.location.href, /^games\/huroof\.html\?/);
    assert.match(rig.window.location.href, /practice=1/);
});

test('resume keeps the matching local Career save even when the phone is currently online', async () => {
    const key = 'pr.match.local.2.career.medium';
    const rig = pickerHarness('career', { [key]: '{"phase":"play"}' }, true);
    await rig.shortcut.emit('click', { preventDefault() {} });
    assert.equal(rig.prompts.length, 1);
    assert.ok(rig.localStorage.getItem(key));
    assert.match(rig.window.location.href, /^games\/career\.html\?/);
    assert.match(rig.window.location.href, /practice=1/);
});
