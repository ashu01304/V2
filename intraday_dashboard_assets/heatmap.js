/* Native HTML cells keep large five-minute tables out of Dash's component tree. */
(function () {
    'use strict';
    let requestNumber = 0;
    let selectedWindow = null;
    function markSelection(scrollIntoView) {
        document.querySelectorAll('#heatmap-matrix [data-window-start]').forEach(cell => {
            const selected = selectedWindow && Number(cell.dataset.windowStart) < selectedWindow.end &&
                Number(cell.dataset.windowEnd) > selectedWindow.start;
            cell.classList.toggle('heatmap-window-selected', Boolean(selected));
        });
        document.querySelectorAll('.bias-table-layout tbody tr').forEach(row => {
            const selected = selectedWindow && Number(row.dataset.windowStart) === selectedWindow.start &&
                Number(row.dataset.windowEnd) === selectedWindow.end &&
                Number(row.dataset.timeframe) === selectedWindow.timeframe && Number(row.dataset.columns) === selectedWindow.columns;
            row.classList.toggle('bias-window-selected', Boolean(selected));
            row.setAttribute('aria-selected', String(Boolean(selected)));
        });
        if (!scrollIntoView || !selectedWindow) return;
        const scroll = document.querySelector('#heatmap-matrix .heatmap-scroll');
        const headers = scroll && scroll.querySelectorAll('thead .heatmap-window-selected');
        if (!headers || !headers.length) return;
        const bounds = scroll.getBoundingClientRect();
        const dateWidth = scroll.querySelector('thead th').getBoundingClientRect().width;
        const left = headers[0].getBoundingClientRect().left;
        const right = headers[headers.length-1].getBoundingClientRect().right;
        if (right-left > bounds.width-dateWidth-8) scroll.scrollLeft += left-(bounds.left+dateWidth+4);
        else if (left < bounds.left+dateWidth+4) scroll.scrollLeft -= bounds.left+dateWidth+4-left;
        else if (right > bounds.right-4) scroll.scrollLeft += right-bounds.right+4;
        scroll.closest('.calendar-heatmap').scrollIntoView({block: 'nearest'});
    }
    function selectWindow(window, origin) {
        selectedWindow = selectedWindow && selectedWindow.start === window.start && selectedWindow.end === window.end &&
            selectedWindow.timeframe === window.timeframe && selectedWindow.columns === window.columns ?
            null : {start: window.start, end: window.end, timeframe: window.timeframe, columns: window.columns, origin: origin || 'bias'};
        markSelection(true);
    }
    function heatmapPanel(event) {
        return event.target instanceof Element && event.target.closest('#intraday-heatmap-panel');
    }
    // Suppress the browser's middle-button autoscroll within the heatmap only.
    document.addEventListener('mousedown', function (event) {
        if (event.button === 1 && heatmapPanel(event)) event.preventDefault();
    });
    document.addEventListener('auxclick', function (event) {
        const panel = heatmapPanel(event);
        if (event.button !== 1 || !panel) return;
        event.preventDefault();
        if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
        panel.setAttribute('aria-busy', 'true');
        // Let debounced input edits commit before requesting their current values.
        setTimeout(function () {
            window.dash_clientside.set_props('heatmap-load-request', {data: ++requestNumber});
        }, 0);
    });
    function node(tag, text, className) {
        const element = document.createElement(tag);
        if (text !== undefined) element.textContent = text;
        if (className) element.className = className;
        return element;
    }
    function compact(value, signed) {
        if (value === null || value === undefined) return 'N/A';
        return (signed && value > 0 ? '+' : '') + Number(value.toFixed(8)).toString();
    }
    function colour(value, scale) {
        if (value === null || value === undefined || Math.abs(value) < 1e-8) return '#e4e9ed';
        const strength = Math.min(1, Math.abs(value) / scale);
        const from = value > 0 ? [222, 243, 232] : [249, 222, 222];
        const to = value > 0 ? [89, 171, 133] : [196, 83, 83];
        return 'rgb(' + from.map((v, i) => Math.round(v + (to[i] - v) * strength)).join(',') + ')';
    }
    function clock(minutes) {
        return String(Math.floor(minutes / 60)).padStart(2, '0') + ':' + String(minutes % 60).padStart(2, '0');
    }
    function containsWindow(windows, selected) {
        return windows.some(window => window.start === selected.start && window.end === selected.end &&
            window.timeframe === selected.timeframe && window.columns === selected.columns);
    }
    function windowTable(result, lookback, origin) {
        const next = origin === 'next';
        const scroll = node('div', undefined, 'bias-scroll');
        const table = node('table', undefined, 'bias-table-layout '+(next ? 'next-window-table' : 'bias-table'));
        table.title = (next ? 'Next complete slot per timeframe, ranked by historical weighted move' : 'Best 3 per timeframe')+
            '; 1/3 columns; lookbacks '+result.minimum+'–'+lookback+' days; at least '+result.minimum+' valid days.';
        const head = node('thead'), headers = node('tr');
        ['Time window', 'Weighted move (ticks)', next ? 'Direction' : 'Bias', 'Timeframe', 'Columns', 'Lookback', 'Valid days'].forEach(label => {
            const th = node('th', label); th.scope = 'col'; headers.appendChild(th);
        });
        head.appendChild(headers); table.appendChild(head);
        const body = node('tbody');
        result.windows.forEach((window, index) => {
            const tr = node('tr');
            if (!next && index && result.windows[index-1].timeframe !== window.timeframe) tr.className = 'bias-timeframe-start';
            tr.dataset.windowStart = window.start;
            tr.dataset.windowEnd = window.end;
            tr.dataset.timeframe = window.timeframe;
            tr.dataset.columns = window.columns;
            tr.tabIndex = 0;
            tr.setAttribute('aria-label', 'Highlight '+clock(window.start)+'–'+clock(window.end)+' in heatmap');
            tr.addEventListener('click', () => selectWindow(window, origin));
            tr.addEventListener('keydown', event => {
                if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); selectWindow(window, origin); }
            });
            const rounded = window.score === null ? null : Number(window.score.toPrecision(4));
            const score = rounded === null ? '—' : (rounded > 0 ? '+' : '')+String(rounded);
            const direction = next ? (window.bias === 'Up' ? 'Long bias' : 'Short bias') : window.bias;
            [clock(window.start)+'–'+clock(window.end), score, direction,
                window.timeframe === 60 ? '1 hr' : window.timeframe+' min', window.columns, window.lookback,
                window.validDays+' / '+window.lookback].forEach((value, i) => {
                const td = node('td', value);
                if (i === 1 || i === 2) td.className = 'bias-'+window.bias.toLowerCase();
                tr.appendChild(td);
            });
            tr.title = 'Click to highlight in heatmap · Valid day weight sum: '+window.weightSum;
            body.appendChild(tr);
        });
        table.appendChild(body); scroll.appendChild(table);
        return scroll;
    }
    window.dash_clientside = Object.assign({}, window.dash_clientside, {
        intraday_heatmap: {
            londonNow: function () {
                const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {timeZone:'Europe/London',
                    year:'numeric',month:'2-digit',day:'2-digit',weekday:'short',hour:'2-digit',minute:'2-digit',hourCycle:'h23'})
                    .formatToParts(new Date()).map(part=>[part.type,part.value]));
                return {date:parts.year+'-'+parts.month+'-'+parts.day, weekday:parts.weekday,
                    minutes:Number(parts.hour)*60+Number(parts.minute), label:parts.hour+':'+parts.minute};
            },
            renderNext: function (report, lookback, range) {
                const host = document.getElementById('heatmap-next-table');
                if (!host) return window.dash_clientside.no_update;
                if (!report) { host.replaceChildren(); return window.dash_clientside.no_update; }
                const now = window.dash_clientside.intraday_heatmap.londonNow();
                const fragment = document.createDocumentFragment();
                const heading = node('h4', 'Next time window · London '+now.label);
                heading.title = 'Historical snapshot: '+report.metadata.as_of;
                fragment.appendChild(heading);
                let result = {windows:[]};
                if (now.date !== report.today) fragment.appendChild(node('p', 'Middle-click to refresh history for today.'));
                else if (['Sat','Sun'].includes(now.weekday)) fragment.appendChild(node('p', 'No next-window bias: history uses weekdays.'));
                else {
                    try { result = window.timeWindowBias.next(window.heatmapFrames.all(report),Number(lookback),now.minutes,range); }
                    catch (error) {
                        host.replaceChildren(heading,node('p',error.message));
                        return window.dash_clientside.no_update;
                    }
                    fragment.appendChild(node('p', 'Historical bias only; live entry conditions are not checked.'));
                    if (result.windows.length) fragment.appendChild(windowTable(result,lookback,'next'));
                    else fragment.appendChild(node('p', 'No qualifying next window in the selected time range.'));
                }
                if (selectedWindow && selectedWindow.origin === 'next' && !containsWindow(result.windows, selectedWindow)) selectedWindow = null;
                host.replaceChildren(fragment);
                markSelection(false);
                return window.dash_clientside.no_update;
            },
            renderBias: function (report, lookback, range) {
                const host = document.getElementById('heatmap-bias-table');
                if (!host) return window.dash_clientside.no_update;
                if (!report) {
                    host.replaceChildren();
                    selectedWindow = null;
                    markSelection(false);
                    return window.dash_clientside.no_update;
                }
                let result;
                try { result = window.timeWindowBias.bestAcross(window.heatmapFrames.all(report), Number(lookback), range); }
                catch (error) {
                    host.replaceChildren(node('p', error.message));
                    return window.dash_clientside.no_update;
                }
                const fragment = document.createDocumentFragment();
                if (selectedWindow && selectedWindow.origin !== 'next' && !containsWindow(result.windows,selectedWindow)) selectedWindow = null;
                if (result.days < result.lookback) fragment.appendChild(node('p',
                    result.days + ' of ' + result.lookback + ' completed trading days available.'));
                fragment.appendChild(windowTable(result,lookback,'bias'));
                if (!result.windows.length) fragment.appendChild(node('p',
                    'No non-flat windows have at least '+result.minimum+' valid days in this time range.'));
                host.replaceChildren(fragment);
                markSelection(false);
                return window.dash_clientside.no_update;
            },
            snapRange: function (interval, value) {
                const step = Number(interval) || 30;
                value = value || [0, 1440];
                const start = Math.max(0, Math.min(1440-step, Math.floor(value[0]/step)*step));
                const end = Math.min(1440, Math.max(start+step, Math.ceil(value[1]/step)*step));
                return [step, step, [start, end]];
            },
            rangeLabel: function (value) {
                value = value || [0, 1440];
                return clock(value[0]) + '–' + clock(value[1]);
            },
            render: function (report, range, interval) {
                const host = document.getElementById('heatmap-matrix');
                if (!host) return window.dash_clientside.no_update;
                if (!report) {
                    host.replaceChildren();
                    return window.dash_clientside.no_update;
                }
                report = window.heatmapFrames.aggregate(report, Number(interval) || 30);
                const scale = 6;
                const meta = report.metadata;
                range = range || [0, 1440];
                const visible = report.columns.map((column, index) => ({column, index})).filter(
                    item => item.column.start >= range[0] && item.column.end <= range[1]);
                const card = node('div', undefined, 'calendar-heatmap');
                card.appendChild(node('h3', report.instrument + ' | ' + meta.start_date + ' to ' + meta.end_date +
                    ' | ' + clock(range[0]) + '–' + clock(range[1]) + ' ' + meta.timezone + ' | ' + meta.interval + 'M'));
                const scroll = node('div', undefined, 'heatmap-scroll');
                scroll.tabIndex = 0;
                scroll.setAttribute('role', 'region');
                scroll.setAttribute('aria-label', 'Date and time window heatmap');
                const table = node('table');
                const head = node('thead');
                const headers = node('tr');
                ['Trading date'].concat(visible.map(item => item.column.label)).forEach((label, i) => {
                    const th = node('th');
                    if (i === 0) th.textContent = label;
                    else {
                        th.dataset.windowStart = visible[i-1].column.start;
                        th.dataset.windowEnd = visible[i-1].column.end;
                        const times = label.split('–');
                        th.append(node('span', times[0] + '–'), node('span', times[1]));
                        th.title = label;
                    }
                    th.scope = 'col';
                    headers.appendChild(th);
                });
                head.appendChild(headers);
                table.appendChild(head);
                const body = node('tbody');
                report.rows.filter(row => row.date >= meta.display_start).forEach(row => {
                    const tr = node('tr');
                    const date = node('th');
                    date.scope = 'row';
                    date.title = 'Observed range over the full London day';
                    date.append(node('div', row.label), node('div', 'Range: ' + compact(row.range_ticks) + ' ticks'));
                    tr.appendChild(date);
                    visible.forEach(item => {
                        const i = item.index;
                        const cell = row.cells[i];
                        const td = node('td');
                        td.dataset.windowStart = item.column.start;
                        td.dataset.windowEnd = item.column.end;
                        td.style.backgroundColor = colour(cell.move, scale);
                        td.title = row.date + ' ' + report.columns[i].label + ' · ' + cell.state +
                            ' · ' + cell.observed + '/' + cell.expected + ' source bars';
                        if (cell.state !== 'future') {
                            let label;
                            if (cell.move === null) label = cell.state === 'forming' ? '…' : 'No data';
                            else label = compact(cell.move, true) +
                                (cell.state === 'complete' ? '' : '*');
                            td.appendChild(node('strong', label));
                        }
                        tr.appendChild(td);
                    });
                    body.appendChild(tr);
                });
                table.appendChild(body);
                scroll.appendChild(table);
                card.appendChild(scroll);
                host.replaceChildren(card);
                markSelection(false);
                return window.dash_clientside.no_update;
            }
        }
    });
}());
