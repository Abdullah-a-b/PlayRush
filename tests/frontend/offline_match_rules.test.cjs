'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function runLocal(game, { cards = 7, recall = 0, points = [0, 0] } = {}) {
    const letters = [...'ابجحخدذرزسشصضطظعغفقكلمنهو'];
    const clueCards = Array.from({ length: cards }, (_, index) => ({
        clues: ['تلميح ' + index], answers: ['جواب ' + index],
    }));
    const bankCard = { q: 'سؤال', a: 'جواب', accepted: [], cat: 'منوع' };
    let now = 0, nextId = 0;
    const timers = new Map(), events = [], storage = new Map();
    const socket = {
        id: 'tester',
        listeners: name => [
            data => events.push({ at: now, name, data }),
            ...(name === 'practice_ready' ? [start => start()] : []),
        ],
    };
    const window = {};
    const random = Object.create(Math);
    random.random = () => .5;
    const ctx = vm.createContext({
        window, socket, Math: random, Date: { now: () => now },
        OFFLINE_DECK: {
            huroof: letters.map((letter, index) => ({ q: 'سؤال ' + index, a: letter + 'حرف' })),
            career: clueCards, whoami: clueCards,
        },
        BANK_PRACTICE: { helps: [], questions: { easy: [bankCard], medium: [bankCard], hard: [bankCard] } },
        BANK_RISK: {}, practiceRecall: () => recall,
        localStorage: {
            getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
            removeItem: key => storage.delete(key),
        },
        sessionStorage: { getItem: () => null },
        document: { body: { classList: { add() {} } }, getElementById: () => null, querySelector: () => null },
        setTimeout(fn, delay) { timers.set(++nextId, { at: now + delay, fn }); return nextId; },
        clearTimeout(id) { timers.delete(id); },
        queueMicrotask: fn => fn(),
    });
    const file = game === 'bank' ? 'bank_practice.js' : 'emergency_match.js';
    vm.runInContext(fs.readFileSync(path.resolve(__dirname, '../../FrontEnd/js', file), 'utf8'), ctx);
    if (game === 'bank') vm.runInContext("attachBankPractice(socket, 'beginner')", ctx);
    else window.startEmergencyMatch(socket, game, { game, level: 'beginner', round: 1, points }, false);
    return {
        socket, events,
        advance(target) {
            for (let count = 0; count < 2000; count++) {
                const next = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
                if (!next || next[1].at > target) { now = target; return; }
                const [id, tick] = next;
                timers.delete(id);
                now = tick.at;
                tick.fn();
            }
            assert.fail('did not make progress');
        },
        matching: name => events.filter(e => e.name === name),
    };
}

test('unanswered Career solo cards still complete the five rounds', () => {
    const match = runLocal('career', { points: [1, 0] });
    match.advance(70000);
    assert.deepEqual(match.matching('career_new_player').map(e => e.data.playerIndex), [1, 2, 3, 4, 5]);
    assert.equal(match.matching('career_match_over').length, 1);
    assert.equal(match.matching('career_match_over')[0].data.winner, 'tester');
});

test('Who Am I replaces an unanswered card without moving the round and ends as a draw when exhausted', () => {
    const match = runLocal('whoami', { cards: 3 });
    match.advance(60000);
    assert.deepEqual(match.matching('whoami_new_character').map(e => e.data.charIndex), [1, 1, 1]);
    const reveals = match.matching('whoami_reveal_answer').map(e => e.data.name);
    assert.equal(new Set(reveals).size, 3);
    assert.equal(match.matching('whoami_match_over').length, 1);
    assert.equal(match.matching('whoami_match_over')[0].data.winner, null);
});

test('Huroof extra time gives ten more seconds without delaying the bot buzz', () => {
    for (const recall of [0, 1]) {
        const base = runLocal('huroof', { recall }), extended = runLocal('huroof', { recall });
        extended.advance(2000);
        extended.socket.emit('huroof_use_help', { helpId: 'extend_time' });
        assert.equal(extended.matching('huroof_help_result')[0].data.new_total, 38);
        base.advance(30000);
        extended.advance(30000);
        if (recall) {
            assert.ok(extended.matching('huroof_buzzed').length);
            assert.equal(extended.matching('huroof_buzzed')[0].at, base.matching('huroof_buzzed')[0].at);
        } else {
            assert.equal(base.matching('huroof_answer_result').length, 1);
            assert.equal(extended.matching('huroof_answer_result').length, 0);
            extended.advance(40000);
            assert.equal(extended.matching('huroof_answer_result')[0].at, 40000);
        }
    }
});

test('Bank ignores another join during countdown so round 2 is not opened at the same time', () => {
    const match = runLocal('bank');
    match.socket.emit('join_room', { player_name: 'QA' });
    match.socket.emit('join_room', { player_name: 'QA' });
    match.advance(3400);
    assert.equal(match.matching('room_joined').length, 1);
    assert.deepEqual(match.matching('bank_round_start').map(e => e.data.round), [1]);
});
