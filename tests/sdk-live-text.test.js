/**
 * The text of a turn arrives in pieces and only its end is redrawn (sdk-view.js _renderLive). The
 * bubble must read, after every piece, as if it had been drawn whole.
 * Run: node tests/sdk-live-text.test.js
 */
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const src = fs.readFileSync(path.join(__dirname, '..', 'web', 'js', 'sdk-view.js'), 'utf8');
const { sdkMarkdown, sdkStableEnd, SdkTerminalInstance } = new Function('TerminalInstance', 'window', 'document',
    src + '; return { sdkMarkdown, sdkStableEnd, SdkTerminalInstance };')(
    class {}, {}, { head: { appendChild() {} }, getElementById: () => null, createElement: () => ({}) });

const fence = '`'.repeat(3);
const pieces = ['a', ' b ', '\n', '\n\n', '`', '`x`', '**', '**y**', fence, fence + 'python\n', '\n' + fence + '\n',
    '<b>', '&', '``', 'ção', '- item\n', '    code\n'];
let seed = 7;
const random = (n) => { seed = (seed * 1103515245 + 12345) % 2147483648; return Math.floor(seed / 2147483648 * n); };

let kept = 0, total = 0;
for (let doc = 0; doc < 1500; doc++) {
    const view = { live: {}, liveText: '', liveDone: 0, liveTail: null };
    let done = '';
    view.liveTail = { innerHTML: '', insertAdjacentHTML: (where, html) => { assert.strictEqual(where, 'beforebegin'); done += html; } };
    for (let i = random(40); i >= 0; i--) {
        view.liveText += pieces[random(pieces.length)];
        if (random(3)) continue;   // a frame draws several pieces at once
        SdkTerminalInstance.prototype._renderLive.call({ _view: () => view });
        assert.strictEqual(done + view.liveTail.innerHTML, sdkMarkdown(view.liveText), JSON.stringify(view.liveText));
    }
    kept += view.liveDone;
    total += view.liveText.length;
}
assert.ok(kept > total * 0.3, `most of the text is drawn once (${kept} of ${total})`);

// An answer with a code block still open is redrawn from where the block starts, no further.
const text = 'intro\nmore\n' + fence + 'js\nlet x;\n';
assert.strictEqual(sdkStableEnd(text), 'intro\nmore\n'.length);
assert.strictEqual(sdkStableEnd('no line yet'), 0);

console.log('sdk-live-text: ok');
