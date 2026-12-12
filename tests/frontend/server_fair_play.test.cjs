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
    runInNewContext(source, {URLSearchParams, localStorage, sessionStorage,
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
