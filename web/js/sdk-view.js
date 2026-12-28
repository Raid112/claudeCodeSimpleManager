/**
 * Aba claude da instância SDK (main.py --sdk, Docs/plans/2026-12-14-cm-sdk.md).
 *
 * Mesmo contrato do TerminalInstance pro App (status, backendState, sendComposerText,
 * dispose...), mas o websocket traz eventos JSON de terminal/sdk_session.py em vez de bytes
 * de terminal, e não existe xterm (_createTerm).
 *
 * Só a aba na tela desenha. Uma que nunca apareceu não pede nem o histórico; uma que saiu da
 * tela guarda os eventos e desenha todos de uma vez quando volta (_hold, setVisible).
 */

const SDK_STYLE = `
.sdk-view { position:absolute; inset:0; display:flex; flex-direction:column; background:var(--bg-primary); font-family:var(--font-mono); font-size:13px; color:var(--text-primary); }
.sdk-bar { display:flex; align-items:center; gap:10px; padding:4px 10px; border-bottom:1px solid var(--border-dim); color:var(--text-dim); font-size:11px; min-height:24px; }
.sdk-bar .sdk-busy { color:var(--status-active); }
.sdk-bar .sdk-asking { color:var(--status-tooluse); }
.sdk-bar button { background:none; border:1px solid var(--border-dim); color:var(--text-secondary); font:inherit; padding:1px 8px; cursor:pointer; }
.sdk-bar button:hover { border-color:var(--danger); color:var(--danger); }
.sdk-log { flex:1; overflow-y:auto; padding:10px 14px 30px; background:var(--bg-primary); contain:strict; } /* o que muda no log não refaz layout nem pintura da aba em volta; com o fundo opaco a rolagem fica no compositor */
.sdk-msg { margin:8px 0; white-space:pre-wrap; word-break:break-word; line-height:1.45; }
.sdk-user { border-left:2px solid var(--text-secondary); padding:4px 10px; color:var(--text-secondary); background:var(--bg-tertiary); }
.sdk-steer { display:block; font-size:11px; opacity:.7; margin-top:2px; }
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
.sdk-live::after { content:'▍'; color:var(--status-active); }
.sdk-tgroup { margin:4px 0; }
.sdk-tgroup > summary { cursor:pointer; color:var(--text-dim); font-size:12px; list-style:none; padding:2px 0; }
.sdk-tgroup > summary::before { content:'▸ '; }
.sdk-tgroup[open] > summary::before { content:'▾ '; }
.sdk-diff { margin:4px 0 0; font-size:12px; max-height:360px; overflow:auto; }
.sdk-diff .f { color:var(--text-secondary); margin-top:4px; }
.sdk-diff pre { margin:0; padding:2px 6px; white-space:pre-wrap; word-break:break-word; }
.sdk-diff .del { background:rgba(255,80,80,.12); color:#ff9d9d; }
.sdk-diff .add { background:rgba(0,255,136,.10); color:#8dffc4; }
.sdk-q { margin:8px 0; border:1px solid var(--status-waiting); padding:6px 10px; }
.sdk-q .q { color:var(--status-waiting); margin:6px 0 4px; }
.sdk-q .q small { color:var(--text-dim); margin-left:6px; }
.sdk-q label { display:block; cursor:pointer; padding:2px 0; }
.sdk-q label small { color:var(--text-dim); margin-left:8px; }
.sdk-q input[type=text] { background:var(--bg-tertiary); border:1px solid var(--border-dim); color:var(--text-primary); font:inherit; padding:2px 6px; width:60%; }
.sdk-q button { margin:6px 8px 0 0; background:none; border:1px solid var(--border-dim); color:var(--text-primary); font:inherit; padding:2px 10px; cursor:pointer; }
.sdk-q button.allow:hover { border-color:var(--status-ready); color:var(--status-ready); }
.sdk-q.done { border-color:var(--border-dim); opacity:.6; }
.sdk-cache { color:var(--text-dim); }
.sdk-bang { margin:8px 0; border-left:2px solid #ff6ac1; background:var(--bg-tertiary); padding:4px 10px; }
.sdk-bang .cmd { color:#ff6ac1; white-space:pre-wrap; word-break:break-word; }
.sdk-bang .cwd { color:var(--text-dim); font-size:11px; margin-left:8px; }
.sdk-bang pre { margin:4px 0 0; white-space:pre-wrap; word-break:break-word; color:var(--text-secondary); max-height:300px; overflow:auto; }
.sdk-bang.err pre { color:var(--danger); }
.sdk-bang .run { color:var(--text-dim); font-size:11px; }
.sdk-bar select { background:var(--bg-secondary); color:var(--text-secondary); border:1px solid var(--border-dim); font:inherit; padding:0 2px; cursor:pointer; }
.sdk-bar select[data-k="model"] { margin-left:auto; }
.sdk-bar select:hover { border-color:var(--text-dim); }
.sdk-agent .sdk-aline { color:var(--text-primary); }
.sdk-agent .sdk-astep { display:block; margin-left:16px; color:var(--text-dim); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.sdk-agent .sdk-asum { color:var(--text-secondary); }
.sdk-agent .sdk-abody { margin-top:4px; border-left:1px solid var(--border-dim); padding-left:6px; }
.sdk-agent .sdk-abody .sdk-sub { margin-left:0; }
.sdk-agentchip { position:relative; color:var(--status-active); cursor:pointer; border:1px solid var(--border-dim); padding:0 6px; }
.sdk-agentchip:hover { border-color:var(--status-active); }
.sdk-agentlist { position:absolute; top:100%; left:0; z-index:20; min-width:260px; max-width:420px; background:var(--bg-secondary); border:1px solid var(--border-dim); padding:4px 0; }
.sdk-agentlist div { padding:2px 10px; color:var(--text-secondary); cursor:pointer; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.sdk-agentlist div:hover { background:var(--bg-hover); color:var(--text-primary); }
.sdk-ctx { color:var(--text-dim); }
.sdk-ctx.low { color:var(--status-tooluse); }
.sdk-ctx.gone { color:var(--danger); }
.sdk-cache.low { color:var(--status-tooluse); }
.sdk-cache.gone { color:var(--danger); }
`;

function sdkEsc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/** 41300 -> "41k", 1234 -> "1.2k", 900 -> "900". */
function sdkFmtTok(n) {
    n = Number(n);
    if (!isFinite(n) || n < 0) return '0';
    if (n < 1000) return String(Math.round(n));
    return (n < 10000 ? (n / 1000).toFixed(1) : String(Math.round(n / 1000))) + 'k';
}

/** 75 -> "1m15s", 12 -> "12s". */
function sdkFmtDur(sec) {
    sec = Math.max(0, Math.floor(Number(sec) || 0));
    return sec < 60 ? sec + 's' : Math.floor(sec / 60) + 'm' + String(sec % 60).padStart(2, '0') + 's';
}

/** Linha de resumo do card de agent: "nome · tipo · 12s · 3 tools · 41k tok". `nowS` em segundos. */
function sdkAgentLine(a, nowS) {
    const bits = [a.name || 'agent'];
    if (a.type) bits.push(a.type);
    const running = !a.status || a.status === 'running';
    const secs = running ? (a.started_ts ? nowS - a.started_ts : (a.ms || 0) / 1000) : (a.ms != null ? a.ms / 1000 : 0);
    bits.push(sdkFmtDur(secs));
    if (a.tool_uses != null) bits.push(a.tool_uses + (a.tool_uses === 1 ? ' tool' : ' tools'));
    if (a.tokens != null) bits.push(sdkFmtTok(a.tokens) + ' tok');
    return bits.join(' · ');
}

/** Texto do estado na barra durante o turno: "● trabalhando 23s · pensando ~1.2k tok". */
function sdkWorkText(elapsedS, thinkTokens) {
    let t = '● trabalhando';
    if (elapsedS != null) t += ' ' + sdkFmtDur(elapsedS);
    if (thinkTokens > 0) t += ' · pensando ~' + sdkFmtTok(thinkTokens) + ' tok';
    return t;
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

// seletores da barra: modelo e permissão trocam ao vivo (set_model / set_permission_mode);
// effort só entra no connect, então o processo é solto e o próximo prompt retoma com ele
const SDK_SELECTS = '<select data-k="model" title="Modelo desta aba (troca na hora)"><option value="">modelo padrão</option><option value="fable">fable</option><option value="opus">opus</option><option value="sonnet">sonnet</option><option value="haiku">haiku</option></select><select data-k="permission_mode" title="Modo de permissão desta aba (troca na hora)"><option value="">modo padrão</option><option value="default">pedir</option><option value="acceptEdits">aceitar edições</option><option value="plan">plano</option><option value="auto">auto</option><option value="bypassPermissions">sem pedir</option></select><select data-k="effort" title="Raciocínio (effort): vale a partir do próximo prompt"><option value="">effort padrão</option><option value="low">low</option><option value="medium">medium</option><option value="high">high</option><option value="xhigh">xhigh</option><option value="max">max</option></select><select data-k="steer" title="Mensagem mandada com o turno rodando (o Hermes sempre espera na fila)"><option value="steer">steer: entra no turno</option><option value="now">now: corta o turno</option><option value="later">later: fila</option></select>';

/** Até onde o texto que está chegando já não muda: o fim da última linha fora de um bloco de
 *  código. sdkMarkdown(antes) + sdkMarkdown(depois) === sdkMarkdown(tudo) nesse ponto, porque o
 *  código inline e o negrito não atravessam linha. */
function sdkStableEnd(text) {
    const fence = '`'.repeat(3);
    let end = text.lastIndexOf('\n') + 1;
    while (end > 0) {
        let fences = 0;
        for (let i = text.indexOf(fence); i >= 0 && i < end; i = text.indexOf(fence, i + 3)) fences++;
        if (fences % 2 === 0) return end;
        // dentro de um bloco aberto: tenta antes de onde ele começou
        end = text.lastIndexOf('\n', text.lastIndexOf(fence, end - 1)) + 1;
    }
    return 0;
}

const SDK_HELD_MAX = 2000;   // eventos guardados de uma aba fora da tela; mais que isso, snapshot novo

class SdkTerminalInstance extends TerminalInstance {
    /** Não há terminal: o que o App pergunta ao `.term` (tamanho, rolagem) responde daqui. */
    _createTerm(opts) {
        const nothing = () => {};
        return {
            cols: opts.cols || 120, rows: opts.rows || 30, element: null, modes: {},
            buffer: { active: { viewportY: 0, baseY: 0 } },
            write: nothing, reset: nothing, refresh: nothing, focus: nothing, scrollToLine: nothing,
            scrollToBottom: nothing, dispose: nothing, hasSelection: () => false, getSelection: () => '',
        };
    }

    _openTerm() { this._opened = false; }

    get _outputDrivesStatus() { return false; }

    _connectWs(wsPort) {
        super._connectWs(wsPort);
        const socket = this.ws;
        const parentOpen = socket.onopen;
        socket.onopen = (ev) => {
            parentOpen(ev);   // manda o handshake primeiro
            this._needsSnapshot = true;
            this._held = [];
            if (this._visible) this._askSnapshot();
        };
        socket.onmessage = (event) => {
            if (this._disposed || socket !== this.ws) return;
            this.lastOutputTime = Date.now();
            let got = null;
            try { got = JSON.parse(event.data); } catch (e) { return; }
            const events = Array.isArray(got) ? got : [got];   // SdkSession.read_batch
            if (this._visible) this._apply(events);
            else events.forEach((ev) => this._hold(ev));
        };
    }

    _askSnapshot() {
        if (this._send({ type: 'sdk.hello' })) this._needsSnapshot = false;
    }

    setVisible(visible) {
        const was = this._visible;
        super.setVisible(visible);
        if (visible === was) return;
        if (!visible) { if (this._sdk) this._ensureTick(); return; }
        if (this._needsSnapshot) this._askSnapshot();
        const held = this._held || [];
        this._held = [];
        this._apply(held);
        this._renderCache();
    }

    /** Evento de uma aba fora da tela: fica guardado, na ordem, até ela aparecer. */
    _hold(ev) {
        if (ev.ts && (ev.t === 'user' || ev.t === 'result')) this._stampTime(ev.ts);   // o timer de cache na barra
        if (this._needsSnapshot) return;   // o snapshot pedido ao aparecer traz tudo
        const held = this._held;
        const last = held[held.length - 1];
        if (ev.t === 'snapshot') { this._held = [ev]; return; }
        if (last && last.t === 'delta') {
            if (ev.t === 'delta') { last.text = (last.text || '') + (ev.text || ''); return; }
            if (ev.t === 'text' && !ev.parent) held.pop();   // o texto inteiro substitui os pedaços
        }
        held.push(ev);
        if (held.length > SDK_HELD_MAX) { this._held = []; this._needsSnapshot = true; }
    }

    /** Aplica os eventos e só depois mede a tela, uma vez. */
    _apply(events) {
        if (!events.length) return;
        const v = this._view();
        for (const ev of events) this._handle(ev);
        v.dirtyGroups.forEach((g) => this._drawGroup(g));
        v.dirtyGroups.clear();
        if (v.barDirty) { v.barDirty = false; this._drawBar(); }
    }

    /** O App chama de tempos em tempos na aba da tela. */
    updateLabels() { this._renderCache(); }

    /** O usuário começou a escrever pra esta aba: o backend conecta agora, não no Enter
     *  (SdkSession._warm). Sem token: conectar não manda mensagem. */
    warm() {
        const now = Date.now();
        if (now - (this._warmedAt || 0) < 60000) return;
        if (this._send({ type: 'sdk.warm' })) this._warmedAt = now;
    }

    _view() {
        if (this._sdk) return this._sdk;
        if (!document.getElementById('sdk-style')) {
            const st = document.createElement('style');
            st.id = 'sdk-style';
            st.textContent = SDK_STYLE;
            document.head.appendChild(st);
        }
        const root = document.createElement('div');
        root.className = 'sdk-view';
        root.innerHTML = '<div class="sdk-bar"><span class="sdk-state">SDK</span><span class="sdk-agentchip" hidden title="Agents vivos"><span class="sdk-agentn"></span></span><span class="sdk-info"></span><span class="sdk-ctx" title="Contexto usado"></span><span class="sdk-cache"></span>' + SDK_SELECTS + '<button type="button" class="sdk-stop" title="Interromper o turno">■ parar</button></div><div class="sdk-log"></div>';
        this.container.appendChild(root);
        const sdk = {
            root,
            log: root.querySelector('.sdk-log'),
            state: root.querySelector('.sdk-state'),
            chip: root.querySelector('.sdk-agentchip'),
            chipN: root.querySelector('.sdk-agentn'),
            info: root.querySelector('.sdk-info'),
            cache: root.querySelector('.sdk-cache'),
            ctx: root.querySelector('.sdk-ctx'),
            sel: {
                model: root.querySelector('select[data-k="model"]'),
                permission_mode: root.querySelector('select[data-k="permission_mode"]'),
                effort: root.querySelector('select[data-k="effort"]'),
                steer: root.querySelector('select[data-k="steer"]'),
            },
            live: null,          // bolha do texto chegando (deltas)
            liveText: '',
            liveTail: null,      // o pedaço dela que ainda muda; antes dele, liveDone caracteres prontos
            liveDone: 0,
            group: null,         // grupo de tools seguidas aberto
            tools: new Map(),
            perms: new Map(),
            busy: false,
            agents: new Map(),   // task_id -> {a, card}
            turnStart: null,     // ms; zera no result
            think: 0,
            tick: 0,
            dirtyGroups: new Set(),   // redesenhados uma vez no fim do _apply
            barDirty: false,
            raf: 0,              // _drawSoon
            wantBottom: false,
            top: 0,              // última posição de rolagem vista
        };
        sdk.chip.addEventListener('click', (e) => { e.stopPropagation(); this._toggleAgentList(); });
        root.addEventListener('click', (e) => { if (!e.target.closest('.sdk-agentchip')) this._closeAgentList(); });
        root.querySelector('.sdk-stop').addEventListener('click', () => this._send({ type: 'sdk.interrupt' }));
        for (const s of Object.values(sdk.sel)) {
            s.addEventListener('change', () => {
                this._send({ type: 'sdk.config', [s.dataset.k]: s.value || null });
                this.focus();   // select focado faz type-ahead: o próximo prompt trocaria a opção
            });
        }
        root.addEventListener('mouseup', (e) => {
            const sel = String(window.getSelection() || '');
            if (sel) { try { navigator.clipboard.writeText(sel); } catch (err) { /* sem clipboard */ } return; }
            // clique sem seleção (fora de botão/detalhe) = começar a digitar
            if (!e.target.closest('button, summary, a, input, label, textarea, select, .sdk-q, .sdk-perm')) this.focus();
        });
        // gruda no fim enquanto o usuário não rolar pra cima
        sdk.stick = true;
        const log = sdk.log;
        log.addEventListener('scroll', () => {
            if (log.clientHeight === 0) return;   // aba escondida: não decide nada
            const gap = log.scrollHeight - log.scrollTop - log.clientHeight;
            if (gap < 80) sdk.stick = true;
            else if (log.scrollTop < sdk.top - 1) sdk.stick = false;   // subiu: foi o leitor
            sdk.top = log.scrollTop;   // parado com mais texto embaixo: a rolagem está a caminho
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

    /** O texto ao vivo e a rolagem saem no mesmo quadro, uma vez: medir a altura a cada evento
     *  refazia o layout do log inteiro, e rolar no quadro seguinte desenhava tudo duas vezes. */
    _drawSoon() {
        const v = this._view();
        if (v.raf) return;
        v.raf = requestAnimationFrame(() => {
            v.raf = 0;
            if (v.live) this._renderLive();
            if (v.wantBottom && v.stick) v.log.scrollTop = v.log.scrollHeight;
            v.wantBottom = false;
        });
    }

    _toBottom() {
        this._view().wantBottom = true;
        this._drawSoon();
    }

    _append(el, parent) {
        const v = this._view();
        // card de permissão/pergunta não quebra o grupo: a tool dele continua lá dentro
        if (!parent && /\bsdk-(user|text|meta|err)\b/.test(el.className)) this._closeGroup();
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

    _setBusy(busy, bg) {
        const v = this._view();
        if (bg !== undefined) v.bg = bg || 0;
        v.busy = busy || v.bg > 0;
        if (busy) { if (!v.turnStart) v.turnStart = Date.now(); } else { v.turnStart = null; v.think = 0; }
        this._renderBar();
        this._ensureTick();
    }

    _runningAgents() {
        return [...this._view().agents.values()].filter((r) => r.a.status === 'running');
    }

    /** Um timer de 1s só enquanto há turno ou agent rodando. */
    _ensureTick() {
        const v = this._view();
        const need = this._visible && (v.busy || this._runningAgents().length > 0);
        if (need && !v.tick) v.tick = setInterval(() => this._tick(), 1000);
        else if (!need && v.tick) { clearInterval(v.tick); v.tick = 0; }
    }

    _tick() {
        if (this._disposed) { clearInterval(this._view().tick); return; }
        this._drawBar();
        this._runningAgents().forEach((r) => this._renderAgent(r));
        this._ensureTick();
    }

    /** Pede o redesenho da barra: sai no fim do _apply, uma vez pra todos os eventos do lote. */
    _renderBar() {
        this._view().barDirty = true;
    }

    _drawBar() {
        const v = this._view();
        const asking = [...v.perms.values()].some((p) => !p.done);
        const question = [...v.perms.values()].some((p) => !p.done && p.el.classList.contains('sdk-q'));
        v.state.className = 'sdk-state ' + (asking ? 'sdk-asking' : v.busy ? 'sdk-busy' : '');
        const work = sdkWorkText(v.turnStart ? (Date.now() - v.turnStart) / 1000 : null, v.think);
        const live = this._runningAgents();
        const n = Math.max(live.length, v.bg || 0);
        v.chip.hidden = n === 0;
        if (n) v.chipN.textContent = n + (n > 1 ? ' agents' : ' agent');
        else this._closeAgentList();
        v.state.textContent = question ? '● pergunta pra você' : asking ? '● aguardando aprovação' : v.busy ? work : 'SDK';
    }

    _closeAgentList() {
        const l = this._view().chip.querySelector('.sdk-agentlist');
        if (l) l.remove();
    }

    _toggleAgentList() {
        const v = this._view();
        if (v.chip.querySelector('.sdk-agentlist')) { this._closeAgentList(); return; }
        const list = this._div('sdk-agentlist', '');
        const live = this._runningAgents();
        if (!live.length) list.appendChild(this._div('', 'agent em background (sem detalhes)'));
        live.forEach((r) => {
            const row = this._div('', sdkEsc(r.a.name || 'agent') + (r.a.step ? ' · ' + sdkEsc(r.a.step) : ''));
            row.addEventListener('click', (e) => {
                e.stopPropagation();
                this._closeAgentList();
                if (r.card) { r.card.open = true; v.stick = false; r.card.scrollIntoView({ block: 'center' }); }
            });
            list.appendChild(row);
        });
        v.chip.appendChild(list);
    }

    /** Card do Agent vira card de agent: linha de resumo + passo atual + corpo com o que o subagent fez. */
    _makeAgentCard(d, info) {
        d.classList.add('sdk-agent');
        d.dataset.name = 'Agent';
        const sum = d.querySelector('summary');
        sum.innerHTML = '<span class="sdk-aline"></span><span class="sdk-astep"></span>';
        const body = document.createElement('div');
        body.className = 'sdk-abody';
        d.appendChild(body);
        d._abody = body;
        d._ainfo = info || {};
        sum.querySelector('.sdk-aline').textContent = [d._ainfo.description || 'agent', d._ainfo.subagent_type].filter(Boolean).join(' · ');
    }

    _renderAgent(r) {
        const a = r.a, c = r.card;
        if (!c) return;
        c.querySelector('.sdk-aline').textContent = sdkAgentLine(a, Date.now() / 1000);
        const running = a.status === 'running';
        const step = c.querySelector('.sdk-astep');
        if (running) step.textContent = a.step ? a.step : '';
        else step.innerHTML = '<span class="sdk-asum">' + sdkEsc(a.summary ? a.summary.slice(0, 200) : a.status) + '</span>';
        if (!running) {
            c.classList.remove('ok', 'err');
            c.classList.add(a.status === 'completed' ? 'ok' : 'err');
        }
    }

    _agentEvent(a) {
        const v = this._view();
        if (!a || !a.task_id) return;
        let r = v.agents.get(a.task_id);
        if (!r) { r = { a, card: null }; v.agents.set(a.task_id, r); }
        r.a = a;
        if (!r.card) {
            let card = a.tool_use_id ? v.tools.get(a.tool_use_id) : null;
            if (!card || !card._abody) {
                // background agent sem o card da tool (snapshot cortado): card avulso
                card = document.createElement('details');
                card.className = 'sdk-tool';
                card.innerHTML = '<summary></summary>';
                this._makeAgentCard(card, { description: a.name, subagent_type: a.type });
                if (a.tool_use_id) v.tools.set(a.tool_use_id, card);
                this._closeGroup();
                this._append(card);
            }
            r.card = card;
            card._atask = a.task_id;
        }
        this._renderAgent(r);
        this._renderBar();
        this._ensureTick();
    }

    /** Onde entra o que o subagent fez: dentro do card do Agent pai, se ele existe. */
    _agentBody(parentId) {
        const c = parentId ? this._view().tools.get(parentId) : null;
        return c && c._abody ? c._abody : null;
    }

    /** Tools seguidas viram um grupo: "4 ferramentas: Bash ×3 · Read". Fecha sozinho quando
     *  algo que não é tool entra depois, se tiver 3 ou mais. */
    _toolInGroup(card) {
        const v = this._view();
        if (!v.group) {
            const g = document.createElement('details');
            g.className = 'sdk-tgroup';
            g.open = true;
            g.innerHTML = '<summary></summary>';
            v.log.appendChild(g);
            v.group = { el: g, cards: [] };
        }
        v.group.cards.push(card);
        card._group = v.group;
        v.group.el.appendChild(card);
        this._renderGroup(v.group);
        if (v.stick) this._toBottom();
    }

    _renderGroup(g) {
        if (g) this._view().dirtyGroups.add(g);
    }

    _drawGroup(g) {
        const counts = new Map();
        let running = 0, errors = 0;
        g.cards.forEach((c) => {
            const n = c.dataset.name || '?';
            counts.set(n, (counts.get(n) || 0) + 1);
            if (!c.classList.contains('ok') && !c.classList.contains('err')) running++;
            if (c.classList.contains('err')) errors++;
        });
        const parts = [...counts].map(([n, k]) => k > 1 ? n + ' ×' + k : n).join(' · ');
        const st = running ? ' (' + running + ' rodando)' : errors ? ' (' + errors + ' com erro)' : '';
        g.el.querySelector('summary').textContent = g.cards.length + (g.cards.length > 1 ? ' ferramentas: ' : ' ferramenta: ') + parts + st;
    }

    _closeGroup() {
        const v = this._view();
        const g = v.group;
        if (!g) return;
        v.group = null;
        if (g.cards.length >= 3) g.el.open = false;
    }

    /** Só o fim do texto ainda muda: o que já fechou linha é desenhado uma vez e fica. Refazer
     *  a bolha inteira a cada quadro custava mais quanto maior a resposta. */
    _renderLive() {
        const v = this._view();
        if (!v.liveTail) {
            v.liveTail = document.createElement('span');
            v.live.appendChild(v.liveTail);
        }
        const rest = v.liveText.slice(v.liveDone);
        const end = sdkStableEnd(rest);
        if (end) {
            v.liveTail.insertAdjacentHTML('beforebegin', sdkMarkdown(rest.slice(0, end)));
            v.liveDone += end;
        }
        v.liveTail.innerHTML = sdkMarkdown(rest.slice(end));
        v.wantBottom = true;
    }

    _dropLive() {
        const v = this._view();
        if (v.live) v.live.remove();
        v.live = null;
        v.liveTail = null;
        v.liveDone = 0;
        v.liveText = '';
    }

    /** Cache do prompt (TTL 1h nas abas SDK) contado da última chamada à API. */
    _renderCache() {
        const v = this._sdk;
        if (!v) return;
        const left = this.cacheRemainingMs;
        if (left == null) { v.cache.textContent = ''; return; }
        if (left <= 0) { v.cache.textContent = 'cache expirado'; v.cache.className = 'sdk-cache gone'; return; }
        const min = Math.ceil(left / 60000);
        v.cache.textContent = 'cache ' + min + 'min';
        v.cache.title = 'Prompt cache expira às ' + new Date(Date.now() + left).toLocaleTimeString().slice(0, 5);
        v.cache.className = 'sdk-cache' + (min <= 10 ? ' low' : '');
    }

    _stampTime(ts) {
        const ms = ts * 1000;
        if (!this.lastUserMessageTime || ms > this.lastUserMessageTime) this.lastUserMessageTime = ms;
    }

    _stamp(ts) {
        if (!ts) return;
        this._stampTime(ts);
        this._renderCache();
    }

    /** O estado no backend já foi escrito antes do evento. Com o push ele chega sozinho; sem, puxa
     *  agora em vez de esperar o poll. */
    _kickStatus() {
        if (this._kickT || (window.app && window.app.push && window.app.push.up)) return;
        this._kickT = setTimeout(() => { this._kickT = 0; if (window.app) window.app.refreshStatus(); }, 50);
    }

    _diffHtml(diff) {
        return '<div class="sdk-diff">' + diff.map((d) => {
            const del = d.old ? '<pre class="del">' + sdkEsc(d.old.split('\n').map((l) => '- ' + l).join('\n')) + '</pre>' : '';
            const add = d.new ? '<pre class="add">' + sdkEsc(d.new.split('\n').map((l) => '+ ' + l).join('\n')) + '</pre>' : '';
            return '<div class="f">' + sdkEsc(d.file) + '</div>' + del + add;
        }).join('') + '</div>';
    }

    _askCard(ev) {
        const v = this._view();
        const qs = Array.isArray(ev.questions) ? ev.questions : [];
        const d = this._div('sdk-q', '');
        let html = '';
        qs.forEach((q, qi) => {
            const multi = !!q.multiSelect;
            html += '<div class="q">' + sdkEsc(q.question) + (q.header ? '<small>' + sdkEsc(q.header) + '</small>' : '') + '</div>';
            (q.options || []).forEach((o) => {
                html += '<label><input type="' + (multi ? 'checkbox' : 'radio') + '" name="q' + qi + '" value="' + sdkEsc(o.label) + '"> '
                    + sdkEsc(o.label) + (o.description ? '<small>' + sdkEsc(o.description) + '</small>' : '') + '</label>';
            });
            html += '<label>outro: <input type="text" data-q="' + qi + '" placeholder="resposta livre"></label>';
        });
        html += '<button type="button" class="allow" data-a="send">Responder</button><button type="button" data-a="skip">Dispensar</button>';
        d.innerHTML = html;
        const rec = { el: d, done: false };
        v.perms.set(ev.rid, rec);
        d.querySelector('[data-a=send]').addEventListener('click', () => {
            if (rec.done) return;
            const answers = {};
            qs.forEach((q, qi) => {
                const free = d.querySelector('input[type=text][data-q="' + qi + '"]').value.trim();
                const picked = [...d.querySelectorAll('input[name="q' + qi + '"]:checked')].map((i) => i.value);
                if (free) picked.push(free);
                if (picked.length) answers[q.question] = picked.join(', ');
            });
            if (!Object.keys(answers).length) return;
            this._send({ type: 'sdk.answer', rid: ev.rid, answers });
        });
        d.querySelector('[data-a=skip]').addEventListener('click', () => {
            if (!rec.done) this._send({ type: 'sdk.permission', rid: ev.rid, decision: 'deny' });
        });
        this._append(d);
        this._renderBar();
    }

    _sdkEvent(ev) { this._apply([ev]); }

    /** Um evento, dentro de um _apply. */
    _handle(ev) {
        const v = this._view();
        switch (ev.t) {
        case 'commands':
            this._commands = Array.isArray(ev.list) ? ev.list : [];
            break;
        case 'snapshot':
            if (Array.isArray(ev.commands) && ev.commands.length) this._commands = ev.commands;
            if (typeof UiLog !== 'undefined') UiLog.push('sdk.snapshot', { session: this.sessionId, events: (ev.events || []).length });
            v.log.innerHTML = '';
            v.tools.clear();
            v.bangs = new Map();
            v.agents.clear();
            v.perms.clear();
            v.group = null;
            v.dirtyGroups.clear();
            this._dropLive();
            (ev.events || []).forEach((e) => this._handle(e));
            (ev.agents || []).forEach((a) => this._agentEvent(a));
            this._setBusy(!!ev.busy, ev.bg || 0);
            v.stick = true;
            this._toBottom();
            break;
        case 'user':
            this._view().stick = true;
            this._dropLive();
            this._stamp(ev.ts);
            this._append(this._div('sdk-msg sdk-user', this._userHtml(ev.text)
                + (ev.images ? '<span class="sdk-img">📎 ' + ev.images + (ev.images > 1 ? ' imagens' : ' imagem') + '</span>' : '')
                + (ev.steer ? '<span class="sdk-steer">' + (ev.steer === 'now' ? '↳ corta o turno no próximo fim de tool' : '↳ no meio do turno') + '</span>' : '')));
            if (!ev.steer) {   // injetada no meio do turno: o relógio do turno segue
                v.turnStart = ev.ts ? ev.ts * 1000 : Date.now();
                v.think = 0;
            }
            this._setBusy(true);
            break;
        case 'bang': {
            v.stick = true;
            const d = this._div('sdk-bang', '<span class="cmd">! ' + sdkEsc(ev.cmd) + '</span><div class="run">rodando...</div>');
            d.title = 'Modo bash (como o ! do Claude Code): roda no Git Bash sem o modelo; a saída vai junto no próximo prompt.'
                + (ev.cwd ? ' Pasta: ' + ev.cwd : '');
            v.bangs = v.bangs || new Map();
            v.bangs.set(ev.id, d);
            this._closeGroup();
            this._append(d);
            break;
        }
        case 'bang_out': {
            const d = v.bangs && v.bangs.get(ev.id);
            if (!d) break;
            const run = d.querySelector('.run');
            if (run) run.remove();
            if (ev.code) d.classList.add('err');
            const pre = document.createElement('pre');
            pre.textContent = (ev.text || '') + (ev.code ? (ev.text ? '\n' : '') + '(exit ' + ev.code + ')' : '');
            if (pre.textContent) d.appendChild(pre);
            if (ev.cwd) d.querySelector('.cmd').insertAdjacentHTML('afterend', '<span class="cwd">→ ' + sdkEsc(ev.cwd) + '</span>');
            if (v.stick) this._toBottom();
            break;
        }
        case 'think':
            v.think = Math.max(v.think, Number(ev.tokens) || 0);
            this._renderBar();
            break;
        case 'agent':
            this._agentEvent(ev);
            break;
        case 'delta':
            if (!v.live) {
                v.live = this._div('sdk-msg sdk-text sdk-live', '');
                this._append(v.live);
            }
            v.liveText += ev.text || '';
            this._drawSoon();
            break;
        case 'text': {
            if (!ev.parent) this._dropLive();
            const d = this._div('sdk-msg sdk-text' + (ev.parent ? ' sdk-sub' : ''), sdkMarkdown(ev.text));
            const body = this._agentBody(ev.parent);
            if (body) body.appendChild(d); else this._append(d);
            break;
        }
        case 'tool': {
            const d = document.createElement('details');
            d.className = 'sdk-tool' + (ev.parent ? ' sdk-sub' : '');
            d.dataset.name = ev.name || '?';
            const input = String(ev.input || '');
            const diff = Array.isArray(ev.diff) && ev.diff.length ? ev.diff : null;
            const head = diff ? (diff[0].file || '') : input.slice(0, 140);
            d.innerHTML = '<summary><span class="sdk-tname">' + sdkEsc(ev.name) + '</span> ' + sdkEsc(head) + '</summary>'
                + (diff ? this._diffHtml(diff) : '<pre class="sdk-in">' + sdkEsc(input) + '</pre>');
            if (diff) d.open = true;
            v.tools.set(ev.id, d);
            if (!ev.parent) this._dropLive();
            if (ev.name === 'Agent') {
                let info = null;
                try { info = JSON.parse(input); } catch (e) {
                    // input cortado em INPUT_MAX (prompt longo): o JSON quebra, os campos curtos do começo não
                    const pick = (k) => { const mm = input.match(new RegExp('"' + k + '"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)"')); return mm ? mm[1] : null; };
                    info = { description: pick('description'), subagent_type: pick('subagent_type') };
                }
                this._makeAgentCard(d, info);
            }
            const body = this._agentBody(ev.parent);
            if (body) body.appendChild(d); else this._toolInGroup(d);
            break;
        }
        case 'tool_result': {
            const d = v.tools.get(ev.id);
            if (!d) break;
            d.classList.add(ev.is_error ? 'err' : 'ok');
            const pre = document.createElement('pre');
            pre.textContent = ev.text || '';
            d.appendChild(pre);
            if (d._group) this._renderGroup(d._group);
            if (d._abody) d.appendChild(pre);   // resultado depois do corpo do agent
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
            this._kickStatus();
            break;
        }
        case 'ask':
            this._askCard(ev);
            this._kickStatus();
            break;
        case 'perm_done': {
            const rec = v.perms.get(ev.rid);
            if (rec) {
                rec.done = true;
                rec.el.classList.add('done');
                rec.el.querySelectorAll('button').forEach((b) => { b.disabled = true; });
                rec.el.querySelectorAll('input').forEach((i) => { i.disabled = true; });
                const label = { allow: 'permitido', always: 'sempre permitido', deny: 'negado', answered: 'respondido' }[ev.decision] || ev.decision;
                const title = rec.el.querySelector('.sdk-ptitle') || rec.el.querySelector('.q');
                if (title) title.textContent += '  ' + label;
            }
            this._renderBar();
            this._kickStatus();
            break;
        }
        case 'result': {
            this._dropLive();
            v.think = 0;
            this._stamp(ev.ts);
            const bits = [];
            if (ev.ms != null) bits.push((ev.ms / 1000).toFixed(1) + 's');
            if (ev.turns != null) bits.push(ev.turns + ' passos');
            if (ev.cache_read != null) bits.push('cache lido ' + ev.cache_read);
            if (ev.is_error) bits.push('erro');
            this._append(this._div('sdk-meta' + (ev.is_error ? ' sdk-err' : ''), sdkEsc(bits.join(' · '))));
            this._setBusy(false);
            this._kickStatus();
            break;
        }
        case 'busy':
            this._setBusy(!!ev.busy, ev.bg || 0);
            this._kickStatus();
            break;
        case 'task':
            // o card do agent (evento "agent") substitui a linha "▸ descrição" de antes
            break;
        case 'init':
            if (typeof ev.ultrathink === 'boolean') this._ultrathink = ev.ultrathink;
            v.info.textContent = ev.model || '';
            v.info.title = ev.version ? 'Claude Code ' + ev.version : '';
            if (ev.mode) this._setSel('permission_mode', ev.mode);
            break;
        case 'config':
            this._setSel('model', ev.model);
            this._setSel('permission_mode', ev.mode);
            this._setSel('effort', ev.effort);
            this._setSel('steer', ev.steer || 'steer');
            break;
        case 'ctx': {
            const pct = Math.round(ev.pct);
            v.ctx.textContent = 'ctx ' + pct + '%';
            if (ev.total != null && ev.max != null) v.ctx.title = 'Contexto usado: ' + ev.total + ' de ' + ev.max + ' tokens';
            v.ctx.className = 'sdk-ctx' + (pct >= 90 ? ' gone' : pct >= 70 ? ' low' : '');
            break;
        }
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

    _setSel(k, value) {
        const s = this._view().sel[k];
        if (!s) return;
        const v = value || '';
        if (v && !Array.from(s.options).some(o => o.value === v)) s.add(new Option(v, v));
        s.value = v;
    }

    get acceptsImages() { return true; }

    /** Slash commands pro autocomplete do composer (evento `commands`, snapshot ou cache em disco). */
    get slashCommands() { return this._commands || []; }

    /** Destaca `ultrathink` sempre, como o TUI. O init manda `ultrathink_available`, mas vem false até com
     *  opus (medido 2026-12-16), então não serve de gate; fica guardado em `_ultrathink` só pra diagnóstico. */
    get highlightsUltrathink() { return true; }

    _userHtml(text) {
        if (!this.highlightsUltrathink || typeof SlashMenu === 'undefined') return sdkEsc(text);
        return SlashMenu.ultrathinkSegments(text)
            .map((g) => g.kw ? '<span class="ut-rainbow">' + sdkEsc(g.text) + '</span>' : sdkEsc(g.text)).join('');
    }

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

    dispose() {
        if (this._sdk) clearInterval(this._sdk.tick);
        clearTimeout(this._kickT);
        super.dispose();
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
