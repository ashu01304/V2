/* Cache five-minute OHLC endpoints once; derive larger candles without rereads. */
(function (root, factory) {
    const frames = factory();
    if (typeof module === 'object' && module.exports) module.exports = frames;
    else root.heatmapFrames = frames;
}(typeof window !== 'undefined' ? window : globalThis, function () {
    'use strict';
    const cache = new WeakMap();
    function clock(minutes) {
        return String(Math.floor(minutes/60)).padStart(2,'0')+':'+String(minutes%60).padStart(2,'0');
    }
    function aggregate(base, interval) {
        if (!base || base.metadata.interval !== 5 || ![5,15,30,60].includes(interval)) throw Error('Use cached five-minute data and a supported timeframe.');
        if (interval === 5) return base;
        if (!cache.has(base)) cache.set(base, new Map());
        const saved = cache.get(base);
        if (saved.has(interval)) return saved.get(interval);
        const factor = interval/5;
        const columns = [];
        for (let start = 0; start < 1440; start += interval) columns.push({
            key:'w'+columns.length, start, end:start+interval, label:clock(start)+'–'+clock(start+interval)});
        const rows = base.rows.map(row => Object.assign({}, row, {cells: columns.map((column,i) => {
            const children = row.cells.slice(i*factor,(i+1)*factor);
            const prices = children.filter(c=>Number.isFinite(c.open) && Number.isFinite(c.close));
            const open = prices.length ? prices[0].open : null;
            const close = prices.length ? prices[prices.length-1].close : null;
            const move = prices.length ? Number(((close-open)/base.metadata.tick).toFixed(8)) : null;
            const observed = children.reduce((sum,c)=>sum+c.observed,0);
            const expected = children.reduce((sum,c)=>sum+c.expected,0);
            const state = children.every(c=>c.state==='future') ? 'future' :
                children.some(c=>c.state==='future' || c.state==='forming') ? 'forming' :
                children.every(c=>c.state==='complete') ? 'complete' : !prices.length ? 'missing' : 'partial';
            return {open,close,move,observed,expected,state};
        })}));
        const result = Object.assign({}, base, {columns,rows,metadata:Object.assign({},base.metadata,{
            interval,windows:columns.length})});
        saved.set(interval,result);
        return result;
    }
    return {aggregate, all:base=>[5,15,30,60].map(interval=>aggregate(base,interval))};
}));
