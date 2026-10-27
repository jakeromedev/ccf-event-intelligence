// Dependency-free state tests; visual layout still requires browser review.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync(require('node:path').join(__dirname, '../app/static/shell.js'), 'utf8');
function harness(width = 1400, stored = null, denied = false, siblings = false) {
    let doc;
    class Element {
        constructor(attrs = {}) { this.attrs = attrs; this.handlers = {}; this.hidden = false; this.style = {}; this.dataset = {}; this.classes = new Set(); this.offsetHeight = 250; this.children = []; }
        classList = {toggle: (name, value) => value ? this.classes.add(name) : this.classes.delete(name), contains: name => this.classes.has(name)};
        setAttribute(name, value) { this.attrs[name] = value; }
        getAttribute(name) { return this.attrs[name]; }
        hasAttribute(name) { return name in this.attrs; }
        removeAttribute(name) { delete this.attrs[name]; }
        addEventListener(type, fn) { (this.handlers[type] ||= []).push(fn); }
        fire(type, extra = {}) { const e = {target: this, preventDefault() {this.prevented = true;}, ...extra}; (this.handlers[type] || []).forEach(fn => fn(e)); return e; }
        focus() { doc.activeElement = this; this.fire('focus'); doc.fire('focusin', {target: this}); }
        closest(selector) { return selector === '[data-nav-root]' ? this.root || null : null; }
        getClientRects() { return this.hidden ? [] : [{}]; }
        getBoundingClientRect() { return {top: 300, right: 76}; }
        querySelector(selector) { return this.queries?.[selector] || null; }
        querySelectorAll(selector) { return this.queries?.[selector] || []; }
    }
    const sidebar = new Element(), main = new Element(), opener = new Element(), collapse = new Element(), close = new Element();
    const backdrop = new Element(), tooltip = new Element(), navigation = new Element(), first = new Element(), last = new Element();
    const root = new Element({'data-nav-root': ''}), nested = new Element();
    const rootButton = new Element({'aria-controls': 'root-panel', 'data-nav-group-toggle': ''});
    const nestedButton = new Element({'aria-controls': 'nested-panel', 'data-nav-group-toggle': ''});
    const rootPanel = new Element(), nestedPanel = new Element();
    [root, nested, rootButton, nestedButton].forEach(item => { item.root = root; });
    if (siblings) { nested.attrs['data-nav-root'] = ''; nested.root = nested; nestedButton.root = nested; }
    const account = new Element(), accountToggle = new Element();
    account.queries = {'summary': accountToggle};
    account.contains = item => item === accountToggle;
    root.queries = {':scope > [data-nav-group-toggle]': rootButton, '[aria-current="page"]': last};
    nested.queries = {':scope > [data-nav-group-toggle]': nestedButton, '[aria-current="page"]': last};
    sidebar.queries = {'[data-sidebar-collapse]': collapse, '[data-sidebar-close]': close, '[data-nav-group]': [root, nested], 'a': [first, last], 'a, button, summary': [first, close, last], '[data-tooltip]': [rootButton], '.workspace-navigation': navigation};
    sidebar.contains = item => [collapse, close, first, last, rootButton, nestedButton].includes(item);
    sidebar.queries['[data-account-menu]'] = account;
    doc = new Element(); doc.body = new Element();
    doc.queries = {'#application-sidebar': sidebar, '.app-main': main, '[data-sidebar-toggle]': opener, '[data-sidebar-backdrop]': backdrop, '#workspace-tooltip': tooltip};
    doc.getElementById = id => id === 'root-panel' ? rootPanel : nestedPanel;
    const mobile = new Element(), tablet = new Element();
    mobile.matches = width <= 780; tablet.matches = width <= 1100;
    const win = new Element(); win.innerHeight = 700; win.matchMedia = query => query.includes('780') ? mobile : tablet;
    const storage = {getItem() { if (denied) throw Error('blocked'); return stored; }, setItem(_key, value) { if (denied) throw Error('blocked'); stored = value; }};
    vm.runInNewContext(source, {document: doc, window: win, localStorage: storage});
    return {doc, sidebar, main, opener, collapse, close, backdrop, rootButton, nestedButton, rootPanel, nestedPanel, mobile, tablet, first, last, account, accountToggle, stored: () => stored};
}
{
    const h = harness();
    assert.equal(h.rootPanel.hidden, false, 'Current destination reveals both ancestors');
    assert.equal(h.nestedPanel.hidden, false);
    h.nestedButton.fire('click');
    assert.equal(h.nestedPanel.hidden, true);
    assert.equal(h.rootPanel.hidden, false, 'Nested disclosure is independent');
    h.collapse.fire('click');
    assert.equal(h.stored(), 'collapsed');
    assert.equal(h.rootPanel.hidden, true);
    h.rootButton.fire('click');
    assert.equal(h.rootPanel.hidden, false, 'Compact group opens a flyout without expanding sidebar');
    assert.equal(h.doc.body.classList.contains('sidebar-collapsed'), true);
    h.doc.fire('keydown', {key: 'Escape'});
    assert.equal(h.rootPanel.hidden, true);
    assert.equal(h.doc.activeElement, h.rootButton);
    h.collapse.fire('click');
    assert.equal(h.stored(), 'expanded');
    assert.equal(h.nestedPanel.hidden, false, 'Current branch is revealed on expansion');
}
{
    const h = harness(390, 'collapsed');
    assert.equal(h.sidebar.inert, true);
    h.opener.fire('click');
    assert.equal(h.main.inert, true);
    assert.equal(h.sidebar.inert, false);
    assert.equal(h.sidebar.getAttribute('aria-modal'), 'true');
    assert.equal(h.doc.activeElement, h.close);
    h.last.focus();
    assert.equal(h.doc.fire('keydown', {key: 'Tab'}).prevented, true);
    assert.equal(h.doc.activeElement, h.first);
    h.doc.fire('keydown', {key: 'Tab', shiftKey: true});
    assert.equal(h.doc.activeElement, h.last);
    h.doc.fire('keydown', {key: 'Escape'});
    assert.equal(h.main.inert, false);
    assert.equal(h.sidebar.inert, true);
    assert.equal(h.doc.activeElement, h.opener);
    h.opener.fire('click'); h.backdrop.fire('click');
    assert.equal(h.backdrop.hidden, true);
    h.opener.fire('click'); h.first.fire('click');
    assert.equal(h.main.inert, false);
    h.mobile.matches = false; h.tablet.matches = false; h.mobile.fire('change');
    assert.equal(h.sidebar.inert, false);
    assert.equal(h.doc.body.classList.contains('sidebar-collapsed'), true);
}
assert.equal(harness(900).doc.body.classList.contains('sidebar-collapsed'), true);
assert.equal(harness(900, 'expanded').doc.body.classList.contains('sidebar-collapsed'), false);
assert.doesNotThrow(() => harness(1400, null, true).collapse.fire('click'));
{
    const h = harness(1400, 'collapsed', false, true);
    h.rootButton.fire('click');
    assert.equal(h.rootPanel.hidden, false);
    h.nestedButton.fire('click');
    assert.equal(h.rootPanel.hidden, true, 'Sibling flyout closes when another opens');
    assert.equal(h.nestedPanel.hidden, false);
    h.doc.fire('keydown', {key: 'Escape'});
    assert.equal(h.doc.activeElement, h.nestedButton);
    h.account.open = true;
    h.doc.fire('keydown', {key: 'Escape'});
    assert.equal(h.account.open, false);
    assert.equal(h.doc.activeElement, h.accountToggle);
    h.account.open = true;
    h.doc.fire('click', {target: h.main});
    assert.equal(h.account.open, false);
}
console.log('PASS: disclosures, compact flyout, preference, mobile focus trap, Escape, backdrop, navigation and breakpoint changes');
