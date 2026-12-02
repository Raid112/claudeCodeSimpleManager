/**
 * Tests for the short task numbers (CM-n) and the "closed behind the app's back" diff in
 * web/js/sidebar.js, plain node asserts. Run: node tests/sidebar-numbers.test.js
 *
 * The numbering must match terminal/work_items.task_numbers (same fixture as
 * tests/work_items_check.py, section 20): active by sort_order first, waiting after.
 */

const assert = require('assert');
const path = require('path');

const { wiTaskNumbers, wiNewlyDoneIds, Sidebar } = require(path.join(__dirname, '..', 'web', 'js', 'sidebar.js'));

const it = (id, order, state = 'active', extra = {}) =>
    ({ id, sort_order: order, workflow_state: state, done: false, ...extra });
const pool = [it('wi_a', 3000), it('wi_w', 500, 'waiting'), it('wi_b', 1000),
    it('wi_d', 100, 'active', { done: true }), it('wi_m', 50, 'active', { merged_into: 'wi_a' }),
    it('wi_w2', 900, 'waiting')];

assert.deepStrictEqual(wiTaskNumbers(pool), { wi_b: 1, wi_a: 2, wi_w: 3, wi_w2: 4 },
    'active first by sort_order, waiting continue; done and merged get none');
assert.deepStrictEqual(wiTaskNumbers([]), {});
assert.deepStrictEqual(wiTaskNumbers(undefined), {});
assert.deepStrictEqual(pool.map(x => 'number' in x), pool.map(() => false), 'the input is not mutated');

const sb = Object.create(Sidebar.prototype);
assert.strictEqual(sb._numChip(4), '<span class="wi-num" title="diga \'CM-4\' ou \'tarefa 4\' para o Claude">CM-4</span>');
assert.strictEqual(sb._numChip(undefined), '', 'no number, no chip');

// A task that was open in the previous snapshot and is done in the next one was closed
// outside the sidebar button (a Claude tab calling complete_task): its tabs must follow.
const before = [it('wi_1', 1), it('wi_2', 2, 'waiting'), it('wi_3', 3, 'active', { done: true })];
const after = [it('wi_1', 1, 'active', { done: true }), it('wi_2', 2, 'waiting', { done: true }),
    it('wi_3', 3, 'active', { done: true }), it('wi_4', 4, 'active', { done: true })];
assert.deepStrictEqual(wiNewlyDoneIds(before, after).sort(), ['wi_1', 'wi_2'],
    'open -> done only: not already-done, not unseen');
assert.deepStrictEqual(wiNewlyDoneIds([], after), [], 'first load closes nothing');
assert.deepStrictEqual(wiNewlyDoneIds(before, before), []);
assert.deepStrictEqual(wiNewlyDoneIds(before, [it('wi_1', 1, 'active', { merged_into: 'wi_9', done: true })]), [],
    'a merged item is not a completion');
assert.deepStrictEqual(wiNewlyDoneIds(undefined, undefined), []);

console.log('sidebar-numbers: ok');
