(function () {
    window.dash_clientside = window.dash_clientside || {};
    const prompt = 'Hover over an orange move to inspect it.';
    const ns = 'http://www.w3.org/2000/svg';
    function panel(text) {
        const target = document.getElementById('adaptive-hover-info');
        if (target) target.textContent = text;
    }
    function bind(graph) {
        if (graph._runHoverBound) return;
        graph._runHoverBound = true;
        const overlay = document.createElementNS(ns, 'svg');
        overlay.setAttribute('class', 'run-hover-overlay');
        overlay.setAttribute('aria-hidden', 'true');
        Object.assign(overlay.style, {position: 'absolute', left: '0', top: '0', width: '100%', height: '100%', pointerEvents: 'none', zIndex: '20'});
        graph.style.position = 'relative';
        graph.appendChild(overlay);
        let active = null, lastPointer = null;
        function clear() {
            active = null;
            overlay.replaceChildren();
            panel(prompt);
        }
        function inspect(event) {
            const layout = graph._fullLayout;
            const data = graph._fullData || [];
            const meta = layout && layout.meta;
            const moves = meta && meta.adaptive_moves || [];
            const xa = layout && layout.xaxis, ya = layout && layout.yaxis;
            if (!xa || !ya || !data[0] || !moves.length) { clear(); return; }
            const bounds = graph.getBoundingClientRect();
            const px = event.clientX - bounds.left - xa._offset;
            const py = event.clientY - bounds.top - ya._offset;
            if (px < 0 || px > xa._length || py < 0 || py > ya._length) { clear(); return; }
            const position = Math.round(xa.p2l(px));
            let low = 0, high = moves.length - 1, index = -1;
            while (low <= high) {
                const middle = Math.floor((low + high) / 2);
                if (moves[middle].start <= position) { index = middle; low = middle + 1; }
                else high = middle - 1;
            }
            const move = index >= 0 && position <= moves[index].end ? moves[index] : null;
            if (!move) { clear(); return; }
            const key = String(layout.uirevision) + ':' + index + ':' + bounds.width + ':' + xa.range + ':' + ya.range;
            if (active === key) return;
            active = key;
            overlay.replaceChildren();
            overlay.setAttribute('viewBox', '0 0 ' + bounds.width + ' ' + bounds.height);
            const band = document.createElementNS(ns, 'rect');
            const x0 = xa._offset + xa.l2p(move.start), x1 = xa._offset + xa.l2p(move.end);
            band.setAttribute('x', Math.min(x0, x1));
            band.setAttribute('y', ya._offset);
            band.setAttribute('width', Math.max(1, Math.abs(x1 - x0)));
            band.setAttribute('height', ya._length);
            band.setAttribute('fill', 'rgba(103,232,249,0.10)');
            band.setAttribute('stroke', '#67e8f9');
            overlay.appendChild(band);
            const line = document.createElementNS(ns, 'polyline');
            const prices = data[0].y;
            const points = [];
            for (let i = move.start; i <= move.end; i++) {
                points.push((xa._offset + xa.l2p(i)) + ',' + (ya._offset + ya.l2p(prices[i])));
            }
            line.setAttribute('points', points.join(' '));
            line.setAttribute('fill', 'none');
            line.setAttribute('stroke', '#67e8f9');
            line.setAttribute('stroke-width', '5');
            line.setAttribute('stroke-linejoin', 'round');
            overlay.appendChild(line);
            const labels = data[0].customdata;
            const signed = move.change_ticks >= 0 ? '+' : '';
            panel((move.change_ticks >= 0 ? 'Upward move' : 'Downward move') +
                ' | ' + labels[move.start] + ' → ' + labels[move.end] + ' London\n' +
                'Change: ' + signed + move.change_ticks.toFixed(2) + ' ticks' +
                ' | Duration: ' + move.minutes + ' min' +
                ' | Speed: ' + move.speed.toFixed(3) + ' ticks/min');
        }
        graph.addEventListener('mousemove', event => { lastPointer = event; inspect(event); });
        graph.addEventListener('mouseleave', () => { lastPointer = null; clear(); });
        graph.addEventListener('touchmove', event => {
            if (event.touches.length) { lastPointer = event.touches[0]; inspect(lastPointer); }
        }, {passive: true});
        graph.addEventListener('touchend', () => { lastPointer = null; clear(); });
        if (graph.on) graph.on('plotly_afterplot', () => {
            active = null;
            if (lastPointer) inspect(lastPointer);
            else clear();
        });
    }
    window.dash_clientside.adaptiveHover = {
        install: function () {
            function attach(attempt) {
                const root = document.getElementById('intraday-adaptive-chart');
                const graph = root && root.querySelector('.js-plotly-plot');
                if (graph && graph._fullLayout) bind(graph);
                else if (attempt < 60) setTimeout(() => attach(attempt + 1), 50);
            }
            setTimeout(() => attach(0), 0);
            return prompt;
        }
    };
})();
