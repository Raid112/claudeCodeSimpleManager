/**
 * Tests for web/js/push.js — plain node asserts, no framework.
 * Run: node tests/push-client.test.js
 */
const assert = require('assert');
const path = require('path');

const js = (name) => path.join(__dirname, '..', 'web', 'js', name);
globalThis.ReconnectController = require(js('terminal-reconnect.js')).ReconnectController;
const { PushClient } = require(js('push.js'));

const sockets = [];
class FakeSocket {
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; sockets.push(this); }
    send(text) { this.sent.push(JSON.parse(text)); }
    open() { this.readyState = 1; this.onopen(); }
    say(obj) { this.onmessage({ data: JSON.stringify(obj) }); }
    drop() { this.readyState = 3; this.onclose(); }
}
const soon = (ms = 0) => new Promise((r) => setTimeout(r, ms));

(async () => {
    const topics = [], states = [];
    let issued = 0;
    const client = new PushClient({
        getChannel: async () => ({ port: 9, id: '_push', capability: `cap${++issued}` }),
        onTopic: (name, data) => topics.push([name, data]),
        onState: (up) => states.push(up),
        WebSocketImpl: FakeSocket,
        controllerOptions: { delays: [1, 1, 1] },
    });
    client.start({ port: 9, id: '_push', capability: 'boot' });
    await soon();
    const first = sockets[0];
    assert.strictEqual(first.url, 'ws://127.0.0.1:9/_push');
    first.open();
    assert.deepStrictEqual(first.sent, [{ type: 'handshake', session_id: '_push', capability: 'boot' }]);
    assert.strictEqual(client.up, false, 'connected is not accepted');
    await assert.rejects(client.read('get_terminals'), 'a read before that goes to the bridge');
    assert.strictEqual(client.log([1]), false);

    first.say({ t: 'terminals', data: [1] });
    assert.ok(client.up);
    assert.deepStrictEqual([topics, states], [[['terminals', [1]]], [true]]);

    const yes = client.read('get_terminals'), no = client.read('close_terminal');
    const [askYes, askNo] = first.sent.slice(-2);
    first.say({ id: askNo.id, ok: false, error: 'not readable here' });   // answers in any order
    first.say({ id: askYes.id, ok: true, data: 'tabs' });
    assert.strictEqual(await yes, 'tabs');
    await assert.rejects(no, /not readable here/);
    first.onmessage({ data: 'not json' });
    assert.strictEqual(client.log([{ event: 'x' }]), true);
    assert.deepStrictEqual(first.sent.at(-1), { type: 'log', records: [{ event: 'x' }] });

    const hanging = client.read('list_work_items');
    first.drop();
    await assert.rejects(hanging, /closed/, 'nobody waits for a socket that is gone');
    assert.strictEqual(client.up, false);
    assert.deepStrictEqual(states, [true, false]);
    await soon(20);
    assert.strictEqual(sockets.length, 2, 'it comes back by itself');
    sockets[1].open();
    assert.strictEqual(sockets[1].sent[0].capability, 'cap1', 'with a capability of its own: each works once');
    sockets[1].say({ t: 'work_items', data: {} });
    assert.deepStrictEqual(states, [true, false, true]);
    first.say({ t: 'terminals', data: ['stale'] });
    assert.ok(!topics.some(([, d]) => d[0] === 'stale'), 'the old socket has no say');

    console.log('push-client: ok');
})().catch((e) => { console.error(e); process.exit(1); });
