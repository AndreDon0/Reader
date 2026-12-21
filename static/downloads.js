const auto = document.getElementById("auto-form");
const toggle = document.getElementById("auto-toggle");
const retry = document.getElementById("retry-missing");
const progress = document.getElementById("book-progress");
const label = progress.querySelector('[role="status"]');
const rows = new Map([...document.querySelectorAll("[data-download-form]")].map(form =>
    [Number(form.dataset.downloadForm), form]));
const url = new URL(auto.action + "-status");
for (const id of rows.keys()) url.searchParams.append("visible", id);

const pending = new Set();
let timer, controller, grace = 0;

function showChapter(form, job) {
    const button = form.querySelector("button");
    const meter = form.querySelector("progress");
    const message = form.querySelector("[data-download-label]");
    const failed = job?.state === "failed";
    const chapter = form.closest("li").querySelector(".chapter-no").textContent;
    form.dataset.state = job?.state || "";
    form.querySelector(".row-meter").hidden = !job;
    button.hidden = job?.state === "downloading";
    button.querySelector("svg").toggleAttribute("hidden", failed);
    button.querySelector("span").hidden = !failed;
    button.title = failed ? "Retry download" : "Download chapter";
    button.setAttribute("aria-label", (failed ? "Retry download of" : "Download") + " chapter " + chapter);
    if (!job) return;
    meter.hidden = failed;
    if (failed) {
        message.textContent = "Failed";
    } else if (job.pages_total) {
        meter.max = job.pages_total;
        meter.value = job.pages_done;
        message.textContent = job.pages_done + " / " + job.pages_total + " pages";
    } else {
        meter.removeAttribute("value");
        message.textContent = job.elapsed ? "Saving · " + Math.round(job.elapsed) + "s" : "Starting…";
    }
}

function showBook({enabled, active, stored, total, ready, jobs}) {
    const complete = stored === total;
    const running = active || grace > 0;
    const downloading = Object.values(jobs).some(job => job.state === "downloading");
    for (const [id, form] of rows) {
        if (pending.has(form)) continue;
        form.hidden = ready.includes(id);
        form.closest("li").querySelector("[data-cached]").hidden = !form.hidden;
        if (!form.hidden) showChapter(form, jobs[id]);
    }
    const meter = progress.querySelector("progress");
    meter.max = total;
    meter.value = stored;
    progress.querySelector("span").textContent = stored + " of " + total + " saved";
    document.getElementById("auto-state").textContent = enabled ? "Auto on" : "Auto off";
    toggle.value = String(!enabled);
    toggle.disabled = !enabled && active;
    toggle.querySelector("span").textContent = enabled ? (complete ? "Turn off" : "Pause") :
        complete ? "Save new chapters" : stored ? "Resume all" : "Download all";
    retry.hidden = !enabled || complete || running || downloading;
    if (!enabled && active) label.textContent = "Finishing current chapter…";
    else if (complete) label.textContent = enabled ? "Up to date" : "All saved";
    else if (running || downloading) label.textContent = "Downloading…";
    else if (enabled) label.textContent = "Some chapters are missing";
    else label.textContent = stored ? "Paused" : "";
    if (running || downloading) timer = setTimeout(refresh, 1400);
}

// A single snapshot covers the book and its visible rows, even during a backfill.
async function refresh() {
    clearTimeout(timer);
    controller?.abort();
    controller = new AbortController();
    const {signal} = controller;
    try {
        const response = await fetch(url, {cache: "no-store", signal});
        if (!response.ok) throw new Error();
        const snapshot = await response.json();
        if (signal.aborted) return;
        if (snapshot.active || !snapshot.enabled || snapshot.stored === snapshot.total) grace = 0;
        else if (grace) grace--;
        showBook(snapshot);
    } catch {
        if (signal.aborted) return;
        label.textContent = "Reconnecting…";
        timer = setTimeout(refresh, 5000);
    }
}

async function submit(event) {
    event.preventDefault();
    const form = event.currentTarget;
    if (pending.has(form)) return;
    pending.add(form);
    const body = new FormData(form, event.submitter);
    if (form === auto) {
        controller?.abort();
        clearTimeout(timer);
        toggle.disabled = retry.disabled = true;
        label.textContent = body.get("enabled") === "true" ? "Starting…" : "Pausing…";
    } else showChapter(form, {state: "downloading"});
    try {
        const response = await fetch(form.action, {method: "POST", headers: {Accept: "application/json"}, body});
        if (response.redirected) return location.assign(response.url);
        if (!response.ok) throw new Error();
        const result = await response.json();
        if (form === auto) grace = result.enabled ? 3 : 0;
        refresh();
    } catch {
        if (form !== auto) showChapter(form, {state: "failed"});
        else label.textContent = "Could not change downloads. Try again.";
    } finally {
        pending.delete(form);
        if (form === auto) toggle.disabled = retry.disabled = false;
    }
}

auto.onsubmit = submit;
for (const form of rows.values()) form.onsubmit = submit;
showBook(JSON.parse(progress.dataset.status));
addEventListener("pageshow", event => { if (event.persisted) refresh(); });
