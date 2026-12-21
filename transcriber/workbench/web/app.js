const $ = id => document.getElementById(id);
const hosted = location.pathname === "/workbench/";
const endpoint = path => hosted ? "/workbench" + path : path;
let books = [];
let localAuth = null;
let authBusy = false;
let authDialogMode = "account";
let authEpoch = 0;
let catalogLoading = false;
let catalogRefreshQueued = false;
let catalogReady = false;
let bookIndex = new Map();
let selected = new Set();
let running = false;
let companionRequest = 0;
let companionBusy = false;
let companionCache = new Map();
let renderedHints = new Map();
let renderedCovers = new Map();
let visibleBooks = new Set();
let observer = null;
let visibleWorker = false;
let jobVersion = 0;
let jobBusy = false;
let jobTimer = null;
let jobActive = false;
let jobRenderedVersion = 0;

function updateHint(id) {
    const hint = renderedHints.get(id);
    if (!hint) return;
    const book = bookIndex.get(id);
    const entry = companionCache.get(id);
    const files = entry?.data?.files;
    if (files) {
        const formats = [...new Set(files.map(file => file.format.toUpperCase()))];
        hint.textContent = formats.length ? formats.join(" / ") + " companion available" : "";
    } else if (book?.ebook_format) {
        hint.textContent = book.ebook_format.toUpperCase() + " companion available";
    } else {
        hint.textContent = entry?.error ? "Ebook availability unknown" : entry ? "Checking ebook…" : "";
    }
    hint.classList.toggle("ebook-unknown", !!entry?.error && !book?.ebook_format);
}

function lookupCompanions(id) {
    const existing = companionCache.get(id);
    if (existing?.promise) return existing.promise;
    const cache = companionCache;
    const entry = {};
    entry.promise = api("/api/companions/" + encodeURIComponent(id)).then(data => {
        if (data.item_id !== id || !Array.isArray(data.files)) throw new Error("Invalid companion response");
        entry.data = data;
        return data;
    }).catch(error => {
        entry.error = error;
        throw error;
    }).finally(() => {
        if (companionCache === cache) updateHint(id);
    });
    cache.set(id, entry);
    updateHint(id);
    return entry.promise;
}

async function scanVisibleBooks() {
    if (visibleWorker || running || (!hosted && localAuth?.state !== "connected")) return;
    visibleWorker = true;
    try {
        while (!running && (hosted || localAuth?.state === "connected")) {
            if (hosted) {
                const cover = [...visibleBooks].map(id => renderedCovers.get(id)).find(image => image?.dataset.url);
                if (!cover) break;
                const url = cover.dataset.url;
                delete cover.dataset.url;
                await new Promise(resolve => {
                    const finish = () => {
                        clearTimeout(timer);
                        cover.onload = null;
                        cover.onerror = null;
                        resolve();
                    };
                    const timer = setTimeout(finish, 20000);
                    cover.onload = finish;
                    cover.onerror = finish;
                    cover.src = url;
                });
            } else {
                const id = [...visibleBooks].find(key => !companionCache.has(key));
                if (!id) break;
                try {
                    await lookupCompanions(id);
                } catch {}
            }
        }
    } finally {
        visibleWorker = false;
    }
}

function observeBooks(rows) {
    observer?.disconnect();
    visibleBooks = new Set();
    if (typeof IntersectionObserver !== "function") {
        if (hosted) {
            visibleBooks = new Set(rows.slice(0, 20).map(row => row.dataset.bookId));
            scanVisibleBooks();
        }
        return;
    }
    observer = new IntersectionObserver(entries => {
        for (const entry of entries) {
            const id = entry.target.dataset.bookId;
            if (entry.isIntersecting) visibleBooks.add(id);
            else visibleBooks.delete(id);
        }
        scanVisibleBooks();
    });
    for (const row of rows) observer.observe(row);
}

function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
}

async function api(path, options) {
    const response = await fetch(endpoint(path), options);
    if (hosted && response.status === 401) location.replace("/workbench/login");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Request failed");
    return data;
}

function duration(seconds) {
    const value = Number(seconds);
    if (!Number.isFinite(value) || value <= 0) return "";
    const minutes = Math.floor(value / 60);
    return Math.floor(minutes / 60) + "h " + minutes % 60 + "m";
}

function transcriptionReady() {
    return localAuth?.state === "connected" && localAuth.transcription_ready !== false;
}

function updateActions() {
    $("count").textContent = selected.size + " selected";
    $("start").disabled = hosted || !transcriptionReady() || authBusy || running || companionBusy || !selected.size || selected.size > 32;
    $("include-ebook").disabled = running;
    if (!hosted) {
        for (const row of $("books").querySelectorAll(".book")) {
            const box = row.querySelector('input[type="checkbox"]');
            box.disabled = !transcriptionReady() || running || authBusy;
            row.classList.toggle("book-selected", box.checked);
        }
    }
}

function clearCompanions() {
    companionRequest++;
    companionBusy = false;
    $("companion-result").replaceChildren();
    $("companion-summary").textContent = "";
    $("companion-diagnostics").hidden = true;
    $("companion-diagnostics").open = false;
}

function signalCatalog(name) {
    if (!hosted) document.dispatchEvent(new Event(name));
}

function renderBooks() {
    const query = $("search").value.toLowerCase();
    const rows = hosted ? books.filter(book => (book.title + " " + book.author).toLowerCase().includes(query)) : books;
    const fragment = document.createDocumentFragment();
    renderedHints = new Map();
    renderedCovers = new Map();
    const observed = [];
    for (const book of rows) {
        const row = element("label", undefined, "book");
        row.dataset.bookId = book.id;
        observed.push(row);
        const box = element("input");
        box.type = hosted ? "radio" : "checkbox";
        if (hosted) box.name = "hosted-book";
        box.checked = selected.has(book.id);
        box.addEventListener("change", () => {
            if (hosted) selected.clear();
            if (box.checked) selected.add(book.id);
            else selected.delete(book.id);
            clearCompanions();
            updateActions();
            discoverSelected();
            if (hosted) refreshJobs();
        });
        const cover = element("img");
        const coverUrl = endpoint("/api/cover/" + encodeURIComponent(book.id));
        cover.alt = "";
        if (hosted) {
            cover.dataset.url = coverUrl;
            renderedCovers.set(book.id, cover);
        } else {
            cover.src = coverUrl;
            cover.loading = "lazy";
        }
        const meta = element("span", undefined, "book-meta");
        meta.append(element("span", book.title, "book-title"),
                    element("span", [book.author, duration(book.duration)].filter(Boolean).join(" · "), "book-info"));
        const hint = element("span", "", "ebook-hint");
        renderedHints.set(book.id, hint);
        meta.append(hint);
        updateHint(book.id);
        row.append(box, cover, meta);
        if (book.previously_imported) row.append(element("span", "Previously imported", "imported"));
        if (hosted) fragment.append(row);
        else {
            const card = element("article", undefined, "workbench-remote-book");
            card.dataset.bookId = book.id;
            card.dataset.searchText = (book.title + " " + book.author).toLowerCase();
            card.append(row);
            fragment.append(card);
        }
    }
    signalCatalog("workbench:before-catalog");
    $("books").replaceChildren(fragment);
    if (!hosted) {
        $("unified-catalog-status").textContent = rows.length + (rows.length === 1 ? " audiobook" : " audiobooks") + " in Audiobookshelf";
        signalCatalog("workbench:catalog-rendered");
    }
    observeBooks(observed);
    if (hosted && !rows.length) $("books").append(element("p", "No matching audiobooks."));
    updateActions();
}

async function refresh() {
    if (!hosted && (authBusy || localAuth?.state !== "connected")) return;
    if (catalogLoading) {
        if (!hosted) catalogRefreshQueued = true;
        return;
    }
    catalogLoading = true;
    const epoch = authEpoch;
    $("refresh").disabled = true;
    if (!hosted) $("unified-catalog-status").textContent = "Refreshing Audiobookshelf library…";
    try {
        const result = await api("/api/books");
        if (epoch !== authEpoch) return;
        books = result;
        catalogReady = true;
        bookIndex = new Map(books.map(book => [book.id, book]));
        companionCache = new Map();
        clearCompanions();
        const ids = new Set(books.map(book => book.id));
        selected = new Set([...selected].filter(id => ids.has(id)));
        renderBooks();
        discoverSelected();
        if (hosted) refreshJobs();
        $("error").textContent = "";
    } catch (error) {
        if (epoch === authEpoch) {
            $("error").textContent = error.message;
            if (!hosted) $("unified-catalog-status").textContent = "Audiobookshelf refresh failed: " + error.message;
        }
    } finally {
        catalogLoading = false;
        $("refresh").disabled = false;
        if (!hosted && localAuth?.state === "connected" && (catalogRefreshQueued || epoch !== authEpoch)) {
            catalogRefreshQueued = false;
            refresh();
        }
    }
}

async function status() {
    try {
        const data = await api("/api/status");
        const wasRunning = running;
        running = data.running;
        if (!hosted && running && !wasRunning) $("transcription-details").open = true;
        if (!authBusy) showLocalAuth(data.auth);
        $("batch-state").textContent = running ? "Running" : "Idle";
        const activity = $("transcriber-activity");
        if (activity) activity.textContent = running ? "Running" : localAuth?.state === "connected" ? (transcriptionReady() ? "Idle" : "Unavailable") : localAuth?.state === "connecting" ? "Connecting" : localAuth?.state === "unconfigured" ? "Not configured" : "Sign in";
        const jobs = Object.entries(data.jobs);
        const fragment = document.createDocumentFragment();
        for (const [id, job] of jobs) {
            const row = element("div", undefined, "job");
            const head = element("div", undefined, "job-head");
            head.append(element("strong", job.title), element("span", job.state, "job-state"));
            const progress = element("progress");
            progress.max = job.total || 1;
            progress.value = job.done || 0;
            progress.setAttribute("aria-label", job.title + " transcription progress");
            const times = element("div", undefined, "checkpoint-time");
            if (job.total > 0) {
                const done = Math.max(0, Math.min(job.done || 0, job.total));
                const percent = (100 * done / job.total).toFixed(1);
                times.append(element("span", clockTime(done) + " / " + clockTime(job.total)),
                             element("span", percent + "%"));
            } else {
                times.append(element("span", "Awaiting audio duration"));
            }
            row.append(head, progress, times);
            if (job.error) row.append(element("p", job.error + " · select again to retry from checkpoints"));
            if (job.enrichment_state) row.append(element("p", "Ebook: " + job.enrichment_state));
            if (job.enrichment_error) row.append(element("p", job.enrichment_error, "enrichment-error"));
            if (job.enrichment_artifact) {
                const artifact = job.enrichment_artifact;
                row.append(element("p", artifact.timed_count + " timed / " + artifact.untimed_count +
                    " untimed visuals · Enrichment ID: " + artifact.artifact_id, "artifact-detail"));
            }
            if (job.delivery_candidate) {
                const delivery = job.delivery_candidate;
                row.append(element("p", delivery.candidate_count + " delivery candidates · " +
                    delivery.withheld_count + " withheld · Delivery ID: " + delivery.artifact_id +
                    (job.visual_stage ? " · Staged on server; not playback-qualified" : " · Local candidate; not playback-qualified"), "artifact-detail"));
                if (delivery.candidate_count) {
                    const link = element("a", "Review visuals", "review-link");
                    link.href = "/review#" + delivery.artifact_id;
                    row.append(link);
                }
            }
            fragment.append(row);
        }
        if (!jobs.length) fragment.append(element("p", localAuth?.state === "connected" && !transcriptionReady() ?
            localAuth.transcription_error || "Transcription unavailable." : "Select books to get started.", "muted"));
        $("jobs").replaceChildren(fragment);
        updateActions();
        if (wasRunning && !running) await refresh();
    } catch (error) {
        $("error").textContent = error.message;
        const activity = $("transcriber-activity");
        if (activity) activity.textContent = "Unavailable";
    } finally {
        setTimeout(status, 1000);
    }
}

if (hosted) $("search").addEventListener("input", renderBooks);
$("refresh").addEventListener("click", refresh);
async function discoverSelected() {
    if (running || companionBusy || selected.size !== 1 || (!hosted && localAuth?.state !== "connected")) return;
    const [id] = selected;
    const request = ++companionRequest;
    companionBusy = true;
    updateActions();
    const result = $("companion-result");
    $("companion-summary").textContent = "Checking companion ebook…";
    try {
        const data = await lookupCompanions(id);
        if (request !== companionRequest || !selected.has(id) || selected.size !== 1) return;
        const epubs = data.files.filter(file => file.format === "epub");
        $("companion-summary").textContent = epubs.length ?
            epubs.length + " EPUB companion" + (epubs.length === 1 ? "" : "s") +
                " detected · Edition not verified" :
            data.files.length ? "Companion ebook found, but no supported EPUB" : "No companion ebooks detected";
        $("companion-diagnostics").hidden = !data.files.length;
        result.replaceChildren();
        for (const file of data.files) {
            const row = element("p", file.filename + " · " + file.format.toUpperCase() + " · " + file.role + " ");
            result.append(row);
            if (!hosted && file.format === "epub") {
                for (const mode of ["inventory", "alignment", "assets", "timing", "enrichment"]) {
                    const labels = {inventory: "Inspect EPUB", alignment: "Test alignment", assets: "Find visuals", timing: "Test visual timing", enrichment: "Prepare enrichment"};
                    const inspect = element("button", labels[mode], mode === "enrichment" ? "" : "secondary");
                    inspect.type = "button";
                    const detail = element("p");
                    inspect.addEventListener("click", async () => {
                        if (running || companionBusy || request !== companionRequest) return;
                        companionBusy = true;
                        inspect.disabled = true;
                        updateActions();
                        detail.textContent = mode === "inventory" ? "Downloading and inspecting EPUB…" :
                            mode === "alignment" ? "Comparing EPUB with retained narration…" :
                            mode === "assets" ? "Extracting original EPUB visuals…" :
                            mode === "timing" ? "Associating visuals with narration…" :
                            "Preparing local enrichment artifact…";
                        try {
                            const inventory = await api("/api/epub-" + mode, {
                                method: "POST", headers: {"Content-Type": "application/json"},
                                body: JSON.stringify({item_id: id, file_id: file.file_id})
                            });
                            if (request !== companionRequest) return;
                            if (mode === "enrichment") {
                                detail.textContent = (inventory.reused ? "Existing artifact verified" : "Local artifact prepared") +
                                    " · " + inventory.timed_count + " timed / " + inventory.untimed_count +
                                    " untimed visuals · " + inventory.unique_asset_count + " unique assets · " +
                                    inventory.artifact_id + " · Not published or playback-qualified";
                                detail.style.overflowWrap = "anywhere";
                                return;
                            }
                            if (mode === "timing") {
                                detail.textContent = inventory.timed_count + " / " + inventory.occurrence_count +
                                    " visuals with bounded timing evidence · " + inventory.untimed_count +
                                    " untimed · Preview only, not playback-qualified";
                                return;
                            }
                            if (mode === "assets") {
                                detail.textContent = inventory.mathml_count + " MathML equations · " +
                                    inventory.raster_count + " raster images · " + inventory.svg_count +
                                    " SVGs · " + inventory.unique_asset_count + " unique assets · " +
                                    inventory.skipped_count + " unsupported references · Not timed or render-qualified";
                                return;
                            }
                            if (mode === "alignment") {
                                detail.textContent = inventory.matched_cue_count + " / " + inventory.cue_count +
                                    " narration cues anchored · " + inventory.eligible_cue_count + " eligible · " +
                                    inventory.matched_section_count + " / " + inventory.section_count +
                                    " reading-order sections · " + inventory.conflicting_cue_count +
                                    " conflicting cues · Edition not verified";
                                return;
                            }
                            detail.textContent = "EPUB " + inventory.version + " · " + inventory.spine_count +
                                " reading-order entries · " + inventory.xhtml_count + " XHTML resources · " +
                                inventory.image_count + " images · Edition not verified";
                            if (inventory.ignored_obfuscated_font_count) detail.textContent += " · " +
                                inventory.ignored_obfuscated_font_count + " obfuscated fonts ignored";
                            if (inventory.title) detail.textContent += " · " + inventory.title;
                        } catch (error) {
                            if (request === companionRequest) detail.textContent = error.message;
                        } finally {
                            if (request === companionRequest) {
                                companionBusy = false;
                                inspect.disabled = false;
                                updateActions();
                            }
                        }
                    });
                    row.append(inspect);
                    result.append(detail);
                }
            }
        }
    } catch (error) {
        if (request === companionRequest) {
            $("companion-summary").textContent = "Companion discovery failed: " +
                (error.message === "Not found" ? "Workbench API unavailable. Restart the Python application after updating." : error.message);
        }
    } finally {
        if (request === companionRequest) {
            companionBusy = false;
            updateActions();
        }
    }
}
$("start").addEventListener("click", async () => {
    if (hosted || authBusy || !transcriptionReady()) return;
    $("start").disabled = true;
    try {
        await api("/api/start", {method: "POST", headers: {"Content-Type": "application/json"},
                                body: JSON.stringify({ids: [...selected], include_ebook: $("include-ebook").checked})});
        running = true;
        selected.clear();
        clearCompanions();
        renderBooks();
        $("error").textContent = "";
    } catch (error) {
        $("error").textContent = error.message;
    } finally {
        updateActions();
    }
});
function jobLabel(value) {
    return String(value || "").replaceAll("_", " ");
}

function clockTime(ms) {
    const seconds = Math.floor(ms / 1000);
    const pad = value => String(value).padStart(2, "0");
    return Math.floor(seconds / 3600) + ":" + pad(Math.floor(seconds / 60) % 60) + ":" + pad(seconds % 60);
}

function scheduleJobRefresh() {
    clearTimeout(jobTimer);
    jobTimer = null;
    if (!jobActive || !selected.size || jobBusy) return;
    jobTimer = setTimeout(() => {
        jobTimer = null;
        if (document.hidden || jobBusy || companionBusy) scheduleJobRefresh();
        else refreshJobs(true);
    }, 10000);
}

async function refreshJobs(poll = false) {
    if (!hosted) return;
    clearTimeout(jobTimer);
    jobTimer = null;
    const version = ++jobVersion;
    const [item] = selected;
    if (!poll) {
        jobRenderedVersion = 0;
        jobActive = false;
        $("hosted-models").replaceChildren();
        $("hosted-jobs").replaceChildren();
        $("hosted-job-error").textContent = "";
        $("hosted-job-note").textContent = item ? "Checking transcription availability…" : "Select a book to view available models and jobs.";
    }
    $("hosted-refresh-jobs").disabled = true;
    if (!item) return;
    try {
        const data = await api("/api/jobs/" + encodeURIComponent(item));
        if (version !== jobVersion || !selected.has(item)) return;
        $("hosted-job-note").textContent = bookIndex.get(item)?.title || "Selected audiobook";
        $("hosted-models").replaceChildren();
        $("hosted-jobs").replaceChildren();
        $("hosted-job-error").textContent = "";
        jobActive = data.jobs.some(job => ["queued", "processing", "waiting_resources"].includes(job.state));
        jobRenderedVersion = version;
        const mutate = async (action, field, value) => {
            if (jobBusy || version !== jobRenderedVersion || !selected.has(item)) return;
            jobBusy = true;
            jobVersion++;
            clearTimeout(jobTimer);
            jobTimer = null;
            for (const button of document.querySelectorAll("#hosted-execution button")) button.disabled = true;
            $("hosted-job-error").textContent = "";
            let failure = "";
            try {
                await api("/api/jobs/" + encodeURIComponent(item), {
                    method: "POST", headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({action, audio_revision: data.audio_revision, [field]: value})
                });
            } catch (error) {
                failure = jobLabel(error.message);
            } finally {
                jobBusy = false;
                await refreshJobs();
                if (selected.has(item) && failure) $("hosted-job-error").textContent = failure;
            }
        };
        for (const model of data.models) {
            const tile = element("div", undefined, "model-tile");
            tile.append(element("strong", model.id[0].toUpperCase() + model.id.slice(1)),
                        element("p", model.available ? "CPU · Ready" : jobLabel(model.reason)));
            const start = element("button", "Transcribe");
            start.disabled = !model.available || jobBusy ||
                data.jobs.some(job => job.model === model.id && job.start_ms === 0);
            start.addEventListener("click", () => mutate("start", "model", model.id));
            tile.append(start);
            $("hosted-models").append(tile);
        }
        if (data.superior_transcript) {
            const tile = element("div", undefined, "model-tile");
            tile.append(element("strong", "Large-v3"), element("p", "Superior transcript available · Imported"));
            $("hosted-models").append(tile);
        }
        for (const job of [...data.jobs, ...(data.superior_transcript ? [data.superior_transcript] : [])]) {
            const row = element("div", undefined, "job");
            const head = element("div", undefined, "job-head");
            head.append(element("strong", job.model), element("span", jobLabel(job.state), "job-state"));
            const progress = element("progress");
            progress.max = job.total_ms || 1;
            progress.value = job.processed_ms || 0;
            row.append(head, progress);
            const total = Math.ceil(job.total_ms / data.window_ms);
            const saved = Math.ceil(job.processed_ms / data.window_ms);
            const percent = job.total_ms ? (100 * job.processed_ms / job.total_ms).toFixed(1) : "0.0";
            const times = element("div", undefined, "checkpoint-time");
            times.append(element("span", clockTime(job.processed_ms) + " / " + clockTime(job.total_ms)),
                         element("span", percent + "%"));
            const checkpoints = element("p", saved + " of " + total + " checkpoints saved", "checkpoint-count");
            row.append(times, checkpoints);
            if (!["completed", "cancelled"].includes(job.state) && job.next_ms < job.end_ms) {
                row.append(element("p", "Next checkpoint: " + clockTime(job.next_ms) + "–" +
                    clockTime(Math.min(job.next_ms + data.window_ms, job.end_ms)), "muted"));
            }
            if (job.start_ms) row.append(element("p", "Partial book · starts at " + duration(job.start_ms / 1000)));
            if (job.error) row.append(element("p", jobLabel(job.error), "enrichment-error"));
            if (job.state === "completed" && job.start_ms === 0) {
                row.append(element("p", "Prepared transcript ID: " + job.job_id, "artifact-detail"));
            }
            if (job.model !== "large-v3" && !["completed", "cancelled"].includes(job.state)) {
                const actions = element("div", undefined, "job-controls");
                const active = ["queued", "processing", "waiting_resources"].includes(job.state);
                for (const action of [active ? "pause" : "resume", "cancel"]) {
                    const button = element("button", action[0].toUpperCase() + action.slice(1), "secondary");
                    button.disabled = jobBusy || (action === "resume" && !!data.superior_transcript);
                    button.addEventListener("click", () => {
                        if (action !== "cancel" || window.confirm("Cancel this transcription job? Existing checkpoints are retained.")) {
                            mutate(action, "job_id", job.job_id);
                        }
                    });
                    actions.append(button);
                }
                row.append(actions);
            }
            $("hosted-jobs").append(row);
        }
    } catch (error) {
        if (version === jobVersion) $("hosted-job-error").textContent = jobLabel(error.message);
    } finally {
        if (version === jobVersion) {
            $("hosted-refresh-jobs").disabled = jobBusy;
            scheduleJobRefresh();
        }
    }
}

function resetCatalog() {
    ++authEpoch;
    catalogReady = false;
    catalogRefreshQueued = false;
    books = [];
    bookIndex = new Map();
    selected.clear();
    companionCache = new Map();
    clearCompanions();
    observer?.disconnect();
    visibleBooks.clear();
    renderedHints.clear();
    renderedCovers.clear();
    signalCatalog("workbench:before-catalog");
    $("books").replaceChildren();
    if (!hosted) {
        $("unified-catalog-status").textContent = "Connect Audiobookshelf to load your library. Local projects remain available.";
        signalCatalog("workbench:catalog-rendered");
    } else $("search").value = "";
    $("error").textContent = "";
    updateActions();
}

function authControls() {
    const state = localAuth?.state;
    const connected = state === "connected";
    const ready = localAuth?.can_change && !authBusy;
    const canSignIn = ["unconfigured", "signed_out", "expired", "connecting"].includes(state);
    const address = $("local-url").value.trim();
    const insecure = /^http:\/\//i.test(address);
    const validAddress = /^https?:\/\/[^\s]+$/i.test(address);
    const canSignOut = connected || state === "expired" || Boolean(localAuth?.remembered);
    const signingOut = authDialogMode === "signout";
    $("local-login").hidden = signingOut || !canSignIn || authDialogMode === "result";
    $("local-signout").hidden = !signingOut || !canSignOut;
    $("local-signout-note").hidden = !signingOut || !canSignOut;
    $("local-signout").textContent = localAuth?.remembered ?
        (state === "signed_out" ? "Forget saved login" : "Sign out and forget") : "Sign out";
    $("local-auth-open").textContent = connected ? "Account" : "Sign in";
    $("local-auth-open").disabled = !state || authBusy || state === "connecting";
    $("local-signout-open").hidden = !canSignOut;
    $("local-signout-open").disabled = !ready;
    $("local-signout-open").textContent = state === "signed_out" && localAuth?.remembered ? "Forget login" : "Sign out";
    $("local-auth-close").disabled = authBusy;
    const summary = ({
        connected: localAuth?.remembered ? "Connected · remembered" : "Connected",
        signed_out: "Signed out", expired: "Session expired", connecting: "Connecting…",
        unconfigured: "Not connected"
    })[state] || "Checking connection…";
    $("local-auth-summary").textContent = summary + (localAuth?.remember_notice || localAuth?.connection_notice || (connected && !transcriptionReady()) ? " · See account" : "");
    $("local-auth-summary").title = localAuth?.remember_notice || localAuth?.connection_notice || (connected && !transcriptionReady() ? localAuth.transcription_error || "Transcription unavailable" : "");
    $("local-remember-option").hidden = !localAuth?.remember_available;
    $("local-remember").disabled = !ready || !localAuth?.remember_available;
    $("local-remember-note").textContent = localAuth?.operator_token ?
        "Save the backend Audiobookshelf session, HTTP consent and any supplied operator credential using system credential protection." :
        "Save the backend session securely for automatic sign-in on restart.";
    $("local-remember-status").textContent = localAuth?.remember_notice || "";
    $("local-connection-status").textContent = localAuth?.connection_notice || "";
    $("local-url").disabled = !ready || Boolean(localAuth?.address_locked);
    $("local-url-note").textContent = localAuth?.address_locked ?
        "This connection is bound to the current workspace or launch settings." :
        "The server address is saved on this computer after a successful sign-in.";
    $("local-signout").disabled = !ready;
    $("local-connect").disabled = !ready || !validAddress || (insecure && !$("local-http-confirm").checked);
    $("local-method").disabled = !ready;
    $("local-password-fields").hidden = $("local-method").value !== "password";
    $("local-token-field").hidden = $("local-method").value !== "token";
    $("local-operator-field").hidden = !localAuth?.operator_token;
    $("local-http-warning").hidden = !insecure;
    $("local-transcriber-content").hidden = !transcriptionReady();
    $("review-link").hidden = !transcriptionReady();
    for (const id of ["local-username", "local-password", "local-token", "local-operator", "local-http-confirm"]) {
        $(id).disabled = !ready;
    }
    updateActions();
}

function showLocalAuth(auth) {
    if (!auth) return;
    const previous = localAuth?.state;
    localAuth = auth;
    if (!$("local-auth").open) $("local-url").value = auth.abs_url || "";
    if (previous !== auth.state) {
        document.documentElement.dataset.absAuth = auth.state;
        document.dispatchEvent(new Event("workbench:abs-auth"));
        resetCatalog();
        if (auth.state === "connected") $("local-auth-error").textContent = "";
    }
    $("local-auth-status").textContent = ({
        connected: auth.remembered ? "Connected · session remembered on this device." :
            "Connected. Audiobookshelf credentials are held in Workbench memory.",
        signed_out: "Sign in to Audiobookshelf for transcription and automatic audiobook delivery. Local-only narration does not require sign-in.",
        expired: "Audiobookshelf access expired. Sign in again when the current operation finishes.",
        connecting: "Connecting to the configured servers…",
        unconfigured: "Enter your Audiobookshelf server address, username and password."
    })[auth.state] || "Connection unavailable.";
    if (auth.abs_url && auth.state === "connected") $("local-auth-status").textContent += " Server: " + auth.abs_url;
    if (auth.state === "connected" && !transcriptionReady()) {
        $("local-auth-status").textContent += " Transcription unavailable: " + (auth.transcription_error || "Reconnect to retry.");
    }
    authControls();
    if (auth.state === "connected" && !catalogReady && previous !== "connected" &&
        !$("transcriber-panel").hidden) refresh();
}

function clearSecrets() {
    for (const id of ["local-username", "local-password", "local-token", "local-operator"]) $(id).value = "";
    $("local-http-confirm").checked = false;
    $("local-remember").checked = false;
}

function initLocalAuth() {
    const dialog = $("local-auth");
    function openAuth(mode) {
        authDialogMode = mode;
        $("local-url").value = localAuth?.abs_url || "";
        $("local-auth-title").textContent = mode === "signout" ?
            ($("local-signout-open").textContent === "Forget login" ? "Forget saved login?" : "Sign out of Audiobookshelf?") :
            localAuth?.state === "connected" ? "Audiobookshelf account" : "Connect Audiobookshelf";
        $("local-auth-error").textContent = "";
        authControls();
        if (!dialog.open) dialog.showModal();
    }
    $("local-auth-open").addEventListener("click", () => openAuth("account"));
    $("local-signout-open").addEventListener("click", () => openAuth("signout"));
    $("local-auth-close").addEventListener("click", () => {
        if (!authBusy) dialog.close();
    });
    dialog.addEventListener("cancel", event => {
        if (authBusy) event.preventDefault();
    });
    dialog.addEventListener("close", () => {
        authDialogMode = "account";
        clearSecrets();
        authControls();
    });
    $("local-method").addEventListener("change", () => {
        clearSecrets();
        authControls();
    });
    $("local-url").addEventListener("input", () => {
        clearSecrets();
        authControls();
    });
    $("local-http-confirm").addEventListener("change", authControls);
    $("local-login").addEventListener("submit", async event => {
        event.preventDefault();
        if ($("local-login").hidden || $("local-connect").disabled || authBusy) return;
        const method = $("local-method").value;
        const value = {method, abs_url: $("local-url").value.trim(), allow_insecure: $("local-http-confirm").checked,
            remember: Boolean(localAuth?.remember_available && $("local-remember").checked)};
        if (method === "password") {
            value.username = $("local-username").value;
            value.password = $("local-password").value;
        } else value.token = $("local-token").value;
        if (localAuth?.operator_token) value.operator_token = $("local-operator").value;
        authBusy = true;
        $("local-auth-error").textContent = "";
        $("local-auth-status").textContent = "Connecting to the configured servers…";
        authControls();
        const body = JSON.stringify(value);
        clearSecrets();
        try {
            await api("/api/auth/login", {method: "POST", headers: {"Content-Type": "application/json"}, body});
            dialog.close();
        } catch (error) {
            $("local-auth-error").textContent = error.message;
        } finally {
            authBusy = false;
            authControls();
        }
    });
    $("local-signout").addEventListener("click", async () => {
        if ($("local-signout").hidden || $("local-signout").disabled || authBusy) return;
        authBusy = true;
        $("local-auth-error").textContent = "";
        authControls();
        try {
            const result = await api("/api/auth/logout", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
            authDialogMode = "result";
            $("local-auth-title").textContent = "Signed out";
            showLocalAuth({...localAuth, state: "signed_out", remembered: false, remember_notice: result.notice || ""});
        } catch (error) {
            $("local-auth-error").textContent = error.message;
        } finally {
            authBusy = false;
            clearSecrets();
            authControls();
        }
    });
}

if (hosted) {
    document.title = "FitBaus Transcriber | Workbench";
    $("brand").textContent = "FITBAUS / TRANSCRIBER";
    $("title").textContent = "Workbench";
    $("description").textContent = "Browse your library and prepare audiobooks using available server CPU models.";
    $("footer").textContent = "Hosted jobs use the existing background scheduler and yield to live transcription. Sign in again and resume if source authorization expires. GPU execution and enrichment remain available through local operator workflows.";
    $("hosted-execution").hidden = false;
    $("hosted-refresh-jobs").addEventListener("click", () => refreshJobs());
    $("logout").hidden = false;
    $("logout").addEventListener("click", async () => {
        try {
            await api("/logout", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
            location.replace("/workbench/login");
        } catch (error) {
            $("error").textContent = error.message;
        }
    });
}
if (hosted) refresh();
else {
    initLocalAuth();
    document.addEventListener("workbench:remote-indexed", event => {
        if (localAuth?.state === "connected" && !bookIndex.has(event.detail)) refresh();
    });
    status();
}
