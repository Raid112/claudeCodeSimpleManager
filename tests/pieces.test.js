/**
 * Tests for web/js/pieces.js — plain node asserts, no framework.
 * Run: node tests/pieces.test.js
 *
 * The tab bar and the sidebar are drawn from strings, one piece per tab/card. What matters is
 * what is NOT touched: a piece that did not change keeps its node (hover, listeners, menus).
 */
const assert = require('assert');
const path = require('path');

const { PieceList, PIECE } = require(path.join(__dirname, '..', 'web', 'js', 'pieces.js'));

/** Just enough DOM: a container whose children are nodes with an html string. */
class Node {
    constructor(owner, html) {
        this.owner = owner;
        this.html = html;
        this.labels = [...html.matchAll(/<span class="([^"]*)"(?: title="([^"]*)")? data-live>([^<]*)/g)]
            .map(([, className, title, textContent]) => ({ className, title: title || '', textContent }));
    }
    replaceWith(content) { this.owner.children.splice(this.owner.children.indexOf(this), 1, new Node(this.owner, content.html)); }
    querySelectorAll() { return this.labels; }
}
class Container {
    constructor() { this.children = []; this.writes = 0; }
    set innerHTML(html) { this.writes++; this.children = html.split('</li>').slice(0, -1).map((h) => new Node(this, h + '</li>')); }
}
globalThis.document = {
    createElement: () => ({ content: {}, set innerHTML(html) { this.content.html = html; } }),
};

const li = (id, state, age = '1m', title = '') =>
    `<li class="${state}">${id}<span class="age"${title ? ` title="${title}"` : ''} data-live>${age}</span></li>`;
const bound = [];
const box = new Container();
const list = new PieceList(box, (root) => bound.push(root));

assert.strictEqual(list.render([li('a', 'ready'), li('b', 'ready'), li('c', 'ready')]), 'all');
const [a, b, c] = box.children;

assert.strictEqual(list.render([li('a', 'ready'), li('b', 'ready'), li('c', 'ready')]), null, 'identical draw');
assert.deepStrictEqual(box.children, [a, b, c]);

assert.strictEqual(list.render([li('a', 'ready'), li('b', 'running'), li('c', 'ready')]), 'some');
assert.ok(box.children[0] === a && box.children[2] === c, 'the others keep their nodes');
assert.notStrictEqual(box.children[1], b);
assert.ok(box.children[1].html.includes('running'));
assert.strictEqual(bound.length, 2, 'listeners only on what was rebuilt');
assert.strictEqual(box.writes, 1);

const running = box.children[1];
assert.strictEqual(list.render([li('a', 'ready', '2m', 'há 2 minutos'), li('b', 'running', '3m'), li('c', 'ready')]), null,
    'a label that only aged rebuilds nothing');
assert.ok(box.children[0] === a && box.children[1] === running);
assert.strictEqual(a.labels[0].textContent, '2m');
assert.strictEqual(a.labels[0].title, 'há 2 minutos');
assert.strictEqual(running.labels[0].textContent, '3m');

assert.strictEqual(list.render([li('a', 'ready'), li('c', 'ready')]), 'all', 'one more or one less redraws the list');
assert.strictEqual(list.render([li('a', 'ready'), li('c', 'ready')], true), 'all', 'force: DOM edited in place goes away');
box.children.push(new Node(box, 'stray'));
assert.strictEqual(list.render([li('a', 'running'), li('c', 'ready')]), 'all', 'a DOM that is not what it drew is redrawn');

assert.deepStrictEqual(PieceList.split(`${PIECE}<x>${PIECE}<y>`), ['<x>', '<y>']);
assert.deepStrictEqual(PieceList.split(''), []);

console.log('pieces: ok');
