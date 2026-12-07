'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const games = ['huroof', 'bank', 'career', 'whoami', 'knowledge'];
const levels = ['beginner', 'medium', 'hard', 'expert'];
const programs = Object.fromEntries(['offline_deck.js', 'solo_recall.js', 'emergency_match.js',
    'bank_practice_data.js', 'bank_practice.js'].map(name => [
    name, new vm.Script(fs.readFileSync(path.resolve(__dirname, '../../FrontEnd/js', name), 'utf8'), { filename: name }),
]));

function simulate(game, level, seed) {
    let now=0, sequence=0, firstAction=null, firstCorrect=null, opened=false, knowledgeAnswer;
    let localFinishes=0;
    const timers=new Map(), microtasks=[], listeners=new Map(), store=new Map();
    const random=Object.create(Math);
    random.random=()=>{
        seed=(Math.imul(seed,1664525)+1013904223)>>>0;
        return seed/4294967296;
    };
    const socket={
        emit() { throw new Error('Practice attempted to emit over the original socket'); },
        id:'qa-person',
        listeners: event=>listeners.get(event)||[],
    };
    const on=(event,fn)=>listeners.set(event,[...(listeners.get(event)||[]),fn]);
    on(game+'_match_over',()=>{localFinishes++;});
    const window={};
    const ctx=vm.createContext({
        window, Math:random, Date:{now:()=>now}, queueMicrotask:fn=>microtasks.push(fn),
        setTimeout:(fn,delay)=>{const id=++sequence; timers.set(id,{fn,deadline:now+delay});return id;},
        clearTimeout:id=>timers.delete(id),
        localStorage:{getItem:k=>store.get(k),setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)},
        sessionStorage:{getItem:()=>null},
        document:{body:{classList:{add(){}}},getElementById:()=>null, querySelector:()=>null},
        socket, level,
    });
    programs['solo_recall.js'].runInContext(ctx);
    if(game==='bank'){
        programs['bank_practice_data.js'].runInContext(ctx);
        programs['bank_practice.js'].runInContext(ctx);
        on('bank_round_start',()=>socket.emit('bank_practice_ready'));
        on('bank_question',()=>{opened=true;});
        on('bank_opp_activity',e=>{
            if(e.type==='answering' && firstAction===null)firstAction=now;
            if(e.type==='correct' && firstCorrect===null)firstCorrect=now;
        });
        vm.runInContext('attachBankPractice(socket,level)',ctx);
        socket.emit('join_room',{player_name:'QA'});
    }else{
        programs['offline_deck.js'].runInContext(ctx);
        programs['emergency_match.js'].runInContext(ctx);
        on('practice_ready',fn=>fn());
        on(game+'_new_question',()=>{opened=true;});
        on(game+'_reveal_state',()=>{opened=true;});
        on('knowledge_round_start',d=>{
            opened=true;
            knowledgeAnswer=vm.runInContext('OFFLINE_DECK.knowledge',ctx).find(row=>row.q===d.q)?.answers[0][0];
        });
        on('knowledge_your_turn',()=>{
            if(knowledgeAnswer){socket.emit('knowledge_submit_answer',{answer:knowledgeAnswer});knowledgeAnswer=null;}
        });
        on('knowledge_turn',d=>{
            if(d.sid==='practice-cpu' && firstAction===null)firstAction=now;
        });
        on(game+'_buzzed',d=>{
            if(d.sid==='practice-cpu' && firstAction===null)firstAction=now;
        });
        on(game+'_answer_result',d=>{
            if(firstAction!==null && d.correct && firstCorrect===null)firstCorrect=now;
        });
        on('knowledge_correct',d=>{if(d.sid==='practice-cpu' && firstCorrect===null)firstCorrect=now;});
        window.startEmergencyMatch(socket,game,{game,level,round:1,points:[0,0]},false);
    }
    for(let i=0;i<500 && firstCorrect===null;i++){
        while(microtasks.length)microtasks.shift()();
        const next=[...timers].sort((a,b)=>a[1].deadline-b[1].deadline)[0];
        if(!next || next[1].deadline>30000)break;
        const [id, t]=next;timers.delete(id);now=t.deadline;t.fn();
    }
    assert.ok(opened, game+'/'+level+' failed to present initial content');
    socket.emit(game+'_surrender');
    while(microtasks.length)microtasks.shift()();
    assert.equal(localFinishes,1,game+'/'+level+' should only display its local result');
    return {firstAction,firstCorrect};
}

for(const game of games)test('offline bot profiles open and react across four levels: '+game, t=>{
    const stats=levels.map(level=>{
        const samples=Array.from({length:48},(_,i)=>simulate(game,level,Math.imul(i+7,0x9e3779b9)>>>0));
        const acted=samples.filter(s=>s.firstAction!==null).length;
        const correct=samples.filter(s=>s.firstCorrect!==null).length;
        const delays=samples.filter(s=>s.firstCorrect!==null).map(s=>s.firstCorrect).sort((a,b)=>a-b);
        return {level,opened:samples.length,acted,correct,medianFirstCorrectMs:delays.length?Math.round(delays[Math.floor(delays.length/2)]):null};
    });
    t.diagnostic(JSON.stringify(stats));
    assert.ok(stats.every(s=>s.acted>0 && s.correct>0), 'all levels should sometimes get a correct answer');
    assert.ok(stats[3].correct>=stats[0].correct, 'expert should not fall behind beginner over the same fixed sample');
});
