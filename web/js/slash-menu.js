/**
 * Pure helpers for the composer of SDK tabs: slash-command autocomplete and the
 * `ultrathink` keyword highlight. No DOM here (covered by tests/slash-menu.test.js).
 */
(function (global) {
    'use strict';

    /**
     * Slash token under the cursor. Only when `/` starts a line (start of text or after a
     * newline) and the cursor sits inside the token (no whitespace between `/` and cursor).
     * Returns {start, end, query} (end = end of the whole token, query = text after `/` up to
     * the cursor) or null.
     */
    function findSlashToken(text, cursor) {
        text = String(text || '');
        if (typeof cursor !== 'number') cursor = text.length;
        cursor = Math.max(0, Math.min(cursor, text.length));
        let i = cursor;
        while (i > 0 && !/\s/.test(text[i - 1])) i--;
        if (text[i] !== '/') return null;
        if (i > 0 && text[i - 1] !== '\n') return null;
        let end = cursor;
        while (end < text.length && !/\s/.test(text[end])) end++;
        return { start: i, end, query: text.slice(i + 1, cursor) };
    }

    /** Rank: 0 prefix of name, 1 prefix after ":" (plugin skills), 2 substring of name, 3 substring of description. */
    function _rank(cmd, q) {
        const name = String(cmd.name || '').toLowerCase();
        if (name.startsWith(q)) return 0;
        const k = name.indexOf(':');
        if (k >= 0 && name.slice(k + 1).startsWith(q)) return 1;
        if (name.includes(q)) return 2;
        return -1;
    }

    function filterCommands(list, query, limit) {
        const q = String(query || '').toLowerCase();
        limit = limit || 12;
        const out = [];
        (Array.isArray(list) ? list : []).forEach((c, idx) => {
            if (!c || !c.name) return;
            const r = q ? _rank(c, q) : 0;
            if (r >= 0) out.push({ c, r, idx });
        });
        out.sort((a, b) => a.r - b.r || String(a.c.name).length - String(b.c.name).length || a.idx - b.idx);
        return out.slice(0, limit).map((o) => o.c);
    }

    /** Replace the token with `/name ` and return {text, cursor}. */
    function applyCompletion(text, token, name) {
        text = String(text || '');
        const tail = text.slice(token.end);
        const ins = '/' + name + (tail.startsWith(' ') ? '' : ' ');
        const before = text.slice(0, token.start) + ins;
        return { text: before + tail, cursor: before.length + (tail.startsWith(' ') ? 1 : 0) };
    }

    /** Split text into [{text, kw}] where kw marks the `ultrathink` keyword (case-insensitive, whole word). */
    function ultrathinkSegments(text) {
        text = String(text || '');
        const out = [];
        const re = /(^|[^A-Za-z0-9_])(ultrathink)(?![A-Za-z0-9_])/gi;
        let last = 0, m;
        while ((m = re.exec(text)) !== null) {
            const s = m.index + m[1].length;
            if (s > last) out.push({ text: text.slice(last, s), kw: false });
            out.push({ text: m[2], kw: true });
            last = s + m[2].length;
        }
        if (last < text.length) out.push({ text: text.slice(last), kw: false });
        return out;
    }

    const api = { findSlashToken, filterCommands, applyCompletion, ultrathinkSegments };
    global.SlashMenu = api;
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
