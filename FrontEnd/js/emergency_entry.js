/* مدخل الطوارئ يسبق التحقق الشبكي ويعرض ساحة الألعاب المعتادة. */
(() => {
    const params=new URLSearchParams(location.search);
    const entry=document.currentScript.hasAttribute('data-entry');
    const practice=params.get('practice')==='1';
    const outage=params.get('outage')==='1';
    const auth=document.currentScript.hasAttribute('data-auth');
    const enterPractice=()=>location.replace('categories.html?practice=1&outage=1');
    if(!practice && !navigator.onLine){enterPractice();return;}
    if(!practice && (entry || auth)){
        const probe=window.watchNetworkLoss(enterPractice);
        // A phone can be on Wi-Fi with no route to PlayRush. navigator.onLine alone
        // cannot distinguish that from a reachable backend.
        if(window.Capacitor?.isNativePlatform?.()
            && (auth || (!localStorage.getItem('token') && !sessionStorage.getItem('token')))){
            document.addEventListener('DOMContentLoaded',probe,{once:true});
        }
    }
    if(auth)return;
    if(entry){
        if(practice)location.replace('categories.html?practice=1'+(outage?'&outage=1':''));
        return;
    }
    if(!practice){
        // A healthy HTTP endpoint cannot establish that Socket.IO is available.
        // Keep this fallback in practice until the player explicitly retries.
        window.watchPracticeLobbySocket=socket=>window.watchNetworkLoss(
            ()=>location.replace('categories.html?practice=1'),socket);
        return;
    }
    window.PRPracticeLobby=true;
    document.addEventListener('DOMContentLoaded',()=>{
        document.documentElement.classList.remove('pr-app-resuming','pr-resume-recovery');
        const container=document.getElementById('mainLobbyContainer');
        container.inert=false;container.style.visibility='visible';
        document.getElementById('appResume').hidden=true;
        const headings=container.querySelectorAll('h1');
        for(const heading of headings)heading.textContent='ساحة التدريب دون اتصال';
        const presence=document.querySelector('#globalPlayersList p');
        if(presence)presence.textContent='تظهر قائمة اللاعبين عند عودة الاتصال.';
        const avatar=document.querySelector('.player-profile img, #playerAvatar');
        if(avatar && !avatar.getAttribute('src'))avatar.src='assets/avatars/avatar_1.svg';
        const name=document.getElementById('playerName');
        if(name)name.textContent=sessionStorage.getItem('playerName')||'لاعب';
        let keepPractice=!outage, leaving=false, inFlight=false;
        window.addEventListener('pagehide',()=>{leaving=true;});
        window.addEventListener('pageshow',event=>{if(event.persisted)leaving=false;});
        for(const card of document.querySelectorAll('.game-card')){
            const button=card.querySelector('[data-solo]');
            card.addEventListener('click',e=>{
                e.preventDefault();e.stopImmediatePropagation();
                if(button){
                    keepPractice=true;
                    window.openSoloLevelPicker(button.dataset.solo);
                }
                else window.showToast?.('هذه اللعبة تحتاج اتصالاً بالإنترنت');
            },true);
        }
        const retry=document.createElement('button');
        retry.type='button';
        retry.style.cssText='min-height:44px;margin:8px 0;padding:8px 16px;border:1px solid #759bc6;'
            +'border-radius:12px;background:#22374c;color:#f4f7fb;font:inherit;cursor:pointer';
        retry.textContent='العودة إلى اللعب عبر الإنترنت';
        container.querySelector('.games-grid')?.insertAdjacentElement('beforebegin',retry);
        let requested=false;
        async function reconnect(manual=false){
            if(leaving || document.hidden || (!manual && (keepPractice || !navigator.onLine)))return;
            if(manual)requested=true;
            if(inFlight)return;
            inFlight=true;
            retry.disabled=true;
            try {
                const healthy=await window.probePlayRushHealth(4000);
                if(leaving || document.hidden || (keepPractice && !requested))return;
                if(healthy){
                    leaving=true;
                    location.replace('index.html');
                }else if(requested)window.showToast?.('الاتصال غير متاح الآن. يمكنك مواصلة التدريب.');
            }catch{
                if(requested && !leaving && !document.hidden)window.showToast?.('الاتصال غير متاح الآن. يمكنك مواصلة التدريب.');
            }finally{
                requested=false;
                inFlight=false;
                retry.disabled=false;
            }
        }
        retry.addEventListener('click',()=>reconnect(true));
        for(const event of ['online','pr-native-online','pr-native-resume'])window.addEventListener(event,()=>reconnect());
        document.addEventListener('visibilitychange',()=>reconnect());

    });
})();
