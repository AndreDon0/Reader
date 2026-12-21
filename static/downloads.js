const auto = document.getElementById("auto-form");
const progress = document.getElementById("book-progress");
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const active = new Set();

async function submit(form) {
    const response = await fetch(form.action, {
        method: "POST", headers: {Accept: "application/json"}, body: new FormData(form, form.querySelector("button"))
    });
    if (response.redirected) location.assign(response.url);
    if (!response.ok) throw new Error();
    return response.json();
}

async function pollChapter(form, start) {
    if (active.has(form)) return;
    active.add(form);
    const button = form.querySelector("button");
    const label = form.querySelector("[data-download-label]");
    const saved = form.closest("li").querySelector("[data-cached]");
    label.textContent = "Starting…";
    form.dataset.state = "downloading";
    button.disabled = true;
    try {
        if (start) await submit(form);
        let missing = 0;
        while (missing < 3) {
            const response = await fetch(form.action + "-status", {cache: "no-store"});
            if (!response.ok) throw new Error();
            const job = await response.json();
            if (job.state === "ready") {
                form.hidden = true;
                saved.hidden = false;
                if (auto?.enabled.value === "false") refreshBook();
                return;
            }
            if (job.state === "failed") break;
            if (job.state === "unknown") missing++;
            else {
                const pages = job.pages_total ? job.pages_done + " / " + job.pages_total + " · " : "";
                label.textContent = pages + Math.round(job.elapsed) + "s";
            }
            await pause(1200);
        }
        throw new Error();
    } catch {
        form.dataset.state = "failed";
        label.textContent = "Failed";
        button.textContent = "Retry";
        button.title = "Retry download";
        button.disabled = false;
    } finally { active.delete(form); }
}

let bookTimer;
async function refreshBook(grace = 0) {
    clearTimeout(bookTimer);
    const label = progress.querySelector("span");
    try {
        const url = new URL(auto.action + "-status");
        for (const form of document.querySelectorAll("[data-download-form]:not([hidden])")) {
            url.searchParams.append("visible", form.closest("li").id.slice("chapter-".length));
        }
        const response = await fetch(url, {cache: "no-store"});
        if (!response.ok) throw new Error();
        const job = await response.json();
        if (auto.enabled.value !== "false") return;
        if (!job.enabled) {
            setAuto(false);
            return;
        }
        const meter = progress.querySelector("progress");
        meter.max = job.total;
        for (const id of job.ready) {
            const row = document.getElementById("chapter-" + id);
            const form = row?.querySelector("form");
            if (form) {
                form.hidden = true;
                row.querySelector("[data-cached]").hidden = false;
            }
        }
        meter.value = job.stored;
        label.textContent = job.stored + " of " + job.total + " saved";
        if (job.stored < job.total && (job.active || grace > 0)) {
            label.textContent += " · Downloading…";
            bookTimer = setTimeout(() => refreshBook(grace - 1), 2500);
        } else if (job.stored < job.total) label.textContent += " · Waiting for the updater";
    } catch { label.textContent = "Could not check progress. Reload to retry."; }
}

function setAuto(enabled) {
    const button = auto.enabled;
    button.value = String(!enabled);
    button.setAttribute("aria-pressed", String(enabled));
    button.querySelector("span").textContent = enabled ? "Turn off" : "Download all";
    progress.hidden = !enabled;
}

if (auto) {
    if (auto.enabled.value === "false") refreshBook(2);
    auto.onsubmit = async event => {
        event.preventDefault();
        const button = auto.enabled;
        const result = submit(auto);
        button.disabled = true;
        clearTimeout(bookTimer);
        try {
            const {enabled} = await result;
            setAuto(enabled);
            if (enabled) refreshBook(4);
        } catch {
            progress.hidden = false;
            progress.querySelector("span").textContent = "Could not change download settings. Try again.";
        } finally { button.disabled = false; }
    };
}
for (const form of document.querySelectorAll("[data-download-form]")) {
    form.onsubmit = event => {
        event.preventDefault();
        pollChapter(form, true);
    };
    if (form.dataset.state) pollChapter(form, false);
}
