const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
function element() {
    return {style: {}, children: [], attributes: {},
        setAttribute(key, value) { this.attributes[key] = value; },
        appendChild(child) { this.children.push(child); },
        replaceChildren() { this.children = []; }};
}
const handlers = {}, events = {};
const graph = element();
graph._fullData = [{y: [1, 2, 3, 4, 5, 6], customdata: ['a', 'b', 'c', 'd', 'e', 'f']}];
graph._fullLayout = {uirevision: 'test', meta: {adaptive_moves: [
    {start: 1, end: 4, change_ticks: 7, minutes: 3, speed: 7 / 3}
]}, xaxis: {_offset: 10, _length: 100, p2l: v => v, l2p: v => v, range: [0, 100]},
   yaxis: {_offset: 20, _length: 100, l2p: v => v, range: [0, 100]}};
graph.getBoundingClientRect = () => ({left: 0, top: 0, width: 150, height: 150});
graph.addEventListener = (name, callback) => { handlers[name] = callback; };
graph.on = (name, callback) => { events[name] = callback; };
const info = {textContent: ''};
global.document = {
    getElementById: id => id === 'adaptive-hover-info' ? info : {querySelector: () => graph},
    createElementNS: () => element()
};
global.window = {dash_clientside: {}};
global.setTimeout = callback => callback();
vm.runInThisContext(fs.readFileSync('intraday_dashboard_assets/adaptive_hover.js', 'utf8'));
window.dash_clientside.adaptiveHover.install();
assert.equal(graph.children.length, 1);
const overlay = graph.children[0];
handlers.mousemove({clientX: 12, clientY: 22});
assert.match(info.textContent, /Change: \+7.00 ticks/);
assert.match(info.textContent, /Duration: 3 min/);
assert.equal(overlay.children.length, 2);
assert.equal(overlay.children[0].attributes.x, 11);
assert.equal(overlay.children[0].attributes.width, 3);
assert.equal(overlay.children[1].attributes.points, '11,22 12,23 13,24 14,25');
handlers.mouseleave();
assert.equal(overlay.children.length, 0);
assert.match(info.textContent, /Hover over/);
handlers.mousemove({clientX: 12, clientY: 22});
events.plotly_afterplot();
assert.equal(overlay.children.length, 2, 'Redraw must preserve the highlight under the pointer');
handlers.mousemove({clientX: 90, clientY: 22});
assert.equal(overlay.children.length, 0);
window.dash_clientside.adaptiveHover.install();
assert.equal(graph.children.length, 1, 'Repeated callbacks must not create duplicate listeners or overlays');
handlers.touchmove({touches: [{clientX: 12, clientY: 22}]});
assert.equal(overlay.children.length, 2);
handlers.touchend();
assert.equal(overlay.children.length, 0);
console.log('PASS: native mouse/touch hover, full-move highlight, details, unhover, redraw reset and one-time binding');
