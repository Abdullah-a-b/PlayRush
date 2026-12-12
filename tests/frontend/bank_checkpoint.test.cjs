const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const source = name => fs.readFileSync(path.join(__dirname,'../../FrontEnd/js',name),'utf8');
function game(store = new Map(), options = {}) {
    const changes = new Map(), listeners = new Map(), events = [];
    let now = options.now ?? 1000, id=0, hidden=false;
    const clock = new Map();
    const socket = {listeners: name=>[
        data=>events.push([name,JSON.parse(JSON.stringify(data))]),
        ...(name==='connect'?[()=>socket.emit('join_room',{player_name:'QA'})]:[]),
        ...(name==='bank_round_start'?[()=>socket.emit('bank_practice_ready')]:[]),
    ]};
    const window = {addEventListener: (k,v)=>listeners.set(k,v)};
    const card = () => ({q:'ماذا؟',a:'صحيح',cat:'عام',accepted:[]});
    const localStorage={
        getItem:k=>store.get(k) ?? null,
        setItem:(k,v)=>store.set(k,v),
        removeItem:k=>store.delete(k),
    };
    const ctx=vm.createContext({socket,window,localStorage,Date:{now:()=>now},
        document:{get hidden(){return hidden;},addEventListener:(k,v)=>changes.set(k,v)},
        BANK_PRACTICE:{helps:[],questions:{easy:[card()],medium:[card()],hard:[card()]}},
        BANK_RISK:{},practiceRecall:()=>0,
        setTimeout:(fn,ms)=>{clock.set(++id,{fn,at:now+ms});return id;},
        clearTimeout:i=>clock.delete(i),queueMicrotask:fn=>fn(),
    });
    const execute = code=>vm.runInContext(code,ctx);
    if (options.random !== undefined) execute('Math.random = () => ' + options.random);
    execute(source('practice_slot.js'));
    execute(source('bank_practice.js'));
    const level=options.level||'medium';
    const key=window.PlayRushPracticeSlot.keyFor('bank',level);
    execute(`attachBankPractice(socket,${JSON.stringify(level)})`);
    return {
        socket,key,store,events,slots:window.PlayRushPracticeSlot,
        latest:name=>events.filter(([event])=>event===name).at(-1)?.[1],
        advance(ms) {
            const target=now+ms;
            for(let i=0;i<4000;i++){
                const next=[...clock].sort((a,b)=>a[1].at-b[1].at)[0];
                if(!next || next[1].at>target){now=target;return;}
                clock.delete(next[0]);now=next[1].at;next[1].fn();
            }
            assert.fail('timer loop');
        },
        hide(){hidden=true;changes.get('visibilitychange')?.();},
    };
}

test('local Bank restores the exact question, draft and remaining answer time after process restart',()=>{
    const first=game();
    first.advance(3400);
    first.socket.emit('bank_answer_start');
    first.advance(2300);
    first.socket.emit('bank_practice_draft',{value:'صحي'});
    first.hide();
    const again=game(first.store,{now:900000});
    again.advance(1);
    const restore=again.latest('bank_practice_restored');
    assert.equal(restore.phase,'writing');
    assert.equal(restore.question.text,'ماذا؟');
    assert.equal(restore.draft,'صحي');
    assert.equal(restore.answerWindow,6);
    assert.ok(restore.remaining>58 && restore.remaining<=60);
    again.socket.emit('bank_submit_answer',{answer:'صحيح'});
    assert.equal(again.latest('bank_answer_result').correct,true);
    again.advance(9000);
    assert.equal(again.events.filter(([name])=>name==='bank_answer_result').length,1);
});

test('Bank keeps points and used assists through restart, then removes checkpoint permanently on surrender',()=>{
    const first=game();
    first.advance(3500);
    first.socket.emit('bank_use_help',{helpId:'b_time_plus'});
    first.socket.emit('bank_answer_start');
    first.socket.emit('bank_submit_answer',{answer:'صحيح'});
    first.advance(1200);
    first.socket.emit('bank_bank');
    first.advance(630);
    first.hide();
    const again=game(first.store,{now:99000});
    again.advance(1);
    const restore=again.latest('bank_practice_restored');
    assert.equal(restore.safe['local-player'],1);
    assert.equal(restore.temp,0);
    assert.deepEqual(restore.used,['b_time_plus']);
    again.socket.emit('bank_use_help',{helpId:'b_time_plus'});
    assert.equal(again.latest('bank_help_result'),undefined);
    again.socket.emit('bank_surrender');
    assert.equal(again.store.has(again.key),false);
    assert.equal(again.events.filter(([name])=>name==='bank_match_over').length,1);
    const restart=game(again.store);
    restart.advance(3400);
    assert.equal(restart.latest('bank_practice_restored'),undefined);
    assert.equal(restart.latest('bank_round_start').round,1);
});

test('Bank practice save is isolated by account and difficulty; corrupt checkpoints reopen fresh',()=>{
    const first=game(new Map([['pr_last_player','PR-1']]));
    first.advance(3400);
    const differentLevel=game(first.store,{level:'expert'});
    differentLevel.advance(3400);
    assert.notEqual(first.key,differentLevel.key);
    assert.equal(differentLevel.latest('bank_practice_restored'),undefined);
    first.store.set('pr_last_player','PR-2');
    const differentAccount=game(first.store);
    differentAccount.advance(3400);
    assert.notEqual(first.key,differentAccount.key);
    assert.equal(differentAccount.latest('bank_practice_restored'),undefined);
    first.store.set(differentAccount.key,'{');
    const corrupt=game(first.store);
    corrupt.advance(3400);
    assert.equal(corrupt.latest('bank_round_start').round,1);
});

test('beginner checkpoints accept the full legitimate bot think time',()=>{
    const first=game(new Map(),{level:'beginner',random:0.99});
    first.advance(3301);
    first.hide();
    const state=JSON.parse(first.store.get(first.key));
    assert.ok(state.actions.find(([name])=>name==='bot:write')[1]>8000);
    const restart=game(first.store,{level:'beginner',now:900000});
    restart.advance(1);
    assert.equal(restart.latest('bank_practice_restored').phase,'question');
});
