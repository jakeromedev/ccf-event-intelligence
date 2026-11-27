(() => {
  document.addEventListener('submit', async event => {
    const upload = event.target.closest('[data-transportation-import]');
    if (!upload) return;
    event.preventDefault();
    const button = upload.querySelector('button');
    if (button.disabled) return;
    const feedback = upload.querySelector('[data-import-status]');
    button.disabled = true;
    feedback.textContent = 'Importing transportation updates…';
    try {
      const response = await fetch(upload.action, {method: 'POST', body: new FormData(upload)});
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.error || 'Import failed. Reload the page and try again.');
      }
      if (response.redirected || !response.headers.get('X-Import-Summary')) throw new Error('Your session expired. Sign in and try again.');
      const summary = JSON.parse(response.headers.get('X-Import-Summary'));
      const blob = await response.blob();
      const link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = upload.elements.workbook.files[0].name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      feedback.textContent = `${summary.updated} rows updated, ${summary.unchanged} unchanged, ${summary.skipped} skipped. Workbook downloaded. Refresh the page to see the updated list.`;
    } catch (err) {
      feedback.textContent = `${err.message} If the connection was interrupted, check History before retrying.`;
    } finally {
      button.disabled = false;
    }
  });
  const dialog = document.querySelector('[data-transportation-dialog]');
  if (!dialog) return;
  const form = dialog.querySelector('form');
  const fields = dialog.querySelector('[data-transportation-fields]');
  const save = dialog.querySelector('[data-transportation-save]');
  const reload = dialog.querySelector('[data-transportation-reload]');
  const error = dialog.querySelector('[data-transportation-error]');
  const status = dialog.querySelector('[data-transportation-status]');
  const person = dialog.querySelector('[data-transportation-person]');
  const contact = dialog.querySelector('[data-transportation-contact]');
  const discard = dialog.querySelector('[data-transportation-discard]');
  const keepEditing = dialog.querySelector('[data-keep-editing]');
  const selects = [...dialog.querySelectorAll('[data-trip]')];
  const reason = form.elements.reason;
  const carpoolRemarks = form.elements.carpool_remarks;
  const carpoolFields = form.querySelector('[data-carpool-fields]');
  const notesChanged = () => state && carpoolRemarks.value.trim() !== state.carpool_remarks;
  let state = null;
  let url = '';
  let busy = false;
  let generation = 0;
  let opener = null;
  let saved = false;
  let successMessage = '';
  const labels = {bus: 'Bus', carpool: 'Carpool', public_transportation: 'Public Transportation', other: 'Other', unreported: 'Not reported', conflicting: 'Conflicting answers'};

  function showError(message) {
    error.textContent = message;
    error.hidden = false;
    error.focus();
  }
  function updateSave() {
    carpoolFields.hidden = !state || !selects.some(select =>
      (select.value === 'keep' ? state.trips[select.dataset.trip].mode : select.value === 'reset' ? state.trips[select.dataset.trip].imported_mode : select.value) === 'carpool');
    save.disabled = busy || !state || (!selects.some(changed) && !notesChanged());
    save.textContent = busy ? (saved ? 'Refreshing…' : 'Saving…') : 'Save changes';
    dialog.querySelectorAll('[data-transportation-close]').forEach(button => { button.disabled = busy; });
  }
  function changed(select) {
    if (!state || select.value === 'keep') return false;
    const trip = state.trips[select.dataset.trip];
    return select.value === 'reset' ? trip.override_mode !== null : select.value !== trip.mode;
  }
  function dirty() {
    return !saved && (selects.some(select => select.value !== 'keep') || reason.value.trim() || notesChanged());
  }
  function requestClose() {
    if (busy) return;
    if (dirty()) {
      discard.hidden = false;
      keepEditing.focus();
    } else dialog.close();
  }
  function bindFilters() {
    const filters = document.querySelector('[data-transportation-filters]');
    const search = filters.elements.q;
    const clear = filters.querySelector('[data-clear-search]');
    let timer;
    const submit = () => { clearTimeout(timer); filters.requestSubmit(); };
    const update = () => {
      clear.hidden = !search.value;
    };
    search.addEventListener('input', () => {
      update();
      clearTimeout(timer);
      timer = setTimeout(submit, 350);
    });
    filters.addEventListener('change', event => { if (event.target !== search) submit(); });
    clear.addEventListener('click', () => { search.value = ''; update(); submit(); });
    update();
  }
  async function refreshPage() {
    busy = true;
    updateSave();
    dialog.setAttribute('aria-busy', 'true');
    reload.hidden = true;
    error.hidden = true;
    reload.disabled = true;
    status.textContent = 'Saved. Refreshing the participant list…';
    try {
      const response = await fetch(window.location.href, {headers: {'Accept': 'text/html'}, cache: 'no-store'});
      if (!response.ok || response.redirected) throw new Error('The list could not be refreshed.');
      const html = new DOMParser().parseFromString(await response.text(), 'text/html');
      const replacement = html.querySelector('[data-transportation-page]');
      if (!replacement) throw new Error('Your session may have expired. Reload the page and sign in again.');
      document.querySelector('[data-transportation-page]').replaceWith(document.importNode(replacement, true));
      bindFilters();
      const feedback = document.querySelector('[data-transportation-feedback]');
      feedback.textContent = successMessage;
      feedback.hidden = false;
      opener = [...document.querySelectorAll('[data-transportation-edit]')].find(button => button.dataset.url === url) || feedback;
      dialog.close();
    } catch (err) {
      status.textContent = successMessage;
      reload.textContent = 'Refresh table';
      reload.hidden = false;
      showError(`${err.message} Your changes are saved. Retry refreshing the table; do not save again.`);
    } finally {
      reload.disabled = false;
      busy = false;
      dialog.removeAttribute('aria-busy');
      updateSave();
    }
  }
  async function responseJSON(response) {
    if (response.redirected || !response.headers.get('content-type')?.includes('application/json')) {
      throw new Error('Your session may have expired. Reload the page and sign in again.');
    }
    return response.json();
  }
  async function load() {
    const requestGeneration = ++generation;
    state = null;
    saved = false;
    discard.hidden = true;
    fields.disabled = true;
    updateSave();
    reload.hidden = true;
    reload.textContent = 'Reload current values';
    error.hidden = true;
    status.textContent = 'Loading current travel arrangements…';
    reason.value = '';
    selects.forEach(select => { select.value = 'keep'; });
    try {
      const response = await fetch(url, {headers: {'Accept': 'application/json'}, cache: 'no-store'});
      const data = await responseJSON(response);
      if (requestGeneration !== generation || !dialog.open) return;
      if (!response.ok) throw new Error(data.error || 'This participant is no longer available. Reload the page.');
      state = data;
      person.textContent = data.name;
      carpoolRemarks.value = data.carpool_remarks || '';
      form.querySelector('[data-carpool-plate]').textContent = data.plate_number ? `Plate from registration: ${data.plate_number}` : '';
      contact.textContent = `${data.email || 'Email not reported'} · ${data.satellite}`;
      selects.forEach(select => {
        const trip = data.trips[select.dataset.trip];
        select.options[0].textContent = `Keep current: ${labels[trip.mode]}`;
        dialog.querySelector(`[data-current="${select.dataset.trip}"]`).textContent =
          `Current: ${labels[trip.mode]}`;
        dialog.querySelector(`[data-imported="${select.dataset.trip}"]`).textContent =
          `Registration answer: ${trip.imported_values.join(' / ') || 'Not reported'}.`;
      });
      fields.disabled = false;
      status.textContent = 'Only changed trip modes create transportation history. Carpool remarks are optional.';
      updateSave();
      selects[0].focus();
    } catch (err) {
      if (requestGeneration !== generation || !dialog.open) return;
      status.textContent = '';
      reload.hidden = false;
      showError(err.message || 'Unable to load transportation. Please try again.');
    }
  }
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-transportation-edit]');
    if (button) {
      opener = button;
      url = button.dataset.url;
      person.textContent = '';
      contact.textContent = '';
      dialog.querySelectorAll('[data-current], [data-imported]').forEach(element => { element.textContent = ''; });
      dialog.querySelectorAll('details').forEach(element => { element.open = false; });
      dialog.showModal();
      load();
    }
  });
  dialog.querySelectorAll('[data-transportation-close]').forEach(button => {
    button.addEventListener('click', requestClose);
  });
  dialog.addEventListener('cancel', event => { event.preventDefault(); requestClose(); });
  keepEditing.addEventListener('click', () => { discard.hidden = true; (fields.disabled ? reload : selects[0]).focus(); });
  dialog.querySelector('[data-discard-changes]').addEventListener('click', () => { if (!busy) dialog.close(); });
  dialog.addEventListener('close', () => {
    generation++;
    state = null;
    opener?.focus();
  });
  reload.addEventListener('click', () => saved ? refreshPage() : load());
  window.addEventListener('beforeunload', event => {
    if (dialog.open && !saved && (busy || dirty())) { event.preventDefault(); event.returnValue = ''; }
  });
  window.addEventListener('pageshow', () => {
    const filters = document.querySelector('[data-transportation-filters]');
    filters.removeAttribute('aria-busy');
    filters.dispatchEvent(new Event('input'));
  });
  bindFilters();
  selects.forEach(select => select.addEventListener('change', updateSave));
  carpoolRemarks.addEventListener('input', updateSave);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !state || save.disabled || !form.reportValidity()) return;
    const changes = {};
    const revisions = {};
    selects.forEach(select => {
      if (!changed(select)) return;
      const trip = select.dataset.trip;
      changes[trip] = select.value === 'reset' ? null : select.value;
      revisions[trip] = state.trips[trip].revision;
    });
    busy = true;
    discard.hidden = true;
    dialog.setAttribute('aria-busy', 'true');
    fields.disabled = true;
    updateSave();
    error.hidden = true;
    reload.hidden = true;
    status.textContent = 'Saving travel arrangements…';
    try {
      const response = await fetch(url, {
        method: 'POST', headers: {'Content-Type': 'application/json', 'Accept': 'application/json', 'X-CSRFToken': form.elements.csrf_token.value},
        body: JSON.stringify({changes, expected_revisions: revisions, expected_batch_id: state.active_batch_id, reason: reason.value,
          carpool_remarks: carpoolRemarks.value, expected_carpool_remarks: state.carpool_remarks}),
      });
      const data = await responseJSON(response);
      if (!response.ok) {
        if (response.status === 409 || response.status >= 500) state = null;
        throw new Error(data.error || 'Unable to save transportation. Reload the page and try again.');
      }
      saved = true;
      state = null;
      successMessage = data.changed.length || data.remarks_changed ? 'Transportation updated.' : 'No transportation changes were needed.';
      await refreshPage();
    } catch (err) {
      // A network failure may have occurred after the server committed. Require
      // fresh values before another save rather than retrying an uncertain edit.
      state = null;
      status.textContent = '';
      reload.hidden = false;
      showError(err.message || 'Connection lost. Reload current values before trying again.');
    } finally {
      busy = false;
      dialog.removeAttribute('aria-busy');
      fields.disabled = !state;
      updateSave();
    }
  });
})();
