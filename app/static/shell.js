(() => {
    const sidebar = document.querySelector('#application-sidebar');
    if (!sidebar) return;
    const mobile = window.matchMedia('(max-width: 780px)');
    const tablet = window.matchMedia('(max-width: 1100px)');
    const main = document.querySelector('.app-main');
    const opener = document.querySelector('[data-sidebar-toggle]');
    const collapse = sidebar.querySelector('[data-sidebar-collapse]');
    const close = sidebar.querySelector('[data-sidebar-close]');
    const backdrop = document.querySelector('[data-sidebar-backdrop]');
    const tooltip = document.querySelector('#workspace-tooltip');
    const account = sidebar.querySelector('[data-account-menu]');
    const groups = [...sidebar.querySelectorAll('[data-nav-group]')];
    const roots = groups.filter(group => group.hasAttribute('data-nav-root'));
    let preference = null;
    try { preference = localStorage.getItem('b1g.sidebar.mode'); } catch (_) { /* Storage is optional. */ }
    const compact = () => !mobile.matches && document.body.classList.contains('sidebar-collapsed');
    const buttonFor = group => group.querySelector(':scope > [data-nav-group-toggle]');
    const panelFor = group => document.getElementById(buttonFor(group).getAttribute('aria-controls'));
    function expanded(group, value) {
        group.classList.toggle('is-expanded', value);
        buttonFor(group).setAttribute('aria-expanded', String(value));
        panelFor(group).hidden = !value;
    }
    function hideTooltip() { tooltip.hidden = true; }
    function closeFlyouts() { roots.forEach(group => expanded(group, false)); hideTooltip(); }
    function positionFlyout(group) {
        const panel = panelFor(group);
        const top = buttonFor(group).getBoundingClientRect().top;
        panel.style.top = `${Math.max(16, Math.min(top, window.innerHeight - panel.offsetHeight - 16))}px`;
    }
    function revealCurrent() {
        groups.forEach(group => {
            if (group.querySelector('[aria-current="page"]')) expanded(group, true);
        });
    }
    function setDrawer(open, restoreFocus = true) {
        if (!open && account) account.open = false;
        document.body.classList.toggle('sidebar-open', open);
        opener.setAttribute('aria-expanded', String(open));
        backdrop.hidden = !open;
        main.inert = open;
        sidebar.inert = mobile.matches && !open;
        if (open) {
            sidebar.setAttribute('role', 'dialog');
            sidebar.setAttribute('aria-modal', 'true');
            close.focus();
        } else {
            sidebar.removeAttribute('role');
            sidebar.removeAttribute('aria-modal');
            if (restoreFocus && mobile.matches) opener.focus();
        }
    }
    function layout() {
        const focused = document.activeElement;
        setDrawer(false, false);
        const collapsed = !mobile.matches && (preference === 'collapsed' || (preference !== 'expanded' && tablet.matches));
        document.body.classList.toggle('sidebar-collapsed', collapsed);
        collapse.setAttribute('aria-expanded', String(!collapsed));
        collapse.setAttribute('aria-label', collapsed ? 'Expand sidebar' : 'Collapse sidebar');
        collapse.title = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
        roots.forEach(group => { panelFor(group).style.top = ''; });
        if (collapsed) closeFlyouts(); else revealCurrent();
        // Keep keyboard focus usable when a breakpoint hides the focused control.
        if (focused && sidebar.contains(focused) && (sidebar.inert || !focused.getClientRects().length)) {
            (mobile.matches ? opener : collapse).focus();
        } else if (focused === opener && !mobile.matches) {
            collapse.focus();
        }
    }
    groups.forEach(group => {
        buttonFor(group).addEventListener('click', () => {
            const open = panelFor(group).hidden;
            if (compact() && roots.includes(group)) closeFlyouts();
            expanded(group, open);
            if (compact()) {
                const root = group.closest('[data-nav-root]');
                if (root && !panelFor(root).hidden) positionFlyout(root);
            }
            hideTooltip();
        });
    });
    collapse.addEventListener('click', () => {
        preference = compact() ? 'expanded' : 'collapsed';
        try { localStorage.setItem('b1g.sidebar.mode', preference); } catch (_) { /* Storage is optional. */ }
        layout();
    });
    opener.addEventListener('click', () => setDrawer(true));
    close.addEventListener('click', () => setDrawer(false));
    backdrop.addEventListener('click', () => setDrawer(false));
    sidebar.querySelectorAll('a').forEach(link => link.addEventListener('click', event => {
        if (mobile.matches && !event.ctrlKey && !event.metaKey && !event.shiftKey) setDrawer(false, false);
    }));
    document.addEventListener('click', event => {
        if (account && !account.contains(event.target)) account.open = false;
        if (compact() && !event.target.closest('[data-nav-root]')) closeFlyouts();
    });
    document.addEventListener('focusin', event => {
        if (compact() && !event.target.closest('[data-nav-root]')) roots.forEach(group => expanded(group, false));
    });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            if (account?.open) {
                account.open = false;
                account.querySelector('summary').focus();
                event.preventDefault();
                return;
            }
            hideTooltip();
            if (mobile.matches && document.body.classList.contains('sidebar-open')) setDrawer(false);
            else if (compact()) {
                const root = roots.find(group => !panelFor(group).hidden);
                if (root) { closeFlyouts(); buttonFor(root).focus(); hideTooltip(); }
            }
        }
        if (event.key === 'Tab' && mobile.matches && document.body.classList.contains('sidebar-open')) {
            const items = [...sidebar.querySelectorAll('a, button, summary')].filter(item => item.getClientRects().length && !item.disabled);
            const first = items[0], last = items[items.length - 1];
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
            else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
    });
    sidebar.querySelectorAll('[data-tooltip]').forEach(item => {
        const show = () => {
            if (!compact() || item.closest('.workspace-submenu')) return;
            if (item.hasAttribute('data-nav-group-toggle') && item.getAttribute('aria-expanded') === 'true') return;
            tooltip.textContent = item.dataset.tooltip;
            tooltip.hidden = false;
            const bounds = item.getBoundingClientRect();
            tooltip.style.left = `${sidebar.getBoundingClientRect().right + 8}px`;
            tooltip.style.top = `${Math.max(8, Math.min(bounds.top, window.innerHeight - tooltip.offsetHeight - 8))}px`;
        };
        item.addEventListener('mouseenter', show);
        item.addEventListener('focus', show);
        item.addEventListener('mouseleave', hideTooltip);
        item.addEventListener('blur', hideTooltip);
    });
    sidebar.querySelector('.workspace-navigation').addEventListener('scroll', () => {
        hideTooltip();
        if (compact()) roots.filter(group => !panelFor(group).hidden).forEach(positionFlyout);
    });
    mobile.addEventListener('change', layout);
    tablet.addEventListener('change', layout);
    window.addEventListener('resize', () => {
        if (compact()) roots.filter(group => !panelFor(group).hidden).forEach(positionFlyout);
    });
    layout();
})();
