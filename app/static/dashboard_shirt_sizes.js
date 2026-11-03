document.querySelectorAll("[data-shirt-toggle], [data-transport-toggle]").forEach((form) => {
    const transport = form.hasAttribute("data-transport-toggle");
    const prefix = transport ? "transport" : "shirt";
    const parameter = transport ? "include_transport_volunteers" : "include_volunteers";
    const section = form.closest("section");
    const checkbox = form.querySelector('input[type="checkbox"]');
    const results = section.querySelector(`[data-${prefix}-results]`);
    const total = section.querySelector(`[data-${prefix}-total]`);
    const status = section.querySelector(`[data-${prefix}-status]`);
    const bars = () => Array.from(results.querySelectorAll(
        transport ? '.dashboard-transport-mode [role="progressbar"] i' : '.dashboard-shirt-bar i'
    ));
    const barKey = (bar) => transport ? bar.parentElement.getAttribute("aria-label") :
        bar.closest(".dashboard-shirt-card").querySelector("strong").textContent;
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let controller;
    let displayedValue = checkbox.checked;
    form.querySelector("button").hidden = true;

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        controller?.abort();
        const pending = new AbortController();
        controller = pending;
        const selected = checkbox.checked;
        const url = new URL(window.location.href);
        url.searchParams.set(parameter, selected ? "1" : "0");
        results.setAttribute("aria-busy", "true");
        status.hidden = true;
        try {
            const response = await fetch(url, {
                signal: pending.signal,
                credentials: "same-origin",
                cache: "no-store",
            });
            if (!response.ok) throw new Error("Request failed");
            const page = new DOMParser().parseFromString(await response.text(), "text/html");
            if (pending.signal.aborted) return;
            const updated = page.getElementById(section.id);
            const nextResults = updated?.querySelector(`[data-${prefix}-results]`);
            const nextTotal = updated?.querySelector(`[data-${prefix}-total]`);
            if (!nextResults || !nextTotal) throw new Error("Dashboard unavailable");

            const widths = new Map(bars().map((bar) => [barKey(bar), bar.style.width]));
            results.replaceChildren(...nextResults.childNodes);
            total.textContent = nextTotal.textContent;
            if (!reducedMotion.matches) {
                results.animate([{ opacity: 0.4 }, { opacity: 1 }], { duration: 240, easing: "ease-out" });
                bars().forEach((bar) => {
                    const previous = widths.get(barKey(bar)) || "0%";
                    bar.animate([{ width: previous }, { width: bar.style.width }], {
                        duration: 360, easing: "ease-out",
                    });
                });
            }
            displayedValue = selected;
            const currentUrl = new URL(window.location.href);
            currentUrl.searchParams.set(parameter, selected ? "1" : "0");
            window.history.replaceState(window.history.state, "", currentUrl);
        } catch (error) {
            if (pending.signal.aborted) return;
            checkbox.checked = displayedValue;
            status.textContent = `Could not update ${transport ? "transportation" : "shirt sizes"}. Please try the toggle again.`;
            status.hidden = false;
        } finally {
            if (controller === pending) results.removeAttribute("aria-busy");
        }
    });
    checkbox.addEventListener("change", () => form.requestSubmit());
});
