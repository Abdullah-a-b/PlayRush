// ============================================================
// utils.js — دوال مشتركة بين جميع الصفحات
// يجب تحميل هذا الملف قبل أي ملف JS آخر (بعد config.js)
// ============================================================


// ============================================================
//  إعداد الاتصال بالسيرفر
// ============================================================

/** رابط الـ API — مصدر واحد للحقيقة.
 *  config.js يتكفّل بالفعل بكل الحالات (محلي / شبكة محلية / تطبيق / إنتاج)،
 *  فنستعمله مباشرة. سابقاً كان هنا نطاق قالبي وهمي على الإنتاج
 *  (api.your-real-domain.com) يجعل كل نداء يفشل بـ "Failed to fetch".
 */
const API_URL = (typeof CONFIG !== 'undefined' && CONFIG.API_URL)
    ? CONFIG.API_URL
    : window.location.origin;


// ============================================================
//  قاموس أسماء الدول بالعربية
// ============================================================

const COUNTRY_NAMES = {
    SA: 'السعودية', EG: 'مصر',    IQ: 'العراق',     YE: 'اليمن',
    SY: 'سوريا',    MA: 'المغرب', DZ: 'الجزائر',    SD: 'السودان',
    JO: 'الأردن',   AE: 'الإمارات', LB: 'لبنان',   LY: 'ليبيا',
    PS: 'فلسطين',   OM: 'عمان',   KW: 'الكويت',     TN: 'تونس',
    QA: 'قطر',      BH: 'البحرين', MR: 'موريتانيا', SO: 'الصومال',
    DJ: 'جيبوتي',  TR: 'تركيا',   GL: 'عالمي',
};

/** أسماء ألعاب المنصة */
const GAME_THEMES = {
    huroof: { title: 'خلية الحروف',   color: '#facc15', icon: '🔠' },
    bank:   { title: 'بنك',         color: '#00ff88', icon: '🏦' },
    career: { title: 'مسيرة لاعب', color: '#00d2ff', icon: '⚽' },
    whoami: { title: 'من أنا؟',     color: '#f43f5e', icon: '🕵️‍♂️' },
    knowledge: { title: 'ماذا تعرف', color: '#a855f7', icon: '🧠' },
};


// ============================================================
//  معالجة مسارات الصور
// ============================================================

/**
 * يُعيد الرابط الصحيح لصورة اللاعب بغض النظر عن مصدرها.
 *  مُحكم ضد XSS عبر avatar URL خبيث (javascript:, data:image/svg+xml, إلخ).
 * @param {string} path - المسار المخزّن في قاعدة البيانات
 */
function getCorrectAvatarUrl(path) {
    // إذا لم يكن هناك مسار، أو كان المسار به خلل، نرجع الصورة الافتراضية الأولى
    if (!path || path === 'undefined' || path === 'null' || path === 'custom' || String(path).trim() === '') {
        return `assets/avatars/avatar_1.svg`;
    }

    const p = String(path).trim();
    const lower = p.toLowerCase();

    //  نمنع كل البروتوكولات الخطيرة (javascript:, data:, vbscript:, file:, إلخ)
    // ونسمح فقط بـ http/https + المسارات النسبية
    const dangerousProtocols = ['javascript:', 'vbscript:', 'data:', 'file:', 'ftp:', 'about:'];
    for (const proto of dangerousProtocols) {
        if (lower.startsWith(proto)) {
            console.warn('[SECURITY] avatar URL blocked:', p);
            return `assets/avatars/avatar_1.svg`;
        }
    }

    //  روابط قديمة ثابتة (127.0.0.1/localhost) محفوظة قبل التحديث → نصلحها للعنوان الحالي
    const staleMatch = p.match(/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/.*)$/i);
    if (staleMatch) {
        const sp = staleMatch[3];
        if (sp.startsWith('/uploads')) return `${API_URL}${sp}`;
        const fn = sp.split('/').pop();
        if (/^[a-zA-Z0-9_-]+\.(svg|png|jpg|jpeg|webp)$/i.test(fn)) return `assets/avatars/${fn}`;
        return `assets/avatars/avatar_1.svg`;
    }

    // إذا كان رابط https/http آمن
    if (lower.startsWith('https://') || lower.startsWith('http://')) {
        return p;
    }

    // إذا كان ملف مرفوع على السيرفر
    if (p.startsWith('/uploads')) return `${API_URL}${p}`;

    //  مسارات نسبية فقط — نأخذ اسم الملف فقط لمنع path traversal
    const fileName = p.split('/').pop();
    // نسمح فقط بأسماء ملفات شرعية (حروف/أرقام/_/-/. ثم svg/png/jpg/jpeg/webp)
    if (!/^[a-zA-Z0-9_-]+\.(svg|png|jpg|jpeg|webp)$/i.test(fileName)) {
        return `assets/avatars/avatar_1.svg`;
    }
    return `assets/avatars/${fileName}`;
}

/**
 * نسخة مبسطة تُستخدم في اللوبي وصفحات اللعبة (مجلد واحد أعمق).
 * تُرجع رابط Dicebear كاحتياط إذا لم تجد صورة.
 */
function fixLobbyAvatar(avatarValue, fallbackName) {
    if (!avatarValue || String(avatarValue).trim() === '') {
        return `https://api.dicebear.com/7.x/bottts/svg?seed=${encodeURIComponent(fallbackName || 'Player')}`;
    }

    const v = String(avatarValue).trim();
    const lower = v.toLowerCase();

    //  نمنع البروتوكولات الخطيرة
    const dangerousProtocols = ['javascript:', 'vbscript:', 'data:', 'file:', 'ftp:', 'about:'];
    for (const proto of dangerousProtocols) {
        if (lower.startsWith(proto)) {
            return `https://api.dicebear.com/7.x/bottts/svg?seed=${encodeURIComponent(fallbackName || 'Player')}`;
        }
    }

    if (lower.startsWith('https://') || lower.startsWith('http://')) return v;

    let name = v.split('/').pop();
    if (!name.includes('.')) name += '.svg';
    //  تحقق من اسم الملف
    if (!/^[a-zA-Z0-9_-]+\.(svg|png|jpg|jpeg|webp)$/i.test(name)) {
        return `https://api.dicebear.com/7.x/bottts/svg?seed=${encodeURIComponent(fallbackName || 'Player')}`;
    }
    return `../assets/avatars/${name}`;
}


// ============================================================
//  الحماية من XSS
// ============================================================

/**
 * ينظّف النص من أكواد HTML الخطرة باستخدام DOMPurify.
 * إذا لم يكن DOMPurify محملاً بعد (تأخر defer)، يُعيد النص كـ plain text آمن.
 * @param {string} str - النص المراد تنظيفه
 * @returns {string} نص آمن خالٍ من XSS
 */
function sanitizeHTML(str) {
    if (str === null || str === undefined) return '';
    const s = String(str);
    if (typeof DOMPurify !== 'undefined' && DOMPurify.isSupported) {
        return DOMPurify.sanitize(s, { USE_PROFILES: { html: true } });
    }
    // احتياط: تحويل المحارف الخطرة إلى HTML entities
    return s
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#x27;')
        .replace(/\//g, '&#x2F;');
}

/**
 * ينظّف النص ويُعيده كنص عادي فقط (بدون أي HTML) — للأسماء والقيم الحرجة.
 * @param {string} str
 * @returns {string}
 */
function sanitizeText(str) {
    if (str === null || str === undefined) return '';
    const div = document.createElement('div');
    div.textContent = String(str);
    return div.textContent;
}


// ============================================================
//  نظام التنبيهات (Toast)
// ============================================================

/**
 * يُظهر رسالة تنبيه مؤقتة في أسفل الشاشة.
 * @param {string} message - نص الرسالة
 * @param {'info'|'success'|'error'} [type='info'] - نوع التنبيه
 */
function showToast(message, type = 'info') {
    let container = document.getElementById('toastContainer');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toastContainer';
        container.className = 'toast-container';
        document.body.appendChild(container);
    }

    const iconMap = { success: 'fa-circle-check', error: 'fa-circle-xmark', info: 'fa-circle-info' };
    const toast = document.createElement('div');
    toast.className = `toast ${sanitizeText(type)}`;
    // نبني الـ toast بـ DOM API لمنع XSS بدلاً من innerHTML
    const icon = document.createElement('i');
    icon.className = `fa-solid ${iconMap[type] || iconMap.info}`;
    const span = document.createElement('span');
    span.textContent = message; // النص الخام — لا نريد HTML في الـ toast
    toast.appendChild(icon);
    toast.appendChild(document.createTextNode(' '));
    toast.appendChild(span);
    container.appendChild(toast);

    setTimeout(() => {
        if (container.contains(toast)) container.removeChild(toast);
    }, 3000);
}


// ============================================================
//  نافذة التأكيد المخصصة
// ============================================================

/* showConfirm انتقلت إلى js/ui_dialog.js (نافذة مستقلة تعمل في كل الصفحات
   بلا الحاجة لعناصر HTML مسبقة). الاسم نفسه محفوظ للتوافق مع الكود القديم. */


// ============================================================
//  الدردشة العامة
// ============================================================

/**
 * يضيف رسالة إلى صندوق الدردشة العامة.
 * يحذف أقدم رسالة تلقائياً إذا تجاوز العدد 50.
 */
function addGlobalChatMessage(sender, text, isSystem = false, senderId = null, emojiId = null) {
    const container = document.getElementById('globalChatMessages');
    if (!container) return;

    const msgDiv = document.createElement('div');
    msgDiv.className = 'chat-msg';

    if (isSystem) {
        msgDiv.style.borderRightColor = '#00ff88';
        const userSpan = document.createElement('span');
        userSpan.className = 'user';
        userSpan.style.color = '#00ff88';
        userSpan.textContent = `${sanitizeText(sender)}:`;
        const textSpan = document.createElement('span');
        textSpan.style.color = '#fff';
        textSpan.textContent = sanitizeText(text);
        msgDiv.appendChild(userSpan);
        msgDiv.appendChild(document.createTextNode(' '));
        msgDiv.appendChild(textSpan);
    } else {
        const userSpan = document.createElement('span');
        userSpan.className = 'user';
        userSpan.textContent = `${sanitizeText(sender)}:`;
        if (senderId && typeof openPlayerProfileById === 'function') {
            userSpan.style.cursor = 'pointer';
            userSpan.style.textDecoration = 'underline';
            userSpan.style.textDecorationStyle = 'dotted';
            userSpan.addEventListener('click', () => openPlayerProfileById(senderId));
        }
        msgDiv.appendChild(userSpan);
        msgDiv.appendChild(document.createTextNode(' '));

        // رسالة إيموجي → Lottie متحرك (مع إعادة محاولة لو المكتبة لم تجهز)
        if (emojiId) {
            const holder = document.createElement('span');
            holder.style.display = 'inline-block';
            holder.style.width = '38px';
            holder.style.height = '38px';
            holder.style.verticalAlign = 'middle';
            holder.style.fontSize = '26px';
            msgDiv.appendChild(holder);
            // عبر المحرّك المشترك: ملف واحد محفوظ بالذاكرة + canvas على الجوال.
            // تكرار أقل على الجوال حفاظاً على سلاسة اللعب.
            if (window.PREmoji) {
                const _replays = window.PREmoji.isTouch ? 2 : 6;
                window.PREmoji.render(holder, emojiId, sanitizeText(text),
                                      { animate: true, replays: _replays });
            } else {
                holder.textContent = sanitizeText(text);
            }
        } else {
            const textSpan = document.createElement('span');
            textSpan.style.color = '#ddd';
            textSpan.textContent = sanitizeText(text);
            msgDiv.appendChild(textSpan);
        }
    }

    container.appendChild(msgDiv);
    if (container.children.length > 50) container.removeChild(container.firstElementChild);
    container.scrollTop = container.scrollHeight;
}


// ============================================================
//  حساب المستوى والـ XP
// ============================================================

/**
 * يحسب المستوى الحالي ونسبة تقدم الـ XP بداخله.
 * الصعوبة تتضاعف: 2000 → 4000 → 8000 → ...
 * @param {number} totalXp - مجموع نقاط الخبرة
 * @returns {{ level: number, progress: number }} - المستوى ونسبة التقدم (0-100)
 */
function calcXpProgress(totalXp) {
    let required    = 2000;
    let accumulated = 0;
    let level       = 0;

    while (totalXp >= accumulated + required) {
        accumulated += required;
        required    *= 2;
        level++;
    }

    const progress = ((totalXp - accumulated) / required) * 100;
    return { level, progress };
}


// ============================================================
//  عرض علم الدولة
// ============================================================

/**
 * يُنشئ HTML لعلم الدولة داخل العنصر المُمرَّر.
 * @param {HTMLElement} el       - عنصر الاحتواء
 * @param {string}      country  - سلسلة الدولة المخزنة (مثل "ye Yemen")
 * @param {string}      [flagPrefix='../'] - مسار مجلد الأعلام
 */
function renderPlayerFlag(el, country, flagPrefix = '../') {
    if (!el || !country) return;

    const code       = sanitizeText(country.split(' ')[0].toUpperCase());
    const arabicName = sanitizeText(COUNTRY_NAMES[code] || code);

    // نبني العنصر بـ DOM API لتجنب injection في attributes
    const img = document.createElement('img');
    img.src   = `${flagPrefix}assets/flags/${code}.svg`;
    img.alt   = arabicName;
    img.title = arabicName;
    img.style.cssText = 'width:28px; height:auto; border-radius:4px; box-shadow:0 1px 3px rgba(0,0,0,0.2);';
    img.addEventListener('error', () => { img.style.display = 'none'; });

    el.innerHTML = '';
    el.appendChild(img);
    el.style.display = 'inline-block';
}


// ============================================================
//  حذف الحساب
// ============================================================

/**
 * يطلب تأكيداً ثم يرسل طلب حذف الحساب للسيرفر.
 * يُستدعى من زر "حذف الحساب" في صفحات الإعدادات.
 */
function deleteAccount() {
    showConfirm(
        '⚠️ تحذير خطير',
        'هل أنت متأكد 100% أنك تريد حذف حسابك نهائياً؟ سيتم مسح اسمك، صورتك، ونقاطك بالكامل ولا يمكن التراجع!',
        async () => {
            const token = getToken();
            try {
                const res = await fetch(`${API_URL}/auth/delete-account`, {
                    method: 'DELETE',
                    headers: { Authorization: `Bearer ${token}` },
                });

                if (res.ok) {
                    showToast('تم حذف حسابك بنجاح، نتمنى أن نراك مجدداً!', 'success');
                    if (typeof closeSettings === 'function') closeSettings();
                    setTimeout(() => {
                        sessionStorage.clear();
                        localStorage.clear();
                        window.location.replace('./index.html');
                    }, 2000);
                } else {
                    // نقرأ الرد بأمان: قد لا يكون JSON (خطأ 500 أو صفحة من المنصة)
                    let data = {};
                    try { data = await res.json(); } catch (e) { data = {}; }

                    let msg;
                    if (res.status === 429) {
                        msg = 'حاولت الحذف مراراً. انتظر قليلاً ثم أعد المحاولة.';
                    } else if (res.status === 401) {
                        msg = 'انتهت جلستك. سجّل الدخول مجدداً ثم أعد المحاولة.';
                    } else {
                        msg = data.detail || `تعذّر الحذف (رمز ${res.status})`;
                    }
                    showToast(`❌ ${msg}`, 'error');
                }
            } catch (err) {
                console.error('deleteAccount error:', err);
                showToast('❌ تعذّر الوصول للخادم. تحقّق من اتصالك بالإنترنت.', 'error');
            }
        }
    );
}


// ============================================================
//  معالج الحظر الإجباري (force_logout)
// يُستدعى من السيرفر عند حظر اللاعب — يجب أن يعمل في كل صفحة فيها socket
// ============================================================

/**
 * يربط معالج 'force_logout' بأي socket — يجب استدعاؤه بعد إنشاء socket.
 * يعرض رسالة الحظر، يمسح الجلسة، ويعيد التوجيه لصفحة login.
 * @param {Socket} socketInstance - الـ socket المُنشأ
 */
function attachForceLogoutHandler(socketInstance) {
    if (!socketInstance) return;
    socketInstance.on('force_logout', (data) => {
        const message = (data && data.message) || 'تم تقييد حسابك.';
        try {
            sessionStorage.setItem('banReason', message);
            sessionStorage.removeItem('token');
            localStorage.removeItem('pr_mobile_resume'); localStorage.removeItem('token');
        } catch (e) {}

        // صفحة حظر لائقة بدل رسالة خام
        const path = window.location.pathname;
        const isInSubfolder = path.includes('/games/');
        const banPage = isInSubfolder ? '../banned.html' : 'banned.html';

        try {
            document.body.innerHTML = `
                <div style="height:100vh; display:flex; flex-direction:column; justify-content:center; align-items:center; background:#0d0d1a; color:#ddd; text-align:center; direction:rtl; font-family:Tajawal, sans-serif;">
                    <div style="font-size:3rem; color:#f44336;">🚫</div>
                    <p style="font-size:1.1rem; margin-top:16px;">جارٍ تحويلك...</p>
                </div>`;
        } catch (e) {}

        setTimeout(() => { window.location.replace(banPage); }, 800);
    });
}/** ينهي جلسات الحساب على الخادم قبل حذف توكن هذا الجهاز. */
async function revokeCurrentSession() {
    const current = (typeof getToken === 'function') ? getToken() : localStorage.getItem('token');
    if (!current) return true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
        const body = new FormData();
        body.append('token', current);
        const response = await fetch(`${CONFIG.API_URL}/auth/logout`, {
            method: 'POST', body, signal: controller.signal, keepalive: true
        });
        if (!response.ok && response.status !== 401 && response.status !== 403) throw new Error('logout_failed');
        return true;
    } catch (error) {
        if (typeof showToast === 'function') showToast('تعذر إنهاء الجلسة على السيرفر؛ تحقق من الاتصال وحاول مجددًا', 'error');
        return false;
    } finally {
        clearTimeout(timeout);
    }
}

/** يميز الجلسة الملغاة عن توكن جديد أعادته عملية تغيير بيانات الأمان. */
function attachSessionExpiryHandler(socketInstance) {
    if (!socketInstance) return;
    socketInstance.on('judge_unavailable', data => window.showToast?.(data.msg));
    socketInstance.on('match_connection_lost', data => window.showToast?.(data.msg));
    socketInstance.on('match_unavailable', data => {
        if(!location.pathname.includes('/games/')) return;
        sessionStorage.removeItem('gameRoomCode');
        const results = {win:'فوز', loss:'خسارة', draw:'تعادل'};
        const msg = data?.status === 'cancelled' ? 'أُلغيت المباراة بسبب تعطل الخادم. أُعيدت المساعدات المستهلكة ولم يتغير تصنيفك.'
            : data?.status === 'settled' ? 'حُفظت نتيجة المباراة: ' + results[data.result]
            : 'تعذّر استعادة المباراة. عُد إلى اللوبي لبدء مباراة جديدة.';
        window.alert(msg);
        location.replace('../lobby.html');
    });
    socketInstance.on('session_expired', () => {
        setTimeout(async () => {
            const current = (typeof getToken === 'function') ? getToken() : localStorage.getItem('token');
            if (current) {
                try {
                    const response = await fetch(`${CONFIG.API_URL}/auth/me`, {
                        headers: { Authorization: `Bearer ${current}` }
                    });
                    if (response.ok) return;
                    if (response.status !== 401 && response.status !== 403) return;
                } catch (error) { return; }
            }
            try {
                localStorage.removeItem('pr_mobile_resume'); localStorage.removeItem('token');
                sessionStorage.removeItem('token');
                sessionStorage.setItem('pr_logged_out', '1');
            } catch (error) {}
            const prefix = window.location.pathname.includes('/games/') ? '../' : '';
            window.location.replace(prefix + 'login.html');
        }, 250);
    });
}

(() => {
    const plugin = window.Capacitor?.Plugins?.RankedPrivacy;
    if(!window.Capacitor?.isNativePlatform?.() || !plugin) return;
    const game = /\/games\/(bank|huroof|career|whoami|knowledge)\.html$/.test(location.pathname);
    const ranked = game && new URLSearchParams(location.search).get('solo') !== '1'
        && sessionStorage.getItem('isFriendly') === '0';
    plugin.setRanked({enabled:ranked}).catch(()=>{});
    if(!ranked)return;
    const cover = document.createElement('div');
    cover.textContent = 'ارجع إلى المباراة لعرض السؤال';
    cover.style.cssText='position:fixed;inset:0;z-index:2147483647;background:#101526;color:white;place-items:center;display:none';
    document.body.appendChild(cover);
    let nativeFocused = true;
    const update = () => {cover.style.display=document.hidden || !nativeFocused || !document.hasFocus() ? 'grid':'none';};
    window.addEventListener('pr-native-focus', event => { nativeFocused = event.detail === true; update(); });
    for(const event of ['focus','blur','pr-native-resume','pageshow'])window.addEventListener(event,update);
    document.addEventListener('visibilitychange',update);
    update();
})();
