// Pure helpers of web/js/sdk-view.js (agent card line, working text). Plain node.
const fs = require('fs');
const path = require('path');
const assert = require('assert');
const src = fs.readFileSync(path.join(__dirname, '..', 'web', 'js', 'sdk-view.js'), 'utf8');
const pure = src.slice(src.indexOf('function sdkEsc'), src.indexOf('/** Markdown mínimo'));
const h = new Function(pure + '; return { sdkFmtTok, sdkFmtDur, sdkAgentLine, sdkWorkText, sdkEsc };')();

assert.strictEqual(h.sdkFmtTok(900), '900');
assert.strictEqual(h.sdkFmtTok(1234), '1.2k');
assert.strictEqual(h.sdkFmtTok(41300), '41k');
assert.strictEqual(h.sdkFmtDur(12), '12s');
assert.strictEqual(h.sdkFmtDur(75), '1m15s');
assert.strictEqual(
    h.sdkAgentLine({ name: 'Contar', type: 'general-purpose', status: 'running', started_ts: 100, tool_uses: 3, tokens: 41300 }, 112),
    'Contar · general-purpose · 12s · 3 tools · 41k tok');
assert.strictEqual(h.sdkAgentLine({ name: 'X', status: 'completed', ms: 5000, tool_uses: 1, tokens: 900 }, 999), 'X · 5s · 1 tool · 900 tok');
assert.strictEqual(h.sdkWorkText(23, 1234), '● trabalhando 23s · pensando ~1.2k tok');
assert.strictEqual(h.sdkWorkText(null, 0), '● trabalhando');
assert.strictEqual(h.sdkEsc('<b>"x"</b>'), '&lt;b&gt;&quot;x&quot;&lt;/b&gt;');
console.log('sdk-agent-view: ok');
