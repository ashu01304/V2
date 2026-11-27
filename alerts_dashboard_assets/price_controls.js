// Price controls use 0.01 steps, without numeric-input stepper buttons.
(function () {
    document.addEventListener('click', function (event) {
        if (!(event.target instanceof Element) || !event.target.closest('#alerts-save')) return;
        const original = window.alertEditOriginal;
        const input = document.getElementById('alerts-target');
        if (!original || !input || input.value.trim() === '') return;
        const value = Number(input.value);
        if (Number.isFinite(value) && value !== original.target && !window.confirm(
            'Change target for ' + original.product + ' ' + original.structure +
            ' from ' + original.target + ' to ' + value + '?')) {
            event.preventDefault();
            event.stopImmediatePropagation();
        }
    }, true);
    function priceInput(target, selector) {
        const control = target instanceof Element && target.closest(selector);
        return control && (control instanceof HTMLInputElement ? control : control.querySelector('input'));
    }
    function patternId(input) {
        try { return JSON.parse(input.id); } catch (_) { return null; }
    }
    function stepPrice(input, direction) {
        const current = input.value.trim() === '' ? 0 : Number(input.value);
        if (!Number.isFinite(current)) return;
        const value = (Math.round(current * 1e8) + direction * 1e6) / 1e8;
        let text = value.toFixed(8).replace(/0+$/, '');
        const parts = text.split('.');
        text = parts[0] + '.' + (parts[1] || '').padEnd(2, '0');
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, text);
        input.dispatchEvent(new Event('input', {bubbles: true}));
        window.dash_clientside.set_props(patternId(input) || input.id, {value: text});
    }
    document.addEventListener('wheel', function (event) {
        const input = priceInput(event.target, '.price-control');
        if (!input || !event.deltaY) return;
        event.preventDefault();
        stepPrice(input, event.deltaY < 0 ? 1 : -1);
    }, {passive: false});
    document.addEventListener('keydown', function (event) {
        const input = priceInput(event.target, '.price-control');
        if (!input || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
        event.preventDefault();
        stepPrice(input, event.key === 'ArrowUp' ? 1 : -1);
    });
    document.addEventListener('focusin', function (event) {
        const input = priceInput(event.target, '.row-target');
        if (!input) return;
        const id = patternId(input);
        if (id) window.dash_clientside.set_props('alerts-target-focus', {data: id.id});
    });
    document.addEventListener('focusout', function (event) {
        if (priceInput(event.target, '.row-target')) {
            window.dash_clientside.set_props('alerts-target-focus', {data: null});
        }
    });
})();
