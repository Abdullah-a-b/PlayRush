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

    void checkAccountStatus();
})();
