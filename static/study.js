import {preferences, restore, store} from "./preferences.js";

const $ = selector => document.querySelector(selector);
const chars = text => Array.from(text);
const length = text => chars(text).length;
const slice = (text, start, end) => chars(text).slice(start, end).join("");

async function post(path, body, signal) {
    const response = await fetch(location.pathname + path, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), signal
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || !data) {
        const error = new Error(typeof data?.detail === "string" ? data.detail : "Could not read this selection.");
        error.status = response.status;
        throw error;
    }
    return data;
}

function speech(text, language, rate) {
    const status = $("#voice-error");
    status.textContent = "";
    if (!window.speechSynthesis) {
        status.textContent = "This browser does not support speech playback.";
        return;
    }
    speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = {zh: "zh-CN", en: "en-US", ru: "ru-RU", ja: "ja-JP", ko: "ko-KR",
                      de: "de-DE", fr: "fr-FR", es: "es-ES"}[language];
    const voices = speechSynthesis.getVoices().filter(v => v.lang.toLowerCase().startsWith(language));
    const voice = voices.find(v => v.localService) || voices[0];
    if (voice) utterance.voice = voice;
    utterance.rate = rate;
    utterance.onerror = event => {
        if (!["canceled", "interrupted"].includes(event.error))
            status.textContent = "No speech playback. Check the installed voices for this language.";
    };
    speechSynthesis.speak(utterance);
}

// DOM offsets use UTF-16. The API counts Unicode code points, including uncommon Han.
function textTap(event, node) {
    const selection = getSelection();
    if (!selection.isCollapsed && selection.rangeCount) {
        const range = selection.getRangeAt(0);
        if (!node.contains(range.commonAncestorContainer) || node.querySelector("ruby")) return;
        const prefix = range.cloneRange();
        prefix.selectNodeContents(node);
        prefix.setEnd(range.startContainer, range.startOffset);
        const selected = range.toString();
        if (!selected.trim()) return;
        const start = length(prefix.toString()) + length(selected) - length(selected.trimStart());
        return {start, end: start + length(selected.trim()), exact: true};
    }
    const ruby = event.target.closest("ruby");
    if (ruby) {
        const start = Number(ruby.dataset.start);
        return {start, end: start + Number(ruby.dataset.length), exact: true};
    }
    if (node.querySelector("ruby")) return;
    const x = event.clientX, y = event.clientY;
    const caret = document.caretPositionFromPoint?.(x, y);
    const point = caret ? null : document.caretRangeFromPoint?.(x, y);
    const text = caret?.offsetNode ?? point?.startContainer;
    if (text?.nodeType !== Node.TEXT_NODE || text.parentNode !== node) return;
    const at = length(text.data.slice(0, caret?.offset ?? point.startOffset));
    const range = document.createRange();
    for (const start of [at, at - 1]) {
        if (start < 0 || start >= length(text.data)) continue;
        range.setStart(text, slice(text.data, 0, start).length);
        range.setEnd(text, slice(text.data, 0, start + 1).length);
        const rect = range.getBoundingClientRect();
        if (x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom) {
            if (!range.toString().trim()) return;
            return {start, end: start + 1, exact: false};
        }
    }
}

// Give the model whole Latin or Cyrillic words as a starting point, including
// apostrophes and hyphens. It decides names, compounds and unspaced boundaries.
function expandTap(pick, limit) {
    if (!pick || pick.exact) return pick;
    const text = chars(pick.text);
    const letter = c => c && /[\p{Script=Latin}\p{Script=Cyrillic}\p{M}]/u.test(c);
    const withinWord = i => letter(text[i]) || (["'", "’", "-", "‑"].includes(text[i])
        && letter(text[i - 1]) && letter(text[i + 1]));
    let {start, end} = pick;
    if (!withinWord(start)) return pick;
    while (withinWord(start - 1)) start--;
    while (withinWord(end)) end++;
    return end - start <= limit ? {...pick, start, end} : pick;
}

function highlight(pick) {
    CSS.highlights?.delete("selection");
    document.querySelectorAll(".focused-text").forEach(node => node.classList.remove("focused-text"));
    if (!pick) return;
    const {node, start, end, page} = pick;
    if (page) {
        for (const line of node.querySelectorAll("[data-bubble]")) {
            if (+line.dataset.bubble === pick.index) line.classList.add("focused-text");
        }
        return node.querySelector(".focused-text")?.getBoundingClientRect();
    } else if (node.querySelector("ruby")) {
        for (const token of node.querySelectorAll("ruby")) {
            const index = +token.dataset.start;
            if (index < end && index + Number(token.dataset.length) > start) token.classList.add("focused-text");
        }
        return node.querySelector(".focused-text")?.getBoundingClientRect();
    } else if (node.firstChild) {
        const range = document.createRange();
        range.setStart(node.firstChild, slice(pick.text, 0, start).length);
        range.setEnd(node.firstChild, slice(pick.text, 0, end).length);
        CSS.highlights?.set("selection", new Highlight(range));
        return range.getBoundingClientRect();
    }
}

function annotate(node, tokens) {
    const fragment = document.createDocumentFragment();
    let offset = 0;
    for (const {text, reading} of tokens) {
        if (!reading) fragment.append(text);
        else {
            const ruby = document.createElement("ruby");
            const rt = document.createElement("rt");
            rt.textContent = reading;
            ruby.dataset.start = offset;
            ruby.dataset.length = length(text);
            ruby.append(text, rt);
            fragment.append(ruby);
        }
        offset += length(text);
    }
    node.replaceChildren(fragment);
    node.normalize();
}

export function initStudy({config, article, blocks, pages, keepPlace, switchMode, showBars}) {
    const limits = config.limits;
    const source = blocks.map(node => node.textContent);
    const target = $("#target");
    const targetKey = "reader:language:" + config.account + ":" + config.base;
    const choice = restore(targetKey, {});
    if (choice.primary === config.target && [...target.options].some(o => o.value === choice.target)) {
        target.value = choice.target;
    }
    const sheet = $("#study-sheet");
    const state = $("#study-state");
    const retry = $("#study-retry");
    const results = $("#study-results");
    const term = $("#term");
    const hint = $("#gesture-hint");
    const modes = document.querySelectorAll("[data-mode]");
    let focus, lookup, lookupMode, previousAnswer, closeWatcher, mode = "original", paired = {};

    function open() {
        if (sheet.hidden) keepPlace(() => {
            sheet.hidden = false;
            document.body.classList.add("studying");
            if (window.CloseWatcher) {
                closeWatcher = new CloseWatcher();
                closeWatcher.onclose = close;
            }
        });
        $(".sheet-body").scrollTop = 0;
    }
    function close() {
        closeWatcher?.destroy();
        lookup?.abort();
        window.speechSynthesis?.cancel();
        highlight(null);
        focus = null;
        if (!sheet.hidden) keepPlace(() => {
            sheet.hidden = true;
            document.body.classList.remove("studying");
        });
    }
    $(".sheet-close").onclick = close;
    document.addEventListener("keydown", event => {
        if (event.key === "Escape" && !document.querySelector("dialog[open]")) close();
        if (event.key === "Enter" && event.target === document.body && !getSelection().isCollapsed) {
            const node = getSelection().anchorNode?.parentElement?.closest("[data-block]");
            if (!node) return;
            const pick = pickAt({target: node});
            if (pick) {
                event.preventDefault();
                getSelection().removeAllRanges();
                study(pick, event.shiftKey || pick.end - pick.start > limits.selection ? "sentence" : "word");
                sheet.focus({preventScroll: true});
            }
        }
    });
    function login() {
        open();
        state.textContent = "Sign in to translate with the local language model.";
        $("#study-login").hidden = false;
        $(".term-line").hidden = $("#adjust").hidden = results.hidden = retry.hidden = true;
        $(".sheet-bar .mode-switch").hidden = true;
        $("#reading").textContent = "";
    }
    function selection() {
        const {index, start, end, page, exact} = focus;
        return {index, start, end, page, exact, target: target.value};
    }
    function adjust() {
        for (const button of $("#adjust").querySelectorAll("button")) {
            const edge = button.dataset.edge;
            const next = focus[edge] + Number(button.dataset.step);
            const tooLong = focus.end - focus.start >= limits.selection && (edge === "start" ? next < focus.start : next > focus.end);
            button.disabled = tooLong || (edge === "start" ? next < 0 || next >= focus.end :
                next <= focus.start || next > length(focus.text));
        }
    }
    function updateTerm() {
        term.textContent = slice(focus.text, focus.start, focus.end);
        adjust();
        const rect = highlight(focus);
        if (!rect || !matchMedia("(max-width: 1119px)").matches) return;
        // Make room for the bottom sheet even before its result has loaded.
        const top = document.body.classList.contains("bars-hidden") ? 0 : $(".reading-bar").offsetHeight;
        const bottom = innerHeight - Math.min(innerHeight / 2, 520);
        if (rect.bottom > bottom - 10 || rect.top < top + 8) {
            scrollBy(0, rect.top - Math.max(top, (top + bottom - rect.height) / 2));
        }
    }
    function partButtons(parts) {
        $("#parts").replaceChildren();
        let offset = 0;
        for (const item of parts) {
            const button = document.createElement("button");
            const title = document.createElement("strong");
            const pronunciation = document.createElement("span");
            title.textContent = item.text;
            title.lang = config.language;
            pronunciation.textContent = item.reading;
            button.append(title, pronunciation, item.meaning);
            const at = term.textContent.indexOf(item.text, offset);
            if (at < 0) continue;
            offset = at + item.text.length;
            const start = focus.start + length(term.textContent.slice(0, at));
            button.onclick = () => study({...focus, start, end: start + length(item.text), exact: true}, "word");
            $("#parts").append(button);
        }
    }

    async function study(pick, action, switchingTab = false) {
        if (!config.account) return login();
        if (!switchingTab) paired = {};
        lookup?.abort();
        lookup = new AbortController();
        const {signal} = lookup;
        focus = pick;
        lookupMode = action;
        open();
        const sentence = action === "sentence";
        for (const button of document.querySelectorAll("[data-study]")) {
            button.setAttribute("aria-pressed", String(action === button.dataset.study));
        }
        $("#adjust").hidden = sentence;
        $("#reading").textContent = $("#voice-error").textContent = "";
        $("#conversation").replaceChildren();
        $("#ask input").value = "";
        $("#ask button").disabled = false;
        previousAnswer = "";
        retry.hidden = results.hidden = true;
        updateTerm();
        state.textContent = sentence ? "Translating…" : "Looking up the word in context…";
        try {
            const result = paired[action] ?? await post("/study", {...selection(), mode: action}, signal);
            if (signal.aborted) return;
            if (sentence) {
                term.textContent = result.source;
                const start = focus.text.lastIndexOf(result.source, slice(focus.text, 0, focus.start).length);
                if (start >= 0) {
                    const left = length(focus.text.slice(0, start));
                    highlight({...focus, start: left, end: left + length(result.source)});
                }
            } else {
                // The model disambiguates the word by translating its context
                // first. The reader can switch between both without a new call.
                paired = {word: result, sentence: result.context};
                focus = {...focus, start: result.start, end: result.start + length(result.term)};
                updateTerm();
            }
            $("#reading").textContent = result.reading;
            $("#meaning").textContent = result.translation || result.meaning;
            $("#meaning").lang = target.value;
            $("#usage").textContent = result.note || "";
            partButtons(result.parts || []);
            state.textContent = "";
            results.hidden = false;
        } catch (error) {
            if (signal.aborted) return;
            if (error.status === 401) return login();
            state.textContent = error.message;
            retry.hidden = false;
        }
    }

    retry.onclick = () => study(focus, lookupMode);
    for (const button of document.querySelectorAll("[data-rate]")) {
        button.onclick = () => speech(term.textContent, config.language, Number(button.dataset.rate));
    }
    for (const button of document.querySelectorAll("[data-study]")) {
        button.onclick = () => study({...focus, exact: button.dataset.study === "word" && focus.exact}, button.dataset.study, true);
    }
    for (const button of document.querySelectorAll("[data-edge]")) {
        button.onclick = () => {
            const edge = button.dataset.edge;
            study({...focus, [edge]: focus[edge] + Number(button.dataset.step), exact: true}, "word");
        };
    }

    $("#ask").onsubmit = async event => {
        event.preventDefault();
        const input = $("#ask input"), send = $("#ask button");
        const question = input.value.trim();
        if (!question || send.disabled) return;
        const {signal} = lookup;
        const prompt = document.createElement("strong"), answer = document.createElement("p");
        prompt.textContent = question;
        answer.textContent = "Thinking…";
        $("#conversation").append(prompt, answer);
        send.disabled = true;
        input.value = "";
        $(".sheet-body").scrollTop = $(".sheet-body").scrollHeight;
        try {
            const req = {...selection(), mode: "ask", question, previous_answer: previousAnswer};
            if (req.end - req.start > limits.selection) req.end = req.start + 1;
            const result = await post("/study", req, signal);
            if (signal.aborted) return;
            answer.textContent = result.answer;
            previousAnswer = slice(question + "\n" + result.answer, 0, 1000);
        } catch (error) {
            if (signal.aborted) return;
            input.value = question;
            answer.textContent = error.message;
        } finally {
            if (!signal.aborted) send.disabled = false;
        }
    };

    let hold, origin, ignoreClick = false;
    function pickAt(event) {
        const line = event.target.closest("[data-bubble]");
        if (line) {
            const {row, text} = line.passage;
            const rect = line.getBoundingClientRect();
            const point = row.vertical ? (event.clientY - rect.top) / rect.height : (event.clientX - rect.left) / rect.width;
            const closest = row.centers.reduce((a, b) => !a || Math.abs(b[1] - point) < Math.abs(a[1] - point) ? b : a, null);
            const start = row.start + (closest?.[0] ?? Math.max(0, Math.min(length(row.text) - 1, Math.floor(point * length(row.text)))));
            const node = line.closest("figure");
            return expandTap({node, text, page: +node.dataset.page, index: +line.dataset.bubble, start, end: start + 1}, limits.selection);
        }
        const node = event.target.closest("[data-block]");
        if (!node || !preferences.tap || mode === "easy") return;
        const range = textTap(event, node);
        if (!range) return;
        const index = +node.dataset.block;
        return expandTap({node, text: source[index], index, ...range}, limits.selection);
    }
    article.addEventListener("pointerdown", event => {
        clearTimeout(hold);
        ignoreClick = false;
        if (event.button !== 0 || !event.isPrimary) return;
        origin = [event.clientX, event.clientY];
        const pick = pickAt(event);
        if (!pick) return;
        hold = setTimeout(() => {
            ignoreClick = true;
            getSelection().removeAllRanges();
            study({...pick, exact: false}, "sentence");
        }, event.pointerType === "touch" ? 420 : 520);
    });
    article.addEventListener("pointermove", event => {
        if (origin && Math.hypot(event.clientX - origin[0], event.clientY - origin[1]) > 8) clearTimeout(hold);
    }, {passive: true});
    for (const type of ["pointerup", "pointercancel", "scroll"]) {
        window.addEventListener(type, () => clearTimeout(hold), {passive: true});
    }
    article.addEventListener("contextmenu", event => {
        if (ignoreClick || event.pointerType === "touch" && preferences.tap && mode !== "easy" && event.target.closest("[data-block],[data-bubble]")) {
            event.preventDefault();
        }
    });
    article.addEventListener("click", event => {
        if (ignoreClick) {
            event.preventDefault();
            ignoreClick = false;
            return;
        }
        const pick = pickAt(event);
        if (!pick) return;
        event.preventDefault();
        getSelection().removeAllRanges();
        study(pick, event.shiftKey || event.detail === 0 || pick.end - pick.start > limits.selection ? "sentence" : "word");
    });

    const status = $("#mode-status");
    const stop = $("#mode-stop"), retryMode = $("#mode-retry");
    const translations = new Map();
    let worker;
    function message(text, paused = false) {
        if (paused) showBars(true);
        status.hidden = !text;
        $("#mode-status span").textContent = text;
        retryMode.hidden = !paused;
        stop.textContent = paused ? "Dismiss" : "Stop";
    }
    function restoreMode(code) {
        const ready = translations.get(code);
        blocks.forEach((node, i) => {
            const item = ready?.get(i);
            node.lang = mode === "easy" && item ? target.value : config.language;
            if (mode === "ruby" && item) annotate(node, item);
            else node.textContent = item || source[i];
        });
    }
    async function runMode(next) {
        if (next !== "original" && !config.account) return login();
        worker?.abort();
        worker = new AbortController();
        const {signal} = worker;
        close();
        message("");
        mode = next;
        const code = mode === "easy" ? "easy-" + target.value : mode;
        // An interrupted translation returns to this passage in the original on reload.
        history.replaceState(mode === "original" ? null : {account: config.account, pendingMode: code}, "");
        for (const button of modes) button.setAttribute("aria-pressed", String(mode === button.dataset.mode));
        switchMode(code, () => {
            article.dataset.mode = mode;
            hint.hidden = mode === "easy" || !preferences.tap;
            restoreMode(code);
        });
        if (mode === "original") return;
        const ready = translations.get(code) || new Map();
        translations.set(code, ready);
        const label = mode === "easy" ? "Translating" : "Adding pronunciation";
        // Start pronunciation at the current paragraph. Easy Read goes in
        // narrative order so each batch has the preceding translation.
        const first = mode === "ruby" ? Math.max(0, blocks.findIndex(node => node.getBoundingClientRect().bottom > 0)) : 0;
        let failures = 0, lastError;
        for (let step = 0; step < source.length;) {
            if (signal.aborted) return;
            const i = (step + first) % source.length;
            if (ready.has(i)) { step++; continue; }
            let count = 1, total = length(source[i]);
            if (mode === "easy") {
                while (count < limits.batch_blocks && i + count < source.length && !ready.has(i + count)
                        && total + length(source[i + count]) <= limits.batch_chars) {
                    total += length(source[i + count]);
                    count++;
                }
            }
            message(label + " · " + ready.size + " / " + source.length);
            try {
                const previous = mode === "easy" ? slice(ready.get(i - 1) || "", -limits.context) : "";
                const data = await post("/study", {mode, target: target.value, index: i, count,
                                        previous_translation: previous}, signal);
                if (signal.aborted) return;
                keepPlace(() => {
                    if (mode === "ruby") {
                        ready.set(i, data.tokens);
                        annotate(blocks[i], data.tokens);
                    } else {
                        data.translations.forEach((text, offset) => {
                            ready.set(i + offset, text);
                            blocks[i + offset].textContent = text;
                            blocks[i + offset].lang = target.value;
                        });
                    }
                });
                failures = 0;
            } catch (error) {
                if (signal.aborted) return;
                if (error.status === 401) { message(""); login(); return; }
                lastError = error;
                if (error.status !== 502 || ++failures >= 3) break;
            }
            step += count;
        }
        if (signal.aborted) return;
        if (ready.size === source.length) {
            message("");
            // Only completed views are restored, and only on this history entry.
            history.replaceState({account: config.account, readingMode: code}, "");
        }
        else message((lastError?.message || "Some passages are unfinished.") + " Original text kept.", true);
    }
    for (const button of modes) button.onclick = () => runMode(button.dataset.mode);
    stop.onclick = () => {
        worker?.abort();
        if (retryMode.hidden) message("Paused. Unfinished passages are in the original language.", true);
        else message("");
    };
    retryMode.onclick = () => runMode(mode);
    target.onchange = () => {
        store(targetKey, {primary: config.target, target: target.value});
        if (mode === "easy") runMode(mode);
        else if (focus) study(focus, lookupMode);
    };
    if (blocks.length) {
        const toggleHint = () => { hint.hidden = config.account && (!preferences.tap || mode === "easy"); };
        $("#preferences").addEventListener("input", toggleHint);
        $("#preferences").addEventListener("reset", toggleHint);
        toggleHint();
        const saved = history.state;
        if (config.account && saved?.account === config.account) {
            if (saved.readingMode === "ruby") queueMicrotask(() => runMode("ruby"));
            if (saved.readingMode === "easy-" + target.value) queueMicrotask(() => runMode("easy"));
        }
    }

    if (!pages.length) return;
    const overlay = $("#overlay");
    const overlayKey = "reader:overlay:" + config.account;
    const pending = new Set();
    let scanning = false, enabled = false;

    function draw(page, bubbles) {
        for (const [index, bubble] of bubbles.entries()) {
            for (const row of bubble.lines) {
                const button = document.createElement("button");
                button.dataset.bubble = index;
                button.passage = {row, text: bubble.text};
                button.setAttribute("aria-label", bubble.text);
                if (row.start) button.tabIndex = -1;
                Object.assign(button.style, {
                    left: row.x * 100 + "%", top: row.y * 100 + "%",
                    width: row.w * 100 + "%", height: row.h * 100 + "%"
                });
                page.append(button);
            }
        }
        page.dataset.scanned = "true";
    }
    async function scanVisible() {
        if (scanning) return;
        scanning = true;
        while (enabled && pending.size) {
            const page = pending.values().next().value;
            pending.delete(page);
            if (page.dataset.scanned) continue;
            const label = document.createElement("button");
            label.className = "scan-label";
            label.textContent = "Reading dialogue…";
            label.disabled = true;
            page.append(label);
            try {
                const data = await post("/pages/" + page.dataset.page + "/bubbles", {});
                draw(page, data.bubbles);
                if (!data.bubbles.length) label.textContent = "No dialogue found";
                else label.remove();
            } catch (error) {
                if (error.status === 401) {
                    label.remove();
                    setOverlay(false);
                    login();
                    break;
                }
                label.textContent = "Scan failed · Retry";
                label.disabled = false;
                label.onclick = () => {
                    label.remove();
                    pending.add(page);
                    scanVisible();
                };
            }
        }
        scanning = false;
    }
    const observer = new IntersectionObserver(entries => {
        for (const {target: page, isIntersecting} of entries) {
            if (isIntersecting && !page.querySelector(".scan-label")) pending.add(page);
            else pending.delete(page);
        }
        scanVisible();
    }, {rootMargin: "400px 0px"});
    function setOverlay(value) {
        if (value && !config.account) return login();
        enabled = value;
        overlay.setAttribute("aria-pressed", String(enabled));
        article.classList.toggle("show-dialogue", enabled);
        if (config.account) keepPlace(() => {
            hint.textContent = value ? "Tap a word. Hold for the whole bubble." :
                "Turn on Tap to translate to highlight dialogue.";
        });
        store(overlayKey, value);
        if (value) pages.forEach(page => observer.observe(page));
        else {
            observer.disconnect();
            pending.clear();
            close();
        }
    }
    overlay.onclick = () => setOverlay(!enabled);
    if (config.account && restore(overlayKey, false)) setOverlay(true);
}
