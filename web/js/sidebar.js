/**
 * Sidebar — work-item-centric. Renders four sections:
 *   Trabalho  — work items (jira/teams/manual) with their live sessions nested
 *   Aguardando — parked items: I answered, the ball is with the other side. Their tabs stay
 *                alive (and out of the tab bar) until the item comes back — by hand, or on its
 *                own when the person replies (terminal/work_items.wake_on_reply).
 *   Avulso    — live terminals not linked to any work item (incl. codex/--continue)
 *   Nova aba  — folder chips that launch a terminal (the old group launcher)
 *
 * Tab state is the task's state, for every tab of the task: active → top tab bar, aguardando →
 * listed under the task here, concluída → closed. There is no per-tab hidden/archived state.
 *
 * Structure comes from app.workItems ({items, session_links}); live state (running/ready)
 * is joined in from get_terminals + the frontend TerminalInstance status. The join key is
 * claude_session_id (session_links) ↔ terminal.claudeSessionId.
 */

// Each top-level element of the sidebar's HTML starts with PIECE (web/js/pieces.js), which is
// where render() cuts it to redraw only what changed.
if (typeof PieceList === 'undefined' && typeof require === 'function') Object.assign(globalThis, require('./pieces.js'));

const SRC_COLOR = { jira: 'var(--t-issue)', teams: 'var(--t-msg)', manual: 'var(--t-todo)' };

function wiWaitingElapsed(tsSeconds, nowMs = Date.now()) {
    if (!tsSeconds) return 'agora';
    const mins = Math.max(0, Math.floor((nowMs - tsSeconds * 1000) / 60000));
    if (mins < 60) return `${mins}m`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours}h`;
    return `${Math.floor(hours / 24)}d`;
}

/** Open items split by lifecycle. With `sessionsByItem` (wi_id -> live tabs), the active
 * ones split again: `doing` has at least one live tab, `queued` has none. */
function wiPartitionWorkItems(items, sessionsByItem = null) {
    const open = (items || []).filter(it => !it.done && !it.merged_into);
    const active = open.filter(it => it.workflow_state !== 'waiting');
    const hasTab = it => !!(sessionsByItem && (sessionsByItem[it.id] || []).length);
    return {
        active,
        waiting: open.filter(it => it.workflow_state === 'waiting'),
        doing: active.filter(hasTab),
        queued: active.filter(it => !hasTab(it)),
    };
}

/** Done tasks and closed tabs of the last 24h, newest first, for "Fechados recentemente".
 * A closed tab of a listed task rides under that task; the rest stand alone. */
function wiRecentlyClosed(items, closedTabs, nowSec = Date.now() / 1000, windowSec = 86400) {
    const cutoff = nowSec - windowSec;
    const tasks = (items || [])
        .filter(it => it.done && !it.merged_into && it.closed_at && it.closed_at >= cutoff)
        .sort((a, b) => b.closed_at - a.closed_at)
        .map(it => ({ item: it, tabs: [] }));
    const byId = Object.fromEntries(tasks.map(t => [t.item.id, t]));
    const loose = [];
    for (const tab of (closedTabs || []).filter(t => t && t.closed_at >= cutoff)
        .sort((a, b) => b.closed_at - a.closed_at)) {
        if (tab.wi_id && byId[tab.wi_id]) byId[tab.wi_id].tabs.push(tab);
        else loose.push(tab);
    }
    return { tasks, tabs: loose };
}

/** Short task numbers of the open items: the number stored on each item by
 * terminal/work_items (assigned once, never shifts). Plain object id -> number. */
function wiTaskNumbers(items) {
    const out = {};
    (items || []).filter(it => !it.done && !it.merged_into && Number.isInteger(it.number))
        .forEach(it => { out[it.id] = it.number; });
    return out;
}

/** Ids open in the previous snapshot and done in the next: a task completed outside the
 * sidebar button (a Claude tab calling complete_task). The first load has no previous
 * snapshot, so it closes nothing. */
function wiNewlyDoneIds(prevItems, nextItems) {
    const wasOpen = new Set((prevItems || []).filter(it => !it.done && !it.merged_into).map(it => it.id));
    return (nextItems || []).filter(it => it.done && !it.merged_into && wasOpen.has(it.id)).map(it => it.id);
}

class Sidebar {
    constructor(container, app) {
        this.container = container;
        this.app = app;
        this.expandedGroups = new Set();      // legacy group expand (unused in chip mode)
        this._terminalType = 'claude';
        this.groups = null;                   // launcher folders (config.json), see loadLaunchers
        this._list = null;                    // PieceList
        this._moreGroups = false;             // "Nova aba" chips: show all vs favourites
        this._dragId = null;                  // work item id being dragged (reorder)
    }

    /** Collapsed section heads (`doing`, `queued`, `waiting`, `avulso`, `nova`, `closed`).
     * Lives on the app (persisted in layout.collapsed_sections). */
    _isCollapsed(key) {
        const set = this.app.collapsedSections;
        return !!(set && set.has(key));
    }

    /** Section head with a working caret. `extra` goes after the title (count, ＋). */
    _secHead(key, title, extra = '', cls = '', attrs = '') {
        const caret = this._isCollapsed(key) ? '▶' : '▼';
        return `${PIECE}<div class="sec-head ${cls}" data-togglesec="${key}"${attrs}><span class="caret">${caret}</span>${title}${extra}</div>`;
    }

    // ---------- status / due helpers ----------
    _sessionStatus(ptyId) {
        const info = this.app.terminals[ptyId];
        return info ? info.instance.status : 'stopped';
    }

    _dotClass(status) {
        return ({
            ready: 'd-ready', running: 'd-active', tooluse: 'd-tooluse',
            waiting: 'd-waiting', stopped: 'd-stopped', suspended: 'd-suspended', error: 'd-error',
        })[status] || 'd-stopped';
    }

    /** Aggregate a work item's dot from its live sessions (attention wins). */
    _itemDot(statuses) {
        if (statuses.includes('waiting')) return 'd-waiting';
        if (statuses.includes('tooluse')) return 'd-tooluse';
        if (statuses.includes('error')) return 'd-error';
        if (statuses.includes('running')) return 'd-active';
        if (statuses.includes('ready')) return 'd-ready';
        if (statuses.length && statuses.every(s => s === 'suspended')) return 'd-suspended';
        return 'd-stopped';
    }

    _dueInfo(item) {
        const raw = item.duedate;
        if (!raw) return { cls: 'sem', txt: 'sem prazo' };
        let d;
        if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
            const [y, m, day] = raw.split('-').map(Number);
            d = new Date(y, m - 1, day);
        } else {
            d = new Date(raw);
        }
        if (isNaN(d)) return { cls: 'sem', txt: 'sem prazo' };
        const now = new Date();
        const d0 = new Date(d.getFullYear(), d.getMonth(), d.getDate());
        const t0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        const diff = Math.round((d0 - t0) / 86400000);
        const dm = `${String(d.getDate()).padStart(2, '0')}/${String(d.getMonth() + 1).padStart(2, '0')}`;
        const hm = item.duedate_has_time
            ? ` ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}` : '';
        if (diff < 0) return { cls: 'venc', txt: `venceu ${dm}` };
        if (diff === 0) return { cls: 'hoje', txt: `hoje${hm}` };
        if (diff === 1) return { cls: 'amanha', txt: `amanhã${hm}` };
        return { cls: 'depois', txt: `${dm}${hm}` };
    }

    /** Key label per source (DS-201 / GUSTAVO / TODO). */
    _keyLabel(item) {
        if (item.source === 'jira') return item.external_key || 'JIRA';
        if (item.source === 'teams') return (((item.person || '?').trim().split(/\s+/)[0]) || '?').toUpperCase();
        return 'TODO';
    }

    /** A descrição do item sob o título: duas linhas no card, o texto (cortado) no tooltip.
     * Texto escrito por um modelo cai aqui: tudo passa pelo _esc, inclusive o title=. */
    _descLine(it) {
        const text = (it.description || '').trim();
        if (!text) return '';
        const cut = (s, n) => (s.length > n ? s.slice(0, n) + '…' : s);
        return `<div class="wi-desc" data-descwi="${it.id}" title="${this._esc(cut(text, 600))}">${this._esc(cut(text, 240))}</div>`;
    }

    /** Project chip. "-" (decided, outside any project) is a dim "sem projeto"; no project yet
     * draws nothing (_projAdd asks instead). The name can come from a model
     * (create_task/update_task): text only, never markup. */
    _projChip(it) {
        const p = (it.project || '').trim();
        if (!p) return '';
        const none = p === '-';
        const tip = none ? 'fora de projeto (clique para trocar)' : `projeto ${p} (clique para trocar)`;
        return `<span class="wi-proj${none ? ' none' : ''}" data-projwi="${it.id}" title="${this._esc(tip)}">${none ? 'sem projeto' : this._esc(p)}</span>`;
    }

    /** The card's project slot, at the right of its footer row: the chip, or "＋ projeto". */
    _projSlot(it) {
        return this._projChip(it) || this._projAdd(it);
    }

    /** "＋ projeto" for a card whose task has none yet. */
    _projAdd(it) {
        if ((it.project || '').trim()) return '';
        return `<span class="addProj" data-addproj="${it.id}" title="vincular a um projeto (ou marcar como fora de projeto)">＋ projeto</span>`;
    }

    /** "CM-4" chip: the short name Caio says to a Claude tab. Empty when the item has no number. */
    _numChip(n) {
        if (!n) return '';
        return `<span class="wi-num" title="diga 'CM-${n}' ou 'tarefa ${n}' para o Claude">CM-${n}</span>`;
    }

    _esc(s) {
        return (s || '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
    }

    /** Timer de cache da sessão (mesmo dado das abas). '' quando não há instância viva
     * (linha arquivada) ou nenhuma mensagem foi enviada ainda. */
    _cacheTimer(ptyId) {
        const info = this.app.terminals[ptyId];
        if (!info) return '';
        const ms = info.instance.cacheRemainingMs;
        if (ms === null) return '';
        const urgency = info.instance.cacheUrgency;
        let label, title;
        if (urgency === 'expired') {
            label = 'exp';
            title = 'Cache expirado — envie qualquer coisa para renovar';
        } else {
            const totalSec = Math.floor(ms / 1000);
            const m = Math.floor(totalSec / 60);
            label = m >= 10 ? `${m}m` : `${m}:${String(totalSec % 60).padStart(2, '0')}`;
            title = `Cache renova em ${label}`;
        }
        return `<span class="cache-timer ${urgency}" title="${title}" data-live>${label}</span>`;
    }

    _waitingCacheSummary(sessions) {
        const values = (sessions || []).map(s => {
            const info = this.app.terminals[s.ptyId];
            if (!info || info.instance.cacheRemainingMs === null) return null;
            return {
                ms: info.instance.cacheRemainingMs,
                urgency: info.instance.cacheUrgency,
            };
        }).filter(Boolean).sort((a, b) => a.ms - b.ms);
        if (!values.length) return '';
        const min = values[0];
        if (min.urgency === 'expired' || min.ms <= 0) {
            return '<span class="wait-cache expired" title="Menor cache entre as abas" data-live>cache exp</span>';
        }
        const totalMin = Math.max(0, Math.floor(min.ms / 60000));
        const label = totalMin >= 60
            ? `${Math.floor(totalMin / 60)}h${String(totalMin % 60).padStart(2, '0')}`
            : `${totalMin}m`;
        return `<span class="wait-cache ${min.urgency}" title="Menor cache entre as abas" data-live>cache ${label}</span>`;
    }

    // ---------- render ----------
    /** The launcher's folders and terminal type. They change through this page, so they are
     * kept: asking for both on every render put two bridge calls in front of a tab switch. */
    setLaunchers(groups, terminalType) {
        this.groups = groups || [];
        if (terminalType) this._terminalType = terminalType;
    }

    async loadLaunchers() {
        const api = window.pywebview.api;
        let type = null;
        try { type = await api.get_terminal_type(); } catch (e) {}
        this.setLaunchers(await api.get_groups(), type);
    }

    /** `onlyIfChanged`: touch only what differs from the last render. Without it everything is
     * rebuilt, which is how callers discard DOM they edited in place. */
    async render(opts = {}) {
        if (!this.groups) await this.loadLaunchers();
        this._render(opts);
    }

    _render(opts) {
        const links = this.app.workItems.session_links || {};
        const allItems = this.app.workItems.items || [];
        const base = wiPartitionWorkItems(allItems);
        const items = base.active;
        const waitingItems = base.waiting;
        this._numbers = wiTaskNumbers(allItems);
        waitingItems.sort((a, b) => (a.sort_order || 0) - (b.sort_order || 0));

        // Group live sessions: linked to an ACTIVE (non-done) item vs avulso.
        // A session linked to a done item, or whose item no longer exists, falls to avulso
        // (never orphaned off-screen).
        const activeItemIds = new Set(items.map(it => it.id));
        const waitingItemIds = new Set(waitingItems.map(it => it.id));
        const sessionsByItem = {};   // wi_id -> [{ptyId, csid}]
        const sessionsByWaiting = {};
        const avulso = [];           // {ptyId, csid|null}
        for (const [ptyId, info] of Object.entries(this.app.terminals)) {
            const csid = this.app.sessionLinkKeyOf(ptyId);
            const legacyCsid = info.claudeSessionId || null;
            const link = this.app.linkOf ? this.app.linkOf(ptyId)
                : ((csid && links[csid]) || (legacyCsid && links[legacyCsid]));
            if (link && link.wi_id && waitingItemIds.has(link.wi_id)) {
                (sessionsByWaiting[link.wi_id] = sessionsByWaiting[link.wi_id] || [])
                    .push({ ptyId, csid: csid || legacyCsid });
                continue;
            }
            if (link && link.wi_id && activeItemIds.has(link.wi_id)) {
                (sessionsByItem[link.wi_id] = sessionsByItem[link.wi_id] || []).push({ ptyId, csid: csid || legacyCsid });
            } else {
                avulso.push({ ptyId, csid: csid || legacyCsid });
            }
        }

        // Em andamento = task ativa com aba viva; na fila = sem aba. Abrir a primeira aba sobe
        // a task, fechar a última desce. sort_order segue global (Hermes/MCP leem ele).
        const bySort = (a, b) => (a.sort_order || 0) - (b.sort_order || 0);
        const split = wiPartitionWorkItems(allItems, sessionsByItem);
        const doing = split.doing.sort(bySort);
        const queued = split.queued.sort(bySort);

        let html = '';
        html += this._renderWorkSection(doing, queued, sessionsByItem);
        html += this._renderWaiting(waitingItems, sessionsByWaiting);
        html += this._renderAvulso(avulso);
        html += this._renderNovaAba(this.groups);
        html += this._renderRecentlyClosed(allItems);
        this._renderRail(doing, sessionsByItem, waitingItems.length);

        if (!this._list) this._list = new PieceList(this.container, (root) => this._bindEvents(root));
        if (this._list.render(PieceList.split(html), !opts.onlyIfChanged) === 'all') this._renderTypeSelector();
    }

    _renderWorkSection(doing, queued, sessionsByItem) {
        let html = '';
        if (doing.length) {
            html += this._secHead('doing', 'Em andamento', `<span class="count">${doing.length}</span>`, 'doing-head',
                ' title="tasks com aba aberta"');
            if (!this._isCollapsed('doing')) {
                doing.forEach((it, idx) => { html += this._renderWorkCard(it, idx, sessionsByItem[it.id] || [], 'doing'); });
            }
        }
        // ＋ depois do .count (que usa margin-left:auto) para o contador seguir alinhado à direita.
        // Item novo nasce sem aba, então o ＋ mora na fila.
        html += this._secHead('queued', doing.length ? 'Na fila' : 'Trabalho',
            `<span class="count">${queued.length}</span>`
            + `<span class="sec-add" data-newwi="1" title="criar work item (issue, mensagem ou TODO) sem abrir aba">＋</span>`,
            '', ' title="tasks sem aba aberta"');
        if (this._isCollapsed('queued')) return html;
        if (!doing.length && !queued.length) {
            html += `${PIECE}<div class="empty-hint">Crie um work item no ＋ ou vincule uma aba a uma issue, mensagem ou TODO</div>`;
            return html;
        }
        queued.forEach((it, idx) => { html += this._renderWorkCard(it, idx, [], 'queued'); });
        return html;
    }

    _renderWorkCard(it, idx, sess, sec) {
        let html = '';
        const color = SRC_COLOR[it.source] || 'var(--t-todo)';
        const statuses = sess.map(s => this._sessionStatus(s.ptyId));
        const hasRunning = statuses.includes('running') || statuses.includes('tooluse');
        const dot = this._itemDot(statuses);
        const due = this._dueInfo(it);
        const statusPill = it.source === 'jira' && it.status
            ? `<span class="st">${this._esc(it.status)}</span>` : '';
        const titleLine = this._esc(it.title);
        // Voltou sozinho porque a pessoa respondeu — o card precisa dizer isso, senão o
        // item reaparece na lista sem explicação. Some no primeiro clique (ack).
        const woke = it.woke_at
            ? `<span class="wi-woke" title="voltou porque responderam">↩ ${this._esc(it.woke_by || 'respondeu')}</span>`
            : '';

        const isLocked = this.app.lockedWiId === it.id;
        html += `${PIECE}<div class="wi ${hasRunning ? 'has-running' : ''} ${isLocked ? 'locked' : ''}" data-wi="${it.id}" data-sec="${sec}" draggable="true" style="--c:${color}">`;
        html += `<div class="wi-top" data-lockwi="${it.id}" title="${isLocked ? 'clique para destravar (mostra todas as abas)' : 'clique para travar: só as abas deste item ficam expandidas'}">`;
        html += `<span class="pri" title="arraste para repriorizar">${idx + 1}</span>`;
        html += `<div class="wi-body">`;
        html += `<div class="l1">${this._numChip((this._numbers || {})[it.id])}<span class="wi-key">${this._esc(this._keyLabel(it))}</span>${statusPill}${woke}`;
        html += `<span class="due ${due.cls}">${due.txt}</span></div>`;
        const renameAttr = (it.source === 'manual' || it.source === 'teams')
            ? ` data-renamewi="${it.id}" title="duplo-clique para renomear"` : '';
        html += `<div class="wi-title"${renameAttr}>${titleLine}</div>`;
        html += this._descLine(it);
        html += `</div><svg class="wi-wait" viewBox="0 0 20 20" title="aguardar resposta (some da barra, mantém o cache; volta sozinho quando responderem)" data-waitwi="${it.id}"><use href="#i-wait"/></svg>`;
        html += `<svg class="wi-done" viewBox="0 0 20 20" title="concluir work item (fecha todas as abas dele)" data-complete="${it.id}"><use href="#i-check"/></svg>`;
        html += `<span class="wi-dot ${dot}"></span></div>`;

        for (const s of sess) {
            const st = this._sessionStatus(s.ptyId);
            const active = this.app.activeTerminalId === s.ptyId;
            html += `<div class="sess ${active ? 'on' : ''}" data-id="${s.ptyId}">`;
            html += `<span class="dot ${this._dotClass(st)}"></span>`;
            html += `<span class="nm" data-id="${s.ptyId}">${this._esc(this.app.getDisplayName(s.ptyId))}</span>`;
            html += this._cacheTimer(s.ptyId);
            html += `</div>`;
        }
        const label = it.source === 'jira' ? '＋ nova aba nesta issue' : '＋ nova aba';
        const addDesc = it.description ? ''
            : `<span class="addDesc" data-adddesc="${it.id}" title="escrever uma descrição para este item">＋ descrição</span>`;
        html += `<div class="addSess" data-additem="${it.id}">${label}${addDesc}${this._projSlot(it)}</div>`;
        html += `</div>`;

        return html;
    }

    _renderWaiting(items, sessionsByItem) {
        if (!items.length) return '';
        let html = this._secHead('waiting', 'Aguardando', `<span class="count">${items.length}</span>`, 'waiting-head',
            ' title="respondi, a bola está com o outro lado"');
        if (this._isCollapsed('waiting')) return html;
        for (const it of items) {
            const color = SRC_COLOR[it.source] || 'var(--t-todo)';
            const sess = sessionsByItem[it.id] || [];
            const since = wiWaitingElapsed(it.waiting_since);
            const tabs = sess.length ? `${sess.length} aba${sess.length === 1 ? '' : 's'}` : 'sem aba viva';
            html += `${PIECE}<div class="wi wi-waiting" data-wi="${it.id}" style="--c:${color}">`;
            html += `<div class="wi-top">`;
            html += `<span class="wait-pulse d-waiting"></span>`;
            html += `<div class="wi-body"><div class="l1">${this._numChip((this._numbers || {})[it.id])}<span class="wi-key">${this._esc(this._keyLabel(it))}</span>`;
            const auto = it.source === 'teams' && (it.external_key || '').startsWith('teams:');
            html += `<span class="wait-label" title="${auto ? 'volta sozinho quando a pessoa responder' : 'sem sinal de resposta: retome pela seta'}">`
                + `${auto ? 'aguardando resposta' : 'aguardando'}</span><span class="wait-since" data-live>há ${since}</span></div>`;
            html += `<div class="wi-title">${this._esc(it.title)}</div>`;
            html += this._descLine(it);
            html += `<div class="wait-meta"><span>${tabs}</span>${this._waitingCacheSummary(sess)}${this._projSlot(it)}</div></div>`;
            html += `<svg class="wi-resume" viewBox="0 0 20 20" title="retomar agora (revela as abas)" data-resumewi="${it.id}"><use href="#i-play"/></svg>`;
            html += `<svg class="wi-done" viewBox="0 0 20 20" title="concluir work item (fecha todas as abas dele)" data-complete="${it.id}"><use href="#i-check"/></svg>`;
            html += `</div>`;
            // As abas da task aguardando moram aqui. Abrir uma = retomar a task inteira.
            for (const s of sess) {
                const st = this._sessionStatus(s.ptyId);
                html += `<div class="sess" data-resumetab="${s.ptyId}" data-resumewi-of="${it.id}" title="retomar a task (todas as abas voltam pra barra)">`;
                html += `<span class="dot ${this._dotClass(st)}"></span>`;
                html += `<span class="nm">${this._esc(this.app.getDisplayName(s.ptyId))}</span>`;
                html += this._cacheTimer(s.ptyId);
                html += `</div>`;
            }
            html += `</div>`;
        }
        return html;
    }

    _renderAvulso(avulso) {
        if (avulso.length === 0) return '';
        let html = this._secHead('avulso', 'Avulso', `<span class="count">${avulso.length}</span>`);
        if (this._isCollapsed('avulso')) return html;
        html += `${PIECE}<div class="wi" style="--c:#2f2f38">`;
        avulso.forEach((s, i) => {
            const st = this._sessionStatus(s.ptyId);
            const active = this.app.activeTerminalId === s.ptyId;
            const linkable = !!s.csid;
            html += `<div class="sess ${active ? 'on' : ''}" data-id="${s.ptyId}" style="${i === 0 ? 'border-top:none;' : ''}padding-left:14px">`;
            html += `<span class="dot ${this._dotClass(st)}"></span>`;
            html += `<span class="nm" data-id="${s.ptyId}">${this._esc(this.app.getDisplayName(s.ptyId))}</span>`;
            if (linkable) {
                html += `<svg class="arch" viewBox="0 0 20 20" data-link="${s.ptyId}" title="vincular a work item"><use href="#i-link"/></svg>`;
            }
            html += `</div>`;
        });
        html += `</div>`;
        return html;
    }

    _renderNovaAba(groups) {
        // Favourite = "clones" first; the rest behind "＋ outra".
        const fav = groups.filter(g => /clone/i.test(g.name));
        const rest = groups.filter(g => !/clone/i.test(g.name));
        const shown = this._moreGroups ? rest : rest.slice(0, 7);
        let html = this._secHead('nova', 'Nova aba');
        if (this._isCollapsed('nova')) return html;
        html += `${PIECE}<div class="chips">`;
        for (const g of fav) {
            html += `<span class="chip fav" data-group="${this._esc(g.name)}" data-path="${this._esc(g.path)}">${this._esc(g.name)}</span>`;
        }
        for (const g of shown) {
            html += `<span class="chip" data-group="${this._esc(g.name)}" data-path="${this._esc(g.path)}">${this._esc(g.name)}</span>`;
        }
        if (!this._moreGroups && rest.length > 7) {
            html += `<span class="chip more" data-moregroups="1">＋ outra…</span>`;
        }
        html += `<span class="chip more" data-addgroup="1">＋ pasta</span>`;
        html += `</div>`;
        return html;
    }

    /** Done tasks and closed tabs of the last 24h. Collapsed by default (`closed` starts in
     * collapsedSections); ↺ brings the task (and its tabs) or the tab back. */
    _renderRecentlyClosed(allItems) {
        const rc = wiRecentlyClosed(allItems, this.app.recentClosedTabs || []);
        const total = rc.tasks.length + rc.tabs.length;
        if (!total) return '';
        let html = this._secHead('closed', 'Fechados recentemente', `<span class="count">${total}</span>`, 'closed-head',
            ' title="últimas 24h: ↺ traz de volta"');
        if (this._isCollapsed('closed')) return html;
        html += `${PIECE}<div class="closed-list">`;
        for (const { item: it, tabs } of rc.tasks) {
            const n = Number.isInteger(it.number) ? `<span class="wi-num">CM-${it.number}</span>` : '';
            const tabsTxt = tabs.length ? ` · ${tabs.length} aba${tabs.length === 1 ? '' : 's'}` : '';
            html += `<div class="closed-row closed-task" title="${this._esc(it.title)}">`;
            html += `<span class="closed-ico">✓</span>${n}<span class="closed-nm">${this._esc(it.title)}</span>`;
            html += `<span class="closed-ago" data-live>${wiWaitingElapsed(it.closed_at)}${tabsTxt}</span>`;
            html += `<span class="closed-revive" data-revivewi="${it.id}" title="reabrir a task${tabs.length ? ' e as abas dela' : ''}">↺</span></div>`;
        }
        for (const tab of rc.tabs) {
            const nm = tab.custom_name || `${tab.group_name || '?'}`;
            const fresh = !(tab.agent_session_id || tab.claude_session_id)
                || ((tab.terminal_type || 'claude') === 'claude' && !tab.last_message_time);
            html += `<div class="closed-row closed-tab" title="${this._esc(`${nm} · ${tab.path || ''}${fresh ? ' (sem sessão: abre nova)' : ''}`)}">`;
            html += `<span class="closed-ico">▢</span><span class="closed-nm">${this._esc(nm)}</span>`;
            html += `<span class="closed-ago" data-live>${wiWaitingElapsed(tab.closed_at)}</span>`;
            html += `<span class="closed-revive" data-revivetab="${this._esc(tab.id)}" title="reabrir a aba${fresh ? '' : ' (retoma a conversa)'}">↺</span></div>`;
        }
        html += `</div>`;
        return html;
    }

    /** Collapsed sidebar: a thin rail with one dot per task in progress (click = its first
     * tab) and the parked count. Its own node (#sidebar-rail), outside #sidebar-groups. */
    _renderRail(doing, sessionsByItem, waitingCount) {
        const rail = typeof document !== 'undefined' && document.getElementById('sidebar-rail-items');
        if (!rail) return;
        let html = '';
        for (const it of doing) {
            const sess = sessionsByItem[it.id] || [];
            const dot = this._itemDot(sess.map(s => this._sessionStatus(s.ptyId)));
            const n = (this._numbers || {})[it.id];
            const label = `${n ? `CM-${n} ` : ''}${it.title || ''}`;
            html += `<span class="rail-dot ${dot}" data-railtab="${sess[0] ? sess[0].ptyId : ''}" title="${this._esc(label)}"></span>`;
        }
        if (waitingCount) html += `<span class="rail-wait" title="${waitingCount} aguardando">${waitingCount}</span>`;
        // Aprovação pendente do Hermes some junto com a lateral: o trilho avisa.
        if (document.querySelector('#agent-approvals .agent-approval-card')) {
            html += `<span class="rail-approval" title="aprovação pendente: expanda a lateral">!</span>`;
        }
        if (rail._lastHtml === html) return;
        rail._lastHtml = html;
        rail.innerHTML = html;
        rail.querySelectorAll('.rail-dot[data-railtab]').forEach(el => el.addEventListener('click', () => {
            if (el.dataset.railtab) this.app.switchToTerminal(el.dataset.railtab);
        }));
    }

    // ---------- events ----------
    /** Listeners of the elements under `root`: the container, or one piece just rebuilt. */
    _bindEvents(root = this.container) {
        const q = sel => root.querySelectorAll(sel);

        // caret dos cabeçalhos: colapsa/expande a seção. Cliques no ＋ não contam.
        q('.sec-head[data-togglesec]').forEach(el => el.addEventListener('click', (e) => {
            if (e.target.closest('.sec-add')) return;
            this.app.toggleSection(el.dataset.togglesec);
        }));

        // fechados recentemente: ↺
        q('.closed-revive[data-revivewi]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation(); this.app.reviveWorkItem(el.dataset.revivewi);
        }));
        q('.closed-revive[data-revivetab]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation(); this.app.reviveTab(el.dataset.revivetab);
        }));

        // switch to a session tab
        q('.sess[data-id]').forEach(el => el.addEventListener('click', (e) => {
            if (e.target.closest('svg')) return;
            this.app.switchToTerminal(el.dataset.id);
        }));

        // aba de task aguardando: abrir = retomar a task e cair nessa aba
        q('.sess[data-resumetab]').forEach(el => el.addEventListener('click', async () => {
            await this.app.setWorkItemWaiting(el.dataset.resumewiOf, false);
            this.app.switchToTerminal(el.dataset.resumetab);
        }));

        // rename via right-click on session name
        q('.sess .nm[data-id]').forEach(el => el.addEventListener('contextmenu', (e) => {
            e.preventDefault(); e.stopPropagation();
            this._startRename(el, el.dataset.id);
        }));

        // rename a manual TODO: double-click (discoverable) or right-click on its title
        q('.wi-title[data-renamewi]').forEach(el => {
            const start = (e) => { e.preventDefault(); e.stopPropagation(); this._startRenameItem(el, el.dataset.renamewi); };
            el.addEventListener('dblclick', start);
            el.addEventListener('contextmenu', start);
        });

        // descrição: duplo-clique edita; "＋ descrição" (item sem nenhuma) abre o mesmo editor
        q('.wi-desc[data-descwi]').forEach(el => el.addEventListener('dblclick', (e) => {
            e.preventDefault(); e.stopPropagation();
            this._startEditDescription(el.dataset.descwi);
        }));
        q('.addDesc[data-adddesc]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation();
            this._startEditDescription(el.dataset.adddesc);
        }));

        // projeto: o chip troca, "＋ projeto" vincula; o mesmo editor
        // O mousedown não tira o foco do campo: um segundo clique no chip não fecha o editor aberto.
        q('.wi-proj[data-projwi], .addProj[data-addproj]').forEach(el =>
            el.addEventListener('mousedown', (e) => e.preventDefault()));
        q('.wi-proj[data-projwi]').forEach(el => el.addEventListener('click', (e) => {
            e.preventDefault(); e.stopPropagation();
            this._startEditProject(el.dataset.projwi);
        }));
        q('.addProj[data-addproj]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation();
            this._startEditProject(el.dataset.addproj);
        }));

        // complete work item (hover check)
        q('.wi-done[data-complete]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation();
            this.app.completeWorkItem(el.dataset.complete);
        }));

        q('.wi-wait[data-waitwi]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation();
            this.app.setWorkItemWaiting(el.dataset.waitwi, true);
        }));
        q('.wi-resume[data-resumewi]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation();
            this.app.setWorkItemWaiting(el.dataset.resumewi, false);
        }));

        // link an avulso session
        q('.arch[data-link]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation();
            if (window.app.workItemsUI) window.app.workItemsUI.openLinkPopover(el.dataset.link);
        }));

        // clique no cabeçalho do card = trava/destrava a gaveta desse work item.
        // Ignora cliques nos ícones (arquivar/concluir) e no título (renomear).
        q('.wi-top[data-lockwi]').forEach(el => el.addEventListener('click', (e) => {
            // .pri é a alça de arraste (repriorizar); svg são aguardar/concluir; .wi-title renomeia.
            if (e.target.closest('svg') || e.target.closest('.wi-title') || e.target.closest('.wi-desc')
                || e.target.closest('.wi-proj') || e.target.closest('.wi-proj-edit') || e.target.closest('.pri')) return;
            this.app.ackWorkItemWake(el.dataset.lockwi);   // "↩ fulano respondeu" já foi visto
            this.app.toggleLockedItem(el.dataset.lockwi);
        }));

        // ＋ do cabeçalho Trabalho: cria um work item sem aba alguma (mesmo popover, sem alvo)
        q('.sec-add[data-newwi]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation();
            if (this.app.workItemsUI) this.app.workItemsUI.openLinkPopover(null);
        }));

        // new tab on an item
        q('.addSess[data-additem]').forEach(el => el.addEventListener('click', (e) => {
            e.stopPropagation(); this.app.openTerminalForItem(el.dataset.additem);
        }));

        // group chips -> launch terminal
        q('.chip[data-group]').forEach(el => el.addEventListener('click', () => {
            this.app.openTerminal(el.dataset.group, el.dataset.path);
        }));
        q('.chip[data-moregroups]').forEach(el => el.addEventListener('click', () => {
            this._moreGroups = true; this.render();
        }));
        q('.chip[data-addgroup]').forEach(el => el.addEventListener('click', () => this.app.addGroup()));

        this._bindDrag(root);
    }

    /** Reorder work items by dragging a card. sort_order is the priority axis (≠ tab order). */
    _bindDrag(root) {
        root.querySelectorAll('.wi[data-wi]').forEach(card => {
            card.addEventListener('dragstart', (e) => {
                this._dragId = card.dataset.wi;
                this._dragSec = card.dataset.sec || null;
                e.dataTransfer.effectAllowed = 'move';
            });
            card.addEventListener('dragover', (e) => { e.preventDefault(); card.classList.add('drop-hint'); });
            card.addEventListener('dragleave', () => card.classList.remove('drop-hint'));
            card.addEventListener('drop', (e) => {
                e.preventDefault(); card.classList.remove('drop-hint');
                const targetId = card.dataset.wi;
                if (!this._dragId || this._dragId === targetId) return;
                // Só dentro da mesma seção: subir pra "em andamento" é abrir aba, não arrastar.
                if (!this._dragSec || card.dataset.sec !== this._dragSec) { this._dragId = null; return; }
                const ids = (this.app.workItems.items || []).filter(it => !it.done)
                    .sort((a, b) => (a.sort_order || 0) - (b.sort_order || 0)).map(it => it.id);
                const from = ids.indexOf(this._dragId), to = ids.indexOf(targetId);
                if (from < 0 || to < 0) return;
                ids.splice(from, 1); ids.splice(to, 0, this._dragId);
                this._dragId = null;
                this.app.reorderWorkItems(ids);
            });
        });
    }

    _startRename(nameEl, sessionId) {
        this.app._isRenaming = true;
        const currentName = this.app.getDisplayName(sessionId);
        const input = document.createElement('input');
        input.type = 'text';
        input.className = 'sidebar-rename-input';
        input.value = currentName;
        nameEl.textContent = '';
        nameEl.appendChild(input);
        input.focus();
        input.select();
        const finish = () => this.app.renameTerminal(sessionId, input.value.trim() || null);
        input.addEventListener('blur', finish);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
            else if (e.key === 'Escape') { e.preventDefault(); input.value = ''; input.blur(); }
        });
        input.addEventListener('click', (e) => e.stopPropagation());
    }

    /** Open inline-rename for a manual item by id, once its card is in the DOM. */
    renameItemById(wiId) {
        requestAnimationFrame(() => {
            const el = document.querySelector(`.wi-title[data-renamewi="${wiId}"]`);
            if (el) this._startRenameItem(el, wiId);
        });
    }

    /** Inline-rename a manual work item's title from the sidebar card. */
    _startRenameItem(titleEl, wiId) {
        this.app._isRenaming = true;
        const it = (this.app.workItems.items || []).find(x => x.id === wiId);
        const input = document.createElement('input');
        input.type = 'text';
        input.className = 'sidebar-rename-input';
        input.value = it ? (it.title || '') : '';
        titleEl.textContent = '';
        titleEl.appendChild(input);
        input.focus();
        input.select();
        let done = false;
        const finish = () => {
            if (done) return;
            done = true;
            const v = input.value.trim();
            if (v) this.app.renameWorkItem(wiId, v);
            else { this.app._isRenaming = false; this.render(); }
        };
        input.addEventListener('blur', finish);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
            else if (e.key === 'Escape') { e.preventDefault(); done = true; this.app._isRenaming = false; this.render(); }
        });
        input.addEventListener('click', (e) => e.stopPropagation());
    }

    /** Editor da descrição dentro do card. Enter salva, Shift+Enter quebra a linha, Esc
     * cancela; salvar vazio apaga a descrição. */
    _startEditDescription(wiId) {
        const card = this.container.querySelector(`.wi[data-wi="${wiId}"]`);
        const body = card && card.querySelector('.wi-body');
        const title = body && body.querySelector('.wi-title');
        if (!title) return;
        const it = (this.app.workItems.items || []).find(x => x.id === wiId);
        let host = body.querySelector('.wi-desc');
        if (!host) {
            host = document.createElement('div');
            host.className = 'wi-desc';
            title.insertAdjacentElement('afterend', host);
        }
        this.app._isRenaming = true;
        card.draggable = false;   // arrastar dentro do textarea selecionaria o card, não o texto
        const input = document.createElement('textarea');
        input.className = 'wi-desc-input';
        input.rows = 3;
        input.value = (it && it.description) || '';
        host.classList.add('editing');
        host.removeAttribute('title');
        host.textContent = '';
        host.appendChild(input);
        input.focus();
        let done = false;
        const cancel = () => { done = true; this.app._isRenaming = false; this.render(); };
        const finish = () => {
            if (done) return;
            done = true;
            this.app.setWorkItemDescription(wiId, input.value);
        };
        input.addEventListener('blur', finish);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); input.blur(); }
            else if (e.key === 'Escape') { e.preventDefault(); cancel(); }
        });
        for (const ev of ['click', 'dblclick']) input.addEventListener(ev, (e) => e.stopPropagation());
    }

    /** Editor do projeto, numa linha própria no fim do corpo do card (sob o título). O campo aceita texto livre e sugere as pastas com projeto.json (datalist); "-" marca
     * "fora de projeto"; vazio desvincula. Enter salva, Esc cancela. */
    async _startEditProject(wiId) {
        const card = this.container.querySelector(`.wi[data-wi="${wiId}"]`);
        const body = card && card.querySelector('.wi-body');
        if (!body || card.querySelector('.wi-proj-edit')) return;
        const it = (this.app.workItems.items || []).find(x => x.id === wiId);
        let names = [];
        try { names = (await window.pywebview.api.list_project_names()) || []; } catch (e) { console.warn('list_project_names failed', e); }
        // redesenhou, ou um segundo clique já abriu o editor, enquanto buscava as sugestões
        if (!document.body.contains(card) || card.querySelector('.wi-proj-edit')) return;
        const row = document.createElement('div');
        row.className = 'wi-proj-edit';
        const input = document.createElement('input');
        input.className = 'wi-proj-input';
        input.type = 'text';
        input.maxLength = 80;
        input.placeholder = 'projeto (- = fora de projeto)';
        input.setAttribute('list', `wi-proj-list-${wiId}`);
        input.value = (it && it.project) || '';
        const list = document.createElement('datalist');
        list.id = `wi-proj-list-${wiId}`;
        for (const [value, label] of [['-', 'fora de projeto'], ...names.map(n => [n, ''])]) {
            const opt = document.createElement('option');
            opt.value = value;
            if (label) opt.label = label;
            list.appendChild(opt);
        }
        row.append(input, list);
        body.appendChild(row);
        this.app._isRenaming = true;
        card.draggable = false;   // arrastar dentro do campo selecionaria o card, não o texto
        input.focus();
        input.select();
        let done = false;
        const cancel = () => { done = true; this.app._isRenaming = false; this.render(); };
        const finish = () => {
            if (done) return;
            done = true;
            this.app.setWorkItemProject(wiId, input.value);
        };
        input.addEventListener('blur', finish);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); input.blur(); }
            else if (e.key === 'Escape') { e.preventDefault(); cancel(); }
        });
        for (const ev of ['click', 'dblclick']) input.addEventListener(ev, (e) => e.stopPropagation());
    }

    _renderTypeSelector() {
        const footer = this.container.parentElement.querySelector('.sidebar-footer');
        if (!footer) return;
        let selector = footer.querySelector('.terminal-type-selector');
        if (!selector) {
            selector = document.createElement('div');
            selector.className = 'terminal-type-selector';
            selector.innerHTML = `
                <label class="terminal-type-label">Tipo de terminal</label>
                <select id="terminal-type-select" class="terminal-type-select">
                    <option value="claude">Claude Code</option>
                    <option value="codex">Codex</option>
                    <option value="opencode">OpenCode</option>
                    <option value="powershell">PowerShell</option>
                </select>`;
            footer.insertBefore(selector, footer.firstChild);
        }
        const select = selector.querySelector('select');
        select.value = this._terminalType;
        select.onchange = async () => {
            this._terminalType = select.value;
            await window.pywebview.api.set_terminal_type(select.value);
        };
    }
}

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { wiWaitingElapsed, wiPartitionWorkItems, wiRecentlyClosed, wiTaskNumbers, wiNewlyDoneIds, Sidebar };
}
