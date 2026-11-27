(() => {
    const toggle = document.querySelector('[data-pre-event-unmatched-toggle]');
    const table = document.getElementById('pre-event-color-table');
    if (!toggle || !table) return;

    const preferenceKey = toggle.dataset.preEventAudience === 'volunteers'
        ? 'b1g.pre-event.volunteers.show-unmatched' : 'b1g.pre-event.show-unmatched';
    const cells = table.querySelectorAll('[data-pre-event-unmatched]');
    try {
        const saved = localStorage.getItem(preferenceKey);
        if (saved !== null) toggle.checked = saved !== 'hidden';
    } catch (_) { /* The toggle also works when browser storage is unavailable. */ }

    function applyVisibility() {
        cells.forEach(cell => { cell.hidden = !toggle.checked; });
        table.classList.toggle('pre-event-unmatched-hidden', !toggle.checked);
    }

    toggle.addEventListener('change', () => {
        applyVisibility();
        try {
            localStorage.setItem(preferenceKey, toggle.checked ? 'shown' : 'hidden');
        } catch (_) { /* Remembering the preference is optional. */ }
    });
    applyVisibility();
})();
