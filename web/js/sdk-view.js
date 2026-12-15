/**
 * Aba claude da instância SDK (main.py --sdk, Docs/plans/2026-12-14-cm-sdk.md).
 *
 * Mesmo contrato do TerminalInstance pro App (status, backendState, sendComposerText,
 * dispose...), mas o websocket traz eventos JSON de terminal/sdk_session.py em vez de bytes
 * de terminal. O xterm do pai continua existindo, escondido, só pra quem ainda lê .term.
 */

const SDK_STYLE = `
.sdk-view { position:absolute; inset:0; display:flex; flex-direction:column; background:var(--bg-primary); font-family:var(--font-mono); font-size:13px; color:var(--text-primary); }
.sdk-bar { display:flex; align-items:center; gap:10px; padding:4px 10px; border-bottom:1px solid var(--border-dim); color:var(--text-dim); font-size:11px; min-height:24px; }
.sdk-bar .sdk-busy { color:var(--status-active); }
.sdk-bar .sdk-ask { color:var(--status-tooluse); }
.sdk-bar button { margin-left:auto; background:none; border:1px solid var(--border-dim); color:var(--text-secondary); font:inherit; padding:1px 8px; cursor:pointer; }
.sdk-bar button:hover { border-color:var(--danger); color:var(--danger); }
.sdk-log { flex:1; overflow-y:auto; padding:10px 14px 30px; }
.sdk-msg { margin:8px 0; white-space:pre-wrap; word-break:break-word; line-height:1.45; }
.sdk-user { border-left:2px solid var(--text-secondary); padding:4px 10px; color:var(--text-secondary); background:var(--bg-tertiary); }
.sdk-text code { background:var(--bg-hover); padding:0 3px; }
.sdk-text pre { background:var(--bg-tertiary); border:1px solid var(--border-dim); padding:6px 8px; overflow-x:auto; white-space:pre; }
.sdk-tool { margin:4px 0; border:1px solid var(--border-dim); padding:3px 8px; font-size:12px; }
.sdk-tool summary { cursor:pointer; color:var(--text-secondary); list-style:none; }
.sdk-tool summary::before { content:'◌ '; color:var(--status-active); }
.sdk-tool.ok summary::before { content:'✓ '; color:var(--status-ready); }
.sdk-tool.err summary::before { content:'✗ '; color:var(--danger); }
.sdk-tool .sdk-tname { color:var(--text-primary); }
.sdk-tool pre { margin:4px 0 0; white-space:pre-wrap; word-break:break-word; color:var(--text-dim); max-height:300px; overflow:auto; }
.sdk-sub { margin-left:22px; opacity:.85; }
.sdk-perm { margin:8px 0; border:1px solid var(--status-tooluse); padding:6px 10px; }
.sdk-perm .sdk-ptitle { color:var(--status-tooluse); }
.sdk-perm pre { white-space:pre-wrap; word-break:break-word; color:var(--text-secondary); max-height:240px; overflow:auto; }
.sdk-perm button { margin-right:8px; background:none; border:1px solid var(--border-dim); color:var(--text-primary); font:inherit; padding:2px 10px; cursor:pointer; }
.sdk-perm button.allow:hover { border-color:var(--status-ready); color:var(--status-ready); }
.sdk-perm button.deny:hover { border-color:var(--danger); color:var(--danger); }
.sdk-perm.done { border-color:var(--border-dim); opacity:.6; }
.sdk-meta { color:var(--text-dim); font-size:11px; margin:2px 0 10px; }
.sdk-err { color:var(--danger); }
.sdk-img { color:var(--text-dim); font-size:11px; margin-left:6px; }
`;

function sdkEsc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/** Markdown mínimo: blocos de código, código inline, negrito. Tudo escapado antes. */
function sdkMarkdown(text) {
    const fence = '`'.repeat(3);
    const parts = String(text || '').split(fence);
    return parts.map((p, i) => {
        if (i % 2 === 1) return '<pre>' + sdkEsc(p.replace(/^[\w+-]*\n/, '')) + '</pre>';
        return sdkEsc(p)
            .replace(/`([^`\n]+)`/g, '<code>$1</code>')
            .replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');
    }).join('');
}

class SdkTerminalInstance extends TerminalInstance {
    _connectWs(wsPort) {
        super._connectWs(wsPort);
        const socket = this.ws;
        const parentOpen = socket.onopen;
        socket.onopen = (ev) => {
            parentOpen(ev);   // manda o handshake primeiro
            if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'sdk.hello' }));
        };
        socket.onmessage = (event) => {
            if (this._disposed || socket !== this.ws) return;
            this.lastOutputTime = Date.now();
            let ev = null;
            try { ev = JSON.parse(event.data); } catch (e) { return; }
            this._sdkEvent(ev);
        };
    }

    _view() {
        if (this._sdk) return this._sdk;
        if (!document.getElementById('sdk-style')) {
            const st = document.createElement('style');
            st.id = 'sdk-style';
            st.textContent = SDK_STYLE;
            document.head.appendChild(st);
        }
        if (this.term && this.term.element) this.term.element.style.display = 'none';
        if (this._scrollBtn) this._scrollBtn.style.display = 'none';
        const root = document.createElement('div');
        root.className = 'sdk-view';
        root.innerHTML = '<div class="sdk-bar"><span class="sdk-state">SDK</span><span class="sdk-info"></span><button type="button" title="Interromper o turno">■ parar</button></div><div class="sdk-log"></div>';
        this.container.appendChild(root);
        const sdk = {
            root,
            log: root.querySelector('.sdk-log'),
            state: root.querySelector('.sdk-state'),
            info: root.querySelector('.sdk-info'),
            tools: new Map(),
            perms: new Map(),
            busy: false,
        };
        root.querySelector('button').addEventListener('click', () => this._send({ type: 'sdk.interrupt' }));
        root.addEventListener('mouseup', (e) => {
            const sel = String(window.getSelection() || '');
            if (sel) { try { navigator.clipboard.writeText(sel); } catch (err) { /* sem clipboard */ } return; }
            // clique sem seleção (fora de botão/detalhe) = começar a digitar
            if (!e.target.closest('button, summary, a')) this.focus();
        });
        // gruda no fim enquanto o usuário não rolar pra cima
        sdk.stick = true;
        const log = sdk.log;
        log.addEventListener('scroll', () => {
            if (log.clientHeight === 0) return;   // aba escondida: não decide nada
            sdk.stick = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
        });
        if (typeof ResizeObserver !== 'undefined') {
            new ResizeObserver(() => { if (sdk.stick) this._toBottom(); }).observe(log);
        }
        this._sdk = sdk;
        return sdk;
    }

    _send(obj) {
        if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
        this.ws.send(JSON.stringify(obj));
        return true;
    }

    _toBottom() {
        const v = this._view();
        v.log.scrollTop = v.log.scrollHeight;
        requestAnimationFrame(() => { if (v.stick) v.log.scrollTop = v.log.scrollHeight; });
    }

    _append(el, parent) {
        const v = this._view();
        (parent || v.log).appendChild(el);
        if (v.stick) this._toBottom();
        return el;
    }

    _div(cls, html) {
        const d = document.createElement('div');
        d.className = cls;
        d.innerHTML = html;
        return d;
    }

    _setBusy(busy) {
        const v = this._view();
        v.busy = busy;
        this._renderBar();
    }

    _renderBar() {
        const v = this._view();
        const asking = [...v.perms.values()].some((p) => !p.done);
        v.state.className = 'sdk-state ' + (asking ? 'sdk-ask' : v.busy ? 'sdk-busy' : '');
        v.state.textContent = asking ? '● aguardando aprovação' : v.busy ? '● trabalhando' : 'SDK';
    }

    _sdkEvent(ev) {
        const v = this._view();
        switch (ev.t) {
        case 'snapshot':
            if (typeof UiLog !== 'undefined') UiLog.push('sdk.snapshot', { session: this.sessionId, events: (ev.events || []).length });
            v.log.innerHTML = '';
            v.tools.clear();
            v.perms.clear();
            (ev.events || []).forEach((e) => this._sdkEvent(e));
            this._setBusy(!!ev.busy);
            v.stick = true;
            this._toBottom();
            break;
        case 'user':
            this._view().stick = true;
            this._append(this._div('sdk-msg sdk-user', sdkEsc(ev.text)
                + (ev.images ? '<span class="sdk-img">📎 ' + ev.images + (ev.images > 1 ? ' imagens' : ' imagem') + '</span>' : '')));
            this._setBusy(true);
            break;
        case 'text': {
            const d = this._div('sdk-msg sdk-text' + (ev.parent ? ' sdk-sub' : ''), sdkMarkdown(ev.text));
            this._append(d);
            break;
        }
        case 'tool': {
            const d = document.createElement('details');
            d.className = 'sdk-tool' + (ev.parent ? ' sdk-sub' : '');
            const input = String(ev.input || '');
            d.innerHTML = '<summary><span class="sdk-tname">' + sdkEsc(ev.name) + '</span> ' + sdkEsc(input.slice(0, 140)) + '</summary><pre class="sdk-in">' + sdkEsc(input) + '</pre>';
            v.tools.set(ev.id, d);
            this._append(d);
            break;
        }
        case 'tool_result': {
            const d = v.tools.get(ev.id);
            if (!d) break;
            d.classList.add(ev.is_error ? 'err' : 'ok');
            const pre = document.createElement('pre');
            pre.textContent = ev.text || '';
            d.appendChild(pre);
            break;
        }
        case 'perm': {
            const d = this._div('sdk-perm', '<div class="sdk-ptitle">Permitir ' + sdkEsc(ev.tool) + '?</div><pre>' + sdkEsc(ev.input) + '</pre>'
                + '<button type="button" class="allow" data-d="allow">Permitir</button>'
                + (ev.can_always ? '<button type="button" class="allow" data-d="always">Sempre</button>' : '')
                + '<button type="button" class="deny" data-d="deny">Negar</button>');
            const rec = { el: d, done: false };
            v.perms.set(ev.rid, rec);
            d.querySelectorAll('button').forEach((b) => b.addEventListener('click', () => {
                if (rec.done) return;
                this._send({ type: 'sdk.permission', rid: ev.rid, decision: b.dataset.d });
            }));
            this._append(d);
            this._renderBar();
            break;
        }
        case 'perm_done': {
            const rec = v.perms.get(ev.rid);
            if (rec) {
                rec.done = true;
                rec.el.classList.add('done');
                rec.el.querySelectorAll('button').forEach((b) => { b.disabled = true; });
                const label = { allow: 'permitido', always: 'sempre permitido', deny: 'negado' }[ev.decision] || ev.decision;
                rec.el.querySelector('.sdk-ptitle').textContent += '  ' + label;
            }
            this._renderBar();
            break;
        }
        case 'result': {
            const bits = [];
            if (ev.ms != null) bits.push((ev.ms / 1000).toFixed(1) + 's');
            if (ev.turns != null) bits.push(ev.turns + ' passos');
            if (ev.cache_read != null) bits.push('cache lido ' + ev.cache_read);
            if (ev.is_error) bits.push('erro');
            this._append(this._div('sdk-meta' + (ev.is_error ? ' sdk-err' : ''), sdkEsc(bits.join(' · '))));
            this._setBusy(false);
            break;
        }
        case 'task':
            if (ev.kind === 'TaskStarted') this._append(this._div('sdk-meta', '▸ ' + sdkEsc(ev.description || ev.task_type || 'tarefa')));
            break;
        case 'init':
            v.info.textContent = [ev.model, ev.mode, ev.version].filter(Boolean).join(' · ');
            break;
        case 'rate':
            if (ev.util != null) {
                v.info.title = ev.kind + ': ' + Math.round(ev.util * 100) + '%';
            }
            break;
        case 'status':
            this._append(this._div('sdk-meta', sdkEsc(ev.text)));
            break;
        case 'error':
            this._append(this._div('sdk-msg sdk-err', sdkEsc(ev.text)));
            this._setBusy(false);
            break;
        default:
            break;
        }
    }

    get status() {
        if (this.suspended) return 'suspended';
        if (!this.alive || (this._sawDisconnect && !this._wsConnected)) return 'stopped';
        return this.backendState || 'ready';
    }

    get acceptsImages() { return true; }

    sendComposerText(text, images) {
        if (!text && !(images && images.length)) return false;
        const msg = { type: 'sdk.prompt', text: text || '' };
        if (images && images.length) msg.images = images;
        const ok = this._send(msg);
        if (ok) this.lastUserMessageTime = Date.now();
        return ok;
    }

    sendPaste(text) {
        return this.sendComposerText(text);
    }

    fit() {
        // sem grade de terminal; o App chama ao mostrar a aba: é a hora de ir pro fim
        if (this._sdk && this._sdk.stick) this._toBottom();
    }

    repaint() { /* nada a repintar */ }

    async restart() { return false; }

    focus() {
        // aba SDK não tem terminal pra digitar: o composer é a entrada, então abre se estiver minimizado
        const sp = window.app && window.app.splitter;
        if (sp && sp._collapsed) sp.setCollapsed(false);
        const ta = document.getElementById('composer-textarea');
        if (ta && !ta.disabled) ta.focus();
    }
}

if (typeof window !== 'undefined') window.SdkTerminalInstance = SdkTerminalInstance;
