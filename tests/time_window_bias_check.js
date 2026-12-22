const assert = require('node:assert/strict');
const analyze = require('../intraday_dashboard_assets/time_window_bias.js');
const columns = Array.from({length: 4}, (_, i) => ({start:i*30, end:(i+1)*30}));
const row = (date, moves) => ({date, cells:moves.map(move=>({move}))});
const report = rows => ({today:'2026-11-30', columns, rows});
let source = report([
    row('2026-11-27', [1,2,0,-1]), row('2026-11-26', [1,1,-1,0]), row('2026-11-25', [-1,0,1,0]),
    row('2026-11-30', [100,100,100,100])
]);
let result = analyze(source,3,2);
assert.equal(result.windows[0].score,2); // (3*3+2*2-1)/6
assert.equal(result.windows[0].bias,'Up');
assert.equal(result.windows[0].validDays,3);
assert.equal(result.windows.length,3); // overlapping windows move one column
assert.equal(result.days,3); // today is excluded
source.rows[1].cells[1].move=null;
result=analyze(source,3,2);
assert.equal(result.windows[0].score,2); // (3*3-1)/4: retain weights 3 and 1
assert.equal(result.windows[0].weightSum,4);
assert.equal(result.windows[0].validDays,2);
result=analyze(report([row('2026-11-27',[0,0,0,0])]),1,3);
assert.equal(result.windows[0].score,0);
assert.equal(result.windows[0].bias,'Flat');
assert.equal(result.windows[0].validDays,1);
assert.equal(result.windows.length,2);
assert.equal(result.windows[0].end,90);
assert.equal(analyze(report([row('2026-11-27',[-1,-2,0,0])]),1,2).windows[0].bias,'Down');
assert.equal(analyze(report([row('2026-11-27',[null,0,null,0])]),1,2).windows[0].score,null);
assert.equal(analyze(report([]),10,2).windows[0].validDays,0);
assert.equal(analyze(report([row('2026-11-27',[0.1,0.2,-0.3,0])]),1,3).windows[0].bias,'Flat');
assert.equal(analyze(report([row('2026-11-27',[2,0,0,0]),row('2026-11-26',[-4,0,0,0])]),2,2).windows[0].bias,'Flat');
assert.equal(analyze(report([row('2026-11-27',[NaN,0,0,0])]),1,2).windows[0].validDays,0);
assert.equal(analyze(report([row('2026-11-27',[Infinity,0,0,0])]),1,2).windows[0].validDays,0);
assert.equal(analyze(source,3,2,[30,90]).windows.length,1);
assert.equal(analyze(source,3,3,[30,90]).windows.length,0);
source=report([row('2026-11-25',[100,0,0,0]),row('2026-11-27',[1,0,0,0]),row('2026-11-26',[2,0,0,0])]);
assert.equal(analyze(source,2,2).windows[0].score,4/3); // newest two, regardless of source order
assert.equal(analyze(report([row('2026-11-27',[1,0,0,0]),row('2026-11-26',[2,0,0,0])]),3,2).windows[0].score,7/5);
assert.throws(()=>analyze(source,0,2));
assert.throws(()=>analyze(source,10,4));
const dates = ['27','26','25','24','23','20','19','18','17','16'];
const optimized = {today:'2026-11-30', columns:Array.from({length:8},(_,i)=>({start:i*30,end:(i+1)*30})),
    rows:dates.map((d,i)=>row('2026-11-'+d,[i<5?2:-1,i<5?2:-1,i<4?1000:null,0,i<5?-3:1,i<5?-3:1,0,1]))};
const best = analyze.best(optimized,10,2);
assert.equal(best.minimum,5);
assert.equal(best.windows.length,5);
assert.equal(best.windows[0].score,-6); // rank Down by magnitude too
assert.equal(best.windows[0].lookback,5);
assert.equal(best.windows.find(w=>w.start===0).score,4);
assert.equal(best.windows.find(w=>w.start===0).lookback,5);
assert.ok(best.windows.every(w=>w.validDays>=5));
assert.ok(!best.windows.some(w=>w.start===30 || w.start===60)); // huge move with only 4/10 valid days is rejected
assert.equal(new Set(best.windows.map(w=>w.start)).size,best.windows.length);
assert.ok(best.windows.every((w,i)=>i===0 || Math.abs(best.windows[i-1].score)>=Math.abs(w.score)));
const broad = {today:'2026-11-30', columns:Array.from({length:10},(_,i)=>({start:i*30,end:(i+1)*30})),
    rows:dates.map(d=>row('2026-11-'+d,Array.from({length:10},(_,i)=>i+1)))};
assert.equal(analyze.best(broad,10,2).windows.length,5);
assert.equal(analyze.best(broad,10,2).windows[0].lookback,10); // equal score prefers more valid days
assert.equal(analyze.best(report([row('2026-11-27',[0,0,0,0])]),1,2).windows.length,0);
assert.equal(analyze.best(report([row('2026-11-27',[100,0,0,0])]),10,2).windows.length,0);
assert.equal(analyze.best(broad,11,2).minimum,6);
const frame = (minutes, moves) => ({today:'2026-11-30', metadata:{interval:minutes},
    columns:moves.map((_,i)=>({start:i*minutes,end:(i+1)*minutes})),
    rows:dates.map(d=>row('2026-11-'+d,moves))});
const frames = [frame(5,[1,1,1,0]),frame(15,[2,2,2,0]),frame(30,[-10,0,0,0]),
    frame(60,[8,0,0,0])];
const across = analyze.bestAcross(frames,10);
assert.equal(across.windows.length,10); // up to 3 per frame; two frames only have 2 directional windows
assert.equal(across.windows[0].timeframe,5);
assert.equal(across.windows.find(w=>w.timeframe===30).score,-10);
assert.ok(across.windows.some(w=>w.timeframe===15 && w.columns===3 && w.score===6));
assert.ok(across.windows.some(w=>w.timeframe===60 && w.columns===1 && w.score===8));
assert.ok(across.windows.every(w=>[1,3].includes(w.columns) && w.validDays>=5));
assert.ok(across.windows.every(w=>w.end-w.start === w.timeframe*w.columns));
assert.equal(new Set(across.windows.map(w=>w.timeframe+':'+w.start+':'+w.end)).size,across.windows.length);
assert.ok(across.windows.every((w,i)=>i===0 || across.windows[i-1].timeframe!==w.timeframe ||
    Math.abs(across.windows[i-1].score)>=Math.abs(w.score)));
for (const timeframe of [5,15,30,60]) assert.ok(across.windows.filter(w=>w.timeframe===timeframe).length<=3);
const fullGroups=analyze.bestAcross([5,15,30,60].map(tf=>frame(tf,[1,2,3,4,5,6])),10);
assert.equal(fullGroups.windows.length,12);
for (const timeframe of [5,15,30,60]) assert.equal(fullGroups.windows.filter(w=>w.timeframe===timeframe).length,3);
assert.ok(across.windows.some(w=>w.timeframe===5 && w.start===0 && w.end===15));
assert.ok(across.windows.some(w=>w.timeframe===15 && w.start===0 && w.end===15));
assert.equal(analyze.bestAcross(frames,10,[0,15]).windows.every(w=>w.end<=15),true);
const badFrame=frame(60,[10000,10000,10000,10000]);
badFrame.rows.slice(4).forEach(r=>r.cells.forEach(c=>c.move=null));
assert.ok(!analyze.bestAcross(frames.concat(badFrame),10).windows.some(w=>w.score>=10000));
assert.ok(!analyze.bestAcross(frames.concat(frame(120,[10000,10000,10000,10000])),10).windows.some(w=>w.timeframe===120));
const upcomingFrames = [5,15,30,60].map(tf=>frame(tf,Array(1440/tf).fill(2)));
const next = analyze.next(upcomingFrames,10,602);
assert.equal(next.windows.length,4);
for (const window of next.windows) {
    assert.equal(window.start,(Math.floor(602/window.timeframe)+1)*window.timeframe);
    assert.equal(window.end,window.start+window.columns*window.timeframe);
    assert.equal(window.columns,3);
    assert.equal(window.score,6);
    assert.ok(window.validDays>=5);
}
assert.equal(analyze.next(upcomingFrames,10,600).windows.find(w=>w.timeframe===5).start,605);
assert.equal(analyze.next(upcomingFrames,10,1430).windows.length,1);
assert.equal(analyze.next(upcomingFrames,10,1430).windows[0].columns,1);
assert.equal(analyze.next(upcomingFrames,10,1439).windows.length,0);
assert.ok(analyze.next(upcomingFrames,10,602,[0,600]).windows.length===0);
assert.ok(analyze.next(upcomingFrames,10,602,[605,620]).windows.every(w=>w.start>=605 && w.end<=620));
const noCoverage=JSON.parse(JSON.stringify(upcomingFrames));
noCoverage.forEach(f=>f.rows.slice(4).forEach(r=>r.cells.forEach(c=>c.move=null)));
assert.equal(analyze.next(noCoverage,10,602).windows.length,0);
const downFrames=[5,15,30,60].map(tf=>frame(tf,Array(1440/tf).fill(-2)));
assert.ok(analyze.next(downFrames,10,602).windows.every(w=>w.bias==='Down' && w.score===-6));
assert.throws(()=>analyze.next(upcomingFrames,10,-1));
console.log('PASS: example, fixed weights, missing/zero cells, completed days, rolling windows, signs, range filtering and insufficient history.');
console.log('PASS: optimized lookbacks, absolute ranking, best-five cap, fixed minimum-day coverage, tie breaks and flat filtering.');
console.log('PASS: all-frame 1/3-column search, best-three groups, per-frame ranking/deduplication, actual durations and range/coverage rules.');
console.log('PASS: next-slot boundaries, 1/3-column selection, minimum coverage, filtered ranges and no midnight wrap.');
