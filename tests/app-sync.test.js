/**
 * App and backend in step (web/js/app.js): what is restored, what is saved and when, what a push
 * does, what happens without one. The page's classes are stubs; app.js is the real file.
 * Run: node tests/app-sync.test.js
 */
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const js = (name) => path.join(__dirname, '..', 'web', 'js', name);
const soon = (ms = 0) => new Promise((r) => setTimeout(r, ms));
/** Arrays made inside the vm have another Array.prototype: compared as JSON. */
const same = (a, b, message) => assert.strictEqual(JSON.stringify(a), JSON.stringify(b), message);
const saved = (n, active = 0) => ({
    active_tab_index: active,
    tabs: Array.from({ length: n }, (_, i) => ({
        group_name: `g${i}`, path: `C:/p${i}`, terminal_type: 'claude', claude_session_id: `c${i}`,
        agent_session_id: `c${i}`, session_key: `k${i}`, custom_name: i === 1 ? 'nome' : null, last_message_time: 1000 + i,
    })),
});

/** A page: `calls` is every bridge call in order; `api` overrides answers. */
function page({ sessions = saved(0), items = { items: [], session_links: {} }, api = {}, pushUp = true } = {}) {
    const calls = [], sounds = [];
    const element = () => new Proxy({
        style: { setProperty() {} }, dataset: {},
        classList: { on: new Set(), add(c) { this.on.add(c); }, remove(c) { this.on.delete(c); }, toggle() {}, contains(c) { return this.on.has(c); } },
        addEventListener() {}, appendChild() {}, remove() {}, replaceChildren() {}, querySelectorAll: () => [],
    }, { set(t, k, v) { t[k] = v; return true; } });
    let opened = 0;
    const answers = {
        get_boot: () => ({ ws_port: 1, push: { port: 1, id: '_push', capability: 'x' }, layout: null, groups: [], terminal_type: 'claude', composer_history: [], sessions }),
        open_terminals: (specs) => specs.map((s) => ({ session_id: `t${opened++}`, ws_capability: 'c', claude_session_id: s.claude_session_id, terminal_type: s.terminal_type, suspended: s.suspended })),
        open_terminal: () => ({ session_id: `t${opened++}`, ws_capability: 'c', claude_session_id: 'new', terminal_type: 'claude' }),
        get_terminals: () => [], list_work_items: () => items, list_closed_tabs: () => [],
        issue_ws_capability: () => 'cap',
        ...api,
    };
    const pywebview = { api: new Proxy({}, { get: (_, name) => async (...args) => { calls.push([name, ...args]); return answers[name] ? answers[name](...args) : null; } }) };

    class TerminalInstance {
        constructor(id) { this.id = id; this.visible = false; this.term = { buffer: { active: { viewportY: 0 } }, write() {} }; }
        setVisible(v) { this.visible = v; }
        syncView() {} focus() {} fit() {} dispose() { this.disposed = true; }
        static playReadySound() { sounds.push('ready'); }
        static playToolUseSound() { sounds.push('ask'); }
    }
    class Panel {
        constructor() { this.draws = 0; this.groups = []; }
        render() { this.draws++; } updateLabels() {} refreshTarget() {} setLaunchers() {} setHistory() {}
        refresh() {} onChange() {} openDaily() {} loadLaunchers() {}
    }
    class PushClient {
        constructor(options) { Object.assign(this, options); this.up = false; world.push = this; }
        async start() { if (pushUp) this.connect(); }
        connect() { this.up = true; this.onState(true); this.onTopic('work_items', items); }
        async read(name) { calls.push([`push:${name}`]); return answers[name](); }
        log() {}
    }
    const listeners = {};
    const { findExternalSessions } = require(js('session-sync.js'));
    const { SuspendPolicy, SUSPENDED_BANNER, WAKING_BANNER } = require(js('suspend-policy.js'));
    const { wiNewlyDoneIds } = require(js('sidebar.js'));
    const world = {
        console: { ...console, warn() {}, error() {} }, setTimeout, clearTimeout, TerminalInstance, PushClient, findExternalSessions, SuspendPolicy,
        SUSPENDED_BANNER, WAKING_BANNER, wiNewlyDoneIds,
        Sidebar: Panel, TabBar: Panel, Composer: Panel, WorkItemsUI: Panel, AgentApprovals: Panel,
        UsageLimits: { summarize: () => null }, requestAnimationFrame: (f) => setTimeout(f, 0),
        document: { hidden: false, hasFocus: () => true, getElementById: element, createElement: element, querySelector: () => null, addEventListener() {}, documentElement: element(), body: element() },
        addEventListener: (event, f) => { listeners[event] = f; }, pywebview,
    };
    world.window = world;
    vm.createContext(world);
    vm.runInContext(fs.readFileSync(js('app.js'), 'utf8') + '\nthis.App = App;', world);
    world.App.prototype._paneSize = () => ({ cols: 100, rows: 30 });
    const app = new world.App();
    world.app = app;
    const stop = () => { clearTimeout(app._tickTimer); };
    return { app, calls, sounds, world, stop, names: () => calls.map((c) => c[0]), saves: () => calls.filter((c) => /^(save|clear)_sessions$/.test(c[0])) };
}

const tests = {
    async 'nothing is saved while the tabs of the last session are coming back'() {
        let release;
        const gate = new Promise((r) => { release = r; });
        const p = page({ sessions: saved(3), api: { open_terminals: async (specs) => { await gate; return specs.map((s, i) => ({ session_id: `t${s.claude_session_id}`, ws_capability: 'c', claude_session_id: s.claude_session_id })); } } });
        const ready = p.app.init();
        await soon(20);
        p.app._tick();          // the push came up, a poll fired, the user closed the window
        p.app._saveSessions();
        same(p.saves(), [], 'an empty list would be written over the saved tabs');
        release();
        await ready;
        p.stop();
        assert.strictEqual(p.saves().length, 1);
        const [, tabs, active] = p.saves()[0];
        same([tabs.map((t) => t.claude_session_id), active], [['c0', 'c1', 'c2'], 0]);
        assert.strictEqual(tabs[1].custom_name, 'nome');
        assert.strictEqual(tabs[2].last_message_time, 1002);
        p.app._saveSessions();
        assert.strictEqual(p.saves().length, 1, 'the same list is not written again');
    },

    async 'the tab that was on screen opens first and the order stays'() {
        const p = page({ sessions: saved(4, 2) });
        await p.app.init();
        p.stop();
        const batches = p.calls.filter((c) => c[0] === 'open_terminals').map((c) => c[1].map((s) => s.claude_session_id));
        same(batches, [['c2'], ['c0', 'c1', 'c3']]);
        same(Object.values(p.app.terminals).map((t) => t.claudeSessionId), ['c0', 'c1', 'c2', 'c3']);
        assert.strictEqual(p.app.terminals[p.app.activeTerminalId].claudeSessionId, 'c2');
        const visible = Object.values(p.app.terminals).filter((t) => t.instance.visible);
        assert.strictEqual(visible.length, 1);
    },

    async 'a tab that does not come back opens fresh, the others are not lost'() {
        let n = 0;
        const p = page({ sessions: saved(3), api: { open_terminals: (specs) => specs.map((s) => (s.claude_session_id === 'c1' ? { error: 'boom' } : { session_id: `t${n++}`, ws_capability: 'c', claude_session_id: s.claude_session_id || 'fresh' })) } });
        await p.app.init();
        p.stop();
        same(Object.values(p.app.terminals).map((t) => t.claudeSessionId), ['c0', 'fresh', 'c2']);
    },

    async 'a parked task\'s tab comes back without a process and off the screen'() {
        const items = { items: [{ id: 'wi_1', workflow_state: 'waiting' }], session_links: { c0: { wi_id: 'wi_1' } } };
        const p = page({ sessions: saved(2, 0), items });
        await p.app.init();
        p.stop();
        const specs = p.calls.filter((c) => c[0] === 'open_terminals').flatMap((c) => c[1]);
        same(specs.map((s) => [s.claude_session_id, s.suspended]), [['c1', false], ['c0', true]]);
        assert.strictEqual(p.app.terminals[p.app.activeTerminalId].claudeSessionId, 'c1');
    },

    async 'a tab closed while the others come back is gone, and the app goes on'() {
        let release;
        const gate = new Promise((r) => { release = r; });
        const p = page({ sessions: saved(3), api: { open_terminals: async (specs) => { if (specs.length > 1) await gate; return specs.map((s) => ({ session_id: `t${s.claude_session_id}`, ws_capability: 'c', claude_session_id: s.claude_session_id })); } } });
        const ready = p.app.init();
        await soon(20);
        await p.app.closeTerminal('tc0');
        release();
        await ready;
        p.stop();
        same(Object.keys(p.app.terminals), ['tc1', 'tc2']);
        same(p.saves().at(-1)[1].map((t) => t.claude_session_id), ['c1', 'c2']);
    },

    async 'with the push up nothing is polled; without it everything is'() {
        const up = page({ sessions: saved(1) });
        await up.app.init();
        const before = up.calls.length;
        up.app._lastRun = {};
        up.app._tick();
        await soon(10);
        up.stop();
        same(up.names().slice(before).filter((n) => /get_terminals|list_/.test(n)), []);

        const down = page({ sessions: saved(1), pushUp: false });
        await down.app.init();   // the first push never comes: asks the bridge
        await soon(10);          // the poll init() itself fired ends first
        down.app._lastRun = {};
        const from = down.calls.length;
        down.app._tick();
        await soon(10);
        down.stop();
        same(down.names().slice(from).filter((n) => /get_terminals|list_/.test(n)).sort(),
            ['get_terminals', 'list_closed_tabs', 'list_work_items']);
    },

    async 'state moves by push: sound once, list redrawn, provider id followed'() {
        const p = page({ sessions: saved(1) });
        await p.app.init();
        const id = p.app.activeTerminalId;
        const say = (state, ts, extra = {}) => p.world.push.onTopic('terminals', [{ id, is_alive: true, state, state_ts: ts, claude_session_id: 'c0', agent_session_id: 'c0', session_key: 'k0', ...extra }]);
        say('running', 5);
        await soon();
        same(p.sounds, [], 'the first look is silent');
        say('ready', 6);
        say('ready', 6);
        await soon();
        same(p.sounds, ['ready']);
        assert.strictEqual(p.app.terminals[id].instance.backendState, 'ready');
        say('ready', 6, { claude_session_id: 'after-clear' });
        await soon();
        p.stop();
        assert.strictEqual(p.saves().at(-1)[1][0].claude_session_id, 'after-clear');
    },

    async 'a tab being opened here is not adopted as somebody else\'s; a closed one does not return'() {
        let answer;
        const p = page({ sessions: saved(1), api: { open_terminal: () => new Promise((r) => { answer = r; }) } });
        await p.app.init();
        const opening = p.app.openTerminal('g', 'C:/x');
        await soon();
        const row = (id) => ({ id, is_alive: true, group_name: 'g', path: 'C:/x', claude_session_id: id });
        p.world.push.onTopic('terminals', [row(p.app.activeTerminalId), row('mine')]);
        await soon();
        assert.ok(!p.names().includes('issue_ws_capability'), 'announced before its own call returned');
        answer({ session_id: 'mine', ws_capability: 'c', claude_session_id: 'mine' });
        await opening;
        await soon();
        assert.strictEqual(p.app.activeTerminalId, 'mine');
        assert.ok(!p.names().includes('issue_ws_capability'));

        p.world.push.onTopic('terminals', [row('mine'), row('gateway')]);   // Hermes opened one
        await soon(5);
        assert.ok(p.app.terminals.gateway, 'that one is adopted');

        const closing = p.app.closeTerminal('gateway');
        assert.ok(!p.app.terminals.gateway, 'off the screen before the process is gone');
        p.world.push.onTopic('terminals', [row('mine'), row('gateway')]);   // still dying
        await closing;
        await soon(5);
        p.stop();
        assert.ok(!p.app.terminals.gateway);
        assert.ok(p.names().includes('close_terminal'));
    },
};

(async () => {
    for (const [name, test] of Object.entries(tests)) {
        await test();
        console.log('ok', name);
    }
    console.log('app-sync: ok');
    process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
