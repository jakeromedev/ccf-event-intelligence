// State/interaction checks without browser or third-party dependencies.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../app/static/transportation.js'), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
const json = (data, status = 200) => ({ok: status < 400, status, headers: {get: () => 'application/json'}, json: async () => data});
const current = () => ({name: 'Test Person', email: 'test@example.com', codes: 'R-1', satellite: 'Main', active_batch_id: 7,
    carpool_remarks: '', plate_number: 'ABC 123',
    trips: {to_mmrc: {mode: 'bus', imported_mode: 'bus', source: 'imported', override_mode: null, imported_values: ['Bus'], revision: 0},
        from_mmrc: {mode: 'carpool', imported_mode: 'bus', source: 'manual', override_mode: 'carpool', imported_values: ['Bus'], revision: 3}}});
function harness() {
    class Element {
        constructor() { this.handlers = {}; this.attrs = {}; this.value = ''; this.hidden = false; this.disabled = false; this.textContent = ''; this.dataset = {}; this.options = [{}]; }
        addEventListener(type, callback) { (this.handlers[type] ||= []).push(callback); }
        fire(type, extra = {}) { const event = {target: this, preventDefault() {this.prevented = true;}, ...extra}; (this.handlers[type] || []).forEach(fn => fn(event)); return event; }
        dispatchEvent(event) { return this.fire(event.type); }
        querySelector(selector) { return this.queries?.[selector] || null; }
        querySelectorAll(selector) { return this.queries?.[selector] || []; }
        setAttribute(key, value) { this.attrs[key] = value; }
        removeAttribute(key) { delete this.attrs[key]; }
        focus() { this.focused = true; }
        closest() { return this.edit ? this : null; }
    }
    const dialog = new Element(), form = new Element(), fields = new Element(), save = new Element(), reload = new Element();
    const error = new Element(), status = new Element(), person = new Element(), contact = new Element(), discard = new Element();
    const keep = new Element(), drop = new Element(), cancel = new Element(), reason = new Element(), csrf = new Element();
    const carpoolRemarks = new Element(), carpoolFields = new Element(), plate = new Element();
    form.queries = {'[data-carpool-fields]': carpoolFields, '[data-carpool-plate]': plate};
    csrf.value = 'csrf-test'; form.elements = {reason, csrf_token: csrf, carpool_remarks: carpoolRemarks}; form.reportValidity = () => true;
    const outbound = new Element(), inbound = new Element(); outbound.dataset.trip = 'to_mmrc'; inbound.dataset.trip = 'from_mmrc';
    const evidence = [new Element(), new Element(), new Element(), new Element()];
    dialog.queries = {'form': form, '[data-transportation-fields]': fields, '[data-transportation-save]': save,
        '[data-transportation-reload]': reload, '[data-transportation-error]': error, '[data-transportation-status]': status,
        '[data-transportation-person]': person, '[data-transportation-contact]': contact, '[data-transportation-discard]': discard,
        '[data-keep-editing]': keep, '[data-discard-changes]': drop, '[data-trip]': [outbound, inbound],
        '[data-transportation-close]': [cancel], '[data-current], [data-imported]': evidence, 'details': [],
        '[data-current="to_mmrc"]': evidence[0], '[data-current="from_mmrc"]': evidence[1],
        '[data-imported="to_mmrc"]': evidence[2], '[data-imported="from_mmrc"]': evidence[3]};
    dialog.showModal = () => { dialog.open = true; }; dialog.close = () => { dialog.open = false; dialog.fire('close'); };
    const filters = new Element(), search = new Element(), clear = new Element(), apply = new Element();
    let submissions = 0; filters.requestSubmit = () => { submissions++; };
    search.value = 'Test'; filters.elements = {q: search}; filters.queries = {'[data-clear-search]': clear, '[type="submit"]': apply};
    const edit = new Element(); edit.edit = true; edit.dataset.url = '/events/1/transportation/2';
    const feedback = new Element(), page = new Element(); let replacements = 0;
    page.replaceWith = () => { replacements++; };
    const document = new Element();
    document.queries = {'[data-transportation-dialog]': dialog, '[data-transportation-filters]': filters, '[data-transportation-edit]': [edit],
        '[data-transportation-page]': page, '[data-transportation-feedback]': feedback};
    document.importNode = item => item;
    const window = new Element(); window.location = {href: 'http://localhost/events/1/transportation?q=Test&source=manual&page=2'};
    const requests = [], queue = [];
    const fetch = async (url, options) => { requests.push({url, options}); if (!queue.length) throw Error('Unqueued fetch'); return await queue.shift()(); };
    class FormData { constructor() { return [['q', search.value], ['direction', 'all'], ['source', 'manual'], ['per_page', '25']]; } }
    class DOMParser { parseFromString() { return {querySelector: () => page}; } }
    class Event { constructor(type) { this.type = type; } }
    vm.runInNewContext(source, {document, window, fetch, FormData, DOMParser, URLSearchParams, Event, setTimeout, clearTimeout});
    return {dialog, form, fields, save, reload, error, status, person, contact, discard, keep, drop, cancel, reason,
        outbound, inbound, carpoolRemarks, carpoolFields, plate, filters, search, clear, apply, edit, feedback, document, window, requests, queue,
        replacements: () => replacements,
        submissions: () => submissions,
        async open() { queue.push(() => json(current())); document.fire('click', {target: edit}); await tick(); },
        select(element, value) { element.value = value; element.fire('change'); }};
}
(async () => {
    const h = harness();
    assert.equal(h.clear.hidden, false);
    h.clear.fire('click');
    assert.equal(h.search.value, ''); assert.equal(h.clear.hidden, true); assert.equal(h.submissions(), 1);
    assert.equal(h.requests.length, 0, 'Typing/clearing never fetches per keystroke');
    await h.open();
    assert.match(h.contact.textContent, /test@example.com.*Main/);
    assert.equal(h.save.disabled, true);
    h.select(h.outbound, 'bus'); assert.equal(h.save.disabled, true, 'Same effective value does not save');
    h.select(h.outbound, 'reset'); assert.equal(h.save.disabled, true, 'Reset imported value is a no-op');
    h.select(h.outbound, 'public_transportation');
    h.cancel.fire('click');
    assert.equal(h.dialog.open, true); assert.equal(h.discard.hidden, false);
    h.keep.fire('click'); assert.equal(h.outbound.value, 'public_transportation');
    h.dialog.fire('cancel'); assert.equal(h.discard.hidden, false);
    h.drop.fire('click'); assert.equal(h.dialog.open, false);
    assert.equal(h.requests.length, 1, 'Cancel never writes');

    await h.open();
    h.select(h.outbound, 'public_transportation'); h.select(h.inbound, 'reset'); h.reason.value = 'Travel change';
    let completePost;
    h.queue.push(() => new Promise(resolve => { completePost = resolve; }));
    h.queue.push(() => ({ok: true, text: async () => '<section>updated</section>'}));
    h.form.fire('submit'); h.form.fire('submit');
    assert.equal(h.requests.filter(r => r.options.method === 'POST').length, 1, 'Duplicate saves blocked');
    assert.equal(h.cancel.disabled, true);
    h.dialog.fire('cancel'); assert.equal(h.dialog.open, true);
    const post = h.requests.find(r => r.options.method === 'POST');
    assert.deepEqual(JSON.parse(post.options.body), {changes: {to_mmrc: 'public_transportation', from_mmrc: null}, expected_revisions: {to_mmrc: 0, from_mmrc: 3}, expected_batch_id: 7, reason: 'Travel change', carpool_remarks: '', expected_carpool_remarks: ''});
    assert.equal(post.options.headers['X-CSRFToken'], 'csrf-test');
    completePost(json({changed: ['to_mmrc', 'from_mmrc']})); await tick(); await tick();
    assert.equal(h.replacements(), 1); assert.equal(h.dialog.open, false);
    assert.equal(h.requests.at(-1).url, h.window.location.href, 'Refresh keeps filters and page');
    assert.equal(h.feedback.textContent, 'Transportation updated.');

    const uncertain = harness(); await uncertain.open(); uncertain.select(uncertain.outbound, 'other');
    uncertain.queue.push(() => { throw Error('Connection lost'); });
    uncertain.form.fire('submit'); await tick();
    assert.equal(uncertain.save.disabled, true); assert.equal(uncertain.reload.hidden, false);
    uncertain.form.fire('submit'); assert.equal(uncertain.requests.length, 2, 'Uncertain saves are not replayed');
    uncertain.queue.push(() => json(current())); uncertain.reload.fire('click'); await tick();
    assert.equal(uncertain.fields.disabled, false); assert.equal(uncertain.outbound.value, 'keep');

    const refreshFailure = harness(); await refreshFailure.open(); refreshFailure.select(refreshFailure.inbound, 'bus');
    refreshFailure.queue.push(() => json({changed: ['from_mmrc']}));
    refreshFailure.queue.push(() => { throw Error('Refresh unavailable'); });
    refreshFailure.form.fire('submit'); await tick(); await tick();
    assert.match(refreshFailure.error.textContent, /Your changes are saved/);
    assert.equal(refreshFailure.reload.textContent, 'Refresh table');
    assert.equal(refreshFailure.save.disabled, true);
    refreshFailure.queue.push(() => ({ok: true, text: async () => '<section>updated</section>'}));
    refreshFailure.reload.fire('click'); await tick();
    assert.equal(refreshFailure.dialog.open, false);
    assert.equal(refreshFailure.requests.filter(r => r.options.method === 'POST').length, 1, 'Refresh retry never saves twice');

    const stale = harness(); let completeLoad;
    stale.queue.push(() => new Promise(resolve => { completeLoad = resolve; }));
    stale.document.fire('click', {target: stale.edit}); stale.cancel.fire('click');
    completeLoad(json(current())); await tick();
    assert.equal(stale.person.textContent, '', 'Closed editor ignores late responses');
    const remarks = harness(); await remarks.open();
    assert.equal(remarks.carpoolFields.hidden, false, 'Carpool details show for a carpool trip');
    assert.match(remarks.plate.textContent, /ABC 123/);
    remarks.carpoolRemarks.value = 'Driver: Ana'; remarks.carpoolRemarks.fire('input');
    assert.equal(remarks.save.disabled, false, 'Remarks-only changes can be saved');
    remarks.queue.push(() => json({changed: [], remarks_changed: true}));
    remarks.queue.push(() => ({ok: true, text: async () => '<section>updated</section>'}));
    remarks.form.fire('submit'); await tick(); await tick();
    const remarksPost = JSON.parse(remarks.requests.find(r => r.options.method === 'POST').options.body);
    assert.deepEqual(remarksPost.changes, {});
    assert.equal(remarksPost.carpool_remarks, 'Driver: Ana');
    assert.equal(remarksPost.expected_carpool_remarks, '');
    assert.equal(remarks.feedback.textContent, 'Transportation updated.');
    console.log('PASS: filters, no-op prevention, unsaved changes, both trips/reset, CSRF, duplicate save prevention, preserved URL, refresh retry, uncertain save recovery and stale response');
})().catch(error => { console.error(error); process.exitCode = 1; });
