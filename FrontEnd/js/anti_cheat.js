// Only the server decides whether an account is banned. Browser layout,
// keyboard shortcuts and focus are not evidence about fair play.
(function () {
    'use strict';

    function token() {
        try {
            return sessionStorage.getItem('token') || localStorage.getItem('token') || '';
        } catch (_) {
            return '';
        }
    }

    async function checkAccountStatus() {
        try {
            localStorage.removeItem('cb');
            localStorage.removeItem('cv');
            localStorage.removeItem('cv_kbfix');
        } catch (_) {}

        const currentToken = token();
        const params = new URLSearchParams(window.location.search);
        if (!currentToken || navigator.onLine === false ||
            params.get('solo') === '1' || params.get('offline') === '1') return;
        const api = (typeof API_URL !== 'undefined' && API_URL) || window.API_URL ||
            (typeof CONFIG !== 'undefined' && CONFIG.API_URL);
        if (!api) return;
        try {
            const response = await fetch(api + '/auth/ban-status', {
                headers: { Authorization: 'Bearer ' + currentToken },
                cache: 'no-store',
            });
            if (!response.ok) return;
            const status = await response.json();
            // A stale request must not change the session for a different user.
            if (status.banned !== true || token() !== currentToken) return;
            try {
                if (localStorage.getItem('token') === currentToken) localStorage.removeItem('token');
                sessionStorage.setItem('banReason', 'حسابك مقيّد. تواصل مع الدعم للمراجعة.');
            } catch (_) {}
            const inGame = window.location.pathname.includes('/games/');
            window.location.replace(inGame ? '../banned.html' : 'banned.html');
        } catch (_) {
            // Network failure is never a ban. Online actions are checked by the server.
        }
    }

    // هذا ردع في المتصفح، وليس إثباتًا على فتح الأدوات أو على الغش.
    function shortcutKind(event) {
        const physicalKey = /^Key[A-Z]$/.test(event.code || '') ? event.code.slice(3) : '';
        const key = (physicalKey || event.key || '').toLowerCase();
        const ctrl = event.ctrlKey && !event.metaKey && !event.altKey;
        const mac = event.metaKey && event.altKey && !event.ctrlKey;
        if (key === 'f12' && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey)
            return 'developer';
        if (ctrl && event.shiftKey && ['i', 'j', 'c', 'k'].includes(key))
            return 'developer';
        if (mac && ['i', 'j', 'c', 'u'].includes(key))
            return key === 'u' ? 'view_source' : 'developer';
        if (ctrl && !event.shiftKey && key === 'u') return 'view_source';
        if (!event.altKey && !event.shiftKey && (event.ctrlKey !== event.metaKey))
            return key === 's' ? 'save' : key === 'o' ? 'open' : key === 'p' ? 'print' : null;
        return null;
    }

    function installShortcutGuard() {
        const page = new URLSearchParams(window.location.search);
        const game = /\/games\/(huroof|bank|career|knowledge|whoami)(?:\.html)?$/.exec(window.location.pathname)?.[1];
        if (page.get('solo') === '1' || page.get('offline') === '1' || page.get('practice') === '1'
            || !window.addEventListener) return;

        const lastReport = new Map();
        function sendShortcutSignal(kind, currentToken) {
            const now = Date.now();
            if (lastReport.has(kind) && now - lastReport.get(kind) < 5000) return;
            const api = (typeof API_URL !== 'undefined' && API_URL) || window.API_URL ||
                (typeof CONFIG !== 'undefined' && CONFIG.API_URL);
            if (!api) return;
            lastReport.set(kind, now);
            const body = new FormData();
            body.set('reason', 'shortcut:' + kind + ':' + game);
            void fetch(api + '/auth/anticheat-report', {
                method:'POST', headers:{Authorization:'Bearer ' + currentToken},
                body, keepalive:true,
            }).catch(() => {}); // الإبلاغ لا يوقف المباراة عند فشل الشبكة.
        }

        function showShortcutNotice(kind, blocked) {
            const label = {save:'حفظ الصفحة', open:'فتح ملف', print:'طباعة الصفحة',
                view_source:'عرض مصدر الصفحة', developer:'أدوات المطوّر'}[kind];
            const message = blocked ? 'تم منع اختصار ' + label + ' في PlayRush.'
                : 'رُصد اختصار ' + label + '، لكن المتصفح لا يتيح حجبه.';
            if (typeof window.showToast === 'function') {
                window.showToast(message);
                return;
            }
            // بعض الصفحات لا تحمّل شريط التنبيهات المشترك.
            if (!window.document?.body) return;
            const doc = window.document;
            let banner = doc.getElementById('pr-fair-play-shortcut');
            if (!banner) {
                banner = doc.createElement('div');
                banner.id = 'pr-fair-play-shortcut';
                banner.setAttribute('role', 'status');
                banner.setAttribute('dir', 'rtl');
                banner.style.cssText = 'position:fixed;bottom:16px;left:50%;transform:translateX(-50%);max-width:min(90vw,32rem);padding:12px 16px;background:#211638;color:#fff;border:1px solid #e6ba55;border-radius:10px;z-index:100000;pointer-events:none;text-align:center';
                doc.body.appendChild(banner);
            }
            banner.textContent = message;
            clearTimeout(noticeTimer);
            noticeTimer = setTimeout(() => banner.remove(), 4000);
        }

        let noticeTimer;
        window.addEventListener('keydown', event => {
            if (!event.isTrusted || event.isComposing || navigator.onLine === false) return;
            const kind = shortcutKind(event);
            if (!kind) return;
            if (event.cancelable) {
                event.preventDefault();
                event.stopPropagation();
            }
            if (event.repeat) return;
            showShortcutNotice(kind, event.defaultPrevented);
            // التنبيه يعمل حتى دون تسجيل الدخول، لكن السجل مرتبط بمباراة وحساب فقط.
            if (!game || !['developer', 'view_source'].includes(kind)) return;
            const currentToken = token();
            if (!currentToken) return;
            try { if (!sessionStorage.getItem('gameRoomCode')) return; } catch (_) { return; }
            sendShortcutSignal(kind, currentToken);
        }, {capture:true});
    }

    installShortcutGuard();
    void checkAccountStatus();
})();
