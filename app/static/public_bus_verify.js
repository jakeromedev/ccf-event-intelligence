(() => {
    const root = document.getElementById('bus-verification');
    const people = JSON.parse(document.getElementById('bus-people').textContent);
    const roster = JSON.parse(document.getElementById('bus-roster-summary').textContent);
    const card = document.getElementById('bus-swipe-card');
    const stage = document.getElementById('bus-review-stage');
    const complete = document.getElementById('bus-complete');
    const finishing = document.getElementById('bus-finishing');
    const error = document.getElementById('bus-save-error');
    const status = document.getElementById('bus-save-status');
    const previous = document.getElementById('bus-previous');
    const buttons = [...document.querySelectorAll('[data-decision]')];
    const yesStamp = card.querySelector('.bus-stamp-right');
    const noStamp = card.querySelector('.bus-stamp-left');
    const labels = {pending: 'Pending', verified: 'Verified', not_verified: 'Not verified'};
    const saved = new Set();
    let index = 0;
    let busy = false;
    let halted = false;
    let drag = null;
    let cardMotion = null;
    let dragFrame = 0;
    let departing = false;
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

    function showRosterCounts() {
        document.getElementById('bus-roster-counts').textContent =
            `${roster.counts.verified} verified · ${roster.counts.not_verified} not verified · ${roster.counts.pending} pending`;
    }

    function controls() {
        buttons.forEach(button => { button.disabled = busy || halted; });
        previous.disabled = busy || halted || index === 0;
        card.setAttribute('aria-busy', String(busy));
    }

    function resetDrag() {
        cancelAnimationFrame(dragFrame);
        dragFrame = 0;
        drag = null;
        card.style.removeProperty('transform');
        card.style.removeProperty('opacity');
        yesStamp.style.removeProperty('opacity');
        noStamp.style.removeProperty('opacity');
        card.classList.remove('is-dragging');
    }

    function paintDrag() {
        dragFrame = 0;
        if (!drag?.active) return;
        const {dx, dy, origin} = drag;
        const tilt = Math.max(-12, Math.min(12, dx / 28));
        drag.transform = `translate3d(${dx}px, ${dy * .08}px, 0) ${origin} rotate(${tilt}deg)`;
        card.style.transform = drag.transform;
        card.style.opacity = '1';
        yesStamp.style.opacity = String(Math.max(0, Math.min(1, dx / 90)));
        noStamp.style.opacity = String(Math.max(0, Math.min(1, -dx / 90)));
    }

    function returnCard() {
        const from = getComputedStyle(card).transform;
        const opacity = getComputedStyle(card).opacity;
        cardMotion?.cancel();
        resetDrag();
        if (!reducedMotion.matches) {
            cardMotion = card.animate([
                {transform: from, opacity}, {transform: 'none', opacity: 1},
            ], {duration: 180, easing: 'cubic-bezier(.2,.8,.2,1)'});
        }
    }

    function copyOutgoingFace() {
        const ghost = card.cloneNode(true);
        ghost.removeAttribute('id');
        ghost.removeAttribute('aria-describedby');
        ghost.setAttribute('aria-hidden', 'true');
        ghost.tabIndex = -1;
        ghost.querySelectorAll('[id]').forEach(element => element.removeAttribute('id'));
        ghost.classList.remove('is-dragging');
        ghost.classList.add('bus-card-ghost');
        return ghost;
    }

    function leaveCard(decision, gesture) {
        // The next face appears underneath immediately. Touch releases use
        // geometry and a face prepared on pointerdown, without layout reads.
        const from = gesture?.transform || getComputedStyle(card).transform;
        const width = gesture?.width || card.offsetWidth;
        const height = gesture?.height || card.offsetHeight;
        const ghost = gesture?.ghost || copyOutgoingFace();
        Object.assign(ghost.style, {transform: from, opacity: '1', width: `${width}px`, height: `${height}px`});
        ghost.querySelector(decision === 'verified' ? '.bus-stamp-right' : '.bus-stamp-left').style.opacity = '1';
        cardMotion?.cancel();
        resetDrag();
        const direction = decision === 'verified' ? 1 : -1;
        if (reducedMotion.matches) return Promise.resolve();
        card.parentElement.append(ghost);
        const distance = Math.max(width + 120, Math.abs(gesture?.dx || 0) + 180);
        const duration = gesture
            ? Math.max(100, Math.min(180, (distance - Math.abs(gesture.dx)) / Math.max(Math.abs(gesture.velocity), 1.5)))
            : 220;
        const startTime = document.timeline.currentTime;
        const motion = ghost.animate([
            {transform: from, opacity: 1},
            {transform: `translate3d(${direction * distance}px, 0, 0) rotate(${direction * 18}deg)`, opacity: 0},
        ], {duration, easing: gesture ? 'linear' : 'cubic-bezier(.25,.65,.3,1)', fill: 'forwards'});
        // A newly inserted overlay otherwise waits for an animation-ready
        // frame, briefly holding the release position before it starts moving.
        if (startTime !== null) motion.startTime = startTime;
        return motion.finished.catch(() => {}).finally(() => ghost.remove());
    }

    function render({enter = false} = {}) {
        cardMotion?.cancel();
        cardMotion = null;
        resetDrag();
        document.getElementById('bus-review-progress').value = index;
        document.getElementById('bus-saved-count').textContent = `${saved.size} decisions saved`;
        const finished = index >= people.length;
        card.style.visibility = finished ? 'hidden' : '';
        stage.hidden = finished && !departing;
        complete.hidden = !finished || busy || departing;
        finishing.hidden = !finished || !busy || departing;
        if (finished) {
            if (busy || departing) return;
            document.getElementById('bus-complete-summary').textContent =
                `${roster.counts.verified} verified · ${roster.counts.not_verified} not verified`;
            complete.querySelector('a').focus({preventScroll: true});
            return;
        }
        const person = people[index];
        document.getElementById('bus-card-position').textContent = `Participant ${index + 1} of ${people.length}`;
        document.getElementById('bus-person-name').textContent = person.name;
        const words = person.name.trim().split(/\s+/);
        document.getElementById('bus-initials').textContent = (Array.from(words[0])[0] + (words.length > 1 ? Array.from(words[words.length - 1])[0] : '')).toLocaleUpperCase();
        const badge = document.getElementById('bus-current-status');
        badge.textContent = `Current status: ${labels[person.status]}`;
        badge.className = `bus-badge ${person.status}`;
        controls();
        if (enter && !reducedMotion.matches) {
            cardMotion = card.animate([
                {transform: 'translate3d(0, 8px, 0) scale(.97)', opacity: 1},
                {transform: 'translate3d(0, 0, 0) scale(1)', opacity: 1},
            ], {duration: 180, easing: 'cubic-bezier(.2,.8,.2,1)'});
        }
        card.focus({preventScroll: true});
    }

    async function decide(decision, gesture = null) {
        if (busy || halted || index >= people.length) return;
        busy = true;
        controls();
        error.hidden = true;
        status.textContent = 'Saving decision…';
        const departingIndex = index;
        const person = people[index];
        // Reveal the next face as soon as the outgoing overlay starts moving.
        // Keep controls locked until confirmation; restore failed decisions.
        departing = true;
        const departure = leaveCard(decision, gesture).then(() => {
            departing = false;
            if (index >= people.length) render();
        });
        index = departingIndex + 1;
        render({enter: true});
        try {
            const response = await fetch(person.save_url, {
                method: 'POST', credentials: 'same-origin', keepalive: true,
                headers: {'Content-Type': 'application/json', 'Accept': 'application/json',
                    'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content},
                body: JSON.stringify({status: decision, revision: person.revision, bus: root.dataset.bus, date: root.dataset.date}),
            });
            const data = response.headers.get('content-type')?.includes('application/json') ? await response.json() : {};
            if (!response.ok) {
                halted = [400, 401, 403, 404, 409].includes(response.status);
                document.getElementById('bus-unlock').hidden = response.status !== 401;
                document.getElementById('bus-reload').hidden = !halted || response.status === 401;
                throw new Error(data.error || 'The decision could not be saved. Reload the participant list and try again.');
            }
            if (person.status !== data.status) {
                roster.counts[person.status] -= 1;
                roster.counts[data.status] += 1;
            }
            person.status = data.status;
            person.revision = data.revision;
            saved.add(person.id);
            showRosterCounts();
            status.textContent = `${person.name}: ${labels[data.status]} saved.`;
            await departure;
            busy = false;
            document.getElementById('bus-saved-count').textContent = `${saved.size} decisions saved`;
            if (index >= people.length) render();
            else controls();
        } catch (failure) {
            await departure;
            if (failure instanceof TypeError) {
                halted = true;
                document.getElementById('bus-reload').hidden = false;
            }
            error.querySelector('p').textContent = failure instanceof TypeError
                ? 'Connection interrupted. Reload the participant list to confirm whether the decision was saved.'
                : failure.message;
            error.hidden = false;
            status.textContent = '';
            busy = false;
            index = departingIndex;
            render({enter: true});
        }
    }

    buttons.forEach(button => button.addEventListener('click', () => decide(button.dataset.decision)));
    previous.addEventListener('click', () => {
        if (!busy && !halted && index > 0) {
            index -= 1;
            status.textContent = 'Previous participant. Choose a decision to keep or change it.';
            render({enter: true});
        }
    });
    card.addEventListener('keydown', event => {
        if (event.altKey || event.ctrlKey || event.metaKey || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
        event.preventDefault();
        decide(event.key === 'ArrowRight' ? 'verified' : 'not_verified');
    });
    card.addEventListener('pointerdown', event => {
        if (busy || halted || !event.isPrimary || event.button !== 0) return;
        // An entrance animation otherwise overrides inline drag transforms.
        // Freeze its current position so the card follows the first movement.
        const style = getComputedStyle(card);
        const origin = style.transform === 'none' ? 'translate3d(0, 0, 0)' : style.transform;
        const opacity = style.opacity;
        cardMotion?.cancel();
        cardMotion = null;
        resetDrag();
        card.classList.add('is-dragging');
        card.style.transform = origin;
        card.style.opacity = opacity;
        drag = {pointerId: event.pointerId, x: event.clientX, y: event.clientY,
            dx: 0, dy: 0, velocity: 0, lastX: event.clientX, lastTime: event.timeStamp,
            origin, width: card.offsetWidth, height: card.offsetHeight,
            ghost: copyOutgoingFace(), active: false};
        card.setPointerCapture(event.pointerId);
    });
    card.addEventListener('pointermove', event => {
        if (!drag || event.pointerId !== drag.pointerId || busy || halted) return;
        const samples = event.getCoalescedEvents?.();
        const sample = samples?.length ? samples[samples.length - 1] : event;
        const dx = sample.clientX - drag.x;
        const dy = sample.clientY - drag.y;
        if (!drag.active) {
            if (Math.abs(dy) > 8 && Math.abs(dy) > Math.abs(dx)) { returnCard(); return; }
            if (Math.abs(dx) < 4 || Math.abs(dx) < Math.abs(dy) * 1.2) return;
            drag.active = true;
        }
        const elapsed = sample.timeStamp - drag.lastTime;
        if (elapsed > 0) drag.velocity = .65 * ((sample.clientX - drag.lastX) / elapsed) + .35 * drag.velocity;
        drag.lastX = sample.clientX;
        drag.lastTime = sample.timeStamp;
        drag.dx = dx;
        drag.dy = dy;
        if (!dragFrame) dragFrame = requestAnimationFrame(paintDrag);
    });
    card.addEventListener('pointerup', event => {
        if (!drag || event.pointerId !== drag.pointerId) return;
        drag.dx = event.clientX - drag.x;
        drag.dy = event.clientY - drag.y;
        const {dx, active, width} = drag;
        const velocity = event.timeStamp - drag.lastTime < 100 ? drag.velocity : 0;
        const flick = Math.abs(dx) >= 40 && Math.abs(velocity) >= .45 && Math.sign(velocity) === Math.sign(dx);
        if (active && (Math.abs(dx) >= Math.min(96, width * .23) || flick)) {
            cancelAnimationFrame(dragFrame);
            paintDrag();
            const gesture = {dx, velocity, transform: drag.transform, width: drag.width,
                height: drag.height, ghost: drag.ghost};
            decide(dx > 0 ? 'verified' : 'not_verified', gesture);
        } else returnCard();
    });
    card.addEventListener('pointercancel', () => { if (drag) returnCard(); });
    card.addEventListener('lostpointercapture', event => {
        // Touch starts with implicit capture on the nested name/avatar. Its
        // release bubbles here when capture transfers to the whole card.
        if (event.target === card && drag) returnCard();
    });
    showRosterCounts();
    render();
})();
