const assert = require('node:assert/strict');
const frames = require('../intraday_dashboard_assets/heatmap_frames.js');
const cells = Array.from({length:288},()=>({open:null,close:null,move:null,observed:0,expected:5,state:'missing'}));
cells[0]={open:10,close:12,move:2,observed:5,expected:5,state:'complete'};
cells[1]={open:15,close:20,move:5,observed:5,expected:5,state:'complete'};
cells[3]={open:25,close:26,move:1,observed:1,expected:5,state:'partial'};
const base={today:'2026-11-30',metadata:{interval:5,tick:1},columns:Array.from({length:288},(_,i)=>({start:i*5,end:(i+1)*5})),
    rows:[{date:'2026-11-27',range_ticks:30,cells}]};
const fifteen=frames.aggregate(base,15);
assert.equal(fifteen.rows[0].cells[0].move,10); // endpoint 20 - 10, not sum of five-minute moves (7)
assert.equal(fifteen.rows[0].cells[0].open,10);
assert.equal(fifteen.rows[0].cells[0].close,20);
assert.equal(fifteen.rows[0].cells[0].state,'partial');
assert.equal(fifteen.rows[0].cells[0].observed,10);
assert.equal(fifteen.rows[0].cells[0].expected,15);
assert.equal(fifteen.rows[0].cells[2].move,null);
assert.equal(fifteen.rows[0].cells[2].state,'missing');
assert.equal(frames.aggregate(base,30).rows[0].cells[0].move,16);
assert.equal(frames.aggregate(base,60).rows[0].cells[0].move,16);
assert.equal(frames.aggregate(base,15),fifteen); // memoized for redraws and ranking
assert.equal(frames.aggregate(base,5),base);
assert.deepEqual(frames.all(base).map(f=>f.metadata.interval),[5,15,30,60]);
assert.equal(fifteen.rows[0].range_ticks,30);
assert.throws(()=>frames.aggregate(base,120));
const live=JSON.parse(JSON.stringify(base));
live.rows[0].cells.forEach(c=>c.state='future');
live.rows[0].cells[0].state='forming';
assert.equal(frames.aggregate(live,15).rows[0].cells[0].state,'forming');
assert.equal(frames.aggregate(live,15).rows[0].cells[1].state,'future');
assert.notEqual(frames.aggregate(live,15),fifteen);
const complete=JSON.parse(JSON.stringify(base));
complete.rows[0].cells.fill({open:10,close:10,move:0,observed:5,expected:5,state:'complete'});
assert.equal(frames.aggregate(complete,60).rows[0].cells[0].state,'complete');
assert.equal(frames.aggregate(complete,60).rows[0].cells[0].move,0);
assert.equal(frames.aggregate(complete,60).rows[0].cells[0].observed,60);
console.log('PASS: cached 5-minute endpoints, larger-frame moves, gaps, coverage, zero moves, ongoing/future states and cache refresh.');
