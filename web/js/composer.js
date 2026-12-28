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

const CARET_IDLE_MS = 10000;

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

        this.wrapEl = document.getElementById('composer-input-wrap');
        this.backdropEl = document.getElementById('composer-backdrop');
        this._menu = null;           // {items, sel, token} enquanto o menu de / está aberto
        this.menuEl = null;

        this._bindEvents();
    }

    /** Sent messages of the last sessions (App.init, from config.json). */
    setHistory(history) {
        if (Array.isArray(history)) this.history = history;
    }

    // ---- aba SDK: autocomplete de / e destaque de ultrathink ------------------------------
    _activeInstance() {
        const id = this.app.activeTerminalId;
        const info = id ? this.app.terminals[id] : null;
        return info ? info.instance : null;
    }

    _slashCommands() {
        const inst = this._activeInstance();
        const l = inst && inst.slashCommands;
        return Array.isArray(l) && l.length && typeof SlashMenu !== 'undefined' ? l : null;
    }

    _updateMenu() {
        const cmds = this._slashCommands();
        const ta = this.textareaEl;
        const tok = cmds && !ta.disabled && ta.selectionStart === ta.selectionEnd
            ? SlashMenu.findSlashToken(ta.value, ta.selectionStart) : null;
        const items = tok ? SlashMenu.filterCommands(cmds, tok.query, 12) : [];
        if (!items.length) { this._closeMenu(); return; }
        const prev = this._menu && this._menu.items[this._menu.sel];
        let sel = prev ? items.findIndex((c) => c.name === prev.name) : 0;
        if (sel < 0) sel = 0;
        this._menu = { items, sel, token: tok };
        this._renderMenu();
    }

    _renderMenu() {
        if (!this.menuEl) {
            this.menuEl = document.createElement('div');
            this.menuEl.className = 'slash-menu';
            // mousedown: não tira o foco do textarea
            this.menuEl.addEventListener('mousedown', (e) => e.preventDefault());
            document.body.appendChild(this.menuEl);
        }
        const esc = (t) => String(t == null ? '' : t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
        this.menuEl.innerHTML = this._menu.items.map((c, i) =>
            '<div class="slash-menu-item' + (i === this._menu.sel ? ' sel' : '') + '" data-i="' + i + '">'
            + '<span class="slash-menu-name">/' + esc(c.name) + '</span>'
            + (c.hint ? '<span class="slash-menu-hint">' + esc(c.hint) + '</span>' : '')
            + (c.description ? '<span class="slash-menu-desc">' + esc(c.description) + '</span>' : '')
            + '</div>').join('');
        this.menuEl.querySelectorAll('.slash-menu-item').forEach((el) => {
            el.addEventListener('click', () => this._completeMenu(Number(el.dataset.i)));
        });
        const r = this.textareaEl.getBoundingClientRect();
        this.menuEl.style.left = r.left + 'px';
        this.menuEl.style.width = Math.min(r.width, 720) + 'px';
        // acima do textarea, medido depois de visível (bottom via innerHeight erra quando a janela não bate com o layout)
        this.menuEl.style.bottom = '';
        this.menuEl.style.display = 'block';
        this.menuEl.style.top = Math.max(4, r.top - this.menuEl.offsetHeight - 2) + 'px';
        const selEl = this.menuEl.querySelector('.sel');
        if (selEl && selEl.scrollIntoView) selEl.scrollIntoView({ block: 'nearest' });
    }

    _closeMenu() {
        this._menu = null;
        if (this.menuEl) this.menuEl.style.display = 'none';
    }

    _completeMenu(i) {
        const m = this._menu;
        if (!m || !m.items[i]) return;
        const ta = this.textareaEl;
        const r = SlashMenu.applyCompletion(ta.value, m.token, m.items[i].name);
        ta.value = r.text;
        ta.setSelectionRange(r.cursor, r.cursor);
        this._closeMenu();
        this._syncBackdrop();
        ta.focus();
    }

    /** Teclas do menu aberto; true se consumiu. Roda antes de histórico e envio. */
    _menuKey(e) {
        const m = this._menu;
        if (!m) return false;
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            const n = m.items.length;
            m.sel = (m.sel + (e.key === 'ArrowDown' ? 1 : n - 1)) % n;
            this._renderMenu();
        } else if (e.key === 'Enter' && m.items[m.sel] && m.items[m.sel].name === m.token.query) {
            // "/compact" já completo: Enter envia, não completa de novo
            this._closeMenu();
            return false;
        } else if ((e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.altKey) || e.key === 'Tab') {
            this._completeMenu(m.sel);
        } else if (e.key === 'Escape') {
            this._closeMenu();
        } else {
            return false;
        }
        e.preventDefault();
        e.stopPropagation();
        return true;
    }

    _blinkCaret() {
        this._caretUntil = Date.now() + CARET_IDLE_MS;
        if (this._caretTimer) return;
        this.textareaEl.classList.remove('caret-still');
        const check = () => {
            const left = this._caretUntil - Date.now();
            this._caretTimer = left > 0 ? setTimeout(check, left + 20) : null;
            if (!this._caretTimer) this.textareaEl.classList.add('caret-still');
        };
        this._caretTimer = setTimeout(check, CARET_IDLE_MS + 20);
    }

    /** Backdrop do ultrathink: espelha o texto do textarea (só alvo SDK); pinta o fundo da palavra.
     *  Sem a palavra no texto não há o que pintar, e a tecla não paga cópia nem medida. */
    _syncBackdrop() {
        const wrap = this.wrapEl, bd = this.backdropEl, ta = this.textareaEl;
        if (!wrap || !bd) return;
        const inst = this._activeInstance();
        const on = !!(inst && inst.highlightsUltrathink && typeof SlashMenu !== 'undefined' && !ta.disabled
            && /ultrathink/i.test(ta.value));
        if (on !== !!this._backdropOn) {
            this._backdropOn = on;
            wrap.classList.toggle('hl', on);
            if (!on) bd.textContent = '';
        }
        if (!on) return;
        const esc = (t) => t.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
        bd.innerHTML = SlashMenu.ultrathinkSegments(ta.value)
            .map((g) => g.kw ? '<span class="ut-rainbow">' + esc(g.text) + '</span>' : esc(g.text)).join('') + '\u200b';
        // a barra de rolagem do textarea come largura: o backdrop reserva a mesma
        const cs = getComputedStyle(ta);
        bd.style.paddingRight = (parseFloat(cs.paddingRight) + (ta.offsetWidth - ta.clientWidth)) + 'px';
        bd.scrollTop = ta.scrollTop;
    }

    _bindEvents() {
        this.textareaEl.addEventListener('keydown', (e) => this._onKeyDown(e));
        // The caret blinks while the box is in use, then stays lit: every blink is a frame drawn,
        // and an idle window with the focus here did little else (theme.css .caret-still).
        for (const event of ['focus', 'input', 'keydown', 'mousedown']) {
            this.textareaEl.addEventListener(event, () => this._blinkCaret());
        }
        this.textareaEl.addEventListener('input', () => {
            this._syncBackdrop();
            this._updateMenu();
            const inst = this._activeInstance();
            if (inst && inst.warm && this.textareaEl.value) inst.warm();
        });
        this.textareaEl.addEventListener('keyup', (e) => {
            // cursor andou sem digitar (setas esquerda/direita, Home/End): reavalia o token
            if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) this._updateMenu();
        });
        this.textareaEl.addEventListener('click', () => this._updateMenu());
        this.textareaEl.addEventListener('blur', () => this._closeMenu());
        this.textareaEl.addEventListener('scroll', () => { if (this.backdropEl) this.backdropEl.scrollTop = this.textareaEl.scrollTop; });
        if (typeof ResizeObserver !== 'undefined') new ResizeObserver(() => this._syncBackdrop()).observe(this.textareaEl);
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
        if (ta.disabled) { ta.value += (ta.value && !/\s$/.test(ta.value) ? ' ' : '') + text; this._syncBackdrop(); return; }
        const s = ta.selectionStart, e = ta.selectionEnd;
        const before = ta.value.slice(0, s), after = ta.value.slice(e);
        const sep = before && !/\s$/.test(before) ? ' ' : '';
        ta.value = before + sep + text + after;
        const pos = (before + sep + text).length;
        ta.focus();
        ta.setSelectionRange(pos, pos);
        this._syncBackdrop();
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
        if (this._menuKey(e)) return;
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
            this._syncBackdrop();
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
            this._syncBackdrop();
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
        this._syncBackdrop();
        this._closeMenu();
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
        this._refreshTarget();
        this._syncBackdrop();
        if (this._menu && !this._slashCommands()) this._closeMenu();
    }

    /** Texto, cor e trava do composer pro estado da aba ativa. Só escreve o que mudou: isto roda
     *  a cada mudança de estado de qualquer aba. */
    _refreshTarget() {
        const sessionId = this.app.activeTerminalId;
        const info = sessionId && this.app.terminals[sessionId];
        let text, cls = '', off = true;
        if (!info) {
            text = 'Sem terminal ativo';
            cls = 'stopped';
        } else {
            const name = this.app.getDisplayName(sessionId);
            const status = info.instance.status;
            if (!info.instance.alive) {
                text = `→ ${name} (parado)`;
                cls = 'stopped';
            } else if (status === 'tooluse') {
                text = info.instance.acceptsImages
                    ? `→ ${name} (aprove no card acima)`
                    : `→ ${name} (aguardando tool-use)`;
                cls = 'tooluse';
            } else {
                // 'waiting' = claude is idle waiting for your input — keep composer usable,
                // just hint at it. (Distinct from 'tooluse', which you answer in the terminal.)
                text = status === 'waiting' ? `→ ${name} (aguardando você)` : `→ ${name}`;
                cls = status === 'waiting' ? 'waiting' : '';
                off = false;
            }
        }
        const className = cls ? `composer-target ${cls}` : 'composer-target';
        if (this.targetEl.textContent !== text) this.targetEl.textContent = text;
        if (this.targetEl.className !== className) this.targetEl.className = className;
        if (this.textareaEl.disabled !== off) this.textareaEl.disabled = off;
        if (this.sendBtnEl.disabled !== off) this.sendBtnEl.disabled = off;
    }

    focus() {
        this.textareaEl.focus();
    }
}
