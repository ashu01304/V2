// Move the zero reference without changing zoom or the contract being plotted.
(function () {
    function shapeIndex(graph) {
        return (graph.layout.shapes || []).findIndex(shape => shape.name === 'zero-reference');
    }

    function commit(graph, value) {
        clearTimeout(graph._zeroReferenceTimer);
        const reference = graph.layout.meta && graph.layout.meta.zeroReference;
        if (!reference || !Number.isFinite(value)) return;
        const day = Math.max(reference.low, Math.min(reference.high, Math.round(value)));
        if (day === reference.x) return;
        graph._zeroReferenceTimer = setTimeout(function () {
            if (!graph.isConnected || !graph.layout.meta.zeroReference) return;
            window.dash_clientside.set_props('seac-zero-reference', {data: day});
        }, 180);
    }

    function bind() {
        const graph = document.querySelector('#seac-chart .js-plotly-plot');
        if (!graph || !graph.on || graph._zeroReferenceBound) return;
        graph._zeroReferenceBound = true;
        graph.on('plotly_relayout', function (changes) {
            const index = shapeIndex(graph);
            if (index < 0) return;
            const prefix = 'shapes[' + index + ']';
            const x = changes[prefix + '.x0'] ?? changes[prefix + '.x1'] ??
                (changes.shapes && changes.shapes[index] && changes.shapes[index].x0);
            if (x !== undefined) commit(graph, Number(x));
        });
    }

    document.addEventListener('wheel', function (event) {
        if (!event.deltaY || !(event.target instanceof Element)) return;
        const graph = event.target.closest('#seac-chart .js-plotly-plot');
        const reference = graph && graph.layout && graph.layout.meta && graph.layout.meta.zeroReference;
        if (!reference || !graph._fullLayout) return;
        const index = shapeIndex(graph);
        if (index < 0) return;
        const axis = graph._fullLayout.xaxis;
        const current = Number(graph.layout.shapes[index].x0);
        const pixel = graph.getBoundingClientRect().left + axis._offset + axis.l2p(current);
        if (Math.abs(event.clientX - pixel) > 24) return;
        event.preventDefault();
        const next = Math.max(reference.low, Math.min(reference.high,
            Math.round(current) + (event.deltaY < 0 ? 1 : -1)));
        const update = {};
        update['shapes[' + index + '].x0'] = next;
        update['shapes[' + index + '].x1'] = next;
        Plotly.relayout(graph, update);
    }, {passive: false});

    let scheduled = false;
    new MutationObserver(function () {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(function () { scheduled = false; bind(); });
    }).observe(document.documentElement, {childList: true, subtree: true});
    bind();
})();
