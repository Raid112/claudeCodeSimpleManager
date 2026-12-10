/**
 * Sidebar sections of web/js/sidebar.js: "Em andamento" (task with a live tab) above "Na fila"
 * (no tab), collapsible heads, and "Fechados recentemente" (24h). Plain node asserts.
 * Run: node tests/sidebar-sections.test.js
 */

const assert = require('assert');
const path = require('path');

const { wiPartitionWorkItems, wiRecentlyClosed, Sidebar } = require(path.join(__dirname, '..', 'web', 'js', 'sidebar.js'));

const it = (id, order, extra = {}) => ({ id, sort_order: order, workflow_state: 'active', done: false, source: 'manual', title: id, ...extra });
const ids = xs => xs.map(x => x.id);

// ---------- partition ----------
const pool = [it('a', 1), it('b', 2), it('c', 3), it('w', 4, { workflow_state: 'waiting' }),
    it('d', 5, { done: true }), it('m', 6, { merged_into: 'a' })];
const p = wiPartitionWorkItems(pool, { b: [{ ptyId: 'p1' }], w: [{ ptyId: 'p2' }], c: [] });
assert.deepStrictEqual(ids(p.doing), ['b'], 'a live tab puts the task in progress');
assert.deepStrictEqual(ids(p.queued), ['a', 'c'], 'no tab (or an empty list) = queued');
assert.deepStrictEqual(ids(p.waiting), ['w'], 'a parked task with tabs stays parked');
assert.deepStrictEqual(ids(p.active), ['a', 'b', 'c'], 'active is still every open, non-parked task');
const noSess = wiPartitionWorkItems(pool);
assert.deepStrictEqual(ids(noSess.doing), [], 'without the session map nothing is in progress');
assert.deepStrictEqual(ids(noSess.queued), ['a', 'b', 'c']);

// ---------- recently closed ----------
const NOW = 1_800_000_000;
const items = [
    it('t1', 1, { done: true, closed_at: NOW - 3600, number: 4 }),
    it('t2', 2, { done: true, closed_at: NOW - 90000 }),                 // > 24h
    it('t3', 3, { done: true, closed_at: NOW - 60, merged_into: 't1' }),  // merged: not a completion
    it('t4', 4, { done: true, closed_at: NOW - 60 }),
    it('open', 5, { closed_at: null }),
];
const tabs = [
    { id: 'r1', wi_id: 't1', closed_at: NOW - 3500 },
    { id: 'r2', wi_id: 'open', closed_at: NOW - 100 },
    { id: 'r3', wi_id: null, closed_at: NOW - 50 },
    { id: 'r4', wi_id: null, closed_at: NOW - 90000 },                     // > 24h
];
const rc = wiRecentlyClosed(items, tabs, NOW);
assert.deepStrictEqual(rc.tasks.map(t => t.item.id), ['t4', 't1'], 'done < 24h, newest first, no merged');
assert.deepStrictEqual(rc.tasks.find(t => t.item.id === 't1').tabs.map(t => t.id), ['r1'], 'a done task carries its closed tabs');
assert.deepStrictEqual(rc.tabs.map(t => t.id), ['r3', 'r2'], 'the other tabs stand alone, newest first');
assert.deepStrictEqual(wiRecentlyClosed(undefined, undefined, NOW), { tasks: [], tabs: [] });

// ---------- render ----------
const collapsed = new Set();
const sb = Object.create(Sidebar.prototype);
sb.app = {
    lockedWiId: null, activeTerminalId: 'p1', collapsedSections: collapsed,
    getDisplayName: () => 'aba', terminals: {}, recentClosedTabs: [],
};
sb._numbers = {};

const doing = [it('b', 2, { title: '<b>fazendo</b>' })];
const queued = [it('a', 1), it('c', 3)];
let html = sb._renderWorkSection(doing, queued, { b: [{ ptyId: 'p1' }] });
assert.ok(html.indexOf('Em andamento') < html.indexOf('Na fila'), 'in progress above the queue');
assert.ok(html.indexOf('data-wi="b"') < html.indexOf('Na fila'), 'the doing card sits in its section');
assert.ok(html.includes('data-sec="doing"') && html.includes('data-sec="queued"'), 'cards name their section (drag)');
assert.ok(html.includes('&lt;b&gt;fazendo&lt;/b&gt;') && !html.includes('<b>fazendo'), 'title escaped');
assert.ok(/Na fila<span class="count">2<\/span><span class="sec-add"/.test(html), 'queue head keeps the ＋');
// priority number restarts per section
const pri = [...html.matchAll(/class="pri"[^>]*>(\d+)</g)].map(m => m[1]);
assert.deepStrictEqual(pri, ['1', '1', '2']);

html = sb._renderWorkSection([], queued, {});
assert.ok(!html.includes('Em andamento') && html.includes('Trabalho'), 'nothing in progress: one "Trabalho" head');
html = sb._renderWorkSection([], [], {});
assert.ok(html.includes('empty-hint') && html.includes('data-newwi'), 'empty: hint and ＋');

collapsed.add('queued');
html = sb._renderWorkSection(doing, queued, { b: [{ ptyId: 'p1' }] });
assert.ok(!html.includes('data-sec="queued"') && html.includes('data-togglesec="queued"'), 'collapsed head, no cards');
assert.ok(html.includes('<span class="caret">▶</span>Na fila'), 'collapsed caret');
collapsed.clear();

// recently closed section: collapsed by default in the app, expanded here
sb.app.recentClosedTabs = [{ id: 'r9', group_name: 'clones', custom_name: '<i>x</i>', path: 'C:/x', claude_session_id: 's', closed_at: Date.now() / 1000 - 60 }];
html = sb._renderRecentlyClosed([it('t9', 1, { done: true, closed_at: Date.now() / 1000 - 120, number: 12, title: 'feito "aspas"' })]);
assert.ok(html.includes('Fechados recentemente<span class="count">2</span>'));
assert.ok(html.includes('data-revivewi="t9"') && html.includes('CM-12') && html.includes('data-revivetab="r9"'));
assert.ok(html.includes('&lt;i&gt;x&lt;/i&gt;') && !html.includes('<i>x'), 'tab name escaped');
assert.ok(html.includes('feito &quot;aspas&quot;'), 'task title escaped in title=');
collapsed.add('closed');
const keepTabs = sb.app.recentClosedTabs;
sb.app.recentClosedTabs = [];
assert.ok(!sb._renderRecentlyClosed([]).length, 'nothing closed: no section');
sb.app.recentClosedTabs = keepTabs;
html = sb._renderRecentlyClosed([it('t9', 1, { done: true, closed_at: Date.now() / 1000 - 120 })]);
assert.ok(html.includes('data-togglesec="closed"') && !html.includes('closed-row'), 'collapsed: head only');

// ---------- full render() with a stubbed DOM/bridge ----------
(async () => {
    global.window = { pywebview: { api: { get_groups: async () => [{ name: 'clones', path: 'C:/c' }], get_terminal_type: async () => 'claude' } } };
    global.document = { getElementById: () => null, querySelector: () => null };
    const container = { innerHTML: '', querySelectorAll: () => [], parentElement: { querySelector: () => null } };
    const s = new Sidebar(container, {
        lockedWiId: null, activeTerminalId: 'p1', collapsedSections: new Set(['closed']),
        workItems: { items: [it('a', 1), it('b', 2), it('w', 3, { workflow_state: 'waiting' }), it('x', 4, { done: true, closed_at: Date.now() / 1000 - 30 })],
            session_links: { s1: { wi_id: 'b' } } },
        terminals: { p1: { instance: { status: 'running', cacheRemainingMs: null }, claudeSessionId: 's1' },
            p9: { instance: { status: 'ready', cacheRemainingMs: null }, claudeSessionId: null } },
        sessionLinkKeyOf: id => (id === 'p1' ? 's1' : null),
        linkOf: id => (id === 'p1' ? { wi_id: 'b' } : null),
        getDisplayName: id => id, recentClosedTabs: [],
    });
    await s.render();
    const h = container.innerHTML;
    const order = ['Em andamento', 'data-wi="b"', 'Na fila', 'data-wi="a"', 'Aguardando', 'Avulso', 'Nova aba', 'Fechados recentemente'];
    const at = order.map(k => h.indexOf(k));
    assert.ok(at.every(i => i >= 0), 'every section rendered: ' + JSON.stringify(at));
    assert.deepStrictEqual([...at].sort((x, y) => x - y), at, 'sections in order');
    assert.ok(!h.includes('closed-row'), '"Fechados" collapsed by default');
    console.log('sidebar-sections: ok');
})().catch(e => { console.error(e); process.exit(1); });
