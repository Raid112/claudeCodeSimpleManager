/**
 * Terminal wrapper — manages xterm.js instance + WebSocket connection to PTY.
 */

const TERMINAL_THEME = {
    background: '#000000',
    foreground: '#e8e8ef',
    cursor: '#ffffff',
    cursorAccent: '#000000',
    selectionBackground: 'rgba(255, 255, 255, 0.22)',
    selectionForeground: '#e2e8f0',
    black: '#1e1e2e',
    red: '#f38ba8',
    green: '#a6e3a1',
    yellow: '#f9e2af',
    blue: '#89b4fa',
    magenta: '#cba6f7',
    cyan: '#74c7ec',
    white: '#cdd6f4',
    brightBlack: '#585b70',
    brightRed: '#f38ba8',
    brightGreen: '#a6e3a1',
    brightYellow: '#f9e2af',
    brightBlue: '#89b4fa',
    brightMagenta: '#cba6f7',
    brightCyan: '#74c7ec',
    brightWhite: '#ffffff',
};

function openExternalUrl(uri) {
    if (window.pywebview && window.pywebview.api) {
        window.pywebview.api.open_url(uri);
    } else {
        window.open(uri, '_blank');
    }
}

/**
 * The cursor's blink, by hand. xterm draws it with an endless CSS animation, which keeps the
 * browser styling and painting 60 times a second for as long as a terminal has focus: measured,
 * it was most of what the idle app cost. Here one class flips twice a second (theme.css
 * `.cursor-off`) and only while the terminal is being used: IDLE_MS after the last key the
 * cursor stays lit and nothing runs.
 */
const CursorBlink = {
    PERIOD_MS: 530,
    IDLE_MS: 10000,
    _el: null,
    _timer: null,
    _until: 0,

    /** Focus or a key in `el` (an .xterm element): cursor lit, blinking from here on. */
    touch(el) {
        if (!el) return;
        if (this._el !== el) this.stop();
        this._el = el;
        this._until = Date.now() + this.IDLE_MS;
        if (el._cursorOff) this._set(false);
        if (this._timer) return;
        this._timer = setInterval(() => {
            if (Date.now() >= this._until) this.stop();
            else this._set(!this._el._cursorOff);
        }, this.PERIOD_MS);
    },

    stop() {
        clearInterval(this._timer);
        this._timer = null;
        if (this._el) this._set(false);
        this._el = null;
    },

    _set(off) {
        this._el._cursorOff = off;
        this._el.classList.toggle('cursor-off', off);
    },
};

/** Output quieter than this = the program stopped working (tabs with no hook state). */
const OUTPUT_IDLE_MS = 3000;

class TerminalInstance {
    /** Audio context for notification sounds (shared across instances) */
    static _audioCtx = null;

    static getAudioContext() {
        if (!TerminalInstance._audioCtx) {
            TerminalInstance._audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        }
        return TerminalInstance._audioCtx;
    }

    static playReadySound() {
        try {
            const ctx = TerminalInstance.getAudioContext();
            const now = ctx.currentTime;

            // Two-tone ascending chime
            [440, 660].forEach((freq, i) => {
                const osc = ctx.createOscillator();
                const gain = ctx.createGain();
                osc.type = 'sine';
                osc.frequency.value = freq;
                gain.gain.setValueAtTime(0.18, now + i * 0.12);
                gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.12 + 0.3);
                osc.connect(gain).connect(ctx.destination);
                osc.start(now + i * 0.12);
                osc.stop(now + i * 0.12 + 0.3);
            });
        } catch (e) { /* ignore audio errors */ }
    }

    static playToolUseSound() {
        try {
            const ctx = TerminalInstance.getAudioContext();
            const now = ctx.currentTime;

            // Single short blip
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = 'triangle';
            osc.frequency.value = 520;
            gain.gain.setValueAtTime(0.12, now);
            gain.gain.exponentialRampToValueAtTime(0.001, now + 0.15);
            osc.connect(gain).connect(ctx.destination);
            osc.start(now);
            osc.stop(now + 0.15);
        } catch (e) { /* ignore audio errors */ }
    }

    /**
     * `opts`: cols, rows = the size the PTY was started with; visible = on screen now (a tab
     * that is not gets its xterm opened, i.e. its DOM built, the first time it is shown).
     */
    constructor(sessionId, wsPort, container, wsCapability, opts = {}) {
        this.sessionId = sessionId;
        this.wsPort = wsPort;
        this.wsCapability = wsCapability;
        this.container = container;
        this.ws = null;
        this.alive = true;
        this.suspended = false;     // parked task's tab with no process (suspend-policy.js)
        this._suspendBusy = false;
        this._disposed = false;
        this._wsGeneration = 0;
        this._wsConnected = false;
        this._sawDisconnect = false;
        this.lastOutputTime = Date.now();

        // Output trail for the "screen freezes, input reaches claude" bug: chunks received vs
        // chunks xterm finished parsing. `pending` stuck > 0 means xterm stalled; no chunks
        // while backend [pty->ws.sum] keeps counting means the socket path stalled.
        // The timer exists only while there is something to report.
        this._rxStats = { chunks: 0, chars: 0, parsed: 0, pending: 0 };
        this._rxTimer = null;
        this._idleTimer = null;     // _watchIdle
        this._visible = !!opts.visible;
        // The size the PTY has. A resize that finds the socket closed is sent when it opens.
        this._ptySize = opts.cols && opts.rows ? { cols: opts.cols, rows: opts.rows } : null;

        this._reconnectController = new ReconnectController(
            () => this._requestReconnect(),
            { delays: [500, 1000, 2000, 5000, 10000] },
        );

        // Ring buffer of recent output chunks (cheap append, O(1) eviction).
        // Concatenated only when classification needs it.
        this._recentChunks = [];
        this._recentChunksSize = 0;
        this._RECENT_LIMIT = 5000;

        // Cached classification (recomputed on new output, not on every status read).
        this._cachedIdleStatus = 'ready';
        this._cachedIdleStale = true;

        // Authoritative state pushed from backend hooks (claude only). null until
        // the first hook event fires; while null we fall back to output heuristics.
        // Set by App._applyTerminals from get_terminals().state.
        this.backendState = null;
        // Wall-clock ms of the hook event that set backendState (state_ts*1000).
        // Used to detect that claude resumed streaming after a 'waiting' state
        // without a new hook firing. null until the first hook event.
        this.backendStateTs = null;
        // Claude Code mod state for this tab (get_terminals().mod_state): 'pending' |
        // 'alive' | 'missing', or null for a tab on the hooks path. With 'alive' the
        // mod reports exact events (Docs/plans/2026-10-19-ClaudeManagerMod.md).
        this.modState = null;

        // Explicit follow-mode state. true = output rolls to bottom; false = user is reading scrollback.
        // autoFollow ONLY changes on a real user scroll (wheel). write/resize/scrollback-trim all
        // emit onScroll too, but must NOT flip follow — that was the old "jumps while reading" bug.
        this.autoFollow = true;
        this._userScrolling = false;   // true briefly after a real wheel event; gates follow changes
        this._userScrollTimer = null;

        // Time of last user-originated message — drives the 1h cache countdown shown on the tab.
        // Set by Composer._send and by direct \r input here (filtered by status).
        // null = no message sent yet; timer hidden.
        this.lastUserMessageTime = null;

        this.term = this._createTerm(opts);
        if (this._visible) this._openTerm();

        // Auto-fit when container resizes (ignore zero-dimension callbacks)
        this._resizeObserver = new ResizeObserver((entries) => {
            const entry = entries[0];
            if (entry && entry.contentRect.height > 0 && entry.contentRect.width > 0) {
                this.fit();
            }
        });
        this._resizeObserver.observe(container);

        this._connectWs(wsPort);
        this._watchIdle();
    }

    static get termOptions() {
        return {
            theme: TERMINAL_THEME,
            // web/fonts (theme.css @font-face). App.init espera ela carregar antes do restore.
            fontFamily: "'OpenMono Nerd', 'Cascadia Code', 'Consolas', 'Courier New', monospace",
            fontSize: 14,
            cursorBlink: false,   // CursorBlink
            cursorStyle: 'bar',
            allowProposedApi: true,
            scrollback: 5000,
            // OSC 8 hyperlinks (Claude Code emits these). Without this, xterm's default
            // handler shows a confirm() and then window.open() → about:blank, which
            // WebView2 hands to the OS ("Obter um aplicativo para abrir este 'about' link").
            linkHandler: {
                activate: (event, uri) => openExternalUrl(uri),
                allowNonHttpProtocols: false,
            },
        };
    }

    /** The xterm.js terminal: parses output from the start, draws nothing until _openTerm. */
    _createTerm(opts) {
        const size = opts.cols && opts.rows ? { cols: opts.cols, rows: opts.rows } : {};
        const term = new Terminal({ ...TerminalInstance.termOptions, ...size });
        this.fitAddon = new FitAddon.FitAddon();
        term.loadAddon(this.fitAddon);
        term.loadAddon(new WebLinksAddon.WebLinksAddon((event, uri) => openExternalUrl(uri)));

        // Follow toggles only on user-driven scroll: up → stop following, back to bottom → resume.
        term.onScroll(() => {
            if (this._userScrolling) {
                const buf = term.buffer.active;
                this.autoFollow = buf.viewportY >= buf.baseY;
            }
            this._updateScrollBtn();
        });

        // Intercept Ctrl+V (paste) and Ctrl+C (copy when selection exists)
        term.attachCustomKeyEventHandler((ev) => {
            if (ev.type !== 'keydown') return true;
            if (ev.ctrlKey && ev.key === 'v') {
                ev.preventDefault();
                navigator.clipboard.readText().then((text) => {
                    if (text) this.sendPaste(text);
                });
                return false; // prevent xterm from sending \x16
            }
            if (ev.ctrlKey && ev.key.toLowerCase() === 'c' && term.hasSelection()) {
                this._copySelection();
                return false; // prevent sending SIGINT when copying
            }
            return true;
        });

        // Handle input -> send to PTY. Do NOT force scroll here; autoFollow controls following.
        term.onData((data) => {
            if (this.ws && this.ws.readyState === WebSocket.OPEN) {
                this.ws.send(data);
            }
            // Reset cache timer on Enter, but only if NOT confirming a tool-use prompt.
            // Tool-use 'y'/'n' + Enter shouldn't be treated as a chat turn.
            if (data.includes('\r') && this.status !== 'tooluse') {
                this.lastUserMessageTime = Date.now();
            }
        });

        term.onKey(() => CursorBlink.touch(term.element));
        term.onResize(() => this._sendSize());
        return term;
    }

    /** Build the terminal's DOM. Once, when the tab is first on screen: 14 restored tabs used
     * to build 14 of them before the first could be used. */
    _openTerm() {
        if (this._opened) return;
        this._opened = true;
        const container = this.container;
        this.term.open(container);
        // Don't fit here — container may be display:none (0 dimensions).
        // fit() will be called by switchToTerminal() or ResizeObserver.

        // "Scroll to bottom" button — appears when user scrolls up
        this._scrollBtn = document.createElement('button');
        this._scrollBtn.className = 'scroll-to-bottom-btn';
        this._scrollBtn.textContent = '↓';
        this._scrollBtn.title = 'Ir para o final';
        this._scrollBtn.style.display = 'none';
        this._scrollBtn.addEventListener('click', () => {
            this.autoFollow = true;
            this._scrollToBottomProgrammatic();
            this.term.focus();
            this._updateScrollBtn();
        });
        container.appendChild(this._scrollBtn);

        // Mark a short window after a real wheel gesture. Only during this window may
        // onScroll change autoFollow — so output/resize/trim-driven onScroll events
        // (which also fire) can never flip follow on their own.
        container.addEventListener('wheel', () => {
            this._userScrolling = true;
            clearTimeout(this._userScrollTimer);
            this._userScrollTimer = setTimeout(() => { this._userScrolling = false; }, 200);
        }, { passive: true });

        // copyOnSelect: copy as soon as the mouse selection is released. The new
        // Claude CLI re-renders constantly (spinner/status line), and each incoming
        // write can clear the selection before Ctrl+C fires — so Ctrl+C would miss
        // the selection and send SIGINT instead. Copying on mouseup sidesteps that.
        container.addEventListener('mouseup', () => {
            if (this.term.hasSelection()) this._copySelection();
        });

        const input = this.term.textarea;
        if (input) {
            input.addEventListener('focus', () => CursorBlink.touch(this.term.element));
            input.addEventListener('blur', () => { if (CursorBlink._el === this.term.element) CursorBlink.stop(); });
        }
    }

    /** On screen or not (App.switchToTerminal, window minimized). */
    setVisible(visible) {
        if (visible) this._openTerm();
        this._visible = visible;
        this.syncView();
    }

    /** Seconds between two deliveries of this tab's output (ws_server.Pace). As it comes only
     * where somebody is looking: each frame drawn costs the browser ~7 ms of CPU, whatever
     * changed in it. Off screen nothing is drawn, and output matters only to a tab whose
     * status is read from it. Switching to a tab brings what it has at once. */
    get _pace() {
        if (!this._visible) return this._outputDrivesStatus ? 1 : 5;
        return document.hasFocus() ? 0 : 0.2;
    }

    /** Tell the backend, when it changed. */
    syncView(force = false) {
        const view = JSON.stringify({ type: 'view', visible: this._visible, every: this._pace });
        if ((view === this._sentView && !force) || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
        this._sentView = view;
        this.ws.send(view);
    }

    /** The PTY only learns about a new size here. If the socket is not open the size waits for
     * it (_connectWs onopen): it used to be lost, leaving xterm and the PTY in disagreement until
     * the next resize — the "broken columns" shape. Both outcomes are logged. */
    _sendSize() {
        const { cols, rows } = this.term;
        const open = !!(this.ws && this.ws.readyState === WebSocket.OPEN);
        if (open) {
            if (this._ptySize && this._ptySize.cols === cols && this._ptySize.rows === rows) return;
            this.ws.send(JSON.stringify({ type: 'resize', cols, rows }));
            this._ptySize = { cols, rows };
        }
        if (typeof UiLog !== 'undefined') {
            UiLog.push(open ? 'resize.sent' : 'resize.waits', {
                session: this.sessionId, cols, rows,
                ws: this.ws ? this.ws.readyState : -1,
            });
        }
    }

    _armRxLog() {
        if (this._rxTimer) return;
        this._rxTimer = setTimeout(() => {
            this._rxTimer = null;
            const rx = this._rxStats;
            // Off screen only a stall is worth a line: the backend logs what it sent either way.
            if (typeof UiLog !== 'undefined' && (this._visible || rx.pending)) {
                UiLog.push('ws.rx', { session: this.sessionId, chunks: rx.chunks, chars: rx.chars, parsed: rx.parsed, pending: rx.pending });
            }
            rx.chunks = 0; rx.chars = 0; rx.parsed = 0;
            if (rx.pending) this._armRxLog();
        }, 5000);
    }

    /** Does output change `status`? Not once hooks or the mod report the state (see status). */
    get _outputDrivesStatus() {
        if (this.suspended) return false;
        return !this.backendState || (this.backendState === 'waiting' && this.modState !== 'alive');
    }

    /** Output arrived in a tab whose status is read from its output: tell the app it is working,
     * and again once it has been quiet for OUTPUT_IDLE_MS. */
    _watchIdle() {
        if (this._idleTimer || !this._outputDrivesStatus) return;
        const notify = () => { if (window.app && window.app.onTabStatus) window.app.onTabStatus(); };
        const check = () => {
            const left = this.lastOutputTime + OUTPUT_IDLE_MS - Date.now();
            if (left > 0) { this._idleTimer = setTimeout(check, left + 20); return; }
            this._idleTimer = null;
            notify();
        };
        this._idleTimer = setTimeout(check, OUTPUT_IDLE_MS + 20);
        notify();
    }

    get bracketedPasteModeEnabled() {
        return !!this.term?.modes?.bracketedPasteMode;
    }

    sendPaste(text) {
        if (!text || !this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
        const payload = TerminalInput.prepareTerminalPaste(text, {
            bracketedPasteMode: this.bracketedPasteModeEnabled,
        });
        this.ws.send(payload);
        return true;
    }

    sendComposerText(text) {
        if (!text || !this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
        const payload = TerminalInput.prepareComposerMessage(text, {
            bracketedPasteMode: this.bracketedPasteModeEnabled,
        });
        this.ws.send(payload);
        this.lastUserMessageTime = Date.now();
        return true;
    }

    async _requestReconnect() {
        if (this._disposed) return true;

        try {
            const api = window.pywebview && window.pywebview.api;
            if (!api || typeof api.issue_ws_capability !== 'function') return false;

            const capability = await api.issue_ws_capability(this.sessionId);
            if (!capability || this._disposed) return false;

            this.wsCapability = capability;
            this._connectWs(this.wsPort);
            return true;
        } catch (error) {
            if (typeof UiLog !== 'undefined') {
                UiLog.push('ws.reconnect.failed', {
                    session: this.sessionId,
                    message: String((error && error.message) || error),
                });
            }
            return false;
        }
    }

    _scheduleReconnect() {
        if (!this._disposed) this._reconnectController.schedule();
    }

    _connectWs(wsPort) {
        const generation = ++this._wsGeneration;
        const socket = new WebSocket(`ws://127.0.0.1:${wsPort}/${this.sessionId}`);
        this.ws = socket;

        socket.onopen = () => {
            if (generation !== this._wsGeneration || this._disposed) {
                socket.close();
                return;
            }

            this._wsConnected = true;
            this.alive = true;
            if (typeof UiLog !== 'undefined') {
                UiLog.push('ws.open', {
                    session: this.sessionId,
                    attempt: this._reconnectController.attempt,
                    cols: this.term.cols, rows: this.term.rows,
                });
            }
            this._reconnectController.reset();
            if (this._sawDisconnect) {
                this.term.write('\r\n\x1b[92m--- Terminal reconectado ---\x1b[0m\r\n');
                this._sawDisconnect = false;
            }

            // The capability is sent only after the socket opens, never in the URL.
            // The server will not start PTY reader/writer tasks until this handshake passes.
            socket.send(JSON.stringify({
                type: 'handshake',
                session_id: this.sessionId,
                capability: this.wsCapability,
            }));
            this.syncView(true);
            this._sendSize();
            if (window.app) window.app.onTabStatus();
        };

        socket.onmessage = (event) => {
            if (generation !== this._wsGeneration || this._disposed) return;
            this.lastOutputTime = Date.now();
            const rx = this._rxStats;
            rx.chunks += 1;
            rx.chars += event.data.length || 0;
            rx.pending += 1;
            this._armRxLog();
            this.term.write(event.data, () => { rx.pending -= 1; rx.parsed += 1; });
            this._appendRecent(event.data);
            this._cachedIdleStale = true;
            this._watchIdle();

            // Follow only when explicitly in follow mode. No threshold heuristics.
            if (this.autoFollow) {
                this._scrollToBottomProgrammatic();
            } else {
                this._updateScrollBtn();
            }
        };

        socket.onclose = (event) => {
            if (generation !== this._wsGeneration) return;
            this._wsConnected = false;
            this.alive = false;
            if (typeof UiLog !== 'undefined') {
                UiLog.push('ws.close', {
                    session: this.sessionId,
                    code: event.code,
                    reason: String(event.reason || ''),
                    clean: !!event.wasClean,
                    disposed: !!this._disposed,
                });
            }
            if (!this._disposed) {
                this._sawDisconnect = true;
                this.term.write('\r\n\x1b[90m--- Terminal desconectado; reconectando... ---\x1b[0m\r\n');
                this._scheduleReconnect();
            }
            if (window.app) window.app.onTabStatus();
        };

        socket.onerror = () => {
            if (generation !== this._wsGeneration || this._disposed) return;
            this._wsConnected = false;
            this.alive = false;
            this._sawDisconnect = true;
            if (typeof UiLog !== 'undefined') UiLog.push('ws.error', { session: this.sessionId });
            this._scheduleReconnect();
        };
    }

    /**
     * Returns status: 'running' | 'ready' | 'tooluse' | 'waiting' | 'stopped' | 'suspended'.
     * 'suspended' = parked task's tab with its process gone; opening it resumes.
     * 'tooluse'  = waiting for tool-use permission (composer blocked; answer in terminal).
     * 'waiting'  = idle, waiting for your input (composer free).
     * 'ready'    = finished responding (idle at prompt).
     *
     * For claude with hooks, backendState is authoritative the moment it exists.
     * Otherwise (opencode/codex, or claude before the first hook event) we fall
     * back to the output-text heuristic with a 3s debounce.
     * Sound on transitions is handled in App._applyTerminals, not here — this getter
     * is read many times per render and must stay side-effect free.
     */
    get status() {
        if (this.suspended) return 'suspended';
        if (!this.alive || (this._sawDisconnect && !this._wsConnected)) return 'stopped';

        const idleMs = Date.now() - this.lastOutputTime;
        if (this.backendState && this.modState === 'alive') {
            // The mod reports every turn start (prompt typed in the terminal included),
            // so its state needs none of the output-based corrections below.
            return this.backendState;
        }
        if (this.backendState) {
            // 'waiting' = claude idle waiting for input. If it resumed via an
            // in-terminal reply (no UserPromptSubmit hook), it streams output
            // before the next hook fires and would stay stuck purple. Fresh
            // output after the hook ts means it's actually working again.
            if (this.backendState === 'waiting' && this.backendStateTs &&
                this.lastOutputTime > this.backendStateTs + 500 && idleMs < OUTPUT_IDLE_MS) {
                return 'running';
            }
            return this.backendState;
        }
        if (idleMs < OUTPUT_IDLE_MS) return 'running';
        return this._classifyIdleStatus();
    }

    /** Append output chunk to ring buffer; O(1) eviction by chunk. */
    _appendRecent(data) {
        this._recentChunks.push(data);
        this._recentChunksSize += data.length;
        while (this._recentChunksSize > this._RECENT_LIMIT && this._recentChunks.length > 1) {
            this._recentChunksSize -= this._recentChunks.shift().length;
        }
    }

    /** Programmatic scroll to bottom. Safe to call freely: onScroll only flips follow
     *  during a user wheel window, so this never accidentally re-enables autoFollow. */
    _scrollToBottomProgrammatic() {
        this.term.scrollToBottom();
    }

    /** Analyze recent terminal output to distinguish tool-use request from chat completion. */
    _classifyIdleStatus() {
        if (!this._cachedIdleStale) return this._cachedIdleStatus;

        const recent = this._recentChunks.join('');
        // Strip ANSI escape sequences for analysis
        const clean = recent.replace(/\x1b\[[0-9;]*[a-zA-Z]/g, '').replace(/\x1b\][^\x07]*\x07/g, '');
        const lastChunk = clean.slice(-2000);

        // Tool-use patterns: Claude Code asks for permission before executing tools
        const toolUsePatterns = [
            /Allow\s+(once|always)/i,
            /Do you want to proceed/i,
            /Esc to cancel/i,
            /Tab to amend/i,
            /\(Y\)es\b/i,
            /Yes\s*\/\s*No/i,
            /Allow\s+this/i,
            /Press Enter to allow/i,
            /\? Yes\s/i,
            />\s*1\.\s*Yes/,
        ];

        let result = 'ready';
        for (const pattern of toolUsePatterns) {
            if (pattern.test(lastChunk)) {
                result = 'tooluse';
                break;
            }
        }
        this._cachedIdleStatus = result;
        this._cachedIdleStale = false;
        return result;
    }

    _updateScrollBtn() {
        const shown = !this.autoFollow;
        if (!this._scrollBtn || shown === !!this._scrollBtnShown) return;   // called per output chunk
        this._scrollBtnShown = shown;
        this._scrollBtn.style.display = shown ? 'block' : 'none';
    }

    /**
     * Cache remaining time, in ms. Anthropic prompt-cache extended TTL is 1h.
     * Returns null if no user message has been sent yet (timer hidden).
     */
    get cacheRemainingMs() {
        if (!this.lastUserMessageTime) return null;
        const TTL_MS = 60 * 60 * 1000;
        return TTL_MS - (Date.now() - this.lastUserMessageTime);
    }

    /** 'fresh' (>30m) | 'warn' (10-30m) | 'critical' (0-10m) | 'expired' (<=0) | null */
    get cacheUrgency() {
        const ms = this.cacheRemainingMs;
        if (ms === null) return null;
        if (ms <= 0) return 'expired';
        if (ms <= 10 * 60 * 1000) return 'critical';
        if (ms <= 30 * 60 * 1000) return 'warn';
        return 'fresh';
    }

    /** Resize xterm to its container. Instrumented: a fit that lands on the wrong cols/rows
     * (container mid-transition, hidden pane, zero-ish box) is the prime suspect for the
     * "layout breaks until I switch tabs" bug, and the numbers are gone by the time anyone
     * asks. Logged only when the geometry CHANGES or looks suspicious — a line per
     * ResizeObserver callback would be noise, and the IPC would cause its own jank. */
    fit() {
        if (!this._opened) return;
        const before = { cols: this.term.cols, rows: this.term.rows };
        let failed = '';
        try {
            this.fitAddon.fit();
        } catch (e) {
            failed = String((e && e.message) || e);
        }
        try {
            const box = this.container ? this.container.getBoundingClientRect() : null;
            const w = box ? Math.round(box.width) : -1;
            const h = box ? Math.round(box.height) : -1;
            const changed = before.cols !== this.term.cols || before.rows !== this.term.rows;
            const suspect = failed || w <= 0 || h <= 0 || this.term.cols < 20 || this.term.rows < 5;
            if ((changed || suspect) && typeof UiLog !== 'undefined') {
                UiLog.push(suspect ? 'fit.suspect' : 'fit', {
                    session: this.sessionId,
                    cols: this.term.cols, rows: this.term.rows,
                    from: `${before.cols}x${before.rows}`,
                    w, h,
                    attached: !!(this.container && this.container.isConnected),
                    active: !!(window.app && window.app.activeTerminalId === this.sessionId),
                    hidden: typeof document !== 'undefined' ? !!document.hidden : false,
                    ws: this.ws ? this.ws.readyState : -1,
                    error: failed,
                });
            }
        } catch (e) { /* instrumentation must never break fit */ }
    }

    /** Manual "reset" for a garbled tab: re-fit, wipe xterm's glyph cache and repaint, then
     * nudge the PTY size (cols-1 -> cols) so the Claude TUI does a full redraw. Doesn't touch
     * the PTY process or scrollback; same effect as the switch-tabs workaround, on demand. */
    repaint() {
        this.fit();
        try { if (typeof this.term.clearTextureAtlas === 'function') this.term.clearTextureAtlas(); } catch (e) { /* optional API */ }
        this.term.refresh(0, this.term.rows - 1);
        const { cols, rows } = this.term;
        const open = !!(this.ws && this.ws.readyState === WebSocket.OPEN);
        if (open && cols > 1) {
            this.ws.send(JSON.stringify({ type: 'resize', cols: cols - 1, rows }));
            setTimeout(() => {
                if (this.ws && this.ws.readyState === WebSocket.OPEN) {
                    this.ws.send(JSON.stringify({ type: 'resize', cols: this.term.cols, rows: this.term.rows }));
                }
            }, 60);
        }
        if (typeof UiLog !== 'undefined') UiLog.push('tab.repaint', { session: this.sessionId, cols, rows, ws: this.ws ? this.ws.readyState : -1 });
        this.term.focus();
    }

    /** Kill and respawn the provider process under this same tab, resuming the session.
     * For a CLI that got slow or stuck (repaint can't help: the bottleneck is the process).
     * The websocket stays open — the backend swaps the PTY underneath it. */
    async restart(mode = null) {
        if (!(window.pywebview && window.pywebview.api && window.pywebview.api.restart_terminal)) return false;
        this.fit();
        const { cols, rows } = this.term;
        // Wipe before the new process starts printing, so its resume redraw lands on a clean screen.
        this.term.reset();
        this.backendState = null;
        const ok = await window.pywebview.api.restart_terminal(this.sessionId, cols, rows, mode);
        if (typeof UiLog !== 'undefined') UiLog.push('tab.restart', { session: this.sessionId, cols, rows, mode, ok: !!ok });
        this.term.focus();
        return !!ok;
    }

    focus() {
        this.term.focus();
    }

    /** Copy current xterm selection to the OS clipboard, with a WebView2 fallback. */
    _copySelection() {
        const text = this.term.getSelection();
        if (!text) return;
        try {
            navigator.clipboard.writeText(text).catch(() => this._copyFallback(text));
        } catch (e) {
            this._copyFallback(text);
        }
    }

    /** Legacy clipboard path for contexts where navigator.clipboard is blocked. */
    _copyFallback(text) {
        try {
            const ta = document.createElement('textarea');
            ta.value = text;
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            document.body.removeChild(ta);
        } catch (e) { /* clipboard unavailable */ }
    }

    dispose() {
        this._disposed = true;
        clearTimeout(this._rxTimer);
        clearTimeout(this._idleTimer);
        if (CursorBlink._el === this.term.element) CursorBlink.stop();
        this._reconnectController.cancel();
        this._wsGeneration += 1;
        clearTimeout(this._userScrollTimer);
        if (this._resizeObserver) {
            this._resizeObserver.disconnect();
        }
        if (this.ws) {
            this.ws.close();
        }
        this.term.dispose();
    }
}
