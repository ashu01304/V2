// Event delegation supports every selector instance, including dynamically mounted ones.
(function () {
    let source = null;
    const config = root => JSON.parse(root.dataset.contractSelector);
    const element = (root, key) => document.getElementById(config(root)[key]);
    function position(root) {
        const cell = root.querySelector('.contract-month-cell.selected');
        const popup = element(root, 'editor');
        if (!cell || !popup) return;
        const rect = cell.getBoundingClientRect(), height = popup.offsetHeight || 110;
        popup.style.left = Math.max(8, Math.min(rect.left, innerWidth - 176)) + 'px';
        popup.style.top = (rect.bottom + height + 6 < innerHeight ? rect.bottom + 6 : Math.max(8, rect.top - height - 6)) + 'px';
    }
    function close(root) {
        const popup = element(root, 'editor');
        if (popup && popup.offsetHeight) element(root, 'close').click();
    }
    document.addEventListener('click', function (event) {
        if (!(event.target instanceof Element)) return;
        document.querySelectorAll('[data-contract-selector]').forEach(root => {
            if (event.target.closest('.contract-month-cell') && root.contains(event.target)) return;
            const popup = element(root, 'editor');
            if (popup && !popup.contains(event.target) &&
                !event.target.closest('[role="option"], [role="listbox"], .dash-dropdown-content, .dash-options-list')) close(root);
        });
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape') document.querySelectorAll('[data-contract-selector]').forEach(close);
    });
    document.addEventListener('wheel', function (event) {
        if (!event.deltaY || !(event.target instanceof Element)) return;
        const root = event.target.closest('[data-contract-selector]');
        if (!root || !element(root, 'editor').offsetHeight) return;
        const ids = config(root), kind = element(root, 'kind'), count = element(root, 'count');
        if (kind.contains(event.target)) {
            event.preventDefault();
            const kinds = root.dataset.legKind === 'outright' ? ['outright', 'spread', 'fly', 'defly'] : ['leg', 'spread', 'fly', 'defly'];
            const index = Math.max(0, kinds.indexOf(root.dataset.currentKind));
            const value = kinds[Math.max(0, Math.min(3, index + (event.deltaY < 0 ? 1 : -1)))];
            root.dataset.currentKind = value;
            window.dash_clientside.set_props(ids.kind, {value});
        } else if (event.target === count || event.target.closest('.dash-input-container')?.contains(count)) {
            event.preventDefault();
            const value = Math.max(-1000000, Math.min(1000000, Number(count.value || 0) + (event.deltaY < 0 ? 1 : -1)));
            if (!Number.isFinite(value)) return;
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(count, String(value));
            count.dispatchEvent(new Event('input', {bubbles: true}));
            window.dash_clientside.set_props(ids.count, {value});
        }
    }, {passive: false});
    const clearTargets = () => document.querySelectorAll('.contract-drop-target').forEach(cell => cell.classList.remove('contract-drop-target'));
    document.addEventListener('dragstart', event => {
        const value = event.target.closest('.contract-month-value[draggable="true"]');
        if (!value) return;
        source = {root: value.closest('[data-contract-selector]'), code: JSON.parse(value.id).code};
        event.dataTransfer.setData('text/plain', source.code);
        event.dataTransfer.effectAllowed = 'move';
    });
    document.addEventListener('dragover', event => {
        const cell = event.target.closest('.contract-month-cell');
        if (!source || !cell || !source.root.contains(cell)) return;
        event.preventDefault(); clearTargets(); cell.classList.add('contract-drop-target');
        event.dataTransfer.dropEffect = 'move';
    });
    document.addEventListener('drop', event => {
        const cell = event.target.closest('.contract-month-cell');
        if (!source || !cell || !source.root.contains(cell)) return;
        event.preventDefault();
        const target = JSON.parse(cell.querySelector('.contract-month-value').id).code;
        if (source.code !== target) window.dash_clientside.set_props(config(source.root).move,
            {data: {source: source.code, target, revision: Date.now()}});
        source = null; clearTargets();
    });
    document.addEventListener('dragend', () => { source = null; clearTargets(); });
    const reposition = () => document.querySelectorAll('[data-contract-selector]').forEach(position);
    addEventListener('resize', reposition);
    document.addEventListener('scroll', reposition, true);
    let scheduled = false;
    new MutationObserver(() => {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(() => { scheduled = false; reposition(); });
    }).observe(document.documentElement, {childList: true, subtree: true});
})();
