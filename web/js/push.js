/**
 * PushClient — the page's end of the push socket (terminal/push.py, terminal/ws_server.py).
 *
 * The backend sends tab states, work items, closed tabs and the approval state when they change,
 * so nothing here asks on a timer. The same socket answers read-only calls (`read`) and takes the
 * diagnostics log (`log`): a bridge call costs a Python thread and three hops through the
 * browser, a message here costs one. Writes, and whatever carries an operator capability, stay
 * on the bridge.
 *
 * `up` is false until the first message arrives and again as soon as the socket closes; while it
 * is down App polls at the pace it used to.
 */
class PushClient {
    /**
     * getChannel() -> Promise<{port, id, capability}>  (Bridge.get_push_channel, one use each)
     * onTopic(name, data), onState(up)
     */
    constructor({ getChannel, onTopic, onState, WebSocketImpl, controllerOptions }) {
        this._getChannel = getChannel;
        this._onTopic = onTopic;
        this._onState = onState || (() => {});
        this._WebSocket = WebSocketImpl || WebSocket;
        this.up = false;
        this._ws = null;
        this._seq = 0;
        this._waiting = new Map();   // read id -> {resolve, reject}
        this._retry = new ReconnectController(() => this._connect(null),
            controllerOptions || { delays: [500, 1000, 2000, 5000, 10000] });
    }

    /** `channel` = one already issued (Bridge.get_boot), so the first connection asks nothing. */
    async start(channel = null) {
        if (!(await this._connect(channel))) this._retry.schedule();
    }

    async _connect(channel) {
        let ch = channel;
        try { if (!ch) ch = await this._getChannel(); } catch (e) { ch = null; }
        if (!ch || !ch.capability) return false;
        return new Promise((resolve) => {
            const socket = new this._WebSocket(`ws://127.0.0.1:${ch.port}/${ch.id}`);
            this._ws = socket;
            socket.onopen = () => socket.send(JSON.stringify({
                type: 'handshake', session_id: ch.id, capability: ch.capability,
            }));
            socket.onmessage = (event) => {
                if (socket !== this._ws) return;
                if (!this.up) {   // the server only talks to an accepted handshake
                    this.up = true;
                    this._onState(true);
                    resolve(true);
                }
                this._message(event.data);
            };
            socket.onclose = () => {
                resolve(false);
                if (socket !== this._ws) return;
                this._ws = null;
                for (const w of this._waiting.values()) w.reject(new Error('push socket closed'));
                this._waiting.clear();
                if (!this.up) return;
                this.up = false;
                this._onState(false);
                this._retry.schedule();
            };
        });
    }

    _message(text) {
        let msg = null;
        try { msg = JSON.parse(text); } catch (e) { return; }
        if (msg.t) { this._onTopic(msg.t, msg.data); return; }
        const w = this._waiting.get(msg.id);
        if (!w) return;
        this._waiting.delete(msg.id);
        if (msg.ok) w.resolve(msg.data);
        else w.reject(new Error(msg.error || 'read failed'));
    }

    _send(obj) {
        if (!this.up || !this._ws || this._ws.readyState !== 1) return false;
        this._ws.send(JSON.stringify(obj));
        return true;
    }

    /** One of ws_server.PUSH_READS. Rejects while the socket is down: ask the bridge then. */
    read(name) {
        const id = ++this._seq;
        return new Promise((resolve, reject) => {
            if (!this._send({ type: 'read', id, name })) { reject(new Error('push socket down')); return; }
            this._waiting.set(id, { resolve, reject });
        });
    }

    /** Diagnostics records (UiLog). False when they were not taken. */
    log(records) {
        return this._send({ type: 'log', records });
    }
}

if (typeof module !== 'undefined' && module.exports) module.exports = { PushClient };
