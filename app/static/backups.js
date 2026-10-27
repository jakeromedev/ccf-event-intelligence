(() => {
    const form = document.querySelector('[data-backup-restore]');
    if (!form) return;
    form.addEventListener('submit', () => {
        form.querySelector('button[type="submit"]').disabled = true;
        form.querySelector('[data-backup-status]').textContent = 'Restoring records. Keep this page open until the operation completes.';
    });
    window.addEventListener('pageshow', () => {
        form.querySelector('button[type="submit"]').disabled = false;
        form.querySelector('[data-backup-status]').textContent = '';
    });
})();
