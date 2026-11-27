// Compact month editor: wheel changes only the control beneath the pointer.
(function () {
    const kinds = ['leg', 'spread', 'fly', 'defly'];
    function editor() { return document.getElementById('alerts-month-editor'); }
    function closeEditor() {
        const close = document.getElementById('alerts-close-month');
        if (close && editor() && editor().offsetHeight) close.click();
    }
    function positionEditor() {
        const cell = document.querySelector('.month-cell.selected');
        const popup = editor();
        if (!cell || !popup) return;
        const rect = cell.getBoundingClientRect();
        const width = Math.min(200, window.innerWidth - 16);
        const height = popup.offsetHeight || 184;
        const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
        const top = rect.bottom + height + 8 < window.innerHeight
            ? rect.bottom + 8 : Math.max(8, rect.top - height - 8);
        document.documentElement.style.setProperty('--alert-editor-left', left + 'px');
        document.documentElement.style.setProperty('--alert-editor-top', top + 'px');
    }
    window.positionAlertMonthEditor = positionEditor;
    document.addEventListener('wheel', function (event) {
        const popup = editor();
        if (!event.deltaY || !popup || !popup.offsetHeight || !(event.target instanceof Element)) return;
        if (event.target.closest('#alerts-builder-kind')) {
            event.preventDefault();
            const index = Math.max(0, kinds.indexOf(window.alertMonthStructure || 'spread'));
            const next = kinds[Math.max(0, Math.min(kinds.length - 1, index + (event.deltaY < 0 ? 1 : -1)))];
            window.alertMonthStructure = next;
            window.dash_clientside.set_props('alerts-builder-kind', {value: next});
        } else if (event.target.closest('#alerts-builder-count, .dash-input-container:has(#alerts-builder-count)')) {
            event.preventDefault();
            const input = document.getElementById('alerts-builder-count');
            const current = Number(input.value || 0);
            if (!Number.isFinite(current)) return;
            const value = Math.max(-1000000, Math.min(1000000, current + (event.deltaY < 0 ? 1 : -1)));
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, String(value));
            input.dispatchEvent(new Event('input', {bubbles: true}));
            window.dash_clientside.set_props('alerts-builder-count', {value: value});
        }
    }, {passive: false});
    document.addEventListener('click', function (event) {
        if (!(event.target instanceof Element)) return;
        if (event.target.closest('.month-cell')) {
            requestAnimationFrame(positionEditor);
            return;
        }
        if (editor() && !editor().contains(event.target) &&
            !event.target.closest('[role="option"], [role="listbox"], .dash-dropdown-content, .dash-options-list')) {
            closeEditor();
        }
    });
    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') closeEditor();
    });
    document.addEventListener('scroll', positionEditor, true);
    window.addEventListener('resize', positionEditor);
})();
