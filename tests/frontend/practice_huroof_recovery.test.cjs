'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function setup(solo = true) {
    const letters = [...'ابجحخدذرزسشصضطظعغفقكلمنهو'];
    const deck = letters.map((l, i) => ({ q: 'سؤال ' + i, a: l + 'ختبار' }));
    const data = new Map(), listeners = new Map(), any = [], boardEvents = [], toasts = [];
    let onLoss, disconnects = 0;
    const field = { value: '', visible: false, getClientRects() { return this.visible ? [{}] : []; } };
    const socket = {
        id: 'human', sendBuffer: [],
        on(k, fn) { listeners.set(k, [...this.listeners(k), fn]); },
        listeners(k) { return listeners.get(k) || []; },
        onAny(fn) { any.push(fn); },
        disconnect() { disconnects++; field.value = ''; },
    };
    function emit(name, payload) {
        for (const callback of any) callback(name, payload);
        for (const callback of socket.listeners(name)) callback(payload);
    }
    socket.on('huroof_board_init', p => boardEvents.push(p));
    socket.on('huroof_new_question', () => { field.visible = false; });
    socket.on('huroof_buzzed', p => { field.visible = p.sid === socket.id; field.value = ''; });
    socket.on('huroof_chance_transfer', p => { field.visible = p.to_sid === socket.id; field.value = ''; });
    const window = { watchNetworkLoss: fn => { onLoss = fn; }, showToast: s => toasts.push(s) };
    const url = new URL('https://playrush.test/games/huroof.html' + (solo ? '?solo=1' : '?ranked=1'));
    const ctx = vm.createContext({
        window, location: url, history: { replaceState() {} }, navigator: { onLine: true },
        URL, URLSearchParams, OFFLINE_DECK: { huroof: deck }, practiceRecall: () => 0,
        localStorage: { getItem: k => data.get(k), setItem: (k, v) => data.set(k, v), removeItem: k => data.delete(k) },
        sessionStorage: { getItem: () => null },
        document: { body: { classList: { add() {} } }, getElementById: () => null, querySelector: s => s.startsWith('#answerInput') ? field : null },
        setTimeout: () => 1, clearTimeout() {}, queueMicrotask: fn => fn(),
    });
    for (const name of ['emergency_match.js', 'practice_recovery.js']) {
        vm.runInContext(readFileSync(path.resolve(__dirname, '../../FrontEnd/js', name), 'utf8'), ctx);
    }
    window.attachPracticeRecovery(socket, 'huroof');
    return {
        letters, deck, field, emit, socket, boardEvents, toasts, goOffline: () => onLoss(),
        state: () => JSON.parse([...data.values()].at(-1)),
        disconnects: () => disconnects,
    };
}

function play(r, question) {
    r.emit('solo_started', { your_color: 'orange' });
    r.emit('huroof_round_over', { next_round: 2, points: { green: 1, orange: 0 } });
    r.emit('huroof_board_init', { board: r.letters.map((letter, i) => ({ letter: i === 0 ? 'أ' : letter, color: i === 1 ? 'orange' : i === 2 ? 'green' : null })) });
    r.emit('huroof_turn_changed', { turn_color: 'orange' });
    r.emit('huroof_hex_locked', { hexIndex: 0 });
    r.emit('huroof_new_question', { questionData: { question } });
    r.emit('huroof_helps_catalog', { used: ['count_letters'] });
}

test('same Huroof card restores the pending answer even if disconnect clears the field', () => {
    const r = setup();
    play(r, r.deck[0].q);
    r.emit('huroof_chance_transfer', { to_sid: 'human' });
    r.field.value = 'أول الجواب';
    r.goOffline();
    const s = r.state();
    assert.equal(r.field.value, 'أول الجواب');
    assert.equal(s.phase, 'typing');
    assert.equal(s.selected, 0);
    assert.equal(s.round, 2);
    assert.deepEqual(s.points, [0, 1]);
    assert.deepEqual(s.aidsUsed, ['count_letters']);
    assert.deepEqual(s.cells.slice(0, 3).map(x => x.owner), [null, 0, 1]);
    assert.equal(r.boardEvents.at(-1).board[0].letter, 'أ');
    r.socket.emit('huroof_submit_answer', { answer: r.deck[0].a });
    assert.equal(r.state().cells[0].owner, 0);
});

test('Huroof replacement preserves the board but never submits the old draft to a different question', () => {
    const r = setup();
    play(r, 'سؤال موجود فقط على الخادم');
    r.emit('huroof_buzzed', { sid: 'human' });
    r.field.value = 'مسودة لسؤال سابق';
    r.goOffline();
    const s = r.state();
    assert.equal(s.phase, 'play');
    assert.equal(s.selected, 0);
    assert.equal(s.cells[1].owner, 0);
    assert.equal(r.field.value, '');
    assert.match(r.toasts.at(-1), /سؤال تدريب جديد لنفس الحرف/);
});

test('starting a new question closes the old typing window', () => {
    const r = setup();
    play(r, r.deck[0].q);
    r.emit('huroof_buzzed', { sid: 'human' });
    r.field.value = 'نص قديم';
    r.emit('huroof_new_question', { questionData: { question: r.deck[0].q } });
    r.goOffline();
    assert.equal(r.state().phase, 'play');
    assert.equal(r.field.value, '');
});

test('ranked Huroof never swaps to a local bot on network loss', () => {
    const r = setup(false);
    assert.equal(r.goOffline(), false);
    assert.equal(r.disconnects(), 0);
    assert.equal(r.toasts.length, 0);
});
