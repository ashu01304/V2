/* Pure rolling-window scores; also exported for offline arithmetic checks. */
(function (root, factory) {
    const analyze = factory();
    if (typeof module === 'object' && module.exports) module.exports = analyze;
    else root.timeWindowBias = analyze;
}(typeof window !== 'undefined' ? window : globalThis, function () {
    'use strict';
    const analyze = function (report, lookback, size, range) {
        if (!Number.isInteger(lookback) || lookback < 1 || lookback > 30) throw Error('Choose 1–30 completed trading days.');
        if (![1, 2, 3].includes(size)) throw Error('Choose 1, 2 or 3 consecutive columns.');
        range = range || [0, 1440];
        const today = report.today;
        const days = report.rows.filter(row => row.date < today).slice().sort(
            (a, b) => b.date.localeCompare(a.date)).slice(0, lookback);
        const results = [];
        for (let start = 0; start+size <= report.columns.length; start++) {
            const first = report.columns[start], last = report.columns[start+size-1];
            if (first.start < range[0] || last.end > range[1]) continue;
            // Never join separated columns or wrap into another day.
            if (report.columns.slice(start, start+size-1).some((c, offset) => c.end !== report.columns[start+offset+1].start)) continue;
            let weighted = 0, denominator = 0, validDays = 0;
            days.forEach((day, index) => {
                const cells = day.cells.slice(start, start+size);
                if (cells.length !== size || cells.some(c => !c || !Number.isFinite(c.move))) return;
                const weight = lookback-index;
                // Heatmap moves have eight decimal places. Integer units preserve
                // exact cancellation (e.g. +0.1 +0.2 -0.3) for the Flat label.
                const move = cells.reduce((sum, c) => sum+Math.round(c.move*1e8), 0);
                weighted += move*weight;
                denominator += weight;
                validDays++;
            });
            const score = denominator ? weighted/denominator/1e8 : null;
            results.push({start: first.start, end: last.end, score,
                bias: score === null ? '—' : score > 0 ? 'Up' : score < 0 ? 'Down' : 'Flat',
                validDays, weightSum: denominator});
        }
        return {windows: results, days: days.length, lookback};
    };
    analyze.best = function (report, maxDays, size, range) {
        const full = analyze(report, maxDays, size, range);
        const minimum = Math.ceil(maxDays/2);
        const candidates = new Map();
        function order(a, b) {
            return Math.abs(b.score)-Math.abs(a.score) || b.validDays-a.validDays ||
                b.lookback-a.lookback || a.start-b.start;
        }
        for (let days = minimum; days <= maxDays; days++) {
            const result = days === maxDays ? full : analyze(report, days, size, range);
            result.windows.forEach(window => {
                if (window.validDays < minimum || window.score === null || window.score === 0) return;
                const candidate = Object.assign({}, window, {lookback: days});
                const key = window.start+':'+window.end;
                if (!candidates.has(key) || order(candidate, candidates.get(key)) < 0) candidates.set(key, candidate);
            });
        }
        return {windows: Array.from(candidates.values()).sort(order).slice(0, 5), days: full.days,
            lookback: maxDays, minimum};
    };
    analyze.bestAcross = function (reports, maxDays, range) {
        if (!Number.isInteger(maxDays) || maxDays < 1 || maxDays > 30) throw Error('Choose 1–30 completed trading days.');
        const minimum = Math.ceil(maxDays/2);
        const candidates = new Map();
        let available = 0;
        function order(a, b) {
            return Math.abs(b.score)-Math.abs(a.score) || b.validDays-a.validDays || b.lookback-a.lookback ||
                a.timeframe-b.timeframe || a.columns-b.columns || a.start-b.start;
        }
        reports.forEach(report => {
            if (![5, 15, 30, 60].includes(report.metadata.interval)) return;
            [1, 3].forEach(size => {
                const result = analyze.best(report, maxDays, size, range);
                available = Math.max(available, result.days);
                result.windows.forEach(window => {
                    const candidate = Object.assign({}, window, {timeframe: report.metadata.interval, columns: size});
                    const key = report.metadata.interval+':'+window.start+':'+window.end;
                    if (!candidates.has(key) || order(candidate, candidates.get(key)) < 0) candidates.set(key, candidate);
                });
            });
        });
        const values = Array.from(candidates.values());
        const windows = [5,15,30,60].flatMap(timeframe => values.filter(
            window => window.timeframe === timeframe).sort(order).slice(0,3));
        return {windows, days: available,
            lookback: maxDays, minimum};
    };
    analyze.next = function (reports, maxDays, minutes, range) {
        if (!Number.isFinite(minutes) || minutes < 0 || minutes >= 1440) throw Error('Use the current London minute of day.');
        if (!Number.isInteger(maxDays) || maxDays < 1 || maxDays > 30) throw Error('Choose 1–30 completed trading days.');
        range = range || [0,1440];
        const minimum = Math.ceil(maxDays/2), candidates = [];
        const order = (a,b)=>Math.abs(b.score)-Math.abs(a.score) || b.validDays-a.validDays ||
            b.lookback-a.lookback || a.start-b.start || a.columns-b.columns;
        reports.forEach(report => {
            const timeframe = report.metadata.interval;
            if (![5,15,30,60].includes(timeframe)) return;
            const start = (Math.floor(minutes/timeframe)+1)*timeframe;
            if (start < range[0] || start >= range[1]) return;
            const options = [];
            [1,3].forEach(size => {
                const end = start+timeframe*size;
                if (end > Math.min(1440,range[1])) return;
                const result = analyze.best(report,maxDays,size,[start,end]);
                result.windows.forEach(window => options.push(Object.assign({},window,{timeframe,columns:size})));
            });
            if (options.length) candidates.push(options.sort(order)[0]);
        });
        return {windows:candidates.sort(order),minimum,lookback:maxDays};
    };
    return analyze;
}));
