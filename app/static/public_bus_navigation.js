// Browser back/forward can restore an old roster or verification queue from
// memory. Fetch current saved decisions instead of displaying that snapshot.
window.addEventListener('pageshow', event => {
    if (event.persisted) window.location.reload();
});
