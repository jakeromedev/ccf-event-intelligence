// Apply the preferred width before rendering the shell to avoid a layout jump.
(() => {
    let mode = null;
    try { mode = localStorage.getItem('b1g.sidebar.mode'); } catch (_) { /* Optional storage. */ }
    const desktop = window.matchMedia('(min-width: 781px)').matches;
    const tablet = window.matchMedia('(max-width: 1100px)').matches;
    document.body.classList.toggle('sidebar-collapsed', desktop && (mode === 'collapsed' || (mode !== 'expanded' && tablet)));
})();
