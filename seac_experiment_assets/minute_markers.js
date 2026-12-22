(function () {
    if (window.marketCurveMinuteMarkers) return;
    var pending = new Map();
    var interacting = false;
    var currentSelection = "";
    var interactionTimer = null;
    var pendingOverlayReference = 0;
    function overlayReference(plot) {
        return (plot.layout && plot.layout.meta && plot.layout.meta.zeroAt) || 0;
    }
    function selectionKey(selection) {
        return selection ? selection.symbol + ":" + selection.expression : "";
    }
    function flush() {
        if (interacting || !window.Plotly) return;
        pending.forEach(function(trace, id) {
            var graph = document.getElementById(id);
            var plot = graph && graph.querySelector(".js-plotly-plot");
            if (!plot || !plot.data || plot._dragging) return;
            pending.delete(id);
            if (id === "popup-overlay-chart" && pendingOverlayReference !== overlayReference(plot)) return;
            var index = plot.data.findIndex(function(item) { return item.name === "Live price"; });
            if (index < 0) {
                if (trace.x && trace.x.length) window.Plotly.addTraces(plot, trace);
            } else {
                window.Plotly.restyle(plot, {
                    x: [trace.x || []], y: [trace.y || []],
                    customdata: [trace.customdata || []]
                }, [index]);
            }
        });
    }
    // Finish zooms and legend clicks before moving the live marker.
    document.addEventListener("pointerdown", function(event) {
        if (event.target.closest && event.target.closest(".js-plotly-plot")) {
            clearTimeout(interactionTimer);
            interacting = true;
        }
    }, true);
    function finishInteraction() {
        clearTimeout(interactionTimer);
        // Plotly waits 300 ms to distinguish legend clicks from double-clicks.
        // Restyling during that wait can discard the pending legend action.
        interactionTimer = setTimeout(function() {
            interacting = false;
            flush();
        }, 400);
    }
    document.addEventListener("pointerup", finishInteraction, true);
    document.addEventListener("pointercancel", finishInteraction, true);
    window.addEventListener("blur", finishInteraction);
    window.marketCurveMinuteMarkers = {
        update: function(data, selection, zeroBase) {
            var key = selectionKey(selection);
            if (key !== currentSelection) {
                pending.clear();
                currentSelection = key;
            }
            if (!data || !key || selectionKey(data.selection) !== key) {
                pending.clear();
                return window.dash_clientside.no_update;
            }
            if (data.candle) pending.set("popup-candle-chart", data.candle);
            var root = document.getElementById("popup-overlay-chart");
            var overlay = root && root.querySelector(".js-plotly-plot");
            var reference = data.zero_at || 0;
            if (data.overlay && data.zero_base === Boolean(zeroBase && zeroBase.length) &&
                (!overlay || reference === overlayReference(overlay))) {
                pendingOverlayReference = reference;
                pending.set("popup-overlay-chart", data.overlay);
            } else {
                pending.delete("popup-overlay-chart");
            }
            flush();
            return Date.now();
        }
    };
})();
