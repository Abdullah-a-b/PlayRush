/* مباراة البنك الفردية تستخدم أحداث واجهة البنك نفسها. */
function attachBankPractice(socket, difficulty) {
    const human = 'local-player', bot = 'local-bank-bot';
    const profiles = {
        beginner: { knowledge: [.57,.30,.12], think: 5.5 },
        medium:   { knowledge: [.72,.48,.24], think: 4.6 },
        hard:     { knowledge: [.84,.66,.40], think: 3.8 },
        expert:   { knowledge: [.93,.80,.58], think: 3.2 }
    };
    difficulty = Object.hasOwn(profiles, difficulty) ? difficulty : 'medium';
    const profile = profiles[difficulty];
    const slots = globalThis.window?.PlayRushPracticeSlot;
    const key = slots?.keyFor('bank', difficulty);
    const actionKeys = ['new', 'human:next', 'human:feedback', 'human:answer', 'bot:next',
        'bot:feedback', 'bot:write', 'bot:answer', 'bot:bank'];
    const phases = ['ready','question','writing','feedback','decision','between','done'];
    const safe = { [human]: 0, [bot]: 0 };
    const usedAids = new Set(), timers = new Map(), seen = new Set();
    let round = 0, starting = false, finished = false, players, draft = '';
    let nextCheckpoint, lastSaved;
    const send = (name, data={}) => socket.listeners(name).slice().forEach(fn => fn(data));
    const notify = (name, data) => send('bank_'+name, data);
    const cancel = key => {
        const timer=timers.get(key);
        if(timer)clearTimeout(timer.id);
        timers.delete(key);
    };
    function schedule(action, delay) {
        cancel(action);
        const id=setTimeout(() => {
            timers.delete(action);
            if(!finished){ dispatch(action); save(); }
        }, delay);
        timers.set(action,{id,at:Date.now()+delay});
    }
    const side = id => id===human?'human':'bot';
    function dispatch(action) {
        if(action==='new')return newRound();
        const [who,op]=action.split(':');
        const id=who==='human'?human:bot, p=players?.[id];
        if(!p || p.phase==='done')return;
        if(op==='next')question(id);
        else if(op==='feedback')afterFeedback(id);
        else if(op==='write')write(id);
        else if(op==='answer')judge(id,id===bot && Math.random()<practiceRecall('bank',difficulty,profile.knowledge[p.tier]),id===human);
        else if(op==='bank')bank(id);
    }
    const decks = () => Object.values(BANK_PRACTICE.questions).flat();
    function save() {
        if(!slots || finished || !round || !players)return;
        const snapshot = {
            version:1, phase:'bank', round, safe, draft, used:[...usedAids],
            seen:[...seen].map(q=>q.q),
            players:[human,bot].map(id=>{
                const {card,end,paused,...rest}=players[id];
                return {...rest, time:players[id].phase==='ready'?60:remaining(players[id]), card:card?.q ?? null};
            }),
            actions:[...timers].map(([name,timer])=>[name,Math.max(0,timer.at-Date.now())]),
        };
        const serialized=JSON.stringify(snapshot);
        if(lastSaved!==serialized){lastSaved=serialized;slots.write(key,serialized);}
    }
    function readSaved() {
        try {
            const st=JSON.parse(slots?.read(key));
            const cards=new Map(decks().map(q=>[q.q,q]));
            if(st?.version!==1 || st.phase!=='bank' || !Number.isInteger(st.round) || st.round<1 || st.round>4
                || ![human,bot].every(id=>Number.isFinite(st.safe?.[id]) && st.safe[id]>=0)
                || !Array.isArray(st.players) || st.players.length!==2
                || !st.players.every(p=>p && phases.includes(p.phase) && Number.isFinite(p.time) && p.time>=0 && p.time<=75
                    && [p.temp,p.tierStart,p.bonus].every(Number.isFinite)
                    && (['ready','done'].includes(p.phase) || (cards.has(p.card) && [0,1,2].includes(p.tier))))
                || !Array.isArray(st.actions) || st.actions.length>actionKeys.length
                || !st.actions.every(a=>Array.isArray(a) && actionKeys.includes(a[0]) && Number.isFinite(a[1]) && a[1]>=0 && a[1]<=(a[0]==='bot:write' ? (profile.think+3)*1000 : 8000)))return null;
            return {st,cards};
        } catch {return null;}
    }
    function restore({st,cards}) {
        round=st.round;safe[human]=st.safe[human];safe[bot]=st.safe[bot];
        draft=typeof st.draft==='string'?st.draft.slice(0,160):'';
        if(Array.isArray(st.used))st.used.forEach(id=>usedAids.add(id));
        if(Array.isArray(st.seen))st.seen.forEach(q=>{if(cards.has(q))seen.add(cards.get(q));});
        const now=Date.now();
        players=Object.fromEntries([human,bot].map((id,i)=>{
            const {time,card,...p}=st.players[i];
            return [id,{...p,card:cards.get(card),end:now+time*1000,paused:p.phase==='writing'?now:0}];
        }));
        for(const [action,delay] of st.actions)schedule(action,delay);
        for(const id of [human,bot])if(!['ready','done'].includes(players[id].phase))watch(id,players[id]);
        const p=players[human];
        if(p.phase==='ready'){
            notify('round_start',{round,totalRounds:4,turnSeconds:60,safe});
        }else{
            notify('practice_restored',{round,safe,temp:p.temp,phase:p.phase,remaining:remaining(p),used:[...usedAids],
                question:p.card?{category:p.card.cat,text:p.card.q}:null,draft,
                answerWindow:Math.max(1,Math.ceil((timers.get('human:answer')?.at-Date.now())/1000)||1)});
        }
    }
    const capture = () => save();
    globalThis.window?.addEventListener?.('pagehide',capture);
    globalThis.window?.addEventListener?.('pr-native-pause',capture);
    globalThis.document?.addEventListener?.('visibilitychange',() => {
        if(document.hidden)capture();
    });
    const activity = (type, amount) => notify('opp_activity', {type,amount});
    const remaining = p => Math.max(0,(p.end-(p.paused || Date.now()))/1000);
    function endMatch(winner) {
        finished=true;
        timers.forEach(timer=>clearTimeout(timer.id));
        timers.clear();
        if(slots)slots.write(key,null);
        notify('match_over',{safe,winner});
    }
    function newRound() {
        round++; draft='';
        players = {};
        for (const id of [human,bot]) players[id]={temp:0,phase:'ready',tierStart:60,paused:0,bonus:0};
        notify('round_start',{round,totalRounds:4,turnSeconds:60,safe});
    }
    function done(id) {
        const p=players[id];
        if (p.phase==='done') return;
        const amount=p.temp;
        for(const key of [...timers.keys()])if(key.startsWith(side(id)+':'))cancel(key);
        if(id===human)draft='';
        safe[id]+=amount; p.temp=0; p.phase='done';
        if(id===human) notify('player_done',{safe,autoBanked:amount});
        else activity('done');
        notify('safe_update',{safe});
        if(Object.values(players).every(v=>v.phase==='done')){
            if(round===4) endMatch(safe[human]===safe[bot]?null:safe[human]>safe[bot]?human:bot);
            else schedule('new',1500);
        }
    }
    function watch(id,p) {
        if(finished || players[id]!==p || p.phase==='done')return;
        if(remaining(p)<=0){done(id);save();}
        else setTimeout(()=>watch(id,p),250);
    }
    function question(id) {
        const p=players[id];
        if(p.phase==='done'||!remaining(p))return;
        const tier=Math.min(2,Math.max(0,Math.floor((p.tierStart+p.bonus-remaining(p))/20)));
        const pool=BANK_PRACTICE.questions[['easy','medium','hard'][tier]];
        let choices=pool.filter(q=>!seen.has(q));
        if(id===human && !choices.length){pool.forEach(q=>seen.delete(q));choices=pool;}
        const key='pr.bank.recent.'+(globalThis.localStorage?.getItem('pr_last_player')||'guest')+'.'+tier;
        let history=[];
        if(id===human){
            try{history=JSON.parse(localStorage.getItem(key)||'[]');}catch{}
            const fresh=choices.filter(q=>!history.includes(q.q));
            choices=fresh.length ? fresh : [choices.reduce((a,b)=>history.indexOf(a.q)<history.indexOf(b.q)?a:b)];
        } else choices=pool;
        const card=choices[Math.floor(Math.random()*choices.length)];
        if(id===human){
            seen.add(card);
            try{localStorage.setItem(key,JSON.stringify([...history.filter(q=>q!==card.q),card.q].slice(-pool.length)));}catch{}
        } p.card=card;p.tier=tier;p.phase='question';
        if(id===human)notify('question',{category:card.cat,text:card.q,remaining:remaining(p)});
        else schedule('bot:write',(profile.think+Math.random()*3)*1000);
    }
    function write(id) {
        const p=players[id];
        if(p.phase!=='question'||!remaining(p))return;
        p.phase='writing';p.paused=Date.now();
        if(id===human){
            draft='';
            notify('answering',{answerWindow:8});
            schedule('human:answer',8000);
        }else{
            activity('answering');
            schedule('bot:answer',(1.3+Math.random()*2.5)*1000);
        }
    }
    function bank(id) {
        const p=players[id];
        if(p.phase!=='decision'||!remaining(p))return;
        const amount=p.temp;
        safe[id]+=amount;p.temp=0;p.tierStart=remaining(p)-p.bonus;p.phase='between';
        if(id===human)notify('banked',{amount,safe,remaining:remaining(p)});
        else activity('banked',amount);
        notify('safe_update',{safe});
        cancel(side(id)+':bank');
        schedule(side(id)+':next',600);
    }
    function judge(id,correct,timedOut) {
        const p=players[id];
        if(p.phase!=='writing')return;
        cancel(side(id)+':answer');
        if(id===human)draft='';
        p.end+=Date.now()-p.paused;p.paused=0;
        const points=p.tier+1,lost=p.temp,card=p.card;
        p.temp=correct?p.temp+points:0;
        if(!correct)p.tierStart=remaining(p)-p.bonus;
        p.phase='feedback';p.correct=correct;
        if(id===human)notify('answer_result',{correct,timedOut,points,lost:correct?0:lost,temp:p.temp,safe,correctAnswer:card.a,remaining:remaining(p)});
        else activity(correct?'correct':'wrong');
        schedule(side(id)+':feedback',1200);
    }
    function afterFeedback(id) {
            const p=players[id];
            if(p.phase!=='feedback')return;
            if(!p.correct)return question(id);
            p.phase='decision';
            if(id===human)notify('decision',{temp:p.temp,remaining:remaining(p)});
            else {
                const behind=safe[human]-safe[bot];
                const gapBin=behind>2?2:behind< -1?0:1;
                const timeBin=remaining(p)<13?0:remaining(p)<30?1:2;
                const row=(gapBin*3+timeBin)*3+p.tier;
                const riskModel=BANK_RISK[difficulty] || BANK_RISK.medium;
                const preferredBalance=({beginner:2,medium:3,hard:4,expert:5}[difficulty] || 3)
                    +(behind>3?2:0)-(remaining(p)<12?1:0);
                const baseline=p.temp>=preferredBalance?.8:.18;
                const bankChance=.65*baseline+.35*riskModel[row][Math.min(8,p.temp)-1];
                if(Math.random()<bankChance)schedule('bot:bank',800+Math.random()*1000);
            }
            schedule(side(id)+':next',5000);
    }
    function normalize(s){
        return String(s).trim().toLowerCase().replace(/[٠-٩]/g,c=>'٠١٢٣٤٥٦٧٨٩'.indexOf(c))
            .replace(/[أإآ]/g,'ا').replace(/ى/g,'ي').replace(/ة/g,'ه').replace(/[\sـ\u064b-\u065f]/g,'');
    }
    socket.id=human;
    socket.emit=(name,data={})=>{
        if(finished)return socket;
        const p=players?.[human];
        if(name==='join_room' && !starting){
            starting=true;
            const people=[{sid:human,name:data.player_name,stats:{name:data.player_name,avatar:data.avatar}},
                {sid:bot,name:'الكمبيوتر',stats:{name:'الكمبيوتر',avatar:'avatar_2.svg'}}];
            const saved=readSaved();
            send('room_joined',{players:people,restored:!!saved});
            if(saved)restore(saved);
            else schedule('new',3300);
        }else if(name==='get_help_loadout'){
            queueMicrotask(()=>send('help_loadout_data',{game:'bank',catalog:BANK_PRACTICE.helps,
                loadout:BANK_PRACTICE.helps.map(h=>h.id),inventory:Object.fromEntries(BANK_PRACTICE.helps.map(h=>[h.id,1]))}));
        }else if(name==='bank_surrender')endMatch(bot);
        else if(p && name==='bank_practice_ready' && p.phase==='ready'){
            for(const id of [human,bot]){players[id].end=Date.now()+60000;question(id);watch(id,players[id]);}
        }else if(p?.phase==='writing' && name==='bank_practice_draft'){
            draft=String(data.value || '').slice(0,160);
            clearTimeout(nextCheckpoint);
            nextCheckpoint=setTimeout(save,180);
            return socket;
        }else if(p && name==='bank_answer_start')write(human);
        else if(p?.phase==='writing' && name==='bank_submit_answer'){
            judge(human,[p.card.a,...p.card.accepted].some(a=>normalize(a)===normalize(data.answer)),false);
        }else if(p && name==='bank_bank')bank(human);
        else if(p && name==='bank_use_help' && p.phase!=='ready' && p.phase!=='done' && !usedAids.has(data.helpId)){
            const id=data.helpId;
            let info;
            if(id==='b_time_plus'){p.end+=10000;p.bonus+=10;info='أضيفت عشر ثوانٍ';}
            else if(p.phase==='question' && id==='b_first_letter')info='الحرف الأول: '+p.card.a[0];
            else if(p.phase==='question' && id==='b_skip'){question(human);info='تم تغيير السؤال';}
            else return socket;
            usedAids.add(id);notify('help_result',{ok:true,helpId:id,info,remaining:p.paused?undefined:remaining(p)});
        }
        save();
        return socket;
    };
    const connect=()=>setTimeout(()=>send('connect'),0);
    if(slots?.usesNative())slots.hydrate(key).then(connect,connect);
    else connect();
}
