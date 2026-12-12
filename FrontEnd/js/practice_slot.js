/* Checkpoints stay local. Android adds an acknowledged disk copy;
   browsers and older Android packages continue to use localStorage. */
(() => {
    const slots = new Map(), pending = new Map(), writes = new Map();
    const keyFor = (game, level) => {
        const key='pr.match.local.2.' + game + '.' + level;
        if(game!=='bank')return key;
        let account='guest';
        try { account=localStorage.getItem('pr_last_player') || 'guest'; } catch {}
        const scope=/^[A-Za-z0-9_-]{1,36}$/.test(account)?account:'guest';
        return key+'.'+scope;
    };
    function bridge() {
        const cap = window.Capacitor;
        if (cap?.getPlatform?.() !== 'android' || !cap?.isPluginAvailable?.('PracticeStorage')) return null;
        return cap.Plugins?.PracticeStorage || null;
    }
    function read(key) {
        if (slots.has(key)) return slots.get(key);
        try { return localStorage.getItem(key); } catch { return null; }
    }
    function mirror(key, value) {
        slots.set(key, value);
        try {
            if (value === null) localStorage.removeItem(key);
            else localStorage.setItem(key, value);
        } catch { /* Native storage can still work when WebView storage is unavailable. */ }
    }
    function bounded(action) {
        return new Promise((resolve, reject) => {
            const timer = setTimeout(() => reject(new Error('Practice storage timed out')), 2000);
            Promise.resolve().then(action).then(resolve, reject).finally(() => clearTimeout(timer));
        });
    }
    async function hydrate(key) {
        const native = bridge();
        if (!native) return read(key);
        try {
            await pending.get(key);
            const revision = writes.get(key);
            const response = await bounded(() => native.loadSlot({key}));
            // A native tombstone is authoritative: an older WebView copy must not
            // resurrect a finished/discarded game after a process stop.
            if (response?.exists && revision === writes.get(key) && !pending.has(key)) mirror(key, response.value || null);
        } catch { /* Use the browser copy if this bridge is temporarily unavailable. */ }
        return read(key);
    }
    function write(key, value) {
        writes.set(key, (writes.get(key) || 0) + 1);
        mirror(key, value);
        const native = bridge();
        if (!native) return Promise.resolve();
        const previous = pending.get(key);
        const operation = Promise.resolve(previous)
            .then(() => bounded(() => native.saveSlot({key, value: value ?? ''})))
            .catch(() => undefined);
        pending.set(key, operation);
        return operation.finally(() => {
            if (pending.get(key) === operation) pending.delete(key);
        });
    }
    window.PlayRushPracticeSlot = { keyFor, read, hydrate, write, hasValueOrTombstone: key => slots.has(key), usesNative: () => !!bridge() };
})();
