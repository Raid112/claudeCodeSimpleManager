/**
 * Tests for the work-item description line of web/js/sidebar.js — plain node asserts.
 * Run: node tests/sidebar-description.test.js
 *
 * A description can be written by a model (the create_task tool a Claude tab calls) and
 * lands in HTML built by string concatenation, inside a window that holds pywebview.api.
 * So the line must be inert: text in the body and in title=, never markup.
 */

const assert = require('assert');
const path = require('path');

const { Sidebar } = require(path.join(__dirname, '..', 'web', 'js', 'sidebar.js'));

const sb = Object.create(Sidebar.prototype);
sb.app = { lockedWiId: null, activeTerminalId: null, getDisplayName: () => 'aba' };

assert.strictEqual(sb._descLine({ id: 'wi_1' }), '', 'no description, no line');
assert.strictEqual(sb._descLine({ id: 'wi_1', description: '   ' }), '', 'blank description, no line');

const hostile = '<img src=x onerror=alert(1)> "aspas" & fim';
const line = sb._descLine({ id: 'wi_1', description: hostile });
assert.strictEqual((line.match(/</g) || []).length, 2, 'only the div itself is markup');
assert.ok(line.includes('&lt;img src=x onerror=alert(1)&gt;'), 'angle brackets are text');
assert.ok(line.includes('title="&lt;img'), 'the tooltip is escaped too');
assert.ok(!/title="[^"]*"aspas/.test(line) && line.includes('&quot;aspas&quot;'), 'a quote cannot close title=');
assert.ok(line.includes('&amp; fim'), 'ampersand is escaped');
assert.ok(line.includes('data-descwi="wi_1"'), 'the line names its item for the editor');

const long = sb._descLine({ id: 'wi_2', description: 'a'.repeat(1000) });
const body = long.slice(long.indexOf('>') + 1, long.lastIndexOf('<'));
const tip = /title="([^"]*)"/.exec(long)[1];
assert.strictEqual(body, 'a'.repeat(240) + '…', 'the card shows the start');
assert.strictEqual(tip, 'a'.repeat(600) + '…', 'the tooltip shows more, still bounded');

// The card: description under the title, "＋ descrição" only where there is none.
const items = [
    { id: 'wi_a', source: 'manual', title: 'com texto', description: 'detalhe <b>x</b>' },
    { id: 'wi_b', source: 'manual', title: 'sem texto' },
];
const html = sb._renderWorkSection([], items, {});
const cardA = html.slice(html.indexOf('data-wi="wi_a"'), html.indexOf('data-wi="wi_b"'));
const cardB = html.slice(html.indexOf('data-wi="wi_b"'));
assert.ok(cardA.includes('class="wi-desc"') && cardA.includes('detalhe &lt;b&gt;x&lt;/b&gt;'), 'card shows the description');
assert.ok(cardA.indexOf('class="wi-title"') < cardA.indexOf('class="wi-desc"'), 'under the title');
assert.ok(!cardA.includes('data-adddesc'), 'no add link when there is one');
assert.ok(!cardB.includes('class="wi-desc"') && cardB.includes('data-adddesc="wi_b"'), 'add link when there is none');

const waiting = sb._renderWaiting([{ id: 'wi_w', source: 'manual', title: 'parado', description: 'por quê' }], {});
assert.ok(waiting.includes('class="wi-desc"') && waiting.includes('por quê'), 'waiting card shows it too');

console.log('sidebar-description: all passed');
