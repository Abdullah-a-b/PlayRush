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
        if (!event.altKey && !event.shiftKey && (event.ctrlKey !== event.metaKey) && key === 's')
            return 'save';
        return null;
    }

    function installShortcutGuard() {
        const page = new URLSearchParams(window.location.search);
        const game = /\/games\/(huroof|bank|career|knowledge|whoami)(?:\.html)?$/.exec(window.location.pathname)?.[1];
        if (page.get('solo') === '1' || page.get('offline') === '1' || page.get('practice') === '1'
            || !game || !window.addEventListener) return;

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

        window.addEventListener('keydown', event => {
            const currentToken = token();
            if (!event.isTrusted || event.isComposing || !event.cancelable || navigator.onLine === false
                || !currentToken) return;
            try { if (!sessionStorage.getItem('gameRoomCode')) return; } catch (_) { return; }
            const kind = shortcutKind(event);
            if (!kind) return;
            event.preventDefault();
            event.stopPropagation();
            if (event.repeat) return;
            window.showToast?.(kind === 'save' ? 'حفظ الصفحة غير متاح أثناء المباراة.'
                : 'اختصار أدوات المطوّر أو عرض المصدر غير متاح أثناء المباراة.');
            if (kind !== 'save') sendShortcutSignal(kind, currentToken);
        }, {capture:true});
    }

    installShortcutGuard();
    void checkAccountStatus();
})();
