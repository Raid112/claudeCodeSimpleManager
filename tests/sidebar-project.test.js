/**
 * Tests for the project chip of web/js/sidebar.js — plain node asserts.
 * Run: node tests/sidebar-project.test.js
 *
 * The project name can be written by a model (create_task / update_task from a Claude tab)
 * and lands in HTML built by string concatenation, so it must come out as text. "-" (decided:
 * outside any project) and "not linked yet" are different states and must look different.
 */

const assert = require('assert');
const path = require('path');

const { Sidebar } = require(path.join(__dirname, '..', 'web', 'js', 'sidebar.js'));

const sb = Object.create(Sidebar.prototype);
sb.app = { lockedWiId: null, activeTerminalId: null, getDisplayName: () => 'aba' };

// Not linked yet: no chip, an "add" link instead.
assert.strictEqual(sb._projChip({ id: 'wi_1' }), '', 'no project, no chip');
assert.strictEqual(sb._projChip({ id: 'wi_1', project: null }), '', 'null project, no chip');
assert.strictEqual(sb._projChip({ id: 'wi_1', project: '  ' }), '', 'blank project, no chip');
assert.ok(sb._projAdd({ id: 'wi_1' }).includes('data-addproj="wi_1"'), 'unlinked task offers to link');
assert.strictEqual(sb._projAdd({ id: 'wi_1', project: 'Onboarding' }), '', 'linked task does not');
assert.strictEqual(sb._projAdd({ id: 'wi_1', project: '-' }), '', 'a task decided outside any project does not either');

// A name: the chip says it and carries the item for the editor.
const chip = sb._projChip({ id: 'wi_2', project: 'Onboarding' });
assert.ok(chip.includes('class="wi-proj"') && chip.includes('>Onboarding<') && chip.includes('data-projwi="wi_2"'), chip);

// "-": a dim chip with its own label, never the raw dash.
const none = sb._projChip({ id: 'wi_3', project: '-' });
assert.ok(none.includes('wi-proj none') && none.includes('>sem projeto<') && !none.includes('>-<'), none);

// Hostile text is inert, in the body and in title=.
const hostile = sb._projChip({ id: 'wi_4', project: '<img src=x onerror=alert(1)> "q" & fim' });
assert.strictEqual((hostile.match(/</g) || []).length, 2, 'only the span itself is markup');
assert.ok(hostile.includes('&lt;img src=x onerror=alert(1)&gt;') && hostile.includes('title="projeto &lt;img'), hostile);
assert.ok(hostile.includes('&quot;q&quot;') && hostile.includes('&amp; fim'), hostile);

// The cards: chip at the right of the footer row (below the title), "＋ projeto" only where there is none.
const items = [
    { id: 'wi_a', source: 'manual', title: 'com projeto', project: 'Onboarding' },
    { id: 'wi_b', source: 'manual', title: 'sem vínculo' },
    { id: 'wi_c', source: 'manual', title: 'fora', project: '-' },
];
const html = sb._renderWorkSection([], items, {});
const cardA = html.slice(html.indexOf('data-wi="wi_a"'), html.indexOf('data-wi="wi_b"'));
const cardB = html.slice(html.indexOf('data-wi="wi_b"'), html.indexOf('data-wi="wi_c"'));
const cardC = html.slice(html.indexOf('data-wi="wi_c"'));
assert.ok(cardA.includes('data-projwi="wi_a"') && !cardA.includes('data-addproj'), 'linked card: chip, no add link');
assert.ok(cardA.indexOf('class="wi-title"') < cardA.indexOf('class="addSess"') && cardA.indexOf('class="addSess"') < cardA.indexOf('class="wi-proj"'),
    'the chip sits in the footer row, below the title, so it never squeezes the top line');
assert.ok(!/class="l1"[^]*?class="wi-proj/.test(cardA.slice(0, cardA.indexOf('class="wi-title"'))), 'nothing of it on the top line');
assert.ok(!cardB.includes('class="wi-proj') && cardB.includes('data-addproj="wi_b"'), 'unlinked card: add link, no chip');
assert.ok(cardC.includes('wi-proj none') && !cardC.includes('data-addproj'), 'decided card: dim chip, no add link');

const waiting = sb._renderWaiting([
    { id: 'wi_w', source: 'manual', title: 'parado', project: 'TdtGuild' },
    { id: 'wi_x', source: 'manual', title: 'parado sem' },
], {});
assert.ok(waiting.includes('data-projwi="wi_w"') && waiting.includes('>TdtGuild<'), 'waiting card shows the chip');
assert.ok(waiting.includes('data-addproj="wi_x"'), 'waiting card without one offers to link');

console.log('sidebar-project: all passed');
