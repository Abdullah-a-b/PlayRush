/* ============================================================
   progression_api.js — طبقة الوصول لنظام التقدّم (Ranked/Quests/Pass)
   يُستخدم في اللوبي وcategories. يعتمد API_URL من config.js.
   ============================================================ */
(function () {
  'use strict';

  function _token() {
    if (typeof getToken === 'function') return getToken();
    return localStorage.getItem('token') || sessionStorage.getItem('token') || '';
  }

  async function _get(path) {
    const res = await fetch(API_URL + path, {
      headers: { 'Authorization': 'Bearer ' + _token() },
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return res.json();
  }

  let _profile;
  function purchaseAccount() {
    const token = _token();
    if (!token) return Promise.reject(new Error('No purchase account'));
    if (_profile?.token !== token) {
      const cached = {token};
      _profile = cached;
      cached.promise = _get('/auth/me').then(profile => {
        if (typeof profile.player_id !== 'string' && typeof profile.player_id !== 'number') {
          throw new Error('No stable player ID');
        }
        const scope = String(profile.player_id).trim();
        if (!scope) throw new Error('No stable player ID');
        return { scope, token };
      }).catch(error => {
        if (_profile === cached) _profile = undefined;
        throw error;
      });
    }
    return _profile.promise;
  }

  async function _post(path, body, signal, token = _token()) {
    const res = await fetch(API_URL + path, {
      method: 'POST',
      signal,
      headers: {
        'Authorization': 'Bearer ' + token,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify(body || {}),
    });
    return res.json();
  }

  window.ProgressionAPI = {
    purchaseAccount,
    myRanks: () => _get('/progression/rank/me'),
    gameRank: (mode) => _get('/progression/rank/' + mode),
    leaderboard: (mode) => _get('/progression/leaderboard/' + mode),
    globalLeaderboard: () => _get('/progression/leaderboard'),
    quests: () => _get('/progression/quests'),
    claimQuest: (key) => _post('/progression/quests/claim', { quest_key: key }),
    pass: () => _get('/progression/pass'),
    buyPremium: async (season) => {
      let account;
      try { account = await purchaseAccount(); }
      catch { return { ok: false, msg: 'تعذّر التحقق من الحساب. أعد المحاولة.' }; }
      if (account.token !== _token()) return { ok: false, msg: 'تغيّر الحساب. افتح المتجر مجددًا.' };
      const key = 'pr:premium:' + encodeURIComponent(account.scope) + ':' + season;
      const requestId = sessionStorage.getItem(key) || (crypto.randomUUID?.() ??
        Array.from(crypto.getRandomValues(new Uint8Array(16)),
          byte => byte.toString(16).padStart(2, '0')).join(''));
      sessionStorage.setItem(key, requestId);
      const timeout = new AbortController();
      const timer = setTimeout(() => timeout.abort(), 12000);
      try {
        const result = await _post('/progression/pass/buy-premium', {season, requestId}, timeout.signal, account.token);
        if (typeof result?.ok !== 'boolean') throw new Error('Unconfirmed purchase');
        if (account.token !== _token()) return { ok: false, msg: 'تغيّر الحساب. افتح المتجر مجددًا.' };
        if (!result.retryable && sessionStorage.getItem(key) === requestId) sessionStorage.removeItem(key);
        return result;
      } catch {
        return { ok: false, retryable: true,
                 msg: 'لم يصل تأكيد الشراء. أعد المحاولة للتحقق من نفس الطلب.' };
      } finally {
        clearTimeout(timer);
      }
    },
    claimPassTier: (tier, track, season) => _post('/progression/pass/claim', { tier, track, season }),
  };
})();
