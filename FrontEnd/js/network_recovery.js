// Use an explicit abort timer for WebViews that lack AbortSignal.timeout.
window.probePlayRushHealth = async function(timeout=5000) {
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),timeout);
    try {
        const response=await fetch(CONFIG.API_URL+'/health',{cache:'no-store',signal:controller.signal});
        return response.ok;
    }catch{
        return false;
    }finally{
        clearTimeout(timer);
    }
};

// A suspended WebView socket can disconnect while the phone still has internet.
window.watchNetworkLoss = function (onLoss, socket) {
    let pending=false, timer, generation=0, failures=0, wasBackground=false, stopped=false;
    function resume(){
        if(document.hidden || stopped) return;
        if(socket && !socket.connected && navigator.onLine) socket.connect();
        if(pending || !navigator.onLine || (socket && !socket.connected)){pending=true;schedule();}
    }
    function cancel() {
        pending=false;failures=0;
        generation++;
        clearTimeout(timer);
    }
    function schedule() {
        if (!pending || document.hidden) return;
        clearTimeout(timer);
        const ticket=++generation;
        timer=setTimeout(async () => {
            if (ticket!==generation || document.hidden) return;
            if (navigator.onLine && socket?.connected) return cancel();
            // HTTP readiness only proves recovery for pages without a game socket.
            // A disconnected socket must complete its own handshake.
            if (navigator.onLine && !socket && await window.probePlayRushHealth()) {
                if(ticket===generation)cancel();
                return;
            }
            if(ticket!==generation || document.hidden) return;
            if(++failures < 2){schedule();return;}
            cancel();stopped=onLoss() !== false;
        }, navigator.onLine ? 5500 : 1200);
    }
    function suspect() { if(!stopped && !pending){pending=true;schedule();} }
    for (const event of ['offline','pr-native-offline']) window.addEventListener(event,suspect);
    for (const event of ['online','pr-native-online']) window.addEventListener(event,resume);
    document.addEventListener('visibilitychange',()=>{
        generation++;clearTimeout(timer);
        if(document.hidden){wasBackground=true;failures=0;}
        else if(wasBackground){wasBackground=false;resume();}
    });
    window.addEventListener('pr-native-resume',resume);
    window.addEventListener('pageshow',event=>{if(event.persisted)resume();});
    socket?.on('disconnect',suspect);
    socket?.on('connect_error',suspect);
    socket?.on('connect',cancel);
    // Call after the page finishes loading if the backend must be checked on entry.
    return suspect;
};

window.openPlayRushSocket = function (url, options = {}) {
    const socket = io(url, {
        transports: ['polling', 'websocket'], upgrade: true, tryAllTransports: true, ...options,
    });
    // لا يكفي أن يبقى المقبس متصلًا إذا لم يؤكّد العامل عضوية الغرفة.
    // نعيد نفس طلب الانضمام فقط، دون إنشاء غرفة أو إعادة دخول الطابور.
    let join, retry=null, attempts=0, retrying=false;
    function clearJoin() {
        clearTimeout(retry); retry=null;
        join=null; attempts=0;
    }
    socket.onAnyOutgoing?.((event, data) => {
        if(event!=='join_room' || !data?.room_code || !data?.token || retrying)return;
        clearJoin();
        join={...data};
    });
    socket.on('match_connection_lost', data => {
        if(data?.retryJoin!==true || !join || join.room_code!==data?.roomCode || retry!==null || !socket.connected)return;
        if(attempts>=2){
            clearJoin();
            window.showToast?.('تعذر الانضمام للمباراة. جرّب إعادة الاتصال.');
            return;
        }
        const expected=join;
        retry=setTimeout(()=>{
            retry=null;
            if(join!==expected || !socket.connected)return;
            attempts++;
            retrying=true;
            try { socket.emit('join_room', expected); }
            finally { retrying=false; }
        },attempts===0?650:1600);
    });
    socket.on('room_joined',clearJoin);
    socket.on('match_unavailable',clearJoin);
    socket.on('disconnect',clearJoin);
    return socket;
};
