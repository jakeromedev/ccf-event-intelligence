// Submit the shared GET form so search and sorting survive dropdown changes.
document.querySelectorAll('select[form="volunteer-filters"]').forEach((select) => {
    select.addEventListener('change', () => {
        select.form?.requestSubmit();
    });
});
