'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function storage(map = new Map()) {
    return {
        getItem: key => map.get(key) ?? null, setItem: (key, value) => map.set(key, value),
        removeItem: key => map.delete(key),
    };
}
function cap(disk) {
    return {
        getPlatform: () => 'android', isPluginAvailable: name => name === 'PracticeStorage',
        Plugins: { PracticeStorage: {
            async loadSlot({ key }) { return { exists: disk.has(key), value: disk.get(key) }; },
            async saveSlot({ key, value }) { disk.set(key, value); },
        }},
    };
}
function init(scripts, {disk, local = storage(), options = {}} = {}) {
    const timers = new Map();
    let nextId = 0;
    const context = vm.createContext({
        window: { Capacitor: cap(disk), ...options.window },
        localStorage: local, sessionStorage: storage(), URL, URLSearchParams,
        navigator: { onLine: false }, Date, queueMicrotask,
        setTimeout(fn, delay) { timers.set(++nextId, {fn, delay}); return nextId; },
        clearTimeout: id => timers.delete(id),
        ...Object.fromEntries(Object.entries(options).filter(([key]) => key !== 'window')),
    });
    for (const name of scripts) {
        vm.runInContext(readFileSync(path.resolve(__dirname, '../../FrontEnd/js', name), 'utf8'), context);
    }
    return {context, timers, slots: context.window.PlayRushPracticeSlot};
}
function ele() {
    const listeners = new Map(), tokens = new Set();
    return {
        children: [], style: {}, classList: { add: v => tokens.add(v), contains: v => tokens.has(v) },
        querySelector: () => ({}), appendChild(child) { this.children.push(child); },
        addEventListener: (e, cb) => listeners.set(e, cb),
        click: () => listeners.get('click')({preventDefault(){}}),
    };
}
async function picker(game, disk, local, resume) {
    const dialogs = [], overlays = [];
    const rig = init(['practice_slot.js','solo_mode.js'], {disk, local, options:{
        window: {location: {}, confirm(message) { dialogs.push(message); return resume; }},
        document: {
            createElement: ele, getElementById: () => null, querySelectorAll: () => [],
            body: {appendChild: e => overlays.push(e)},
        },
    }});
    rig.context.window.openSoloLevelPicker(game);
    const shortcut = overlays[0].children[0].children.find(e => e.textContent === 'تدريب دون اتصال');
    await shortcut.click();
    assert.match(rig.context.window.location.href, /practice=1/);
    return {dialogs,slots:rig.slots};
}
const letters = [...'ابجحخدذرزسشصضطظعغفقكلمنهو'];
const deck = {
    huroof: letters.map((letter, i) => ({q:'سؤال '+i,a:letter+'اختبار'})),
    career: [{clues:['نادي أول','نادي ثانٍ'],answers:['لاعب']},{clues:['نادي آخر'],answers:['آخر']}],
    whoami: [{clues:['وصف أول','وصف ثانٍ'],answers:['شخص']},{clues:['وصف آخر'],answers:['آخر']}],
    knowledge: [{q:'قائمة واحدة',answers:[['عنصر أول'],['عنصر ثانٍ']]}],
};
async function gamePage(game, disk, local, initial, surrender = false) {
    const rendered = [], handlers = new Map();
    const socket = {
        id:'human', sendBuffer:[], disconnect(){}, onAny(){},
        on(name, fn) { handlers.set(name, [...this.listeners(name),fn]); },
        listeners(name) { return handlers.get(name) || []; },
    };
    socket.on('practice_ready', start => start());
    for (const event of ['board_init','new_question','reveal_state','round_start']) {
        socket.on(game+'_'+event, d => rendered.push({event, data:JSON.parse(JSON.stringify(d))}));
    }
    const url = new URL('https://localhost/games/'+game+'.html?solo=1&practice=1&difficulty=medium');
    const rig = init(['practice_slot.js','emergency_match.js','practice_recovery.js'], {disk,local,options:{
        window:{}, location:url, history:{replaceState(){}}, OFFLINE_DECK:deck, practiceRecall:()=>0,
        document:{body:{classList:{add(){}}},getElementById:()=>null,querySelector:()=>null},
    }});
    if (initial) await rig.slots.write(rig.slots.keyFor(game,'medium'),JSON.stringify(initial));
    rig.context.window.attachPracticeRecovery(socket,game);
    const [,timer] = [...rig.timers].find(([,t])=>t.delay===0);
    await timer.fn();
    if(surrender)socket.emit(game+'_surrender');
    // Let the native bridge acknowledge all checkpoint transitions.
    await new Promise(setImmediate);
    return rendered;
}
function checkpoint(game) {
    const common = {round:2, points:[2,1], seen:[0], phase:'play', color:'green', step:1, used:[], strikes:[0,0], turn:0};
    return game==='huroof'
        ? {...common, selected:7, cells:letters.map((_,i)=>({q:i,owner:i===2?0:null}))}
        : {...common,index:0};
}
for (const game of Object.keys(deck)) {
    test(game+' restores matching active snapshot after same-process Back and cold Android start', async () => {
        const disk=new Map(), warm=storage();
        const original=await gamePage(game,disk,warm,checkpoint(game));
        assert.ok(original.length,'actual question or board was rendered');
        for (const webview of [warm,storage()]) {
            const {dialogs}=await picker(game,disk,webview,true);
            assert.equal(dialogs.length,1);
            const resumed=await gamePage(game,disk,webview);
            assert.deepEqual(resumed,original,'restore original question, clue count or board');
        }
    });
}
test('discard survives process death even if WebView returns an old checkpoint and legacy copy', async () => {
    const key='pr.match.local.2.career.medium', old=JSON.stringify(checkpoint('career'));
    const disk=new Map([[key,old],['pr.match.local.2.career.hard',old]]);
    const fresh=await picker('career',disk,storage(),false);
    assert.equal(fresh.dialogs.length,1);
    assert.equal(disk.get(key),'');
    assert.ok(disk.get('pr.match.local.2.career.hard'));
    const stale = storage(new Map([[key,old],['pr.practice.v1.career',JSON.stringify({level:'medium',done:false})]]));
    assert.equal((await picker('career',disk,stale,true)).dialogs.length,0);
    const normal=await gamePage('career',disk,stale);
    assert.equal(normal[0].data.playerIndex,1);
});
test('browser fallback still reads and writes localStorage', async () => {
    const rig=init(['practice_slot.js'],{options:{window:{Capacitor:undefined}}});
    assert.equal(rig.slots.usesNative(),false);
    await rig.slots.write('web-only','{ "phase":"play" }');
    assert.match(await rig.slots.hydrate('web-only'),/play/);
});
test('a late native read cannot overwrite a newer mutation', async () => {
    const key='pr.match.local.2.career.medium', disk=new Map([[key,'old']]);
    const rig=init(['practice_slot.js'],{disk});
    let delayed;
    rig.context.window.Capacitor.Plugins.PracticeStorage.loadSlot=()=>new Promise(resolve=>{delayed=resolve;});
    const read=rig.slots.hydrate(key);
    while(!delayed)await Promise.resolve();
    await rig.slots.write(key,'new');
    delayed({exists:true,value:'old'});
    assert.equal(await read,'new');
});

test('actual game events persist a new slot and retire it on ordinary surrender', async () => {
    const key='pr.match.local.2.whoami.medium', disk=new Map();
    const original=await gamePage('whoami',disk,storage());
    assert.ok(original.length);
    assert.equal(JSON.parse(disk.get(key)).phase,'play');
    await gamePage('whoami',disk,storage(),null,true);
    assert.equal(disk.get(key),'');
    assert.equal((await picker('whoami',disk,storage(),true)).dialogs.length,0);
});
