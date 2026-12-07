/**
 * Suspended tabs: a parked ("aguardando") task's tab drops its process when idle and
 * resumes (`claude --resume`) when the task comes back or the user opens the tab.
 * Active tabs are never touched. The idle gate (hook state + tree CPU over 60s) lives
 * in the backend (PtyManager.suspend_session); this only decides who to ask.
 */

const SUSPENDED_BANNER = '\r\n\x1b[90m--- Aba suspensa (task aguardando): sem processo até a task voltar ou você abrir esta aba ---\x1b[0m\r\n';
const WAKING_BANNER = '\r\n\x1b[90m--- Retomando a sessão... ---\x1b[0m\r\n';

const SuspendPolicy = {
    /**
     * One tab's next move: 'wake' | 'suspend' | null.
     * hidden = its task is parked (isTabHidden); active = on screen right now.
     */
    decide({ hidden, suspended, active, busy }) {
        if (busy) return null;                       // a wake/suspend call is in flight
        if (suspended) return (hidden && !active) ? null : 'wake';
        return (hidden && !active) ? 'suspend' : null;
    },

    /** Does a saved tab (sessions.json entry) belong to a parked task? Same link keys
     * App.linkOf tries, read from the saved fields since no tab exists yet. */
    savedTabWaiting(tab, workItems) {
        if (!tab || !workItems) return false;
        const links = workItems.session_links || {};
        let link = null;
        for (const k of [tab.claude_session_id, tab.session_key, tab.agent_session_id]) {
            if (k && links[k]) { link = links[k]; break; }
        }
        if (!link || !link.wi_id) return false;
        return (workItems.items || []).some(it => it.id === link.wi_id && !it.done
            && !it.merged_into && it.workflow_state === 'waiting');
    },
};

if (typeof module !== 'undefined' && module.exports) {
    module.exports = { SuspendPolicy, SUSPENDED_BANNER, WAKING_BANNER };
}
