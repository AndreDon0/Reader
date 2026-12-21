import {restore, store} from "./preferences.js";
import {initStudy} from "./study.js";

const $ = selector => document.querySelector(selector);
const config = JSON.parse($("#chapter-data").textContent);
const article = $("#chapter-content");
const pages = [...article.querySelectorAll("figure")];
const blocks = [...article.querySelectorAll("[data-block]")];
const live = $("[data-live-pages]");
const items = live?.children ?? (pages.length ? pages : blocks);
const locationButton = $("#location");
const topBar = $(".reading-bar");
const readingLine = () => Math.min(topBar.offsetHeight + 16, innerHeight * 0.25);
const key = "reader:positions:" + (config.account || "guest") + ":" + location.pathname;
const positions = history.state?.positionKey === key ? history.state.positions : restore(key, {});
for (const [mode, data] of Object.entries(config.positions)) {
    if (!positions[mode] || data.stamp > positions[mode].stamp) positions[mode] = data;
}
let currentMode = "original";
const recent = Object.values(positions).sort((a, b) => b.stamp - a.stamp)[0];
const pendingMode = history.state?.account === config.account && history.state?.pendingMode;
const initial = positions[pendingMode] ?? positions.original ?? recent;
let previewTotal = 0, previewPlace = live && initial;
let lastY = 0, saveTimer, frame, moved = false;
// Let the browser recover an immediate reload if no anchor has been saved yet.
history.scrollRestoration = initial || config.position || live ? "manual" : "auto";

function showBars(show) {
    document.body.classList.toggle("bars-hidden", !show);
}

// Anchor the viewport to a paragraph or page. The ratio also survives a
// different font size, wider display or translation changing the line count.
function measure() {
    const nodes = items;
    const total = document.documentElement.scrollHeight - innerHeight;
    const stopped_at = total <= 0 ? 0 : Math.max(0, Math.min(1, scrollY / total));
    const line = readingLine();
    if (!nodes.length || !stopped_at || nodes[0].getBoundingClientRect().top > line) {
        return {stopped_at, fraction: 0};
    }
    let low = 0, high = nodes.length;
    while (low + 1 < high) {
        const mid = Math.floor((low + high) / 2);
        if (nodes[mid].getBoundingClientRect().top <= line) low = mid;
        else high = mid;
    }
    const rect = nodes[low].getBoundingClientRect();
    const bottom = nodes[low + 1]?.getBoundingClientRect().top ?? rect.bottom;
    return {stopped_at, anchor: low, fraction: Math.min(1, (line - rect.top) / Math.max(1, bottom - rect.top))};
}

function targetY(place) {
    const ratio = place?.stopped_at ?? config.position;
    const node = items[place?.anchor];
    if (node && ratio < 1) {
        const rect = node.getBoundingClientRect();
        const bottom = items[place.anchor + 1]?.getBoundingClientRect().top ?? rect.bottom;
        const top = scrollY + rect.top - readingLine();
        // A fractional page boundary can round down to the previous page.
        return place.fraction === 0 ? Math.ceil(top) : top + place.fraction * (bottom - rect.top);
    }
    return (document.documentElement.scrollHeight - innerHeight) * ratio;
}

function move(place) {
    window.scrollTo(0, targetY(place));
    lastY = scrollY;
    if (lastY === 0) showBars(true);
    updateIndicator();
}

function keepPlace(change) {
    const place = measure();
    change();
    move(place);
}

function save(leaving = false) {
    clearTimeout(saveTimer);
    if (!items.length || !moved) return;
    moved = false;
    const data = {...measure(), stamp: Date.now()};
    if (live) {
        // The bottom of a preview is rarely the end of the chapter.
        const ratio = previewTotal ? ((data.anchor ?? 0) + data.fraction) / previewTotal : data.stopped_at;
        data.stopped_at = Math.min(0.999, ratio);
        data.preview = true;
    }
    positions[currentMode] = data;
    remember();
    if (config.account && !live) syncPosition(currentMode, data, leaving);
}

function remember() {
    if (store(key, positions)) return;
    // History entries survive a reload even when browser storage is blocked.
    history.replaceState({...history.state, positionKey: key, positions}, "");
}

function syncPosition(mode, data, leaving = false) {
    const url = location.pathname + "/progress";
    const body = new URLSearchParams({...data, mode, account: config.account});
    if (leaving && navigator.sendBeacon?.(url, body)) return;
    fetch(url, {method: "POST", body, keepalive: true}).catch(() => {});
}

function switchMode(mode, render) {
    save();
    const previous = measure();
    currentMode = mode;
    render();
    move(positions[mode] ?? previous);
}

function updateIndicator() {
    frame = null;
    const {stopped_at, anchor = 0} = measure();
    $("#reading-progress").style.transform = "scaleX(" + stopped_at + ")";
    const total = previewTotal || pages.length;
    const page = !live && stopped_at === 1 ? total : anchor + 1;
    const progress = total ? page + " / " + total : Math.round(stopped_at * 100) + "%";
    locationButton.querySelector("span").textContent = progress;
    locationButton.setAttribute("aria-label", "Reading progress " + progress + (live ? "" : ". Jump within chapter"));
}

if (items.length) {
    initStudy({config, article, blocks, pages, keepPlace, switchMode, showBars});
    if (initial || config.position) move(initial);
    else updateIndicator();
    if (initial?.preview) {
        positions.original = {...measure(), stamp: initial.stamp};
        remember();
    }
    // Retry an offline save, or the place reached while a comic was loading.
    // Keep its original timestamp so it cannot overwrite a newer device.
    if (config.account) {
        for (const [mode, data] of Object.entries(positions)) {
            if (data.stamp > (config.positions[mode]?.stamp || 0)) syncPosition(mode, data);
        }
    }

    const seek = $("#seek"), range = $("#seek-range"), number = $("#seek-number");
    locationButton.disabled = false;
    locationButton.onclick = () => {
        const place = measure();
        const page = place.stopped_at === 1 ? pages.length : (place.anchor ?? 0) + 1;
        range.value = number.value = pages.length ? page : Math.round(place.stopped_at * 100);
        seek.showModal();
    };
    range.oninput = () => { number.value = range.value; };
    number.oninput = () => { if (number.validity.valid) range.value = number.value; };
    for (const button of seek.querySelectorAll("button[value]")) {
        button.onclick = () => { range.value = number.value = button.value; };
    }
    $("#seek-form").onsubmit = event => {
        event.preventDefault();
        seek.close();
        const value = number.valueAsNumber;
        move(pages.length ? {anchor: value - 1, fraction: 0, stopped_at: 0} : {stopped_at: value / 100});
        moved = true;
        save();
    };
}

if (items.length || live) {
    addEventListener("scroll", () => {
        if (lastY === scrollY) return;
        previewPlace = null;
        if (scrollY <= 0 || scrollY < lastY - 2 || scrollY + innerHeight >= document.documentElement.scrollHeight - 1) {
            showBars(true);
        } else if (scrollY > lastY + 2) showBars(false);
        lastY = scrollY;
        moved = true;
        if (!frame) frame = requestAnimationFrame(updateIndicator);
        clearTimeout(saveTimer);
        saveTimer = setTimeout(save, 350);
    }, {passive: true});

    const flush = () => {
        if (scrollY !== lastY) moved = true;
        save(true);
    };
    addEventListener("pagehide", flush);
    document.addEventListener("visibilitychange", () => { if (document.hidden) flush(); });
    for (const event of ["input", "reset"]) {
        $("#preferences").addEventListener(event, () => {
            const place = measure();
            queueMicrotask(() => move(place));
        }, {capture: true});
    }
}

$("#reading-area").addEventListener("click", event => {
    if (event.defaultPrevented || event.target.closest("a,button,input,select") || !getSelection().isCollapsed) return;
    showBars(document.body.classList.contains("bars-hidden"));
});
document.addEventListener("focusin", event => {
    if (event.target.closest("[data-chapter-nav]")) showBars(true);
});
document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.metaKey || event.altKey || event.ctrlKey ||
        event.target.closest("input,textarea,select,dialog,aside") || document.querySelector("dialog[open]")) return;
    if (event.key === "ArrowRight") $('a[rel="next"]')?.click();
    if (event.key === "ArrowLeft") $('a[rel="prev"]')?.click();
});

let chapters;
const find = $("#find-chapter"), list = $("#chapter-list");
const activeId = location.pathname.split("/").pop();
function renderChapters(offset) {
    if (!chapters) return;
    const query = find.value.toLocaleLowerCase().trim();
    const matches = !query ? chapters : chapters.filter(([, number, name]) =>
        String(number) === query || name.toLocaleLowerCase().includes(query));
    const exact = matches.findIndex(([id, number]) => query ? String(number) === query : String(id) === activeId);
    const start = offset ?? Math.max(0, exact - 30);
    list.replaceChildren();
    function more(label, index) {
        const button = document.createElement("button");
        button.textContent = label;
        button.onclick = () => renderChapters(index);
        list.append(button);
    }
    if (start) more("Earlier chapters", Math.max(0, start - 80));
    for (const [id, number, name] of matches.slice(start, start + 80)) {
        const link = document.createElement("a");
        link.href = config.base + "/chapters/" + id;
        link.textContent = name || "Chapter " + number;
        if (String(id) === activeId) link.setAttribute("aria-current", "page");
        if (query && String(number) === query) link.className = "match";
        list.append(link);
    }
    if (start + 80 < matches.length) more("Later chapters", start + 80);
    if (!matches.length) list.textContent = "No matching chapters.";
    list.scrollTop = 0;
    if (offset === undefined) list.querySelector(query ? ".match" : "[aria-current]")?.scrollIntoView({block: "center"});
}
find.addEventListener("input", () => renderChapters());
for (const button of document.querySelectorAll("[data-dialog]")) {
    button.addEventListener("click", async () => {
        const dialog = document.getElementById(button.dataset.dialog);
        dialog.showModal();
        if (dialog.id !== "contents") return;
        find.value = "";
        if (!chapters) {
            list.textContent = "Loading chapters…";
            try {
                const response = await fetch(config.base + "/contents");
                if (!response.ok) throw new Error();
                chapters = await response.json();
            } catch {
                list.textContent = "Could not load chapters. Close and reopen to retry.";
                return;
            }
        }
        renderChapters();
    });
}
for (const dialog of document.querySelectorAll("dialog")) {
    dialog.querySelector("[data-close]").onclick = () => dialog.close();
    dialog.addEventListener("click", event => {
        if (event.target === dialog && !dialog.matches(":hover")) dialog.close();
    });
}

async function download() {
    const heading = $("[data-download-heading]");
    const label = $("[data-download-label]");
    const progress = $(".download-card progress");
    const statusLine = $("[data-live-status]");
    function pageLoaded() {
        // Do not jump early while images above the saved page still have zero height.
        const anchor = previewPlace?.anchor;
        if (items[anchor] && Array.from(items).slice(0, anchor + 1).every(img => img.naturalHeight)
                && targetY(previewPlace) <= document.documentElement.scrollHeight - innerHeight) {
            move(previewPlace);
            previewPlace = null;
        }
        updateIndicator();
    }
    let failures = 0;
    while (failures < 4) {
        try {
            const response = await fetch(location.pathname + "/download-status", {cache: "no-store"});
            if (!response.ok) throw new Error();
            const status = await response.json();
            if (status.state === "failed") break;
            if (status.state === "unknown") throw new Error();
            failures = 0;
            if (status.state === "ready") {
                if (scrollY !== lastY) moved = true;
                save(true);
                location.reload();
                return;
            }
            const {pages_done: done, pages_total: total} = status;
            if (total) {
                previewTotal = progress.max = total;
                progress.value = done;
                statusLine.textContent = done + " of " + total + " pages ready";
                if (done) heading.textContent = "Start reading below as pages arrive";
            } else statusLine.textContent = "Downloading…";
            label.textContent = (total ? done + " / " + total + " pages · " : "") + Math.round(status.elapsed) + "s";
            while (live.children.length < done) {
                const image = new Image();
                const page = live.children.length + 1;
                image.alt = "Page " + page;
                image.onload = pageLoaded;
                image.src = location.pathname + "/pages/" + page;
                live.append(image);
            }
        } catch { failures++; }
        await new Promise(resolve => setTimeout(resolve, failures ? 2500 : 1200));
    }
    heading.textContent = "The chapter could not be downloaded.";
    statusLine.textContent = "Download interrupted";
    progress.hidden = label.hidden = true;
    $("[data-download-failed]").hidden = false;
}
if (config.downloading) download();
