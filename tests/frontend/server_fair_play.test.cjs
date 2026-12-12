const fs = require('node:fs');
const path = require('node:path');
const {runInNewContext} = require('node:vm');
const assert = require('node:assert/strict');
const {test} = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '../../FrontEnd/js/anti_cheat.js'), 'utf8');

function storage(data) {
    const m = new Map(Object.entries(data));
    return {getItem: key => m.get(key), removeItem: key => m.delete(key), setItem: (key,val) => m.set(key,val)};
}
async function run({offline = false, search = '', response, swap = false} = {}) {
    const calls = [], redirects = [];
    const localStorage = storage({cb:'1', cv:'5', cv_kbfix:'1', token:'qa'});
    const sessionStorage = storage({});
    runInNewContext(source, {URLSearchParams, FormData, localStorage, sessionStorage,
        navigator:{onLine:!offline},
        window:{API_URL:'http://127.0.0.1', location:{search, pathname:'/games/huroof.html', replace: x => redirects.push(x)}},
        fetch:async (url, args) => {
            calls.push({url,args});
            if (swap) sessionStorage.setItem('token','new-session');
            if (!response) throw new Error('down');
            return {ok:true,json:async()=>response};
        }});
    await new Promise(setImmediate);
    return {calls, redirects, localStorage, sessionStorage};
}
test('offline and training ignore historical local flags without requesting account status', async () => {
    for (const config of [{offline:true},{search:'?solo=1'}]) {
        const r = await run(config);
        assert.equal(r.localStorage.getItem('cb'), undefined);
        assert.deepEqual(r.calls, []);
        assert.deepEqual(r.redirects, []);
    }
});
test('transport errors and a normal account never cause a redirect', async () => {
    for (const response of [undefined, {banned:false}]) {
        const r = await run({response});
        assert.equal(r.calls.length, 1);
        assert.match(r.calls[0].url, /\/auth\/ban-status$/);
        assert.deepEqual(r.redirects, []);
        assert.equal(r.localStorage.getItem('token'), 'qa');
    }
});
test('confirmed current-account ban is displayed, stale account response is ignored', async () => {
    const r = await run({response:{banned:true}});
    assert.deepEqual(r.redirects,['../banned.html']);
    assert.equal(r.localStorage.getItem('token'), undefined);
    const stale = await run({response:{banned:true},swap:true});
    assert.deepEqual(stale.redirects,[]);
    assert.equal(stale.sessionStorage.getItem('token'),'new-session');
});

function shortcutFixture({search='?x=1', pathname='/games/huroof.html', online=true, room='QATEST', authenticated=true}={}) {
    const handlers = new Map(), hints = [], calls = [], bans = [];
    const localStorage = storage(authenticated ? {token:'qa'} : {});
    const sessionStorage = storage(room ? {gameRoomCode:room} : {});
    runInNewContext(source, {URLSearchParams, FormData, localStorage, sessionStorage,
        navigator:{onLine:online},
        window:{API_URL:'http://127.0.0.1', location:{search, pathname, replace:x=>bans.push(x)},
            addEventListener:(name, handler)=>handlers.set(name, handler), showToast:text=>hints.push(text)},
        fetch:async (url,args)=>{calls.push({url,args}); return {ok:true,json:async()=>({banned:false})};}});
    return {hints, calls, bans, press(overrides) {
        let prevented = 0, stopped = 0;
        const event={isTrusted:true,cancelable:true,ctrlKey:false,metaKey:false, defaultPrevented:false,
            altKey:false,shiftKey:false,preventDefault(){prevented++;this.defaultPrevented=true;},
            stopPropagation:()=>stopped++, ...overrides};
        handlers.get('keydown')?.(event);
        assert.equal(prevented,stopped);
        return prevented;
    }};
}

test('intercepts developer and page-save shortcuts only as a browser deterrent during a match', () => {
    const q=shortcutFixture();
    for(const key of [
        {key:'F12'}, {code:'KeyI',key:'ه',ctrlKey:true,shiftKey:true},
        {code:'KeyJ',ctrlKey:true,shiftKey:true}, {code:'KeyK',ctrlKey:true,shiftKey:true},
        {code:'KeyC',ctrlKey:true,shiftKey:true}, {code:'KeyU',ctrlKey:true},
        {code:'KeyJ',altKey:true,metaKey:true}, {code:'KeyU',altKey:true,metaKey:true},
        {code:'KeyS',ctrlKey:true}, {code:'KeyS',metaKey:true},
    ]) assert.equal(q.press(key),1);
    assert.equal(q.hints.length,10);
    assert.equal(q.calls.length,3);
    assert.match(q.calls[0].url, /ban-status$/);
    const reports=q.calls.slice(1);
    assert.ok(reports.every(({url,args}) => url.endsWith('/auth/anticheat-report') &&
        args.headers.Authorization==='Bearer qa' && !args.body.has('token')));
    assert.deepEqual(reports.map(r=>r.args.body.get('reason')),
        ['shortcut:developer:huroof','shortcut:view_source:huroof']);
    assert.deepEqual(q.bans,[]);
    assert.equal(q.press({key:'F12',repeat:true}),1);
    assert.equal(q.hints.length,10);
    assert.equal(q.calls.length,3);
});

test('ordinary accessibility and editing shortcuts, non-play pages, offline and practice remain unaffected', () => {
    const q=shortcutFixture();
    for (const key of [
        {code:'KeyC',ctrlKey:true}, {code:'KeyV',ctrlKey:true}, {code:'KeyJ',metaKey:true},
        {key:'Enter'}, {key:'Tab'}, {key:'+' ,ctrlKey:true}, {key:'F12',isTrusted:false},
        {key:'F12',isComposing:true},
    ]) assert.equal(q.press(key),0);
    for (const opts of [
        {search:'?practice=1'}, {search:'?solo=1'}, {search:'?offline=1'},
        {online:false},
    ]) assert.equal(shortcutFixture(opts).press({key:'F12'}),0);
    assert.equal(q.hints.length,0);
});


test('lobby and homepage show visible notices without sending match audit reports', () => {
    for (const context of [{pathname:'/lobby',room:null},{pathname:'/',room:null,authenticated:false}]) {
        const q=shortcutFixture(context);
        const initialCalls=q.calls.length;
        assert.equal(q.press({key:'F12'}),1);
        assert.match(q.hints[0], /تم منع/);
        assert.equal(q.press({code:'KeyU',ctrlKey:true,cancelable:false}),0);
        assert.match(q.hints[1], /لا يتيح حجبه/);
        assert.equal(q.calls.length,initialCalls);
        assert.deepEqual(q.bans,[]);
    }
});


test('open and print shortcuts are blocked and warned but do not report a violation', () => {
    const q=shortcutFixture();
    for (const modifier of ['ctrlKey','metaKey']) {
        for (const code of ['KeyO','KeyP']) assert.equal(q.press({code,[modifier]:true}),1);
    }
    assert.match(q.hints[0], /فتح ملف/);
    assert.match(q.hints[1], /طباعة الصفحة/);
    assert.equal(q.calls.length,1);
    assert.deepEqual(q.bans,[]);
});
