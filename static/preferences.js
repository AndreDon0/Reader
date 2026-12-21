export function restore(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
    catch { return fallback; }
}

export function store(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); return true; }
    catch { return false; }
}

const form = document.getElementById("preferences");
const defaults = {paper: "paper", face: "serif", size: 21, leading: 1.85, width: 740, tap: true};
const account = form.dataset.account;
const key = account ? "reader:appearance:" + account : "reader:appearance";
const local = restore(key, null);
const remote = JSON.parse(form.dataset.preferences || "null");
const status = form.querySelector('[role="status"]');
const unsynced = local?.stamp > (remote?.stamp || 0);
const legacy = account && !remote && !local && restore("reader:appearance", null);
export const preferences = {...defaults, ...(unsynced ? local : remote ?? local)};
let timer;

async function sync(leaving = false) {
    clearTimeout(timer);
    timer = null;
    const body = new URLSearchParams({...preferences, account});
    const stamp = preferences.stamp;
    const url = "/settings/reading";
    if (leaving && navigator.sendBeacon?.(url, body)) return;
    try {
        const response = await fetch(url, {method: "POST", body, keepalive: true});
        if (!response.ok) throw new Error();
        if (preferences.stamp === stamp) status.textContent = "Synced with your account";
    } catch {
        if (preferences.stamp === stamp) status.textContent = "Saved here. Sync will retry on your next visit.";
    }
}

function save() {
    preferences.stamp = Math.max(Date.now(), (preferences.stamp || 0) + 1);
    const stored = store(key, preferences);
    if (!account) {
        status.textContent = stored ? "Saved on this device" : "Browser storage is disabled";
        return;
    }
    status.textContent = "Saving…";
    clearTimeout(timer);
    timer = setTimeout(sync, 300);
}

function apply() {
    const {size, width, leading, face, paper, tap} = preferences;
    const root = document.documentElement;
    root.style.setProperty("--reading-size", size + "px");
    root.style.setProperty("--reading-width", width + "px");
    root.style.setProperty("--reading-leading", leading);
    root.dataset.face = face;
    root.dataset.paper = paper;
    root.dataset.tap = tap;
    for (const output of form.querySelectorAll("output")) {
        output.value = preferences[output.getAttribute("for")] + output.dataset.unit;
    }
}

function fill() {
    for (const [name, value] of Object.entries(defaults)) {
        const input = form.elements[name];
        if (typeof value === "boolean") input.checked = preferences[name];
        else input.value = preferences[name];
    }
    apply();
}

form.addEventListener("input", ({target}) => {
    preferences[target.name] = target.type === "checkbox" ? target.checked :
        target.type === "range" ? target.valueAsNumber : target.value;
    apply();
    save();
});
form.addEventListener("reset", event => {
    event.preventDefault();
    Object.assign(preferences, defaults);
    fill();
    save();
});
// Older Reader builds used one unstamped, browser-wide appearance.
if (legacy && !legacy.stamp) {
    Object.assign(preferences, legacy);
    save();
    store("reader:appearance", preferences);
} else if (account && unsynced) sync();
fill();
addEventListener("pagehide", () => { if (timer) sync(true); });
