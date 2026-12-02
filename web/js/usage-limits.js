/**
 * Title-bar chips for the account's rate limits (5h and weekly windows).
 *
 * The limits belong to the account, but the Claude Code mod reports them per tab
 * (get_terminals()[].usage.rate_limits), so the reading shown is the freshest tab's.
 * Pure on purpose: covered by tests/usage-limits.test.js.
 */
const UsageLimits = (() => {
    const ORDER = ['five_hour', 'seven_day'];
    const LABELS = { five_hour: '5h', seven_day: 'semana', spend_limit: 'gasto' };
    const KIND_NAMES = { five_hour: 'Janela de 5h', seven_day: 'Janela semanal', spend_limit: 'Limite de gasto' };

    function level(percent) {
        if (percent >= 90) return 'high';
        if (percent >= 70) return 'warn';
        return 'ok';
    }

    function percentText(percent) {
        return `${percent}`.replace('.', ',') + '%';
    }

    function countdown(ms) {
        const minutes = Math.max(1, Math.round(ms / 60000));
        if (minutes < 60) return `${minutes}min`;
        const hours = Math.floor(minutes / 60);
        if (hours < 24) return `${hours}h${String(minutes % 60).padStart(2, '0')}`;
        const days = Math.floor(hours / 24);
        return `${days}d ${hours % 24}h`;
    }

    function freshestWithLimits(terminals) {
        let best = null;
        for (const t of terminals || []) {
            const usage = t && t.usage;
            if (!usage || !Array.isArray(usage.rate_limits) || usage.rate_limits.length === 0) continue;
            if (best === null || (usage.ts || 0) > (best.ts || 0)) best = usage;
        }
        return best;
    }

    function toItem(limit, nowMs) {
        const resetMs = limit.resetsAt ? Date.parse(limit.resetsAt) - nowMs : null;
        // A window that already reset is a reading from before the reset: not current.
        if (resetMs !== null && resetMs <= 0) return null;
        const percent = limit.percentUsed;
        const label = LABELS[limit.kind] || limit.kind;
        const resets = resetMs === null ? '' : countdown(resetMs);
        const name = KIND_NAMES[limit.kind] || limit.kind;
        return {
            kind: limit.kind,
            label,
            percent,
            level: level(percent),
            text: `${label} ${percentText(percent)}` + (resets ? ` · ${resets}` : ''),
            title: `${name}: ${percentText(percent)} usado` + (resets ? `, reseta em ${resets}` : ''),
        };
    }

    function rank(kind) {
        const i = ORDER.indexOf(kind);
        return i === -1 ? ORDER.length : i;
    }

    /** @returns {{items: object[], ageSec: number} | null} */
    function summarize(terminals, nowMs) {
        const usage = freshestWithLimits(terminals);
        if (!usage) return null;
        const items = usage.rate_limits
            .filter((limit) => limit && typeof limit.percentUsed === 'number')
            .sort((a, b) => rank(a.kind) - rank(b.kind))
            .map((limit) => toItem(limit, nowMs))
            .filter(Boolean);
        if (items.length === 0) return null;
        return { items, ageSec: Math.max(0, Math.round(nowMs / 1000 - (usage.ts || 0))) };
    }

    return { summarize };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = { UsageLimits };
