/**
 * Tests for web/js/usage-limits.js: plain node asserts, no framework.
 * Run: node tests/usage-limits.test.js
 *
 * The rate limits belong to the account, but the mod reports them per tab, so the
 * title bar shows the freshest tab's reading. What is worth pinning: which tab wins,
 * that a window that already reset is not shown as if it were current, and the
 * wording of the chips.
 */

const assert = require('assert');
const path = require('path');

const { UsageLimits } = require(path.join(__dirname, '..', 'web', 'js', 'usage-limits.js'));

const NOW = Date.parse('2026-11-17T12:00:00Z');
const tab = (id, ts, limits) => ({ id, usage: limits === null ? null : { ts, rate_limits: limits } });
const five = (percentUsed, resetsAt = '2026-11-17T14:13:00Z') => ({ kind: 'five_hour', percentUsed, resetsAt });
const week = (percentUsed, resetsAt = '2026-11-20T16:00:00Z') => ({ kind: 'seven_day', percentUsed, resetsAt });
const secs = (iso) => Date.parse(iso) / 1000;

let failed = 0;
function test(name, fn) {
    try {
        fn();
        console.log(`ok   ${name}`);
    } catch (err) {
        failed++;
        console.log(`FAIL ${name}\n     ${err.message}`);
    }
}

test('no tab with a reading means nothing to show', () => {
    assert.strictEqual(UsageLimits.summarize([], NOW), null);
    assert.strictEqual(UsageLimits.summarize([tab('a', 1, null), tab('b', 2, [])], NOW), null);
    assert.strictEqual(UsageLimits.summarize([{ id: 'c' }], NOW), null);
});

test('the freshest tab with limits wins, a fresher tab without limits does not', () => {
    const tabs = [
        tab('old', secs('2026-11-17T11:00:00Z'), [five(10), week(5)]),
        tab('new', secs('2026-11-17T11:59:00Z'), [five(20), week(6)]),
        tab('empty', secs('2026-11-17T11:59:50Z'), []),
    ];
    const s = UsageLimits.summarize(tabs, NOW);
    assert.deepStrictEqual(s.items.map((i) => i.percent), [20, 6]);
    assert.strictEqual(s.ageSec, 60);
});

test('five_hour first, seven_day second, labels in pt-BR', () => {
    const s = UsageLimits.summarize([tab('a', secs('2026-11-17T11:59:00Z'), [week(40), five(12.5)])], NOW);
    assert.deepStrictEqual(s.items.map((i) => i.label), ['5h', 'semana']);
});

test('chip text: decimal comma, whole numbers stay whole, reset countdown', () => {
    const s = UsageLimits.summarize([tab('a', secs('2026-11-17T11:59:00Z'), [five(12.5), week(7)])], NOW);
    assert.strictEqual(s.items[0].text, '5h 12,5% · 2h13');
    assert.strictEqual(s.items[1].text, 'semana 7% · 3d 4h');
});

test('reset countdown under an hour is in minutes', () => {
    const s = UsageLimits.summarize([tab('a', secs('2026-11-17T11:59:00Z'), [five(50, '2026-11-17T12:45:00Z')])], NOW);
    assert.strictEqual(s.items[0].text, '5h 50% · 45min');
});

test('level follows the percentage: ok under 70, warn from 70, high from 90', () => {
    const level = (p) => UsageLimits.summarize([tab('a', 1, [five(p)])], NOW).items[0].level;
    assert.deepStrictEqual([level(69.9), level(70), level(89.9), level(90), level(120)], ['ok', 'warn', 'warn', 'high', 'high']);
});

test('a window whose reset time already passed is a stale reading and is dropped', () => {
    const s = UsageLimits.summarize([tab('a', 1, [five(80, '2026-11-17T11:00:00Z'), week(30)])], NOW);
    assert.deepStrictEqual(s.items.map((i) => i.label), ['semana']);
    assert.strictEqual(UsageLimits.summarize([tab('a', 1, [five(80, '2026-11-17T11:00:00Z')])], NOW), null);
});

test('a window without resetsAt is kept, without a countdown', () => {
    const s = UsageLimits.summarize([tab('a', 1, [{ kind: 'five_hour', percentUsed: 33 }])], NOW);
    assert.strictEqual(s.items[0].text, '5h 33%');
});

test('an unknown window kind keeps its own name', () => {
    const s = UsageLimits.summarize([tab('a', 1, [{ kind: 'spend_limit', percentUsed: 10 }])], NOW);
    assert.strictEqual(s.items[0].label, 'gasto');
    const other = UsageLimits.summarize([tab('a', 1, [{ kind: 'mystery', percentUsed: 10 }])], NOW);
    assert.strictEqual(other.items[0].label, 'mystery');
});

if (failed) {
    console.log(`\n${failed} failed`);
    process.exit(1);
}
console.log('\nall passed');
