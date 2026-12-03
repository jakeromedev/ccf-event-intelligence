const search = document.getElementById('bus-search');
const passengers = [...document.querySelectorAll('[data-passenger-name]')];
search.addEventListener('input', () => {
    const query = search.value.trim().toLocaleLowerCase();
    passengers.forEach(person => { person.hidden = !person.dataset.passengerName.includes(query); });
    document.getElementById('bus-no-matches').hidden = passengers.some(person => !person.hidden);
});

const people = new Map(JSON.parse(document.getElementById('bus-roster-people').textContent).map(person => [String(person.id), person]));
const dialog = document.getElementById('bus-status-dialog');
const form = document.getElementById('bus-status-form');
const selection = document.getElementById('bus-edit-status');
const save = document.getElementById('bus-edit-save');
const cancel = document.getElementById('bus-edit-cancel');
const error = document.getElementById('bus-edit-error');
const reload = document.getElementById('bus-edit-reload');
const unlock = document.getElementById('bus-edit-unlock');
const labels = {verified: 'Verified', not_verified: 'Not verified', pending: 'Pending'};
let editing = null;
let busy = false;

passengers.forEach(row => row.querySelector('.bus-edit-status').addEventListener('click', () => {
    editing = {row, person: people.get(row.dataset.participantId)};
    document.getElementById('bus-edit-person-name').textContent = editing.person.name;
    selection.value = editing.person.status;
    save.disabled = false;
    error.hidden = true;
    reload.hidden = true;
    unlock.hidden = true;
    dialog.showModal();
    selection.focus();
}));
cancel.addEventListener('click', () => { if (!busy) dialog.close(); });
dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });

form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || save.disabled || !editing) return;
    const {person, row} = editing;
    busy = true;
    save.disabled = true;
    cancel.disabled = true;
    selection.disabled = true;
    save.textContent = 'Saving…';
    form.setAttribute('aria-busy', 'true');
    error.hidden = true;
    let blocked = false;
    try {
        const response = await fetch(person.edit_url, {
            method: 'POST', credentials: 'same-origin', keepalive: true,
            headers: {'Content-Type': 'application/json', 'Accept': 'application/json',
                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content},
            body: JSON.stringify({status: selection.value, revision: person.revision, bus: form.dataset.bus, date: form.dataset.date}),
        });
        const data = response.headers.get('content-type')?.includes('application/json') ? await response.json() : {};
        if (!response.ok) {
            blocked = [400, 401, 403, 404, 409].includes(response.status);
            reload.hidden = !blocked || response.status === 401;
            unlock.hidden = response.status !== 401;
            throw new Error(data.error || 'The status could not be saved. Reload the participant list and try again.');
        }
        person.status = data.status;
        person.revision = data.revision;
        const badge = row.querySelector('.bus-badge');
        badge.className = `bus-badge ${person.status}`;
        badge.textContent = `${person.status === 'verified' ? '✓ ' : person.status === 'not_verified' ? '× ' : ''}${labels[person.status]}`;
        document.querySelectorAll('[data-status-count]').forEach(counter => {
            counter.textContent = [...people.values()].filter(item => item.status === counter.dataset.statusCount).length;
        });
        document.getElementById('bus-roster-feedback').textContent = `${person.name}: ${labels[person.status]} saved.`;
        dialog.close();
    } catch (failure) {
        if (failure instanceof TypeError || failure instanceof SyntaxError) {
            blocked = true;
            reload.hidden = false;
        }
        error.querySelector('p').textContent = failure instanceof TypeError
            ? 'Connection interrupted. Reload the participant list to confirm whether the change was saved.'
            : failure.message;
        error.hidden = false;
    } finally {
        busy = false;
        save.disabled = blocked;
        cancel.disabled = false;
        selection.disabled = false;
        save.textContent = 'Save changes';
        form.removeAttribute('aria-busy');
    }
});
