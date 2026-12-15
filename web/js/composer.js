/**
 * Composer — bottom-pane message editor.
 *
 * Behavior:
 *   - Enter (no shift)              -> send (text + \r) to active terminal, clear textarea, push to history
 *   - Shift+Enter                   -> insert literal newline
 *   - ArrowUp at start / ArrowDown  -> navigate sent-history
 *   - Disabled when status === 'tooluse' to avoid accidentally confirming a tool-use prompt
 *
 * History persists via bridge.set_composer_history (capped at 50 entries).
 */

class Composer {
    constructor(app) {
        this.app = app;
        this.textareaEl = document.getElementById('composer-textarea');
        this.sendBtnEl = document.getElementById('composer-send-btn');
        this.targetEl = document.getElementById('composer-target');
        this.statusEl = document.getElementById('composer-status');

        this.history = [];           // last 50 sent messages
        this.historyIdx = null;      // null = editing fresh; number = browsing history
        this._draft = '';            // saves the in-progress text when entering history mode
        this._saveTimer = null;
        this.images = [];            // imagens coladas (só aba SDK): [{media_type, data}]
        this.attachEl = document.createElement('span');
        this.attachEl.className = 'composer-status';
        this.attachEl.title = 'Esc com o texto vazio remove as imagens';
        this.statusEl.parentNode.insertBefore(this.attachEl, this.statusEl);

        this._bindEvents();
        this._loadHistory();
    }

    async _loadHistory() {
        try {
            const h = await window.pywebview.api.get_composer_history();
            if (Array.isArray(h)) this.history = h;
        } catch (e) { /* defaults */ }
    }

    _bindEvents() {
        this.textareaEl.addEventListener('keydown', (e) => this._onKeyDown(e));
        this.textareaEl.addEventListener('paste', (e) => this._onPaste(e));
        this.textareaEl.addEventListener('dragover', (e) => { if (this._imageTarget()) e.preventDefault(); });
        this.textareaEl.addEventListener('drop', (e) => this._onDrop(e));
        this.sendBtnEl.addEventListener('click', () => this._send());
        this.micBtnEl = document.getElementById('composer-mic-btn');
        if (this.micBtnEl) this.micBtnEl.addEventListener('click', () => this.toggleDictation());
        // Ctrl+Shift+Espaço em qualquer lugar (capture: antes do xterm)
        document.addEventListener('keydown', (e) => {
            if (e.ctrlKey && e.shiftKey && e.code === 'Space') { e.preventDefault(); e.stopPropagation(); this.toggleDictation(); }
            else if (e.key === 'Escape' && this._dictState === 'rec') { e.preventDefault(); e.stopPropagation(); this._cancelDictation(); }
        }, true);
    }

    /** Ditado: grava no Python, transcreve local (faster-whisper) e insere no cursor. */
    async toggleDictation() {
        const api = window.pywebview && window.pywebview.api;
        if (!api || !api.dictation_start) { this._flashStatus('Ditado pede reiniciar o app', true); return; }
        if (this._dictState === 'busy') return;
        if (this._dictState !== 'rec') {
            const r = await api.dictation_start();
            if (!r || r.ok === false) { this._flashStatus('Microfone: ' + ((r && r.error) || 'falhou'), true); return; }
            this._setDict('rec');
            this.statusEl.textContent = '● gravando... (clique no 🎤 ou Ctrl+Shift+Espaço)';
            return;
        }
        this._setDict('busy');
        this.statusEl.textContent = 'transcrevendo...';
        let r = null;
        try { r = await api.dictation_stop(); } catch (e) { r = { error: String(e) }; }
        this._setDict('');
        this.statusEl.textContent = '';
        if (r && r.error) { this._flashStatus('Ditado: ' + r.error, true); return; }
        const text = (r && r.text) || '';
        if (!text) { this._flashStatus('Nada reconhecido', true); return; }
        this._insertAtCursor(text);
    }

    async _cancelDictation() {
        try { await window.pywebview.api.dictation_cancel(); } catch (e) { /* */ }
        this._setDict('');
        this._flashStatus('Ditado cancelado', false);
    }

    _setDict(state) {
        this._dictState = state;
        if (!this.micBtnEl) return;
        this.micBtnEl.classList.toggle('rec', state === 'rec');
        this.micBtnEl.classList.toggle('busy', state === 'busy');
    }

    _insertAtCursor(text) {
        const ta = this.textareaEl;
        if (ta.disabled) { ta.value += (ta.value && !/\s$/.test(ta.value) ? ' ' : '') + text; return; }
        const s = ta.selectionStart, e = ta.selectionEnd;
        const before = ta.value.slice(0, s), after = ta.value.slice(e);
        const sep = before && !/\s$/.test(before) ? ' ' : '';
        ta.value = before + sep + text + after;
        const pos = (before + sep + text).length;
        ta.focus();
        ta.setSelectionRange(pos, pos);
    }

    /** A aba ativa aceita imagem (aba SDK)? */
    _imageTarget() {
        const id = this.app.activeTerminalId;
        const info = id ? this.app.terminals[id] : null;
        return !!(info && info.instance.acceptsImages);
    }

    _onPaste(e) {
        if (!this._imageTarget() || !e.clipboardData) return;
        const files = [...e.clipboardData.items]
            .filter((it) => it.kind === 'file' && /^image\//.test(it.type))
            .map((it) => it.getAsFile()).filter(Boolean);
        if (!files.length) return;
        // print do Windows vem só como imagem; Office manda texto + imagem: aí o texto ganha
        if (e.clipboardData.getData('text/plain')) return;
        e.preventDefault();
        files.forEach((f) => this._addImage(f));
    }

    _onDrop(e) {
        if (!this._imageTarget() || !e.dataTransfer) return;
        const files = [...e.dataTransfer.files].filter((f) => /^image\//.test(f.type));
        if (!files.length) return;
        e.preventDefault();
        files.forEach((f) => this._addImage(f));
    }

    _addImage(fileObj) {
        if (this.images.length >= 8) { this._flashStatus('Máximo de 8 imagens', true); return; }
        if (fileObj.size > 5 * 1024 * 1024) { this._flashStatus('Imagem maior que 5 MB', true); return; }
        // tudo vai num frame do websocket (max_size 16 MiB): base64 somado até ~12 MB
        const used = this.images.reduce((n, im) => n + im.data.length, 0);
        if (used + fileObj.size * 4 / 3 > 12 * 1024 * 1024) { this._flashStatus('Imagens demais pra uma mensagem (12 MB)', true); return; }
        const reader = new FileReader();
        reader.onload = () => {
            const m = /^data:(image\/[a-z0-9.+-]+);base64,([A-Za-z0-9+/=]*)$/.exec(String(reader.result || ''));
            if (!m) return;
            this.images.push({ media_type: m[1], data: m[2] });
            this._renderAttach();
        };
        reader.readAsDataURL(fileObj);
    }

    _renderAttach() {
        // miniaturas com × pra tirar uma; Esc (texto vazio) tira todas
        this.attachEl.innerHTML = '';
        this.images.forEach((im, i) => {
            const box = document.createElement('span');
            box.style.cssText = 'position:relative;display:inline-block;margin-right:6px;vertical-align:middle';
            const img = document.createElement('img');
            img.src = 'data:' + im.media_type + ';base64,' + im.data;
            img.style.cssText = 'height:34px;max-width:60px;object-fit:cover;border:1px solid var(--border-dim);cursor:zoom-in';
            img.title = 'Clique para ampliar';
            img.addEventListener('click', () => {
                const big = img.style.height === '240px';
                img.style.height = big ? '34px' : '240px';
                img.style.maxWidth = big ? '60px' : '480px';
            });
            const x = document.createElement('span');
            x.textContent = '×';
            x.title = 'Remover';
            x.style.cssText = 'position:absolute;top:-6px;right:-6px;background:var(--bg-primary);border:1px solid var(--border-dim);border-radius:50%;width:14px;height:14px;line-height:12px;text-align:center;font-size:11px;cursor:pointer';
            x.addEventListener('click', () => { this.images.splice(i, 1); this._renderAttach(); });
            box.appendChild(img);
            box.appendChild(x);
            this.attachEl.appendChild(box);
        });
    }

    _onKeyDown(e) {
        if (e.key === 'Escape' && this.images.length && !this.textareaEl.value) {
            this.images = [];
            this._renderAttach();
            return;
        }
        // Enter (no shift) → send
        if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.altKey) {
            e.preventDefault();
            this._send();
            return;
        }

        // History navigation: only when at boundaries to avoid hijacking normal cursor moves
        if (e.key === 'ArrowUp' && this._isCursorAtStart()) {
            if (this.history.length === 0) return;
            e.preventDefault();
            if (this.historyIdx === null) {
                this._draft = this.textareaEl.value;
                this.historyIdx = this.history.length - 1;
            } else if (this.historyIdx > 0) {
                this.historyIdx -= 1;
            } else {
                return;
            }
            this.textareaEl.value = this.history[this.historyIdx];
            this._cursorToEnd();
            return;
        }

        if (e.key === 'ArrowDown' && this._isCursorAtEnd()) {
            if (this.historyIdx === null) return;
            e.preventDefault();
            if (this.historyIdx < this.history.length - 1) {
                this.historyIdx += 1;
                this.textareaEl.value = this.history[this.historyIdx];
            } else {
                this.historyIdx = null;
                this.textareaEl.value = this._draft;
            }
            this._cursorToEnd();
            return;
        }

        // Any other key cancels history-browsing mode (treats current text as fresh draft)
        if (this.historyIdx !== null && e.key.length === 1) {
            this.historyIdx = null;
            this._draft = '';
        }
    }

    _isCursorAtStart() {
        return this.textareaEl.selectionStart === 0 && this.textareaEl.selectionEnd === 0;
    }
    _isCursorAtEnd() {
        const len = this.textareaEl.value.length;
        return this.textareaEl.selectionStart === len && this.textareaEl.selectionEnd === len;
    }
    _cursorToEnd() {
        const len = this.textareaEl.value.length;
        this.textareaEl.setSelectionRange(len, len);
    }

    _send() {
        const text = this.textareaEl.value;
        const images = this._imageTarget() ? this.images : [];
        if ((!text || !text.trim()) && !images.length) return;

        const sessionId = this.app.activeTerminalId;
        const info = sessionId ? this.app.terminals[sessionId] : null;
        if (!info || !info.instance.alive) return;

        const status = info.instance.status;
        if (status === 'tooluse') {
            this._flashStatus('Bloqueado: terminal aguardando confirmação de tool-use', true);
            return;
        }

        const ws = info.instance.ws;
        if (!ws || ws.readyState !== WebSocket.OPEN) {
            this._flashStatus('WebSocket desconectado', true);
            return;
        }

        // Use the same terminal input contract as direct paste.
        // Bracketed paste is used automatically when the active terminal supports it.
        if (!(images.length ? info.instance.sendComposerText(text, images) : info.instance.sendComposerText(text))) {
            this._flashStatus('Falha ao enviar para o terminal', true);
            return;
        }

        this.images = [];
        this._renderAttach();

        // Push to history (no consecutive duplicates)
        if (text.trim() && this.history[this.history.length - 1] !== text) {
            this.history.push(text);
            if (this.history.length > 50) this.history = this.history.slice(-50);
            this._persistHistory();
        }

        this.textareaEl.value = '';
        this.historyIdx = null;
        this._draft = '';
        this._flashStatus(`Enviado para ${this.app.getDisplayName(sessionId)}`, false);

        // Re-focus the textarea (don't yank focus to terminal)
        this.textareaEl.focus();
    }

    _flashStatus(text, isWarn) {
        this.statusEl.textContent = text;
        this.statusEl.classList.toggle('warn', !!isWarn);
        if (this._statusTimer) clearTimeout(this._statusTimer);
        this._statusTimer = setTimeout(() => {
            this.statusEl.textContent = '';
            this.statusEl.classList.remove('warn');
        }, 2500);
    }

    _persistHistory() {
        if (this._saveTimer) clearTimeout(this._saveTimer);
        this._saveTimer = setTimeout(() => {
            try { window.pywebview.api.set_composer_history(this.history); } catch (e) {}
        }, 400);
    }

    /** Called by App when active terminal changes or status updates. */
    refreshTarget() {
        const sessionId = this.app.activeTerminalId;
        if (!sessionId || !this.app.terminals[sessionId]) {
            this.targetEl.textContent = 'Sem terminal ativo';
            this.targetEl.className = 'composer-target stopped';
            this.textareaEl.disabled = true;
            this.sendBtnEl.disabled = true;
            return;
        }
        const info = this.app.terminals[sessionId];
        const name = this.app.getDisplayName(sessionId);
        const status = info.instance.status;

        if (!info.instance.alive) {
            this.targetEl.textContent = `→ ${name} (parado)`;
            this.targetEl.className = 'composer-target stopped';
            this.textareaEl.disabled = true;
            this.sendBtnEl.disabled = true;
            return;
        }

        if (status === 'tooluse') {
            this.targetEl.textContent = info.instance.acceptsImages
                ? `→ ${name} (aprove no card acima)`
                : `→ ${name} (aguardando tool-use)`;
            this.targetEl.className = 'composer-target tooluse';
            this.textareaEl.disabled = true;
            this.sendBtnEl.disabled = true;
            return;
        }

        // 'waiting' = claude is idle waiting for your input — keep composer usable,
        // just hint at it. (Distinct from 'tooluse', which you answer in the terminal.)
        if (status === 'waiting') {
            this.targetEl.textContent = `→ ${name} (aguardando você)`;
            this.targetEl.className = 'composer-target waiting';
            this.textareaEl.disabled = false;
            this.sendBtnEl.disabled = false;
            return;
        }

        this.targetEl.textContent = `→ ${name}`;
        this.targetEl.className = 'composer-target';
        this.textareaEl.disabled = false;
        this.sendBtnEl.disabled = false;
    }

    focus() {
        this.textareaEl.focus();
    }
}
