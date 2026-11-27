"""Exercise the browser statistics callback without a live feed or score cards."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which('node'), 'Node.js is needed to execute dashboard JavaScript')
class SeacOverlayCallbackTests(unittest.TestCase):
    def test_overlays_refresh_without_scores_and_preserve_hidden_zones(self):
        from seac_experiment import app
        script = r'''const assert=require('assert');
global.window={dash_clientside:{no_update:'SKIP'}};
const graph={layout:{meta:{stats:'test'}},data:Array.from({length:13},()=>({visible:'legendonly'}))};
global.document={querySelector:()=>graph};
let update, indices;
global.Plotly={restyle:async(g,u,i)=>{update=u;indices=i;}};
for(const code of SCRIPTS) new Function(code)();
const callbacks=Object.values(window.dash_clientside._dashprivate_clientside_funcs);
const callback=callbacks.find(fn=>fn.toString().includes('function rollingZone'));
assert(callback);
assert(!callback.toString().includes('coverage('));
assert(!callback.toString().includes('distanceScore'));
const xs=Array.from({length:11},(_,i)=>i-10);
const rows=xs.map((_,i)=>[10,20,30,i===10?1000:(i%2===0?2:4)]);
const stats={revision:'test',x:xs,sourceX:xs,sourceValues:rows,currentX:xs,
    currentYear:2027,currentColumn:3,currentValues:rows.map(row=>[row[3]]),
    traces:[0,1,2],currentTraces:[3,4],zoneTraces:[5,6],
    foldZones:[{column:0,traces:[7,8]},{column:1,traces:[9,10]},{column:2,traces:[11,12]}]};
(async()=>{
    assert.strictEqual(await callback(['sd','current'],2,20,2,stats),'test');
    assert.deepStrictEqual(update.visible.slice(0,5),['legendonly',true,true,true,true]);
    assert.deepStrictEqual(update.visible.slice(5),Array(8).fill('legendonly'));
    assert.strictEqual(update.y[5].at(-1),10);
    assert.strictEqual(update.y[6].at(-1),30);
    // Current-year bands exclude the evaluated day, even with today's extreme price.
    const expected=3+2*Math.sqrt(10/9);
    assert(Math.abs(update.y[3].at(-1)-expected)<1e-8);
    graph.data[5].visible=graph.data[6].visible=true;
    await callback(['mean','sd','current'],2,10,2,stats);
    assert.strictEqual(update.visible[0],true);
    assert.strictEqual(update.visible[5],true); // Legend choice survives live/stat updates.
    assert.strictEqual(callback([],2,20,2,null),'SKIP');
    assert.strictEqual(callback([],2,0,2,stats),'SKIP');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
        script = 'const SCRIPTS=' + json.dumps(app._inline_scripts) + ';\n' + script
        result = subprocess.run(['node', '-'], input=script, encoding='utf-8', capture_output=True,
                                cwd=Path(__file__).resolve().parents[1], timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
