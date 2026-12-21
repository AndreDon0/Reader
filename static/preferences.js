export function restore(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
    catch { return fallback; }
}

export function store(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); }
    catch { /* Private browsing can disable local storage. */ }
}

const form = document.getElementById("preferences");
const defaults = {paper: "paper", face: "serif", size: 21, leading: 1.85, width: 740, tap: true};
export const preferences = {...defaults, ...restore("reader:appearance", {})};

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
    store("reader:appearance", preferences);
});
form.addEventListener("reset", event => {
    event.preventDefault();
    Object.assign(preferences, defaults);
    fill();
    store("reader:appearance", preferences);
});
fill();
