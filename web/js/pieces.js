/**
 * PieceList — draws a list of HTML pieces (a tab, a sidebar card) and, on the next draw, touches
 * only the pieces that changed.
 *
 * The tab bar and the sidebar are drawn from scratch as strings whenever a tab's state moves.
 * Writing the whole string rebuilt every tab and card (nodes, listeners, layout) to turn one dot
 * green; here that costs the one tab and the one card.
 *
 * Labels that change with the clock alone ("12m", "há 5m") are marked `data-live`: they do not
 * make a piece different, their text is rewritten in place. A live label is a <span> with
 * class, optionally title, then data-live, holding only text.
 */
const LIVE_LABEL = /<span class="([^"]*)"(?: title="([^"]*)")? data-live>([^<]*)/g;

/** Starts every piece in a string that holds several (PieceList.split). A control character:
 * it is in no label, and HTML has no use for it. */
const PIECE = String.fromCharCode(30);

class PieceList {
    /** `bind(root)` attaches the listeners of the elements under root. */
    constructor(container, bind) {
        this.container = container;
        this._bind = bind;
        this._pieces = null;
        this._keys = null;
    }

    static split(html) {
        return html.split(PIECE).slice(1);
    }

    /** `pieces`: one string per child element. `force` rebuilds everything: for a caller that
     * edited the DOM in place (rename input) and wants it gone. Returns what was rebuilt:
     * 'all', 'some' or null. */
    render(pieces, force = false) {
        const keys = pieces.map((p) => p.replace(LIVE_LABEL, '<span data-live>'));
        const old = { pieces: this._pieces, keys: this._keys };
        this._pieces = pieces;
        this._keys = keys;
        const same = old.keys && old.keys.length === keys.length;
        if (!force && same && pieces.every((p, i) => p === old.pieces[i])) return null;
        const nodes = this.container.children;
        if (force || !same || !nodes || nodes.length !== pieces.length) {
            this.container.innerHTML = pieces.join('');
            this._bind(this.container);
            return 'all';
        }
        let rebuilt = null;
        for (let i = 0; i < pieces.length; i++) {
            if (pieces[i] === old.pieces[i]) continue;
            if (keys[i] === old.keys[i]) { this._relabel(nodes[i], pieces[i]); continue; }
            const tpl = document.createElement('template');
            tpl.innerHTML = pieces[i];
            this._bind(tpl.content);
            nodes[i].replaceWith(tpl.content);
            rebuilt = 'some';
        }
        return rebuilt;
    }

    _relabel(node, html) {
        const labels = node.querySelectorAll('[data-live]');
        let i = 0;
        for (const [, cls, title, text] of html.matchAll(LIVE_LABEL)) {
            const el = labels[i++];
            if (!el) return;
            if (el.className !== cls) el.className = cls;
            if (title !== undefined && el.title !== title) el.title = title;
            if (el.textContent !== text) el.textContent = text;
        }
    }
}

if (typeof module !== 'undefined' && module.exports) module.exports = { PieceList, PIECE };
