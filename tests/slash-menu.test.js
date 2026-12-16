const assert = require('node:assert/strict');
const S = require('../web/js/slash-menu.js');

// token
assert.deepEqual(S.findSlashToken('/br', 3), { start: 0, end: 3, query: 'br' });
assert.deepEqual(S.findSlashToken('/', 1), { start: 0, end: 1, query: '' });
assert.deepEqual(S.findSlashToken('abc\n/co', 7), { start: 4, end: 7, query: 'co' });
assert.deepEqual(S.findSlashToken('/brainstorm', 3), { start: 0, end: 11, query: 'br' });
assert.deepEqual(S.findSlashToken('abc /co', 7), { start: 4, end: 7, query: 'co' });  // any word start
assert.equal(S.findSlashToken('http://x', 8), null);
assert.equal(S.findSlashToken('a/b', 3), null);
assert.equal(S.findSlashToken('/cmd arg', 8), null);         // cursor past the token
assert.equal(S.findSlashToken('/cmd arg', 4).query, 'cmd');
assert.equal(S.findSlashToken('', 0), null);

// filter + rank
const L = [
    { name: 'compact' }, { name: 'context' }, { name: 'anthropic-skills:pdf' },
    { name: 'my-pdf-tool' }, { name: 'pdf' }, { name: 'model' },
];
assert.deepEqual(S.filterCommands(L, 'co').map((c) => c.name), ['compact', 'context']);
assert.deepEqual(S.filterCommands(L, 'PDF').map((c) => c.name), ['pdf', 'anthropic-skills:pdf', 'my-pdf-tool']);
assert.deepEqual(S.filterCommands(L, 'del').map((c) => c.name), ['model']);
assert.equal(S.filterCommands(L, '').length, 6);
assert.equal(S.filterCommands(L, '', 2).length, 2);
assert.deepEqual(S.filterCommands(L, 'zzz'), []);
assert.deepEqual(S.filterCommands(null, 'a'), []);

// completion
assert.deepEqual(S.applyCompletion('/co', { start: 0, end: 3 }, 'compact'), { text: '/compact ', cursor: 9 });
assert.deepEqual(S.applyCompletion('/co rest', { start: 0, end: 3 }, 'compact'), { text: '/compact rest', cursor: 9 });
assert.deepEqual(S.applyCompletion('x\n/co', { start: 2, end: 5 }, 'model'), { text: 'x\n/model ', cursor: 9 });

// ultrathink
assert.deepEqual(S.ultrathinkSegments('abc'), [{ text: 'abc', kw: false }]);
assert.deepEqual(S.ultrathinkSegments('ultrathink'), [{ text: 'ultrathink', kw: true }]);
assert.deepEqual(S.ultrathinkSegments('faz ULTRAThink isso'), [
    { text: 'faz ', kw: false }, { text: 'ULTRAThink', kw: true }, { text: ' isso', kw: false }]);
assert.deepEqual(S.ultrathinkSegments('ultrathinking xultrathink'), [{ text: 'ultrathinking xultrathink', kw: false }]);
assert.deepEqual(S.ultrathinkSegments('ultrathink, ultrathink'), [
    { text: 'ultrathink', kw: true }, { text: ', ', kw: false }, { text: 'ultrathink', kw: true }]);
assert.equal(S.ultrathinkSegments('a\nultrathink\nb').map((s) => s.text).join(''), 'a\nultrathink\nb');
assert.deepEqual(S.ultrathinkSegments(''), []);
console.log('slash-menu ok');
