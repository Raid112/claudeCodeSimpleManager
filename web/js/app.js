/**
 * Main app — orchestrates sidebar, tabs, and terminal instances.
 */

/**
 * Splitter — drags the divider between terminal-pane and composer-pane.
 * Persists ratio to config.json via bridge (debounced).
 */
class Splitter {
    constructor(splitAreaEl, splitterEl, terminalPaneEl, composerPaneEl) {
        this.splitArea = splitAreaEl;
        this.splitter = splitterEl;
        this.terminalPane = terminalPaneEl;
        this.composerPane = composerPaneEl;
        this._dragging = false;
        this._saveTimer = null;
        this.onResize = null; // callback for re-fitting terminal

        this.splitter.addEventListener('mousedown', (e) => this._onDown(e));
        document.addEventListener('mousemove', (e) => this._onMove(e));
        document.addEventListener('mouseup', () => this._onUp());

        // Double-click splitter → toggle composer collapse
        this.splitter.addEventListener('dblclick', () => this.toggleCollapse());
    }

    setRatio(ratio) {
        ratio = Math.max(0.1, Math.min(0.95, ratio));
        this.terminalPane.style.flexBasis = `${ratio * 100}%`;
        this.composerPane.style.flexBasis = `${(1 - ratio) * 100}%`;
        this._currentRatio = ratio;
        if (this.onResize) this.onResize();
    }

    setCollapsed(collapsed) {
        this.composerPane.classList.toggle('collapsed', collapsed);
        // Keep splitter visible even when collapsed — it's the only way back via mouse.
        this.splitter.classList.toggle('collapsed-handle', collapsed);
        this.splitter.title = collapsed
            ? 'Composer minimizado — clique duplo ou Ctrl+\\ para reabrir'
            : 'Arraste para redimensionar (duplo-clique minimiza)';
        this.terminalPane.style.flexBasis = collapsed ? '100%' : `${(this._currentRatio || 0.6) * 100}%`;
        this._collapsed = collapsed;
        if (this.onResize) this.onResize();
    }

    toggleCollapse() {
        this.setCollapsed(!this._collapsed);
        this._persist();
    }

    _onDown(e) {
        // When collapsed, mousedown on the handle opens the composer back instead of dragging.
        if (this._collapsed) {
            this.setCollapsed(false);
            this._persist();
            e.preventDefault();
            return;
        }
        this._dragging = true;
        this.splitter.classList.add('dragging');
        this.splitArea.classList.add('resizing');
        e.preventDefault();
    }

    _onMove(e) {
        if (!this._dragging) return;
        const rect = this.splitArea.getBoundingClientRect();
        const offset = e.clientY - rect.top;
        const ratio = offset / rect.height;
        this.setRatio(ratio);
    }

    _onUp() {
        if (!this._dragging) return;
        this._dragging = false;
        this.splitter.classList.remove('dragging');
        this.splitArea.classList.remove('resizing');
        this._persist();
    }

    _persist() {
        if (this._saveTimer) clearTimeout(this._saveTimer);
        this._saveTimer = setTimeout(() => {
            window.pywebview.api.set_layout({
                split_ratio: this._currentRatio,
                composer_collapsed: !!this._collapsed,
            });
        }, 300);
    }
}

class App {
    constructor() {
        this.terminals = {};  // { sessionId: { instance: TerminalInstance, groupName, container } }
        this.activeTerminalId = null;
        this.wsPort = null;
        this._isRenaming = false;
        this._adoptingExternal = new Set();

        // Work-items snapshot ({version, items, session_links}), refreshed after local
        // mutations and periodically so external actors (Hermes/gateway) appear without
        // requiring an app restart. Live state (running/ready) is joined in from get_terminals
        // at render time.
        this.workItems = { items: [], session_links: {} };

        // Gaveta: id do work item travado (só as abas dele ficam expandidas). null = nada travado.
        this.lockedWiId = null;
        this.sidebarWidth = 260;
        this.sidebarCollapsed = false;
        // Cabeçalhos colapsados da sidebar (layout.collapsed_sections). "Fechados" começa fechado.
        this.collapsedSections = new Set(['closed']);
        // Abas fechadas nas últimas 24h (terminal/recent_closed.py), lidas no tick de 5s.
        this.recentClosedTabs = [];

        this.sidebarEl = document.getElementById('sidebar-groups');
        this.tabBarEl = document.getElementById('tab-bar');
        this.terminalContainerEl = document.getElementById('terminal-container');
        this.welcomeEl = document.getElementById('welcome');

        this.sidebar = new Sidebar(this.sidebarEl, this);
        this.tabBar = new TabBar(this.tabBarEl, this);

        // Splitter for terminal/composer panes
        this.splitter = new Splitter(
            document.getElementById('split-area'),
            document.getElementById('pane-splitter'),
            document.getElementById('terminal-pane'),
            document.getElementById('composer-pane'),
        );
        this.splitter.onResize = () => this._fitActiveTerminal();

        // Composer (bottom message editor)
        this.composer = new Composer(this);

        // Work-items overlays (link popover, close ceremony, daily digest)
        this.workItemsUI = new WorkItemsUI(this);
        this.agentApprovals = new AgentApprovals(this, document.getElementById('agent-approvals'));
        const reloadSessionsBtn = document.getElementById('reload-sessions-btn');
        if (reloadSessionsBtn) {
            reloadSessionsBtn.addEventListener('click', () => this.refreshStatus());
        }
        const softBtn = document.getElementById('soft-reload-btn');
        if (softBtn) softBtn.addEventListener('click', () => this._softReload(softBtn));
        const dailyBtn = document.getElementById('daily-btn');
        if (dailyBtn) dailyBtn.addEventListener('click', () => this.workItemsUI.openDaily());
        // Sem DevTools aberto por padrão, a pasta de logs é a única porta de entrada do
        // diagnóstico — deixá-la a um clique é o que faz o log ser usado quando o bug acontece.
        const logsBtn = document.getElementById('logs-btn');
        if (logsBtn) logsBtn.addEventListener('click', async () => {
            if (typeof UiLog !== 'undefined') await UiLog.flush();
            try { await window.pywebview.api.open_logs_dir(); } catch (e) {}
        });

        // Add group is now the "＋ pasta" chip in the sidebar's Nova aba section.
        const addGroupBtn = document.getElementById('add-group-btn');
        if (addGroupBtn) addGroupBtn.addEventListener('click', () => this.addGroup());

        // Resize handler
        window.addEventListener('resize', () => this._fitActiveTerminal());

        // Ctrl+\ → toggle composer collapse. Capture phase so we run BEFORE xterm
        // intercepts the keystroke and forwards it to the PTY.
        window.addEventListener('keydown', (e) => {
            if (e.ctrlKey && (e.key === '\\' || e.code === 'Backslash' || e.keyCode === 220)) {
                e.preventDefault();
                e.stopPropagation();
                this.splitter.toggleCollapse();
            }
        }, true);

        // Status polling
        setInterval(() => this.refreshStatus(), 2000);
        // Skip the poll while a dispatch (approve/retry) is in flight: dispatch
        // is synchronous and can visibly block on the pywebview thread (Task 2),
        // so a poll firing mid-dispatch would just queue behind it and then
        // re-render the card out from under the pending "Enviando…" state.
        // refresh() itself also guards on this, but checking here first skips
        // the round trip entirely instead of firing it and discarding the result.
        setInterval(() => {
            if (!this.agentApprovals.dispatchInFlight) this.agentApprovals.refresh();
        }, 2000);

        // Cache-timer tick — re-render tab bar each 15s so MM:SS counts down visibly
        // without coupling to the heavier 2s status poll.
        setInterval(() => {
            if (Object.keys(this.terminals).length > 0) this.tabBar.render({ onlyIfChanged: true });
        }, 15000);

        this._bindSidebarResize();
        const toggleBtn = document.getElementById('sidebar-toggle-btn');
        if (toggleBtn) toggleBtn.addEventListener('click', () => this.setSidebarCollapsed(!this.sidebarCollapsed));
        const railExpand = document.getElementById('sidebar-rail-expand');
        if (railExpand) railExpand.addEventListener('click', () => this.setSidebarCollapsed(false));
    }

    // ---------- sidebar collapse ----------
    /** Colapsada = trilho fino com um ponto por task em andamento (Sidebar._renderRail).
     * Sem atalho de teclado: Ctrl+B é do Claude Code (manda o comando pro background). */
    setSidebarCollapsed(collapsed, persist = true) {
        this.sidebarCollapsed = !!collapsed;
        const el = document.getElementById('sidebar');
        if (el) el.classList.toggle('collapsed', this.sidebarCollapsed);
        const btn = document.getElementById('sidebar-toggle-btn');
        if (btn) btn.textContent = this.sidebarCollapsed ? '»' : '«';
        requestAnimationFrame(() => this._fitActiveTerminal());
        if (persist) {
            try { window.pywebview.api.set_layout({ sidebar_collapsed: this.sidebarCollapsed }); } catch (e) {}
        }
    }

    async toggleSection(key) {
        if (this.collapsedSections.has(key)) this.collapsedSections.delete(key);
        else this.collapsedSections.add(key);
        await this.sidebar.render();
        try { window.pywebview.api.set_layout({ collapsed_sections: [...this.collapsedSections] }); } catch (e) {}
    }

    // ---------- fechados recentemente ----------
    async refreshClosedTabs() {
        const api = window.pywebview && window.pywebview.api;
        if (!api || typeof api.list_closed_tabs !== 'function') return false;   // app sem restart
        let next;
        try { next = await api.list_closed_tabs(); } catch (e) { return false; }
        next = Array.isArray(next) ? next : [];
        if (JSON.stringify(next) === JSON.stringify(this.recentClosedTabs)) return false;
        this.recentClosedTabs = next;
        return true;
    }

    /** O que precisa pra reabrir a aba depois: lido antes do delete em closeTerminal. */
    _closedTabRecord(sessionId) {
        const info = this.terminals[sessionId];
        if (!info || info.terminalType === 'powershell') return null;
        const link = this.linkOf(sessionId);
        return {
            group_name: info.groupName,
            path: info.path,
            terminal_type: info.terminalType || 'claude',
            claude_session_id: info.claudeSessionId || null,
            agent_session_id: info.agentSessionId || null,
            session_key: info.sessionKey || null,
            custom_name: info.customName || null,
            wi_id: (link && link.wi_id) || null,
            last_message_time: info.instance.lastUserMessageTime || null,
        };
    }

    /** Reabre uma aba fechada: --resume pela sessão dela, mesmo nome, mesma task. Se a
     * sessão já está aberta noutra aba, só vai pra ela. */
    async reviveTab(recId, opts = {}) {
        const rec = (this.recentClosedTabs || []).find(t => t.id === recId);
        if (!rec) return null;
        const api = window.pywebview.api;
        // Aba claude sem nenhuma mensagem não tem transcript: --resume falharia. Abre nova.
        const resumable = (rec.terminal_type || 'claude') !== 'claude' || !!rec.last_message_time;
        const providerId = resumable ? (rec.agent_session_id || rec.claude_session_id || null) : null;
        const already = providerId && Object.keys(this.terminals).find(id => {
            const i = this.terminals[id];
            return i.agentSessionId === providerId || i.claudeSessionId === providerId;
        });
        let sessionId = already || null;
        if (!sessionId) {
            // Task aguardando: reabrir a aba é voltar a trabalhar nela.
            const it = rec.wi_id && (this.workItems.items || []).find(x => x.id === rec.wi_id);
            if (it && !it.done && it.workflow_state === 'waiting') await this.setWorkItemWaiting(it.id, false);
            const before = new Set(Object.keys(this.terminals));
            await this.openTerminal(rec.group_name, rec.path, false, resumable ? (rec.claude_session_id || null) : null,
                rec.terminal_type || null, providerId, resumable ? (rec.session_key || null) : null);
            sessionId = Object.keys(this.terminals).find(id => !before.has(id)) || null;
            if (sessionId) {
                const info = this.terminals[sessionId];
                if (rec.custom_name) info.customName = rec.custom_name;
                if (rec.last_message_time) info.instance.lastUserMessageTime = rec.last_message_time;
                // O link sobrevive ao fechar (session_links não é limpo), então a aba
                // normalmente já volta ligada. Só religa quando ele sumiu.
                const open = it && !it.done && !it.merged_into;
                if (open && !this.linkOf(sessionId)) await this.linkSessionToItem(sessionId, it.id);
            }
        }
        try { await api.forget_closed_tab(recId); } catch (e) {}
        await this.refreshClosedTabs();
        if (!opts.quiet) {
            if (sessionId) this.switchToTerminal(sessionId);
            this.tabBar.render();
            await this.sidebar.render();
            this._saveSessions();
        }
        if (typeof UiLog !== 'undefined') UiLog.push('tab.revive', { rec: recId, session: sessionId, reused: !!already });
        return sessionId;
    }

    /** Reabre uma task concluída e as abas dela que fecharam nas últimas 24h. A task volta
     * antes das abas: aba aberta antes cairia em Avulso. */
    async reviveWorkItem(wiId) {
        const tabs = (this.recentClosedTabs || []).filter(t => t.wi_id === wiId);
        await this.reopenWorkItem(wiId);
        let first = null;
        for (const t of tabs) {
            // Uma aba que não volta não segura as outras nem o redesenho.
            try {
                const id = await this.reviveTab(t.id, { quiet: true });
                if (!first && id) first = id;
            } catch (e) { console.warn('reviveTab failed', t.id, e); }
        }
        if (first) this.switchToTerminal(first);
        this.tabBar.render();
        await this.sidebar.render();
        this._saveSessions();
    }

    // ---------- sidebar resize ----------
    /** Arrastar a borda direita da sidebar. O handle mora em .sidebar (não em
     * #sidebar-groups, que é reescrito inteiro a cada 2s e mataria o arrasto).
     * O fit do xterm só roda no mouseup: cada fit manda um resize do PTY pelo WebSocket. */
    _bindSidebarResize() {
        const handle = document.getElementById('sidebar-resizer');
        const el = document.getElementById('sidebar');
        if (!handle || !el) return;
        let dragging = false;
        handle.addEventListener('mousedown', (e) => {
            e.preventDefault();
            dragging = true;
            document.body.classList.add('col-resizing');
        });
        const stop = () => {
            if (!dragging) return;
            dragging = false;
            document.body.classList.remove('col-resizing');
            this._fitActiveTerminal();
            try { window.pywebview.api.set_layout({ sidebar_width: this.sidebarWidth }); } catch (e) {}
        };
        document.addEventListener('mousemove', (e) => {
            if (!dragging) return;
            // Soltar o botão fora da janela não dispara mouseup — e o handle fica na borda
            // esquerda, onde arrastar pra fora é fácil. e.buttons===0 = já soltou.
            if (e.buttons === 0) { stop(); return; }
            this.setSidebarWidth(e.clientX - el.getBoundingClientRect().left);
        });
        document.addEventListener('mouseup', stop);
    }

    setSidebarWidth(px) {
        this.sidebarWidth = Math.max(180, Math.min(600, Math.round(px)));
        document.documentElement.style.setProperty('--sidebar-w', `${this.sidebarWidth}px`);
    }

    /** Trava/destrava a gaveta de um work item. Travado = só as abas dele expandidas na barra;
     * clicar no mesmo card de novo destrava (e nada colapsa). */
    async toggleLockedItem(wiId) {
        this.lockedWiId = (this.lockedWiId === wiId) ? null : wiId;
        this.tabBar.render();
        await this.sidebar.render();
        await this.agentApprovals.refresh();
        try { await window.pywebview.api.set_layout({ locked_wi_id: this.lockedWiId }); } catch (e) {}
    }

    async init() {
        this.wsPort = await window.pywebview.api.get_ws_port();

        // Apply saved layout before sessions render so xterm fits the right size on first paint
        try {
            const layout = await window.pywebview.api.get_layout();
            if (layout) {
                this.splitter.setRatio(layout.split_ratio || 0.6);
                this.splitter.setCollapsed(!!layout.composer_collapsed);
                this.setSidebarWidth(layout.sidebar_width || 260);
                this.lockedWiId = layout.locked_wi_id || null;
                if (Array.isArray(layout.collapsed_sections)) this.collapsedSections = new Set(layout.collapsed_sections);
                this.setSidebarCollapsed(!!layout.sidebar_collapsed, false);
            }
        } catch (e) { /* defaults remain */ }

        // Load work-items snapshot before first sidebar paint so links render immediately.
        try {
            this.workItems = await window.pywebview.api.list_work_items();
        } catch (e) { /* empty default remains */ }
        await this.refreshClosedTabs();

        await this.sidebar.render();
        this._updateWelcome();

        // xterm mede a célula no open: abrir antes da fonte carregar fixa a métrica do fallback.
        await this._fontsReady();

        // Restore previous sessions
        await this._restoreSessions();

        // Periodic session save (every 10s) to survive crashes
        setInterval(() => this._saveSessions(), 10000);

        // Work Items can also be created/changed through the Hermes gateway, outside this
        // webview. Keep the sidebar/tab projection fresh without requiring a restart.
        setInterval(async () => {
            await this._pollWake();
            // Uma aba claude também cria item agora (terminal/task_tools.py), então o snapshot
            // muda sem clique. Com um editor aberto (renomear, descrição) o redesenho espera
            // o próximo tick. Olha o DOM, não uma flag: sem editor na tela, nada segura.
            if (document.querySelector('.wi-desc-input, .wi-proj-input, .sidebar-rename-input, .tab-rename-input')) return;
            const items = await this.refreshWorkItems();
            // refreshWorkItems já redesenhou se o snapshot mudou; senão, só a lista de fechados.
            if (await this.refreshClosedTabs() && !items) await this.sidebar.render();
            await this._reconcileSuspension();
        }, 5000);
    }

    /** OpenMono Nerd (web/fonts) carregada antes do primeiro terminal. Teto de 3s: sem a
     * fonte o app abre com o fallback, não trava. */
    async _fontsReady() {
        if (typeof document === 'undefined' || !document.fonts || !document.fonts.load) return;
        const want = Promise.all(['14px', 'bold 14px', 'italic 14px']
            .map(s => document.fonts.load(`${s} "OpenMono Nerd"`))).catch(() => {});
        await Promise.race([want, new Promise(r => setTimeout(r, 3000))]);
        // Fallback é a Cascadia: falha de carga parece "nada mudou". O log responde.
        let ok = false;
        try { ok = document.fonts.check('14px "OpenMono Nerd"'); } catch (e) {}
        if (typeof UiLog !== 'undefined') UiLog.push('font.ready', { family: 'OpenMono Nerd', ok });
    }

    /** Parked task's tab off screen → ask the backend to suspend it (it says no while the
     * tab is mid-turn or its process tree is using CPU). Suspended tab whose task came back
     * (by hand or a Teams reply) or that is on screen → wake. Active tasks: untouched. */
    async _reconcileSuspension() {
        const api = window.pywebview && window.pywebview.api;
        if (!api || typeof api.suspend_terminal !== 'function') return;
        for (const [id, info] of Object.entries(this.terminals)) {
            const inst = info.instance;
            const move = SuspendPolicy.decide({
                hidden: this.isTabHidden(id),
                suspended: !!inst.suspended,
                active: id === this.activeTerminalId,
                busy: !!inst._suspendBusy,
            });
            if (move === 'wake') {
                await this.wakeTerminal(id);
            } else if (move === 'suspend') {
                inst._suspendBusy = true;
                try {
                    const verdict = await api.suspend_terminal(id);
                    if (verdict === 'suspended' && !inst.suspended) {
                        inst.suspended = true;
                        inst.backendState = null;
                        inst.term.write(SUSPENDED_BANNER);
                        if (typeof UiLog !== 'undefined') UiLog.push('tab.suspend', { session: id });
                        this.sidebar.render();
                    }
                } catch (e) { /* best-effort: next tick asks again */ }
                finally { inst._suspendBusy = false; }
            }
        }
    }

    async wakeTerminal(sessionId) {
        const info = this.terminals[sessionId];
        if (!info || !info.instance.suspended || info.instance._suspendBusy) return false;
        const inst = info.instance;
        inst._suspendBusy = true;
        try {
            inst.fit();
            const { cols, rows } = inst.term;
            inst.term.write(WAKING_BANNER);
            const ok = await window.pywebview.api.wake_terminal(sessionId, cols, rows);
            if (ok) inst.suspended = false;
            if (typeof UiLog !== 'undefined') UiLog.push('tab.wake', { session: sessionId, cols, rows, ok: !!ok });
            this.tabBar.render();
            this.sidebar.render();
            return !!ok;
        } catch (e) {
            return false;
        } finally {
            inst._suspendBusy = false;
        }
    }

    async openTerminal(groupName, path, continueSession = false, claudeSessionId = null, terminalType = null, agentSessionId = null, sessionKey = null, suspended = false) {
        const result = await window.pywebview.api.open_terminal(
            groupName, path, 120, 30, terminalType, continueSession, claudeSessionId,
            agentSessionId, sessionKey, !!suspended);
        const sessionId = result.session_id;
        // Fresh claude sessions get their claude_session_id at spawn — capture it so the
        // work-item link is available immediately (no waiting for the 2s poll to backfill).
        if (!claudeSessionId && result.claude_session_id) {
            claudeSessionId = result.claude_session_id;
        }

        // Create container for this terminal
        const wrapper = document.createElement('div');
        wrapper.className = 'terminal-wrapper';
        wrapper.id = `term-${sessionId}`;
        this.terminalContainerEl.appendChild(wrapper);

        // Create xterm instance
        // Instância --sdk: aba claude é SdkTerminalInstance (web/js/sdk-view.js).
        const InstanceClass = (result.sdk && window.SdkTerminalInstance) ? window.SdkTerminalInstance : TerminalInstance;
        const instance = new InstanceClass(sessionId, this.wsPort, wrapper, result.ws_capability);
        instance.suspended = !!result.suspended;
        if (instance.suspended) instance.term.write(SUSPENDED_BANNER);

        this.terminals[sessionId] = {
            instance,
            groupName,
            path,
            container: wrapper,
            claudeSessionId: claudeSessionId,
            agentSessionId: result.agent_session_id || agentSessionId || claudeSessionId || null,
            sessionKey: result.session_key || sessionKey || null,
            terminalType: result.terminal_type || terminalType || 'claude',
            customName: null,
        };

        // Switch to this terminal
        this.switchToTerminal(sessionId);
        await this.sidebar.render();
    }

    switchToTerminal(sessionId) {
        if (!this.terminals[sessionId]) return;
        // Opening a suspended tab (sidebar click, task back to active) brings its process
        // back. Not during restore: openTerminal switches to every tab it opens.
        if (!this._restoring && this.terminals[sessionId].instance.suspended) {
            this.wakeTerminal(sessionId);
        }

        // Save scroll position of the outgoing terminal
        if (this.activeTerminalId && this.terminals[this.activeTerminalId]) {
            const outgoing = this.terminals[this.activeTerminalId].instance;
            const buf = outgoing.term.buffer.active;
            outgoing._savedViewportY = buf.viewportY;
            outgoing._savedAutoFollow = outgoing.autoFollow;
        }

        this.activeTerminalId = sessionId;

        // Hide all, show active. ResizeObserver on the wrapper will fire once layout settles
        // and call fit() — no double-fit hack needed.
        for (const [id, info] of Object.entries(this.terminals)) {
            info.container.classList.toggle('active', id === sessionId);
        }

        this._updateWelcome();
        this.tabBar.render();
        this.sidebar.render();
        if (this.composer) this.composer.refreshTarget();

        // Focus the terminal so its interactive menus (arrows/Enter/Esc, plan mode,
        // selection prompts) get the keyboard immediately. The composer takes focus
        // only when the user clicks into it — otherwise arrows would drive composer
        // history instead of the menu and the tab would feel "stuck".
        const active = this.terminals[sessionId].instance;
        active.focus();
        if (active._savedAutoFollow === false && typeof active._savedViewportY === 'number') {
            // Defer one frame so xterm has rendered after display flip
            requestAnimationFrame(() => {
                try {
                    active.term.scrollToLine(active._savedViewportY);
                    active.autoFollow = false;
                    active._updateScrollBtn();
                } catch (e) { /* ignore */ }
            });
        }
    }

    async closeTerminal(sessionId) {
        const info = this.terminals[sessionId];
        if (!info || info._closing) return;
        info._closing = true;   // the 5s refresh and completeWorkItem can both ask for the same tab
        // "Fechados recentemente": registra antes de matar, enquanto o link e os ids existem.
        const closedRec = this._closedTabRecord(sessionId);
        if (closedRec && typeof window.pywebview.api.record_closed_tab === 'function') {
            try { await window.pywebview.api.record_closed_tab(closedRec); } catch (e) {}
        }

        // Dispose xterm + close WS
        info.instance.dispose();
        info.container.remove();

        // Kill PTY on server
        await window.pywebview.api.close_terminal(sessionId);

        delete this.terminals[sessionId];

        // Switch to another tab or show welcome. Só abas visíveis na barra: cair numa aba
        // escondida/aguardando deixava o terminal na tela sem aba correspondente.
        const remaining = Object.keys(this.terminals).filter(id => !this.isTabHidden(id));
        if (remaining.length > 0) {
            this.switchToTerminal(remaining[remaining.length - 1]);
        } else {
            this._clearActive();
        }

        await this.refreshClosedTabs();
        await this.sidebar.render();
        this._saveSessions();
    }

    async addGroup() {
        const result = await window.pywebview.api.add_group();
        if (result) {
            await this.sidebar.render();
        }
    }

    async _adoptExternalSession(serverData) {
        const sessionId = serverData.id;
        if (!sessionId || this.terminals[sessionId] || this._adoptingExternal.has(sessionId)) return false;

        this._adoptingExternal.add(sessionId);
        try {
            const capability = await window.pywebview.api.issue_ws_capability(sessionId);
            if (!capability) return false;

            const wrapper = document.createElement('div');
            wrapper.className = 'terminal-wrapper';
            wrapper.id = `term-${sessionId}`;
            this.terminalContainerEl.appendChild(wrapper);

            const InstanceClass = (serverData.sdk && window.SdkTerminalInstance) ? window.SdkTerminalInstance : TerminalInstance;
            const instance = new InstanceClass(sessionId, this.wsPort, wrapper, capability);
            instance.backendState = serverData.state || null;
            instance.backendStateTs = serverData.state_ts ? serverData.state_ts * 1000 : null;
            instance.modState = serverData.mod_state || null;
            this.terminals[sessionId] = {
                instance,
                groupName: serverData.group_name,
                path: serverData.path,
                container: wrapper,
                claudeSessionId: serverData.claude_session_id || null,
                agentSessionId: serverData.agent_session_id || serverData.claude_session_id || null,
                sessionKey: serverData.session_key || null,
                terminalType: serverData.terminal_type || 'claude',
                customName: null,
            };

            this.switchToTerminal(sessionId);
            return true;
        } finally {
            this._adoptingExternal.delete(sessionId);
        }
    }

    _renderUsageLimits(serverTerminals) {
        const el = document.getElementById('usage-limits');
        if (!el) return;
        const summary = UsageLimits.summarize(serverTerminals, Date.now());
        el.hidden = !summary;
        el.replaceChildren();
        if (!summary) return;
        for (const item of summary.items) {
            const chip = document.createElement('span');
            chip.className = `usage-chip ${item.level}`;
            chip.textContent = item.text;
            chip.title = `${item.title} (leitura há ${summary.ageSec}s)`;
            el.appendChild(chip);
        }
    }

    async refreshStatus() {
        // Update alive status from backend
        const serverTerminals = await window.pywebview.api.get_terminals();
        const serverMap = {};
        let sessionMetadataChanged = false;
        for (const t of serverTerminals) {
            serverMap[t.id] = t;
        }
        this._renderUsageLimits(serverTerminals);

        // Sessions opened through the Hermes gateway already have a PTY. Attach the
        // frontend to that PTY instead of opening a second one. This also makes the
        // manual reload button useful when the first poll raced the gateway dispatch.
        const externalSessions = findExternalSessions(serverTerminals, Object.keys(this.terminals));
        for (const session of externalSessions) {
            await this._adoptExternalSession(session);
        }

        for (const [id, info] of Object.entries(this.terminals)) {
            const serverData = serverMap[id];
            if (serverData !== undefined) {
                info.instance.alive = serverData.is_alive;
                if (!info.instance._suspendBusy) info.instance.suspended = !!serverData.suspended;
                // Sync the Claude session id from the backend — and FOLLOW it when it
                // changes (user ran /clear or /resume, backend reconciled + migrated the
                // link). Not just the first-detect case, or restore would resume the old id.
                if (serverData.claude_session_id && serverData.claude_session_id !== info.claudeSessionId) {
                    info.claudeSessionId = serverData.claude_session_id;
                }
                if (serverData.agent_session_id && serverData.agent_session_id !== info.agentSessionId) {
                    info.agentSessionId = serverData.agent_session_id;
                    sessionMetadataChanged = true;
                }
                if (serverData.session_key && !info.sessionKey) {
                    info.sessionKey = serverData.session_key;
                    sessionMetadataChanged = true;
                }
                if (serverData.terminal_type && !info.terminalType) {
                    info.terminalType = serverData.terminal_type;
                }
                // Authoritative hook state (claude only; null otherwise).
                info.instance.backendState = serverData.state || null;
                info.instance.backendStateTs = serverData.state_ts ? serverData.state_ts * 1000 : null;
                info.instance.modState = serverData.mod_state || null;
                this._maybePlayStateSound(id, info.instance, serverData.state, serverData.state_ts);
            }
        }

        // Persist provider IDs as soon as Codex/OpenCode discovery completes; a
        // quick app close must not lose the only information needed for resume.
        if (sessionMetadataChanged) this._saveSessions();

        // Skip re-render while user is editing a tab name
        if (this._isRenaming) return;

        // Always re-render to pick up ready/running transitions based on idle time
        this.tabBar.render({ onlyIfChanged: true });
        await this.sidebar.render({ onlyIfChanged: true });
        if (this.composer) this.composer.refreshTarget();
    }

    /**
     * Edge-trigger transition sounds from the authoritative hook state.
     * Driven by state_ts (each hook event bumps it) so it fires once per real
     * transition, not once per 2s poll. First observation sets a baseline with
     * no sound, so restoring sessions with pre-existing state stays silent.
     */
    _maybePlayStateSound(id, instance, state, stateTs) {
        const ts = stateTs || 0;
        if (instance._lastStateTs === undefined) {
            instance._lastStateTs = ts;
            return;
        }
        if (ts > instance._lastStateTs) {
            instance._lastStateTs = ts;
            if (state === 'ready') {
                TerminalInstance.playReadySound();
            } else if (state === 'tooluse' || state === 'waiting' || state === 'error') {
                TerminalInstance.playToolUseSound();
            }
            // Toast only when the window is in the background — sound covers the
            // foreground case and the toast would be redundant noise.
            if ((state === 'ready' || state === 'tooluse' || state === 'error') && !document.hasFocus()) {
                try {
                    window.pywebview.api.notify_state(id, this.getDisplayName(id), state);
                } catch (e) { /* notifications are best-effort */ }
            }
        }
    }

    // Soft reload (terminal/hot_reload.py): new Python for the gateway, the Hermes
    // publisher and the task tools; the tabs keep running. The label keeps the outcome
    // (green done, amber "still needs the full restart", red error) until the next click,
    // so "did it finish?" is answered by looking at the button.
    async _softReload(btn) {
        if (btn.classList.contains('busy')) return;
        btn.className = 'titlebar-daily busy';
        btn.textContent = '⏳ recarregando…';
        let r;
        try {
            r = await window.pywebview.api.soft_reload();
        } catch (e) {
            r = { ok: false, summary: 'falhou: ' + (e && e.message || e), errors: [String(e)] };
        }
        r = r || { ok: false, summary: 'sem resposta', errors: [] };
        const at = r.at ? ' ' + r.at.slice(0, 5) : '';
        const hard = r.needs_restart || [];
        let cls, label;
        if (!r.ok) { cls = 'err'; label = '✗ soft' + at + ': ' + (r.summary || 'erro'); }
        else if (hard.length) { cls = 'warn'; label = '⚠ soft' + at + ': falta restart (' + hard.length + ')'; }
        else { cls = 'ok'; label = '✓ soft' + at + ': ' + (r.summary || 'ok'); }
        btn.className = 'titlebar-daily ' + cls;
        btn.textContent = label;
        const lines = [r.summary || ''];
        if (r.changed && r.changed.length) lines.push('Recarregado: ' + r.changed.join(', '));
        if (r.restarted && r.restarted.length) lines.push('Subiu de novo: ' + r.restarted.join(', '));
        if (hard.length) lines.push('Só com restart completo: ' + hard.join(', '));
        if (r.errors && r.errors.length) lines.push('Erros: ' + r.errors.join(' | '));
        btn.title = lines.filter(Boolean).join('\n');
        if (typeof UiLog !== 'undefined' && UiLog.push) UiLog.push('soft.reload', { ok: !!r.ok, summary: r.summary, needs_restart: hard, errors: r.errors || [] });
    }

    async _restoreSessions() {
        try {
            const saved = await window.pywebview.api.load_sessions();
            if (!saved || !saved.tabs || saved.tabs.length === 0) return;

            this._restoring = true;
            for (const tab of saved.tabs) {
                try {
                    const tType = tab.terminal_type || null;
                    const providerSessionId = tab.agent_session_id || tab.claude_session_id || null;
                    if (providerSessionId) {
                        // Parked task's tab: registered without a process (the backend
                        // ignores it for a tab that cannot resume as itself).
                        const parked = SuspendPolicy.savedTabWaiting(tab, this.workItems);
                        await this.openTerminal(tab.group_name, tab.path, false, tab.claude_session_id, tType, providerSessionId, tab.session_key || null, parked);
                    } else {
                        await this.openTerminal(tab.group_name, tab.path, tType === 'claude', null, tType, null, tab.session_key || null);
                    }
                    // Restore custom name + cache timer if saved
                    const lastId = Object.keys(this.terminals).pop();
                    if (lastId) {
                        if (tab.custom_name) this.terminals[lastId].customName = tab.custom_name;
                        if (tab.last_message_time) {
                            this.terminals[lastId].instance.lastUserMessageTime = tab.last_message_time;
                        }
                    }
                } catch (e) {
                    console.warn(`Failed to restore tab ${tab.group_name}, trying fresh`, e);
                    try {
                        await this.openTerminal(tab.group_name, tab.path, false, null, tab.terminal_type || null, null, tab.session_key || null);
                    } catch (e2) {
                        console.error(`Failed to open terminal for ${tab.group_name}`, e2);
                    }
                }
            }
            this._restoring = false;

            // Switch to previously active tab
            const terminalIds = Object.keys(this.terminals);
            const activeIdx = saved.active_tab_index || 0;
            // Aba de task aguardando não abre como ativa: mora na sidebar.
            const visible = terminalIds.filter(id => !this.isTabHidden(id));
            const want = terminalIds[activeIdx];
            const pick = want && !this.isTabHidden(want) ? want : visible[0];
            if (pick) this.switchToTerminal(pick);
            else if (terminalIds.length) this._clearActive();
        } catch (e) {
            console.error('Session restore failed:', e);
            this._restoring = false;
        }
    }

    _saveSessions() {
        if (this._restoring) return;

        const tabs = [];
        let activeIndex = 0;
        let i = 0;

        for (const [id, info] of Object.entries(this.terminals)) {
            tabs.push({
                group_name: info.groupName,
                path: info.path,
                tab_order: i,
                claude_session_id: info.claudeSessionId || null,
                agent_session_id: info.agentSessionId || null,
                session_key: info.sessionKey || null,
                terminal_type: info.terminalType || 'claude',
                custom_name: info.customName || null,
                last_message_time: info.instance.lastUserMessageTime || null,
            });
            if (id === this.activeTerminalId) {
                activeIndex = i;
            }
            i++;
        }

        if (tabs.length > 0) {
            window.pywebview.api.save_sessions(tabs, activeIndex);
        } else {
            window.pywebview.api.clear_sessions();
        }
    }

    getDisplayName(sessionId) {
        const info = this.terminals[sessionId];
        if (!info) return sessionId;
        if (info.customName) return info.customName;
        return `${info.groupName} #${sessionId.slice(0, 4)}`;
    }

    /** Reorder tabs by moving draggedId to targetId's slot. Rebuilds this.terminals
     *  in the new key order — every Object.entries() consumer follows it automatically. */
    reorderTab(draggedId, targetId) {
        const ids = Object.keys(this.terminals);
        const from = ids.indexOf(draggedId);
        const to = ids.indexOf(targetId);
        if (from < 0 || to < 0 || from === to) return;
        ids.splice(from, 1);
        ids.splice(to, 0, draggedId);
        const reordered = {};
        for (const id of ids) reordered[id] = this.terminals[id];
        this.terminals = reordered;
        this.tabBar.render();
        this._saveSessions();
    }

    renameTerminal(sessionId, newName) {
        this._isRenaming = false;
        const info = this.terminals[sessionId];
        if (!info) return;
        info.customName = newName && newName.trim() ? newName.trim() : null;
        this.tabBar.render();
        this.sidebar.render();
        this._saveSessions();
    }

    // ---------- work items ----------
    /** claude_session_id for a pty session (the durable join key; null for codex/--continue). */
    claudeSessionIdOf(sessionId) {
        const info = this.terminals[sessionId];
        return info ? (info.claudeSessionId || null) : null;
    }

    sessionLinkKeyOf(sessionId) {
        const info = this.terminals[sessionId];
        if (!info) return null;
        if (info.terminalType === 'powershell') return null;
        // Keep the existing Claude work-item keys intact; other providers use
        // the durable manager tab key because their IDs may be discovered later.
        if (info.terminalType === 'claude') return info.claudeSessionId || info.sessionKey || null;
        return info.sessionKey || info.agentSessionId || info.claudeSessionId || null;
    }

    activeClaudeSessionId() {
        return this.activeTerminalId ? this.claudeSessionIdOf(this.activeTerminalId) : null;
    }

    /** session_links entry for a pty session: current key, then claudeSessionId, then the
     * tab's sessionKey (a claude tab linked before its session id existed). */
    linkOf(sessionId) {
        const info = this.terminals[sessionId];
        if (!info) return null;
        const links = (this.workItems && this.workItems.session_links) || {};
        for (const k of [this.sessionLinkKeyOf(sessionId), info.claudeSessionId, info.sessionKey]) {
            if (k && links[k]) return links[k];
        }
        return null;
    }

    /** Aba não tem estado próprio, segue a task: ativa → barra do topo, aguardando → sidebar,
     * concluída → fechada. Fora da barra = só aba de task "aguardando". */
    isTabHidden(sessionId) {
        const link = this.linkOf(sessionId);
        if (!link) return false;
        return !!link.wi_id && (this.workItems.items || []).some(
            it => it.id === link.wi_id && !it.done && !it.merged_into && it.workflow_state === 'waiting');
    }

    /** Trava apontando pra item que saiu da lista ativa (concluído/aguardando) é limpa —
     * senão ela re-engata sozinha quando o item volta. */
    async _dropStaleLock(wiId) {
        if (this.lockedWiId !== wiId) return;
        this.lockedWiId = null;
        try { await window.pywebview.api.set_layout({ locked_wi_id: null }); } catch (e) {}
    }

    /** The work item a pty session is linked to (via session_links), or null. */
    workItemForSession(sessionId) {
        if (!this.sessionLinkKeyOf(sessionId)) return null;
        const link = this.linkOf(sessionId);
        if (!link || !link.wi_id) return null;
        // Mesmo critério da sidebar (wiPartitionWorkItems): item concluído/mesclado não
        // "segura" a aba. Antes a barra seguia pintando a aba com o TODO concluído enquanto
        // a sidebar a listava em Avulso, e fechar a aba reabria o diálogo com "Concluir".
        const it = this.workItems.items.find(x => x.id === link.wi_id);
        return it && !it.done && !it.merged_into ? it : null;
    }

    /** Pergunta ao backend se alguém respondeu num item parado (ele mesmo se limita a uma
     * ida ao Graph a cada 2 min). Fica no tick do frontend de propósito: a escrita no store
     * passa pelo mesmo caminho das ações do usuário, em vez de uma thread mexendo no arquivo
     * sozinha. O re-render sai do refreshWorkItems logo em seguida. */
    async _pollWake() {
        try { await window.pywebview.api.poll_wake(); } catch (e) { /* offline/Graph fora */ }
    }

    /** Refetch the work-items snapshot and re-render the sidebar/tabs. Call after mutations. */
    async refreshWorkItems() {
        let closedBehindUs = [];
        try {
            const next = await window.pywebview.api.list_work_items();
            // Avoid rebuilding the sidebar/tab DOM on every polling tick when the snapshot
            // did not change. This keeps drag state and active UI interactions stable.
            if (JSON.stringify(next) === JSON.stringify(this.workItems)) return false;
            // Done outside the sidebar button (a Claude tab's complete_task): same effect as the
            // button, the task's tabs close. Read before this.workItems is replaced, because the
            // tab -> task link is resolved through the snapshot.
            closedBehindUs = wiNewlyDoneIds(this.workItems.items, next.items)
                .flatMap(id => this.tabsOfItem(id));
            this.workItems = next;
        } catch (e) {
            console.warn('list_work_items failed', e);
            return false;
        }
        await this.sidebar.render();
        this.tabBar.render();
        for (const id of closedBehindUs) await this.closeTerminal(id);
        return true;
    }

    async linkSessionToItem(sessionId, wiId) {
        const key = this.sessionLinkKeyOf(sessionId);
        if (!key) {
            console.warn('cannot link: session has no stable session key');
            return false;
        }
        const info = this.terminals[sessionId];
        await window.pywebview.api.link_session(
            key, wiId, info.groupName, info.path, this.getDisplayName(sessionId));
        await this.refreshWorkItems();
        return true;
    }

    async createWorkItem(source, title, opts = {}) {
        const it = await window.pywebview.api.create_work_item(
            source, title,
            opts.external_key || null, opts.external_url || null,
            opts.status || null, opts.duedate || null,
            !!opts.duedate_has_time, opts.person || null);
        await this.refreshWorkItems();
        return it;
    }

    /** Create an item from the popover and link the active tab to it in one gesture. */
    async createAndLinkActive(source, title, opts = {}) {
        const sessionId = this.activeTerminalId;
        const it = await this.createWorkItem(source, title, opts);
        if (sessionId && it) await this.linkSessionToItem(sessionId, it.id);
        return it;
    }

    /** Rename a work item's title (manual TODOs). Reflects on every tab/sidebar row that reads it. */
    async renameWorkItem(wiId, title) {
        this._isRenaming = false;
        const t = (title || '').trim();
        if (!t) return;
        try { await window.pywebview.api.rename_work_item(wiId, t); } catch (e) { console.warn('rename_work_item failed', e); }
        await this.refreshWorkItems();
    }

    /** Grava a descrição de um work item (texto vazio apaga). O editor fica na sidebar. */
    async setWorkItemDescription(wiId, text) {
        this._isRenaming = false;
        try {
            await window.pywebview.api.set_work_item_description(wiId, text || '');
        } catch (e) { console.warn('set_work_item_description failed', e); }
        // Texto igual não muda o snapshot, e aí o refresh não redesenha: o editor tem que sair.
        if (!(await this.refreshWorkItems())) this.sidebar.render();
    }

    /** Vincula um work item a um projeto ("-" = fora de projeto, vazio desvincula). */
    async setWorkItemProject(wiId, text) {
        this._isRenaming = false;
        try {
            await window.pywebview.api.set_work_item_project(wiId, (text || '').trim());
        } catch (e) { console.warn('set_work_item_project failed', e); }
        // Mesmo valor não muda o snapshot, e aí o refresh não redesenha: o editor tem que sair.
        if (!(await this.refreshWorkItems())) this.sidebar.render();
    }

    /** pty ids das abas vivas vinculadas a uma task. */
    tabsOfItem(wiId) {
        return Object.keys(this.terminals).filter(id => {
            const link = this.linkOf(id);
            return link && link.wi_id === wiId;
        });
    }

    /** Concluir = fim: a task sai e todas as abas dela fecham junto. */
    async completeWorkItem(wiId) {
        await this._dropStaleLock(wiId);
        const tabs = this.tabsOfItem(wiId);
        await window.pywebview.api.complete_work_item(wiId);
        await this.refreshWorkItems();
        for (const id of tabs) await this.closeTerminal(id);
    }

    async reopenWorkItem(wiId) {
        await window.pywebview.api.reopen_work_item(wiId);
        await this.refreshWorkItems();
    }

    /** Park/unpark an item. Parked = "respondi, não tenho ação até voltarem": its tabs stay
     * alive but leave the tab bar, and a Teams item comes back on its own when the person
     * replies (main.py's wake poll). This is the ONLY way to park — there is no separate
     * "arquivar item". */
    async setWorkItemWaiting(wiId, waiting = true) {
        const matching = this.tabsOfItem(wiId);

        if (waiting) await this._dropStaleLock(wiId);
        if (waiting && matching.includes(this.activeTerminalId)) {
            const next = Object.keys(this.terminals)
                .find(id => !matching.includes(id) && !this.isTabHidden(id));
            if (next) this.switchToTerminal(next);
            else this._clearActive();   // nenhuma aba sobra na barra: tela de boas-vindas
        }
        await window.pywebview.api.set_work_item_waiting(wiId, waiting);
        await this.refreshWorkItems();
        if (!waiting && matching.length) this.switchToTerminal(matching[0]);
    }

    /** Dismiss the "↩ fulano respondeu" badge on an item that unparked itself. No state
     * change (the item is already active) — just marks the notice as seen. */
    async ackWorkItemWake(wiId) {
        const it = (this.workItems.items || []).find(x => x.id === wiId);
        if (!it || !it.woke_at) return;
        try { await window.pywebview.api.ack_work_item_wake(wiId); } catch (e) { return; }
        await this.refreshWorkItems();
    }

    async reorderWorkItems(orderedIds) {
        await window.pywebview.api.reorder_work_items(orderedIds);
        await this.refreshWorkItems();
    }

    /** Open a new terminal for an existing work item, reusing a folder it was used in. */
    async openTerminalForItem(wiId) {
        // Prefer the directory of any session already linked to this item.
        let group = null, path = null;
        for (const link of Object.values(this.workItems.session_links)) {
            if (link.wi_id === wiId && link.group_name && link.path) {
                group = link.group_name; path = link.path;
            }
        }
        // Fall back to the active terminal's folder.
        if (!group && this.activeTerminalId) {
            const info = this.terminals[this.activeTerminalId];
            group = info.groupName; path = info.path;
        }
        // Item criado pelo ＋ (sem aba) e nenhum terminal aberto: não há pasta a herdar.
        // Usa a favorita (clone) ou a primeira do config — abrir na pasta errada custa um
        // fechar-aba; não abrir nada é um botão morto.
        if (!group || !path) {
            const groups = await window.pywebview.api.get_groups();
            const g = groups.find(x => /clone/i.test(x.name)) || groups[0];
            if (g) { group = g.name; path = g.path; }
        }
        if (!group || !path) {
            console.warn('openTerminalForItem: no folder known for item', wiId);
            return;
        }
        await this.openTerminal(group, path);
        if (this.activeTerminalId) await this.linkSessionToItem(this.activeTerminalId, wiId);
    }

    _fitActiveTerminal() {
        if (this.activeTerminalId && this.terminals[this.activeTerminalId]) {
            this.terminals[this.activeTerminalId].instance.fit();
        }
    }

    _updateWelcome() {
        // Abas vivas mas todas aguardando (na sidebar) = nada ativo na tela.
        const showing = !!this.activeTerminalId && !!this.terminals[this.activeTerminalId];
        this.welcomeEl.style.display = showing ? 'none' : 'flex';
    }

    /** Nenhuma aba ativa (as que restam estão aguardando na sidebar). */
    _clearActive() {
        this.activeTerminalId = null;
        for (const info of Object.values(this.terminals)) info.container.classList.remove('active');
        this._updateWelcome();
        this.tabBar.render();
        if (this.composer) this.composer.refreshTarget();
    }
}

// Boot
window.addEventListener('pywebviewready', () => {
    window.app = new App();
    window.app.init();
});
