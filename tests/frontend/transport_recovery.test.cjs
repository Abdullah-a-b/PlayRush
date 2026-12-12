const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const assert=require('node:assert/strict');
const test=require('node:test');
const source=fs.readFileSync(path.join(__dirname,'../../FrontEnd/js/network_recovery.js'),'utf8');
function fixture() {
    const listeners=new Map(), timers=new Map(), emitted=[], messages=[];
    let id=0, outgoing;
    const socket={
        connected:true,
        io:{opts:{transports:['websocket','polling']}},
        on:(event,fn)=>listeners.set(event,fn),
        onAnyOutgoing:fn=>outgoing=fn,
        emit(event,payload){outgoing(event,payload);emitted.push({event,payload});},
    };
    const window={showToast:text=>messages.push(text)};
    vm.runInNewContext(source,{window,io:(url,opts)=>{ socket.io.opts=opts; return socket; },
        setTimeout:fn=>(timers.set(++id,fn),id),clearTimeout:id=>timers.delete(id)});
    window.openPlayRushSocket('local-test');
    return {socket,emitted,messages,run(){
        for(const [id,fn] of [...timers]){timers.delete(id);fn();}
    }, server(event,data){listeners.get(event)?.(data);}};
}
const payload={room_code:'ROOM-A',token:'qa-synthetic-only'};
const transient={roomCode:'ROOM-A',retryJoin:true};

test('opening keeps the published Polling-first upgrade path',()=>{
    const q=fixture();
    assert.deepEqual(Array.from(q.socket.io.opts.transports),['polling','websocket']);
    assert.equal(q.socket.io.opts.upgrade,true);
    assert.equal(q.socket.io.opts.tryAllTransports,true);
});
test('temporary room admission failure retries the same join at most twice',()=>{
    const q=fixture();
    q.socket.emit('join_room',payload);
    q.server('match_connection_lost',{roomCode:'ROOM-A'}); q.run();
    q.server('match_connection_lost',{...transient,roomCode:'OLD'}); q.run();
    assert.equal(q.emitted.length,1);
    q.server('match_connection_lost',transient);
    q.server('match_connection_lost',transient);
    q.run();
    q.server('match_connection_lost',transient); q.run();
    q.server('match_connection_lost',transient); q.run();
    assert.equal(q.emitted.length,3);
    assert.ok(q.emitted.every(x=>x.event==='join_room'&&x.payload.room_code===payload.room_code&&x.payload.token===payload.token));
    assert.equal(q.messages.length,1);
});
test('room join acknowledgement or new room cancels pending retry',()=>{
    for(const replacing of [false,true]){
        const q=fixture();
        q.socket.emit('join_room',payload);
        q.server('match_connection_lost',transient);
        if(replacing)q.socket.emit('join_room',{...payload,room_code:'ROOM-B'});
        else q.server('room_joined',{});
        q.run();
        assert.equal(q.emitted.length,replacing?2:1);
    }
});
