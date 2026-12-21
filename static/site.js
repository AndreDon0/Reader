const search = document.querySelector("#search");
const preview = document.querySelector("#search-preview");
const partial = {headers: {"HX-Request": "true"}};

document.addEventListener("click", event => {
    for (const popup of document.querySelectorAll("details[data-status][open], details[data-popup][open]")) {
        if (!popup.contains(event.target)) popup.open = false;
    }
    preview.hidden = !preview.parentElement.contains(event.target);
});
document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const popup = document.activeElement.closest("details[data-status][open], details[data-popup][open]");
    if (popup) {
        popup.open = false;
        popup.querySelector("summary").focus();
    }
    if (event.target === search && !preview.hidden && preview.childElementCount) event.preventDefault();
    preview.hidden = true;
});

let searchTimer, pendingSearch;
search.addEventListener("input", () => {
    clearTimeout(searchTimer);
    pendingSearch?.abort();
    preview.replaceChildren();
    preview.hidden = false;
    if (!search.value.trim()) return;
    pendingSearch = new AbortController();
    const {signal} = pendingSearch;
    searchTimer = setTimeout(async () => {
        try {
            const response = await fetch("/search?" + new URLSearchParams({q: search.value}), {...partial, signal});
            if (!response.ok) return;
            const html = await response.text();
            if (!signal.aborted) preview.innerHTML = html;
        } catch { /* The full search form still works without a preview. */ }
    }, 250);
});

// Slow upstreams must leave browser connections free for search and navigation.
// The typeset jacket stays visible until the cover has loaded.
const queuedCovers = new Set();
let activeCovers = 0;
const covers = new IntersectionObserver(entries => {
    for (const {target, isIntersecting} of entries) {
        if (isIntersecting) queuedCovers.add(target);
        else queuedCovers.delete(target);
    }
    loadCovers();
}, {rootMargin: "240px 0px"});
function loadCovers() {
    for (const img of queuedCovers) {
        if (activeCovers >= 4) break;
        queuedCovers.delete(img);
        covers.unobserve(img);
        if (!img.isConnected || !img.dataset.cover) continue;
        activeCovers++;
        img.onload = img.onerror = event => {
            if (event.type === "load") img.classList.remove("opacity-0");
            else img.remove();
            activeCovers--;
            loadCovers();
        };
        img.src = img.dataset.cover;
        delete img.dataset.cover;
    }
}

// A real link keeps paging usable if a fetch fails or JavaScript is disabled.
const more = new IntersectionObserver(entries => {
    for (const entry of entries) if (entry.isIntersecting) loadPage(entry.target);
});
function watchNextPage() {
    document.querySelectorAll("img[data-cover]").forEach(img => covers.observe(img));
    const link = document.querySelector("[data-next-page]");
    if (!link) return;
    link.addEventListener("click", event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        loadPage(link);
    });
    more.observe(link);
}
async function loadPage(link) {
    if (link.ariaBusy === "true") return;
    more.unobserve(link);
    link.ariaBusy = "true";
    link.textContent = "Loading chapters…";
    try {
        const response = await fetch(link.href, partial);
        if (!response.ok) throw new Error();
        link.parentElement.outerHTML = await response.text();
        watchNextPage();
    } catch {
        link.ariaBusy = "false";
        link.textContent = "Try loading more chapters";
    }
}
watchNextPage();
