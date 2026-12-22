(function () {
    document.addEventListener('wheel', function (event) {
        if (!(event.target instanceof Element) || event.target.id !== 'intraday-days' || !event.deltaY) return;
        event.preventDefault();
        const input = event.target;
        const current = Number(input.value) || 1;
        const value = Math.max(1, Math.min(30, Math.round(current) + (event.deltaY < 0 ? 1 : -1)));
        if (String(value) === input.value) return;
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setter.call(input, String(value));
        input.dispatchEvent(new Event('input', {bubbles: true}));
    }, {passive: false});
})();
