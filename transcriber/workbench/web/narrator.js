import {IndexWatch} from "./narrator-index.mjs";

const $ = id => document.getElementById(id);
let indexRows = new Map();
let indexChecking = false;
let indexAuthState = document.documentElement.dataset.absAuth || "";
let indexAuthEpoch = 0;
let recentDelivery = "";
const indexWatch = new IndexWatch();
let current = null;
let sectionReady = false;
let working = false;
let uploading = false;
let configured = false;
let sectionVersion = 0;
let audioKey = "";
let activePreview = null;
let requestVersion = 0;
let refreshing = false;
let bookSelection = [];
let activeBook = null;
let recovery = null;
let restoredSelection = null;
let recoveryError = null;
let restoredIntent = null;
let restoredMastered = false;
let destinationPreference = null;
let lastLifecycleKey = "";

function restoredSelectionMatches() {
    return restoredSelection?.join(",") === bookSelection.join(",");
}

function selectionAlreadyMastered() {
    return Boolean((restoredMastered && restoredSelectionMatches()) ||
        (activeBook?.state === "ready" && activeBook.book &&
            activeBook.sections.map(section => section.index).join(",") === bookSelection.join(",")));
}

function restoreDestination(intent) {
    if (!intent) return;
    $("book-deliver").checked = intent.mode !== "local";
    $("book-local").checked = intent.mode === "local";
    if (intent.mode !== "local") {
        const desired = intent.mode === "api" ? intent.destination_key : "legacy";
        if (desired !== (destinationPreference ?? $("abs-destination").value)) {
            $("book-license").checked = false;
            $("delivery-approval").checked = false;
        }
        destinationPreference = desired;
        renderDestinations();
    }
}

function matchingRecovery() {
    return recovery && bookSelection.join(",") === recovery.selection.join(",") ? recovery : null;
}
function completedChapterSource() {
    const candidates = [activeBook, recovery];
    for (const book of candidates) {
        if (!book || !book.job_id || !["interrupted", "failed", "cancelled"].includes(book.state)) continue;
        const complete = book.sections.filter(s => s.completed_segments === s.segment_count).map(s => s.index);
        if (complete.length && complete.length < book.sections.length) return {book, complete};
    }
    return null;
}

function matchingChapterRecovery() {
    const saved = matchingRecovery();
    if (saved && saved.completed_segments === saved.segment_count) return null;
    if (restoredSelectionMatches() && restoredIntent?.recovery_job)
        return {book: {job_id: restoredIntent.recovery_job}};
    const candidate = completedChapterSource();
    if (!candidate || !bookSelection.length ||
            !bookSelection.every(index => candidate.complete.includes(index))) return null;
    return candidate;
}

let bookAudioKey = "";
let libraryKey = "";
let libraryLoading = false;
let deliveryBook = null;
let deliveryAvailable = false;
let automaticDeliveryConfigured = false;
let legacyConfigured = false;
let legacyAvailable = false;
let apiDestinations = [];
let readableDestinationKeys = [];
let destinationEpoch = 0;

function signalProjects(name) {
    if (typeof Event === "function" && typeof document.dispatchEvent === "function")
        document.dispatchEvent(new Event(name));
}

function setReadableKeys(keys) {
    readableDestinationKeys = keys;
    document.documentElement.dataset.workbenchReadableKeys = JSON.stringify(keys);
    signalProjects("workbench:scope-changed");
}

function projectActionRoot() {
    return $("unified-library") || $("library-books");
}
let destinationDiscovery = "idle";
let destinationFailure = "";

function apiDestination() {
    const key = $("abs-destination").value;
    return apiDestinations.some(row => row.key === key) ? key : "";
}

function selectDestination() {
    const legacy = $("abs-destination").value === "legacy";
    automaticDeliveryConfigured = Boolean(apiDestination()) || (legacy && legacyConfigured);
    deliveryAvailable = Boolean(apiDestination()) || (legacy && legacyAvailable);
}

function renderDestinations() {
    const select = $("abs-destination");
    const previous = select.value;
    const desired = destinationPreference ?? previous;
    const temporary = ["loading", "error"].includes(destinationDiscovery);
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Choose a private audiobook library";
    const rows = [placeholder];
    for (const row of apiDestinations) {
        const option = document.createElement("option");
        option.value = row.key;
        option.textContent = row.label;
        rows.push(option);
    }
    if (legacyConfigured) {
        const option = document.createElement("option");
        option.value = "legacy";
        option.textContent = "Configured shared folder (legacy)";
        rows.push(option);
    }
    select.replaceChildren(...rows);
    select.value = desired && rows.some(row => row.value === desired) ? desired :
        !desired && apiDestinations.length === 1 ? apiDestinations[0].key : "";
    selectDestination();
    if (desired && !select.value) destinationPreference = desired;
    if (select.value !== previous &&
            !(desired && (select.value === desired || (temporary && !select.value)))) {
        $("book-license").checked = false;
        $("delivery-approval").checked = false;
    }
    if (!select.value && desired && !temporary) {
        $("book-license").checked = false;
        $("delivery-approval").checked = false;
    }
}

async function refreshDestinations() {
    const epoch = ++destinationEpoch;
    apiDestinations = [];
    setReadableKeys([]);
    const note = $("abs-destination-status");
    destinationFailure = "";
    if (indexAuthState !== "connected") {
        $("book-license").checked = false;
        $("delivery-approval").checked = false;
        destinationDiscovery = "signed_out";
        renderDestinations();
        note.textContent = "Connect Audiobookshelf above to discover libraries.";
        controls();
        await refreshLibrary();
        return;
    }
    destinationDiscovery = "loading";
    note.textContent = "Checking libraries and upload permission…";
    selectDestination();
    controls();
    try {
        const data = await api("destinations");
        if (epoch !== destinationEpoch) return;
        apiDestinations = Array.isArray(data.destinations) ? data.destinations : [];
        setReadableKeys(Array.isArray(data.readable_keys) ? data.readable_keys : []);
        destinationDiscovery = apiDestinations.length ? "ready" : "empty";
        note.textContent = apiDestinations.length ?
            "Choose an authorized private library. Delivery uses your current login." :
            "No eligible book folders found. Check your account's upload permission and library access.";
    } catch (failure) {
        if (epoch !== destinationEpoch) return;
        destinationDiscovery = "error";
        destinationFailure = failure.message;
        note.textContent = failure.message;
    }
    renderDestinations();
    controls();
    await refreshLibrary();
}

function destinationNotice() {
    if (destinationDiscovery === "loading") return "Checking Audiobookshelf libraries and upload permission…";
    if (destinationDiscovery === "error") return "Library discovery failed: " + destinationFailure;
    if (destinationDiscovery === "empty") return "No eligible book folders found. Check upload permission and library access.";
    if (indexAuthState === "connected") return "Select a private audiobook library in Audiobookshelf destination.";
    return "Connect Audiobookshelf above.";
}

function proposalDestination(local) {
    if (!local?.automatic_delivery) return null;
    return apiDestinations.find(row => row.key === local.destination_key) || null;
}

function proposalDestinationReady(local) {
    return !local?.automatic_delivery || Boolean(proposalDestination(local));
}

function derivedTagNote(delivery) {
    if (delivery?.phase !== "indexed") return "";
    if (delivery.derived_tag === "confirmed") return " · Derived-edition tag confirmed";
    if (delivery.derived_tag === "missing") return " · Derived-edition tag missing in Audiobookshelf; check metadata settings";
    return " · Derived-edition tag not confirmed";
}

function deliveryStatus(state, key, phase = state) {
    const labels = {
        indexed: "Audiobook and EPUB verified in Audiobookshelf",
        pending: "Waiting for backend delivery",
        attempting: "Backend checking or transferring saved audiobook",
        transferred: "Transferred · waiting for index and integrity confirmation",
        uncertain: "Upload interrupted or unconfirmed · checking remote copy",
        not_indexed: "Waiting for Audiobookshelf indexing",
        incomplete: "Remote item is missing expected files · local copy retained",
        occupied: "Remote folder is occupied · nothing overwritten; inspect Audiobookshelf",
        conflict: "Remote content conflicts with saved audiobook · inspect Audiobookshelf",
        settling: "Checking that the interrupted upload is absent before retry",
        upgrade_required: "Automatic retry requires Audiobookshelf 2.39 or later (2.x)",
        upload_denied: "Upload permission unavailable · restore access to approved library",
        legacy_hold: "Older interrupted delivery has no retry history · manual review required",
        retry_exhausted: "Upload attempts exhausted · local copy retained",
        exhausted: "Automatic checks exhausted · inspect Audiobookshelf; local copy retained",
        sign_in: "Sign in to the approved Audiobookshelf account",
        unavailable: "Audiobookshelf unavailable · waiting to reconnect",
        inconclusive: "Remote verification inconclusive · local copy retained",
        blocked: "Delivery blocked · check saved approval, files and destination",
        invalid: "Delivery records could not be verified · local files protected"
    };
    if (phase !== "indexed" && !["conflict", "exhausted", "retry_exhausted", "legacy_hold", "invalid", "blocked"].includes(state)) {
        if (indexAuthState !== "connected") return labels.sign_in;
        if (key && ["ready", "empty"].includes(destinationDiscovery)) {
            if (!readableDestinationKeys.includes(key) && !apiDestinations.some(row => row.key === key))
                return "Approved account or library unavailable · reconnect with the original account and library";
            if (phase === "pending" && !apiDestinations.some(row => row.key === key))
                return labels.upload_denied;
        }
        if (destinationDiscovery === "error" && state === "pending")
            return "Cannot discover Audiobookshelf libraries · refresh connection";
    }
    return labels[state] || "Delivery needs attention · local copy retained";
}

function canDeliverBook(book) {
    if (!book || book.local_audio === false || !deliveryAvailable) return false;
    const key = apiDestination();
    if (book.saved_derived) return Boolean(key && book.can_deliver && indexAuthState === "connected" &&
        (!book.destination_key || key === book.destination_key) &&
        (!book.approved_picker || key === book.approved_picker));
    if (["invalid", "destination_changed"].includes(book.delivery)) return false;
    if (book.api_delivery) return Boolean(key && key === book.api_delivery.key);
    const intent = book.production_intent;
    if (intent?.mode === "api") return key === intent.destination_key;
    if (intent?.mode === "filesystem") return $("abs-destination").value === "legacy";
    if (key) return book.delivery === "local";
    return true;
}

$("abs-destination").addEventListener("change", () => {
    destinationPreference = $("abs-destination").value;
    selectDestination();
    $("book-license").checked = false;
    $("delivery-approval").checked = false;
    closeDelivery();
    refreshLibrary();
});
$("abs-destination-refresh").addEventListener("click", refreshDestinations);
let delivering = false;
let libraryPlaying = "";
let lastBookReady = "";
let collectionRefreshQueued = false;
const expandedGroups = new Set();
let cleanupReview = null;
let cleanupBusy = false;
let cleanupPending = false;

function storageSize(bytes) {
    if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(2) + " GiB";
    if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MiB";
    if (bytes >= 1024) return (bytes / 1024).toFixed(1) + " KiB";
    return bytes + " B";
}

function storageRequest(body) {
    return api("storage", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body)});
}

function closeCleanup() {
    cleanupReview = null;
    $("cleanup-panel").hidden = true;
    $("cleanup-confirm").disabled = true;
    controls();
}

async function reviewCleanup(kind, identity, label) {
    if (working || uploading || delivering || indexChecking || cleanupBusy || cleanupPending || cleanupReview) return;
    cleanupReview = null;
    cleanupBusy = true;
    closeDelivery();
    $("cleanup-panel").hidden = false;
    $("cleanup-title").textContent = label;
    $("cleanup-detail").textContent = "Checking storage ownership and calculating size…";
    $("cleanup-status").textContent = "";
    controls();
    $("cleanup-panel").scrollIntoView({block: "nearest"});
    try {
        const result = await storageRequest({action: "review", kind, identity});
        cleanupReview = result;
        $("cleanup-confirm").textContent = kind === "release" ? "Verify remote files and release local audio" : "Delete reviewed local files";
        $("cleanup-detail").textContent = kind === "release" ?
            storageSize(result.bytes) + " of local audio, mastered copies and " + result.job_count + " checkpoint jobs. " +
            "Audiobookshelf will be checked again before removing these local files. Your source EPUB, project, and publication records stay here. " +
            "Audiobookshelf is not modified. Local playback and download will no longer be available." :
            storageSize(result.bytes) + " of local files · " +
            result.project_count + " saved plans · " + result.job_count + " checkpoint jobs · " +
            result.output_count + " mastered audiobooks. This permanently removes the reviewed local files. " +
            "Audiobookshelf is not modified. The editor will close; other saved versions remain available.";
    } catch (failure) {
        $("cleanup-detail").textContent = failure.message;
    } finally {
        cleanupBusy = false;
        controls();
    }
}

function stopLocalPlayback() {
    libraryPlaying = "";
    for (const id of ["library-audio", "book-audio", "audio"]) {
        $(id).pause();
        $(id).removeAttribute("src");
        $(id).load();
    }
    $("library-player").hidden = true;
    $("library-download").removeAttribute("href");
}

async function commitCleanup(recoverOnly = false) {
    if (working || uploading || delivering || indexChecking || cleanupBusy || (!recoverOnly && !cleanupReview)) return;
    const review = cleanupReview;
    cleanupBusy = true;
    ++requestVersion;
    stopLocalPlayback();
    controls();
    $("cleanup-status").textContent = recoverOnly ? "Recovering local storage…" :
        review.kind === "release" ? "Verifying remote M4B and EPUB before releasing local audio…" : "Removing reviewed local files…";
    try {
        const result = await storageRequest(recoverOnly ? {action: "recover"} :
            {action: "delete", kind: review.kind, identity: review.identity, token: review.token, confirm: true});
        cleanupPending = result.cleanup_pending === true;
        closeCleanup();
        showSource(null, true);
        showBook(null);
        $("cleanup-status").textContent = cleanupPending ?
            "Local storage cleanup pending. Choose Recover cleanup." :
            recoverOnly ? "Storage cleanup recovered." : review.kind === "release" ?
                "Local audio released (" + storageSize(result.bytes) + "). Publication history retained." :
                "Local files deleted (" + storageSize(result.bytes) + ").";
    } catch (failure) {
        closeCleanup();
        $("cleanup-status").textContent = failure.message;
    } finally {
        cleanupBusy = false;
        controls();
        await refresh();
        await refreshLibrary();
    }
}

$("cleanup-confirm").addEventListener("click", () => commitCleanup());
$("cleanup-cancel").addEventListener("click", closeCleanup);
$("cleanup-recover").addEventListener("click", () => commitCleanup(true));

async function api(path, options) {
    const response = await fetch("/api/narrator/" + path, {cache: "no-store", ...options});
    const data = await response.json();
    if (!response.ok) {
        const failure = new Error(data.error || "Narrator request failed");
        failure.status = response.status;
        throw failure;
    }
    return data;
}

function error(message) {
    $("narrator-error").textContent = message || "";
    $("narrator-error").hidden = !message;
}

function statusError(message) {
    $("narrator-status-error").textContent = message || "";
    $("narrator-status-error").hidden = !message;
}

function activeProjectMatches(projectId) {
    return Boolean(projectId && working && activeBook?.project_id === projectId &&
        ["checking", "running", "pausing", "paused", "cancelling", "assembling"].includes(activeBook.state));
}

function viewProduction() {
    if ($("production-editor")) $("production-editor").open = true;
    $("book-output").scrollIntoView({block: "start"});
}

function stoppedProject() {
    return !working && activeBook?.project_id && !activeBook.book &&
        ["failed", "cancelled"].includes(activeBook.state) ? activeBook.project_id : null;
}

function controls() {
    const busy = working || uploading || delivering || cleanupBusy || cleanupPending || Boolean(cleanupReview);
    $("book-local-edition-prepare").disabled = busy || !activeBook?.local_edition_available;
    $("book-local-edition-build").disabled = busy || !activeBook?.local_edition?.can_complete ||
        activeBook.local_edition.state !== "proposal" || !proposalDestinationReady(activeBook.local_edition) ||
        !$("book-local-edition-approval").checked;
    $("book-experimental-create").disabled = busy || !activeBook?.experimental_preview_available ||
        activeBook.experimental_preview?.state === "building";
    const storageBusy = working || uploading || delivering || indexChecking || cleanupBusy;
    $("cleanup-confirm").disabled = storageBusy || cleanupPending || !cleanupReview ||
        (cleanupReview.kind === "release" && indexAuthState !== "connected");
    $("cleanup-cancel").disabled = cleanupBusy;
    $("cleanup-recover").disabled = storageBusy || !cleanupPending;
    for (const button of projectActionRoot().querySelectorAll(".delete-project")) button.disabled = busy || indexChecking;
    for (const button of projectActionRoot().querySelectorAll(".release-audio")) button.disabled = busy || indexChecking || indexAuthState !== "connected";
    $("delivery-confirm").disabled = busy || !canDeliverBook(deliveryBook) || !$("delivery-approval").checked;
    $("abs-destination").disabled = busy;
    $("abs-destination-refresh").disabled = busy;
    $("delivery-cancel").disabled = delivering;
    for (const button of projectActionRoot().querySelectorAll(".deliver-book")) button.disabled = busy || indexChecking;
    for (const button of projectActionRoot().querySelectorAll(".check-index")) button.disabled = busy || indexChecking;
    $("ebook").disabled = busy;
    if ($("new-ebook")) $("new-ebook").disabled = busy;
    $("prepare").disabled = busy || !$("ebook").files.length;
    $("clear-ebook").hidden = !current && !$("ebook").files.length;
    $("clear-ebook").disabled = busy || indexChecking || $("clear-ebook").hidden;
    $("sections").disabled = busy;
    $("budget").disabled = busy;
    $("reviewed").disabled = busy || !sectionReady;
    $("license").disabled = busy || !sectionReady;
    $("generate").disabled = busy || !configured || !sectionReady || !$("reviewed").checked || !$("license").checked;
    const selectable = current ? current.sections.filter(r => r.eligible) : [];
    const chosen = bookSelection.filter(i => selectable.some(r => r.index === i));
    $("book-all").disabled = busy || !selectable.length;
    for (const button of projectActionRoot().querySelectorAll(".restore-project")) {
        const live = activeProjectMatches(button.dataset.projectId);
        button.disabled = !live && busy;
    }
    $("book-none").disabled = busy || !chosen.length;
    $("book-reviewed").disabled = busy || !chosen.length;
    $("book-license").disabled = busy || !chosen.length;
    const sendToAbs = $("book-deliver").checked;
    const destinationBlocked = sendToAbs && !automaticDeliveryConfigured;
    $("book-deliver").disabled = busy;
    $("book-local").disabled = busy;
    $("book-delivery-rights").hidden = !sendToAbs;
    const selectedDestination = apiDestinations.find(row => row.key === apiDestination());
    $("book-deliver-note").textContent = destinationBlocked ? destinationNotice() :
        sendToAbs ? "After mastering, the M4B and complete EPUB are transferred automatically to " +
            (selectedDestination?.label || "the configured private library") + ". A local copy is retained." :
        "The M4B is saved on this computer only.";
    $("book-destination-link").hidden = !sendToAbs;
    $("book-destination-link").textContent = destinationBlocked ? "Choose or refresh library" : "Change library";
    $("book-deliver-note").classList.toggle("destination-blocked", destinationBlocked);
    const saved = matchingRecovery();
    const blocked = recoveryError && restoredSelection?.join(",") === bookSelection.join(",");
    const chapterSource = completedChapterSource();
    const finish = matchingChapterRecovery();
    const allCompletedSelected = chapterSource && bookSelection.length === chapterSource.complete.length &&
        bookSelection.every(index => chapterSource.complete.includes(index));
    $("book-completed-recovery").hidden = busy || !chapterSource || Boolean(allCompletedSelected);
    $("book-use-completed").disabled = busy || !chapterSource || Boolean(allCompletedSelected);
    if (chapterSource) {
        const remaining = chapterSource.book.sections.length - chapterSource.complete.length;
        $("book-completed-note").textContent = chapterSource.complete.length + " of " + chapterSource.book.sections.length +
            " chapters fully narrated. Skip " + remaining + " unfinished " + (remaining === 1 ? "chapter" : "chapters") +
            " to avoid further narration.";
    }
    const mastered = selectionAlreadyMastered();
    const readyToMaster = saved && saved.completed_segments === saved.segment_count;
    $("book-create").textContent = readyToMaster ? "Master saved audio" : saved ? "Resume audiobook" : "Create audiobook";
    $("book-create").title = readyToMaster ? "Verify the saved audio and master it without starting Breeze." : saved ?
        "Continue narrating the unfinished segments of the selected chapters, then assemble the audiobook." :
        "Narrate the selected chapters, reusing matching saved audio, then assemble the audiobook.";
    $("book-create-help").textContent = readyToMaster ?
        "All segments are saved. Verify and master them without new GPU synthesis." : saved ?
        "Continue narrating unfinished segments, then assemble the M4B." :
        "Narrates the selected chapters in reading order, reusing matching saved audio.";
    $("book-create").hidden = Boolean(finish) || mastered;
    $("book-create-help").hidden = Boolean(finish) || mastered;
    $("book-finish").hidden = !finish || mastered;
    $("book-finish-help").hidden = !finish || mastered;
    $("book-mastered-note").hidden = !mastered;
    $("book-finish").disabled = busy || !configured || destinationBlocked || !finish || mastered || Boolean(blocked) || !$("book-reviewed").checked || !$("book-license").checked;
    $("book-recovery").hidden = !saved || busy;
    if (saved && !busy) {
        const percent = Math.round(100 * saved.completed_segments / saved.segment_count);
        $("book-recovery-text").textContent = percent + "% · " + saved.completed_segments + " of " + saved.segment_count + " segments saved";
        $("book-recovery-progress").max = saved.segment_count;
        $("book-recovery-progress").value = saved.completed_segments;
    }
    $("book-create").disabled = busy || !configured || destinationBlocked || !chosen.length || !$("book-reviewed").checked || !$("book-license").checked || Boolean(blocked) || Boolean(finish) || mastered;
    if (!activeBook || activeBook.state === "interrupted") {
        if (saved !== activeBook) showBook(saved);
    }
    const book = activeBook;
    $("selection-count").textContent = chosen.length + " of " + selectable.length + " eligible chapters selected";
    const canPause = book?.state === "running";
    const canResume = book?.state === "paused";
    const canStop = ["checking", "running", "paused", "pausing"].includes(book?.state);
    $("book-job-actions").hidden = !canPause && !canResume && !canStop;
    $("book-pause").hidden = !canPause;
    $("book-resume").hidden = !canResume;
    $("book-cancel").hidden = !canStop;
    $("book-pause").disabled = !canPause;
    $("book-review-saved").hidden = !stoppedProject();
    $("book-review-saved").disabled = busy;
    for (const input of $("book-sections").querySelectorAll("input, button")) {
        const row = current?.sections.find(s => s.index === Number(input.closest(".narrator-chapter-row").dataset.index));
        input.disabled = busy || !row?.eligible || (input.tagName === "BUTTON" && row.preview_eligible === false);
    }
    $("book-resume").disabled = !book || book.state !== "paused";
    $("book-cancel").disabled = !book || !["checking", "running", "paused", "pausing"].includes(book.state);
}

function showSource(source, force = false) {
    if (!force && source?.manifest_sha256 === current?.manifest_sha256) return;
    current = source;
    if (source && $("production-editor")) $("production-editor").open = true;
    ++sectionVersion;
    sectionReady = false;
    bookSelection = source ? source.sections.filter(r => r.eligible && !r.back_matter).map(r => r.index) : [];
    $("book-reviewed").checked = false;
    $("book-license").checked = false;
    $("book-deliver").checked = true;
    activeBook = null;
    recovery = restoredSelection = recoveryError = restoredIntent = null;
    restoredMastered = false;
    bookAudioKey = "";
    $("book-audio").pause();
    $("book-audio").removeAttribute("src");
    $("book-audio").load();
    $("book-output").hidden = true;
    $("review").hidden = !source;
    $("audiobook").hidden = !source;
    $("book-title").textContent = source ? source.title || "Untitled ebook" : "Choose an ebook";
    $("book-author").textContent = source?.author || "";
    $("book").textContent = source ? source.word_count.toLocaleString() + " words · " + source.sections.length + " sections" : "Select an EPUB to begin.";
    $("book-art").hidden = !source;
    $("cover").hidden = !source?.has_cover;
    $("cover-fallback").hidden = Boolean(source?.has_cover);
    if (source?.has_cover) $("cover").src = "/api/narrator/cover/" + source.manifest_sha256;
    else $("cover").removeAttribute("src");
    $("sections").replaceChildren();
    $("reviewed").checked = false;
    $("license").checked = false;
    $("text").textContent = "";
    $("findings").textContent = "";
    if (!source) {
        $("review").open = false;
        renderBookSections(true);
        return;
    }
    const placeholder = new Option("Select a section", "");
    placeholder.disabled = true;
    placeholder.selected = true;
    $("sections").append(placeholder);
    for (const row of source.sections) {
        const option = new Option(row.title + " · " + row.word_count + " words" +
            (row.preview_eligible === false ? " · preview unavailable" : ""), row.index);
        option.disabled = !row.eligible || row.preview_eligible === false;
        $("sections").append(option);
    }
    bookSectionsKey = "";
    renderBookSections();
}

let bookSectionsKey = "";
function renderBookSections(force = false) {
    const key = (current?.manifest_sha256 || "") + "|" + (working || uploading) + "|" + bookSelection.join(",");
    if (!force && key === bookSectionsKey) return;
    bookSectionsKey = key;
    $("book-sections").replaceChildren();
    if (!current) return;
    for (const row of current.sections) {
        const label = document.createElement("label");
        label.className = "enrichment-option";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.value = String(row.index);
        box.disabled = !row.eligible || working || uploading;
        box.checked = bookSelection.includes(row.index);
        box.addEventListener("change", () => {
            const index = Number(box.value);
            bookSelection = box.checked ? [...new Set([...bookSelection, index])].sort((a, b) => a - b)
                                        : bookSelection.filter(i => i !== index);
            $("book-reviewed").checked = false;
            controls();
        });
        const text = document.createElement("span");
        text.textContent = row.title;
        const meta = document.createElement("small");
        meta.textContent = row.word_count.toLocaleString() + " words" +
            (row.back_matter ? " · Back matter" : "") +
            (!row.eligible ? " · unavailable" : row.preview_eligible === false ? " · preview exceeds size limit" : "");
        text.append(meta);
        label.append(box, text);
        const line = document.createElement("div");
        line.className = "narrator-chapter-row";
        line.dataset.index = String(row.index);
        line.append(label);
        const preview = document.createElement("button");
        preview.type = "button";
        preview.className = "secondary";
        preview.textContent = "Review";
        preview.disabled = box.disabled || row.preview_eligible === false;
        preview.addEventListener("click", () => {
            $("review").open = true;
            $("sections").value = String(row.index);
            loadSection();
        });
        line.append(preview);
        $("book-sections").append(line);
    }
}

function formatTime(seconds) {
    if (seconds === null || seconds === undefined) return "—";
    const total = Math.max(0, Math.round(seconds));
    if (total >= 3600) return Math.floor(total / 3600) + "h " + String(Math.floor(total / 60) % 60).padStart(2, "0") + "m";
    return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0");
}

const reviewReasons = {
    omission: "words missing", repetition: "repeated words", mismatch: "wording differs from the text",
    "duration-short": "too short, possibly cut off", "duration-long": "too long, possibly looping",
    "token-limit": "stopped at the generation limit", silence: "long silence", "over-cap": "longer than 60 s",
    unscorable: "could not be checked", "edge-omission": "first or last words missing (confirmed twice)",
    "edge-uncertain": "first or last words unclear; listen before accepting",
    "edge-word-missing": "a first or last word seems missing (heard twice); listen before accepting",
    "words-missing": "words missing (confirmed)", "words-repeated": "repeated words (confirmed)",
    "words-added": "extra words (confirmed)", "word-wrong": "a wrong word (confirmed)",
    "number-wrong": "a wrong number (confirmed)",
    "readings-disagree": "something sounds different, but not in both checks; listen before accepting",
    "name-uncertain": "a name or rare word sounds different; listen before accepting",
    "word-ending": "a word ending sounds different; listen before accepting",
    "reference-mark-missing": "a small reference number was not spoken; listen before accepting"};

let reviewSignature = "";
let reviewOpen = null;

function showExperimentalPreview(book) {
    const preview = book?.experimental_preview;
    const ready = preview?.state === "ready" && Boolean(book?.job_id && preview.preview_id);
    const visible = book?.state === "needs_review" && (book.experimental_preview_available || ready || preview?.state === "building");
    $("book-experimental-preview").hidden = !visible;
    $("book-experimental-create").hidden = ready || !book?.experimental_preview_available;
    $("book-experimental-create").disabled = working || uploading || delivering || cleanupBusy || cleanupPending ||
        Boolean(cleanupReview) || preview?.state === "building";
    $("book-experimental-status").textContent = preview?.state === "building" ? "Assembling local preview…" :
        preview?.state === "failed" ? preview.error : ready ?
        "Saved experimental snapshot · " + preview.needs_review + " passages awaited review when assembled. " +
        "This snapshot does not change if you review or regenerate passages later." : "";
    $("book-experimental-files").hidden = !visible || !ready;
    const player = $("book-experimental-audio");
    const base = ready && visible ? "/api/narrator/experimental-preview/" + book.job_id + "/" + preview.preview_id : "";
    if (base) {
        if (player.getAttribute("src") !== base + "/audio") player.src = base + "/audio";
        $("book-experimental-download").href = base + "/audio";
        $("book-experimental-notes").href = base + "/notes";
    } else if (player.hasAttribute("src")) {
        player.pause();
        player.removeAttribute("src");
        player.load();
        $("book-experimental-download").removeAttribute("href");
        $("book-experimental-notes").removeAttribute("href");
    }
}

$("book-experimental-create").addEventListener("click", async () => {
    if (!activeBook?.experimental_preview_available || working) return;
    $("book-experimental-create").disabled = true;
    try {
        await api("experimental-preview", {method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({job_id: activeBook.job_id})});
        working = true;
        error("");
        await refresh();
    } catch (failure) {
        error(failure.message);
    } finally {
        controls();
    }
});

let localEditionSignature = "";
function showLocalEdition(book) {
    const local = book?.local_edition;
    const visible = book?.state === "needs_review" && (book.local_edition_available || local?.state === "ready");
    $("book-local-edition").hidden = !visible;
    const proposal = visible && local?.state === "proposal";
    const ready = visible && local?.state === "ready";
    $("book-local-edition-prepare").hidden = !visible || ready || (proposal && local.can_complete) || ["preparing", "building"].includes(local?.state);
    $("book-local-edition-proposal").hidden = !proposal;
    $("book-local-edition-files").hidden = !ready;
    const signature = proposal ? book.job_id + ":" + local.proposal_sha256 : "";
    if (signature !== localEditionSignature) {
        localEditionSignature = signature;
        $("book-local-edition-approval").checked = false;
        $("book-local-edition-findings").replaceChildren(...(proposal ? local.findings.map(f => {
            const p = document.createElement("p");
            p.textContent = "Passage " + (f.segment_index + 1) + ", piece " + (f.piece + 1) + " · " +
                (f.status === "blocked" ? "No eligible audio" : f.status === "repair-candidate" ?
                    "Targeted repair candidate" : "Attempt " + (f.attempt + 1) + " · " + f.status) +
                " · " + f.reasons.join(", ") + " · " + f.text +
                (f.transcript ? " | Recognizer: " + f.transcript : "");
            return p;
        }) : []));
    }
    const counts = local?.counts || {};
    $("book-local-edition-status").textContent = !visible ? "" : local?.state === "preparing" ?
        "Checking retained attempts and running bounded targeted repairs if needed…" : local?.state === "building" ? "Mastering and checking the local edition…" :
        local?.state === "failed" ? local.error : proposal ?
        (counts["parent-verifier"] || 0) + " already-passed pieces · " + (counts.uncertain || 0) +
        " uncertain · " + (counts["verifier-rejected"] || 0) + " verifier-rejected · " +
        (counts["repair-candidate"] || 0) + " repair candidates · " + (counts.blocked || 0) + " blocked. " + (local.can_complete ?
            "Unverified pieces require explicit assumption; they may contain errors." +
            (local.automatic_delivery ? (proposalDestination(local) ?
                " Approval also authorizes automatic delivery to " + proposalDestination(local).label + "." :
                " Approved Audiobookshelf destination unavailable. Reconnect or refresh libraries before approving.") : "") :
            "Repair blocked pieces before completing.") : ready ?
        "Local edition ready · " + (local.basis_counts["owner-assumed"] || 0) +
        " pieces accepted by assumption · " + (local.basis_counts["external-evidence"] || 0) +
        " repaired candidates. Neither is listening or production verification." +
        (local.delivery ? " · " + deliveryStatus(local.delivery.state, local.delivery.destination_key, local.delivery.phase) +
            derivedTagNote(local.delivery) : "") : "";
    $("book-local-edition-approval").disabled = !proposal || !local.can_complete || working || !proposalDestinationReady(local);
    const player = $("book-local-edition-audio");
    const url = ready ? "/api/narrator/local-edition/" + book.job_id + "/" + local.completion_id : "";
    if (url) {
        if (player.getAttribute("src") !== url) player.src = url;
        $("book-local-edition-download").href = url;
    } else if (player.getAttribute("src")) {
        player.pause();
        player.removeAttribute("src");
        player.load();
        $("book-local-edition-download").removeAttribute("href");
    }
}

async function localEditionAction(approve) {
    if (!activeBook?.local_edition_available || working) return;
    const body = {job_id: activeBook.job_id};
    if (approve) {
        const proposal = activeBook.local_edition;
        if (!proposal?.can_complete || proposal.state !== "proposal" || !proposalDestinationReady(proposal) ||
                !$("book-local-edition-approval").checked) return;
        body.proposal_sha256 = proposal.proposal_sha256;
        body.approve_assumption = true;
    }
    working = true;
    controls();
    try {
        await api(approve ? "local-edition-build" : "local-edition-prepare", {method: "POST",
            headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
        error("");
    } catch (failure) {
        error(failure.message);
        working = false;
    } finally {
        await refresh();
        controls();
    }
}
$("book-local-edition-prepare").addEventListener("click", () => localEditionAction(false));
$("book-local-edition-build").addEventListener("click", () => localEditionAction(true));
$("book-local-edition-approval").addEventListener("change", controls);

function showReview(book) {
    showExperimentalPreview(book);
    showLocalEdition(book);
    const reviewing = book.state === "needs_review";
    const passages = reviewing && Array.isArray(book.review) ? book.review : [];
    const resolved = reviewing ? (book.regenerating || []).length + (book.reviewed || []).length : 0;
    $("book-review").hidden = !reviewing;
    $("book-review-summary").textContent = passages.length ?
        (passages.length === 1 ? "1 passage" : passages.length + " passages") +
        " did not pass verification after every allowed attempt. No audio was accepted for " +
        (passages.length === 1 ? "it" : "them") + ", and the verified production audiobook will not be mastered with gaps. All attempts are kept." :
        reviewing ? "Every flagged passage has been accepted or queued for regeneration." : "";
    $("book-review-continue").hidden = !reviewing || !resolved;
    $("book-review-pending").textContent = reviewing && resolved ?
        [(book.reviewed || []).length ? (book.reviewed.length + " accepted after listening") : "",
         (book.regenerating || []).length ? (book.regenerating.length + " queued for regeneration") : ""]
            .filter(Boolean).join(" · ") : "";
    const signature = JSON.stringify([book.job_id, passages.map(p => p.index)]);
    if (signature !== reviewSignature) {
        reviewSignature = signature;
        $("book-review-passages").replaceChildren(...passages.map(passage => {
            const row = document.createElement("div");
            const name = document.createElement("span");
            const reasons = document.createElement("small");
            const open = document.createElement("button");
            const excerpt = passage.text.length > 140 ? passage.text.slice(0, 140) + "…" : passage.text;
            name.textContent = passage.section_title + " · passage " + (passage.index + 1) + ": " + excerpt;
            reasons.textContent = passage.reasons.map(reason => reviewReasons[reason] || reason).join(", ");
            open.type = "button";
            open.className = "secondary";
            open.textContent = "Review";
            open.addEventListener("click", () => openReview(book.job_id, passage.index));
            row.append(name, reasons, open);
            return row;
        }));
        if (reviewOpen && !passages.some(p => p.index === reviewOpen.index)) closeReview();
    }
    if (!reviewing) closeReview();
}

function closeReview() {
    reviewOpen = null;
    $("book-review-detail").hidden = true;
    $("book-review-pieces").replaceChildren();
}

async function openReview(job, index) {
    try {
        const detail = await api("review/" + job + "/" + index);
        reviewOpen = {job, index, detail};
        $("book-review-title").textContent = detail.section_title + " · passage " + (index + 1);
        $("book-review-reasons").textContent = "Flagged for: " +
            detail.reasons.map(reason => reviewReasons[reason] || reason).join(", ") +
            ". Listen to the attempts, then accept one per piece or ask for another round.";
        $("book-review-note").value = "";
        $("book-review-regenerate").textContent = "Regenerate (" + detail.regeneration_rounds_left + " left)";
        $("book-review-regenerate").disabled = detail.regeneration_rounds_left < 1 ||
            Boolean(detail.pending && detail.pending.action !== "regenerate");
        $("book-review-pieces").replaceChildren(...detail.pieces.map(piece => {
            const box = document.createElement("fieldset");
            const legend = document.createElement("legend");
            const text = document.createElement("p");
            legend.textContent = "Piece " + (piece.piece + 1) + (piece.content_class === "structured" ? " · list" : "");
            text.textContent = piece.text;
            box.append(legend, text);
            const chosen = piece.attempts.findIndex(a => a.outcome === "passed" && a.manual_approval_allowed !== false);
            piece.attempts.forEach((attempt, position) => {
                const row = document.createElement("div");
                const label = document.createElement("label");
                const choice = document.createElement("input");
                const play = document.createElement("button");
                const heard = document.createElement("small");
                choice.type = "radio";
                choice.name = "review-piece-" + piece.piece;
                choice.value = attempt.attempt;
                choice.checked = position === chosen;
                choice.disabled = attempt.manual_approval_allowed === false;
                label.append(choice, " Attempt " + (attempt.attempt + 1) + " · " + attempt.precision.toUpperCase() +
                    " · " + attempt.audio_s.toFixed(1) + " s · " + (attempt.outcome === "passed" ? "passed" :
                    attempt.reasons.map(reason => reviewReasons[reason] || reason).join(", ")) +
                    (choice.disabled ? " · Cannot approve" : ""));
                play.type = "button";
                play.className = "secondary";
                play.textContent = "Listen";
                play.addEventListener("click", () => {
                    const audio = document.createElement("audio");
                    audio.controls = true;
                    audio.src = "/api/narrator/attempt/" + job + "/" + index + "/" + piece.piece + "/" + attempt.attempt;
                    play.replaceWith(audio);
                    audio.play().catch(() => {});
                });
                heard.textContent = attempt.transcript ? "Heard: " + attempt.transcript : "";
                row.append(label, play, heard);
                box.append(row);
            });
            return box;
        }));
        $("book-review-detail").hidden = false;
        error("");
    } catch (failure) {
        error(failure.message);
    }
}

async function reviewAction(path, body) {
    try {
        await api(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
        closeReview();
        reviewSignature = "";
        error("");
        await refresh();
    } catch (failure) {
        error(failure.message);
    }
}

$("book-review-close").addEventListener("click", closeReview);
$("book-review-accept").addEventListener("click", () => {
    if (!reviewOpen) return;
    const choices = reviewOpen.detail.pieces.map(piece =>
        document.querySelector('input[name="review-piece-' + piece.piece + '"]:checked'));
    if (choices.some(choice => !choice)) return error("Choose one attempt for every piece of the passage.");
    if (!$("book-review-note").value.trim()) return error("Describe what you checked before accepting.");
    reviewAction("review-accept", {job_id: reviewOpen.job, index: reviewOpen.index,
        choices: reviewOpen.detail.cuda ? choices.map((choice, i) => {
            const piece = reviewOpen.detail.pieces[i];
            const attempt = piece.attempts.find(a => a.attempt === Number(choice.value));
            return {piece: piece.piece, attempt: attempt.attempt, audio_sha256: attempt.audio_sha256,
                verification_sha256: attempt.verification_sha256};
        }) : choices.map(choice => Number(choice.value)), note: $("book-review-note").value});
});
$("book-review-regenerate").addEventListener("click", () => {
    if (reviewOpen) reviewAction("review-regenerate", {job_id: reviewOpen.job, index: reviewOpen.index});
});
$("book-review-continue").addEventListener("click", () => reviewAction("review-continue", {}));

function deliveryLabel(state) {
    return ({pending: "Audiobookshelf delivery pending", transferring: "Transferring to Audiobookshelf…",
        transferred: "Transferred · Audiobookshelf verification pending",
        uncertain: "Upload result uncertain · check Audiobookshelf before retrying",
        audio_only: "Existing audiobook already transferred · EPUB not copied",
        failed: "Delivery failed · local audiobook retained; retry from Library",
        destination_changed: "Private destination changed · previous delivery not retried",
        invalid: "Delivery record unavailable · inspect local workspace"})[state] || "";
}

const masteringStages = [
    ["verify_checkpoints", "Verifying saved audio"],
    ["assemble_chapters", "Assembling chapters"],
    ["analyze_loudness", "Analyzing loudness"],
    ["encode_m4b", "Normalizing volume and encoding M4B"],
    ["verify_output", "Verifying finished audio"]
];

function showBookProgress(book) {
    const bar = $("book-progress");
    const note = $("book-progress-note");
    const stages = $("book-mastering-stages");
    const percent = $("book-percent");
    const event = book.mastering_progress;
    const deliveringBook = book.delivery === "transferring";
    const mastering = book.state === "assembling" || (book.state === "failed" && event);
    note.hidden = true;
    stages.hidden = true;
    bar.setAttribute("aria-label", "Narration progress");
    bar.max = book.segment_count;
    bar.value = book.completed_segments;
    percent.textContent = Math.floor(100 * book.completed_segments / book.segment_count) + "%";
    if (book.state === "checking") {
        percent.textContent = "Checking";
        bar.removeAttribute("value");
        bar.setAttribute("aria-label", "Checking saved audio");
        note.textContent = "Verifying retained narration before choosing the next production stage.";
        note.hidden = false;
        return;
    }
    if (deliveringBook) {
        percent.textContent = "Delivery";
        bar.removeAttribute("value");
        bar.setAttribute("aria-label", "Audiobookshelf delivery in progress");
        const progress = book.delivery_progress;
        const measured = progress && Number.isFinite(progress.sent) && Number.isFinite(progress.total) && progress.total > 0;
        if (measured) {
            bar.max = progress.total;
            bar.value = Math.min(progress.sent, progress.total);
            note.textContent = progress.sent >= progress.total ?
                "Upload bytes sent · awaiting server confirmation" :
                "Uploading verified files · " + Math.floor(100 * progress.sent / progress.total) + "% sent";
        } else note.textContent = "Narration and mastering complete · transferring files";
        note.hidden = false;
        return;
    }
    if (!mastering) {
        if (book.state === "ready") {
            percent.textContent = "100%";
            bar.setAttribute("aria-label", "Audiobook complete");
        } else if (book.state === "needs_review") {
            const flagged = Number.isInteger(book.needs_review_segments) ? book.needs_review_segments : 0;
            const processed = Math.min(book.segment_count, book.completed_segments + flagged);
            percent.textContent = Math.floor(100 * processed / book.segment_count) + "% processed";
            bar.value = processed;
            bar.setAttribute("aria-label", "Passages processed, including passages needing review");
            note.textContent = book.completed_segments + " / " + book.segment_count + " verified · " +
                flagged + " require review · " + (book.segment_count - processed) +
                " unprocessed · synthesis paused; mastering awaits verification.";
            note.hidden = false;
        } else if (book.state === "running") {
            const detail = [book.completed_segments + " / " + book.segment_count + " verified segments"];
            if (book.eta_state === "estimated" && Number.isFinite(book.segments_per_minute)) {
                detail.push(book.segments_per_minute.toFixed(1) + " segments/min");
                if (Number.isFinite(book.audio_realtime_factor)) {
                    detail.push(book.audio_realtime_factor.toFixed(2) + "× real time");
                }
                detail.push("ETA covers narration only");
            } else if (book.eta_state === "stale") {
                detail.push("Awaiting a new checkpoint · ETA temporarily unavailable");
            } else {
                detail.push("Measuring synthesis throughput · ETA not yet available");
            }
            note.textContent = detail.join(" · ");
            note.hidden = false;
        }
        return;
    }
    const stage = event?.stage;
    const stageIndex = stage === "finalize" ? masteringStages.length - 1 :
        masteringStages.findIndex(item => item[0] === stage);
    const label = stage === "recover_audio" ? "Recovering saved audio" :
        stage === "finalize" ? "Finalizing M4B and verifying file integrity" :
        stageIndex >= 0 ? masteringStages[stageIndex][1] : "Preparing mastering";
    percent.textContent = book.state === "failed" ? "Failed" :
        stageIndex >= 0 ? "Stage " + (stageIndex + 1) + " of 5" : "Preparing";
    bar.setAttribute("aria-label", label);
    bar.max = 100;
    const measured = event && Number.isFinite(event.completed) && Number.isFinite(event.total) &&
        event.total > 0 && event.completed >= 0 && event.completed <= event.total;
    let detail = label;
    if (event?.attempt === 2 && ["encode_m4b", "verify_output"].includes(stage)) detail += " · peak correction, attempt 2";
    if (measured) {
        const progress = Math.floor(100 * event.completed / event.total);
        bar.value = progress;
        detail += " · " + progress + "% of this stage";
    } else {
        bar.removeAttribute("value");
    }
    note.textContent = (book.completed_segments === book.segment_count ?
        "Narration complete · " : "") + detail;
    note.hidden = false;
    if (stageIndex >= 0) {
        stages.hidden = false;
        Array.from(stages.children).forEach((row, index) => {
            row.dataset.status = index < stageIndex ? "done" :
                index === stageIndex ? (book.state === "failed" ? "failed" : "active") : "pending";
            if (index === stageIndex) row.setAttribute("aria-current", "step");
            else row.removeAttribute("aria-current");
        });
    }
}

function showBook(book) {
    if (!book) {
        activeBook = null;
        showExperimentalPreview(null);
        showLocalEdition(null);
        bookAudioKey = "";
        $("book-audio").pause();
        $("book-audio").removeAttribute("src");
        $("book-audio").load();
        $("book-output").hidden = true;
        return;
    }
    activeBook = book;
    $("book-output").hidden = false;
    showBookProgress(book);
    const stateText = {interrupted: "Saved progress · verify before continuing", checking: "Checking saved audio", running: "Narrating", pausing: "Pausing after current segment", paused: "Paused", cancelling: "Cancelling after current segment", assembling: "Mastering M4B", ready: "Audiobook ready", failed: "Failed", cancelled: "Cancelled", needs_review: "Needs passage review"}[book.state] || book.state;
    $("book-status").textContent = (book.delivery === "transferring" ? "Delivering audiobook" : stateText) + (book.error ? " · " + book.error : "");
    $("book-job-title").textContent = current?.title || "Audiobook";
    $("elapsed").textContent = formatTime(book.elapsed_s);
    $("audio-created").textContent = formatTime(book.audio_seconds);
    $("remaining").textContent = book.state === "running" && book.eta_state === "measuring" ?
        "Measuring…" : formatTime(book.eta_s);
    $("completed").textContent = book.sections.filter(s => s.completed_segments === s.segment_count).length + " / " + book.sections.length;
    $("book-chapters").replaceChildren(...book.sections.map(s => {
        const row = document.createElement("div");
        const name = document.createElement("span");
        const status = document.createElement("small");
        name.textContent = s.title;
        status.textContent = s.completed_segments === s.segment_count ? "Complete" : s.completed_segments ? Math.floor(100 * s.completed_segments / s.segment_count) + "%" : "Queued";
        row.append(name, status);
        return row;
    }));
    showReview(book);
    const indexEntry = book.book && indexRows.get(book.book.book_id);
    const verifiedLink = indexEntry && !indexEntry.link.hidden && indexAuthState === "connected";
    const indexDetail = indexEntry?.note.textContent;
    const deliveryText = book.state === "ready" && book.delivery === "local" ?
        "Saved locally · Audiobookshelf delivery not recorded" :
        deliveryLabel(book.delivery) + (["transferred", "audio_only"].includes(book.delivery) ?
            " · " + (indexDetail || "Indexing not yet confirmed") : "");
    $("book-delivery-state").textContent = deliveryText;
    $("book-delivery-state").hidden = !deliveryText;
    $("book-abs-link").hidden = !verifiedLink;
    if (verifiedLink) $("book-abs-link").href = indexEntry.link.href;
    else $("book-abs-link").removeAttribute("href");
    $("book-finished").hidden = !book.book || working;
    if (book.book) {
        const key = book.book.book_id;
        if (key !== bookAudioKey) {
            bookAudioKey = key;
            $("book-audio").pause();
            $("book-audio").src = "/api/narrator/audiobook/" + book.job_id;
        }
        $("book-download").href = "/api/narrator/audiobook/" + book.job_id;
        $("book-download").download = ([book.book.title || "Audiobook", current?.author].filter(Boolean).join(" - ")).replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").slice(0, 120) + ".m4b";
    } else if (bookAudioKey) {
        bookAudioKey = "";
        $("book-audio").pause();
        $("book-audio").removeAttribute("src");
        $("book-audio").load();
    }
}

async function loadSection() {
    const version = ++sectionVersion;
    sectionReady = false;
    $("reviewed").checked = false;
    $("license").checked = false;
    $("text").textContent = "Loading extracted text…";
    $("findings").textContent = "";
    controls();
    try {
        const row = await api("section/" + current.manifest_sha256 + "/" + $("sections").value);
        if (version !== sectionVersion) return;
        $("text").textContent = row.text;
        const findings = Object.entries(row.findings);
        $("findings").textContent = findings.length ? "Review findings: " + findings.map(([key, value]) => key.replaceAll("_", " ") + " (" + value + ")").join(" · ") : "No extraction findings reported. Verify reading order and text.";
        sectionReady = true;
    } catch (failure) {
        if (version === sectionVersion) error(failure.message);
    } finally {
        controls();
    }
}

function playSegment(index, autoplay = false) {
    if (!activePreview || !Number.isInteger(index) || index < 0 || index >= activePreview.completed_segments) return;
    const segment = activePreview.segments[index];
    if (!segment || segment.index !== index) return;
    $("play-segment").value = String(index);
    $("previous").disabled = index === 0;
    $("next").disabled = index + 1 === activePreview.completed_segments;
    $("spoken").textContent = segment.text;
    const key = activePreview.job_id + "/" + index;
    if (key !== audioKey) {
        audioKey = key;
        $("audio").pause();
        $("audio").src = "/api/narrator/audio/" + key;
    }
    if (autoplay) $("audio").play().catch(() => error("Automatic playback could not start; press Play."));
}

function showPreview(preview) {
    if (!preview) {
        activePreview = null;
        audioKey = "";
        $("audio").pause();
        $("audio").removeAttribute("src");
        $("audio").load();
        $("output").hidden = true;
        return;
    }
    if (activePreview?.job_id === preview.job_id && activePreview.completed_segments === preview.completed_segments) return;
    const priorIndex = activePreview?.job_id === preview.job_id ? Number($("play-segment").value) : 0;
    activePreview = preview;
    $("play-segment").replaceChildren(...preview.segments.map(s => new Option("Segment " + (s.index + 1), s.index)));
    $("progress").textContent = (current?.sections.find(s => s.index === preview.section)?.title || "Chapter") + " · " + preview.completed_segments + " of " + preview.segment_count + " clips";
    $("preview-progress").max = preview.segment_count;
    $("preview-progress").value = preview.completed_segments;
    $("output").hidden = false;
    playSegment(Math.min(priorIndex, preview.completed_segments - 1));
}

$("play-segment").addEventListener("change", () => playSegment(Number($("play-segment").value)));
$("previous").addEventListener("click", () => playSegment(Number($("play-segment").value) - 1));
$("next").addEventListener("click", () => playSegment(Number($("play-segment").value) + 1));
$("audio").addEventListener("ended", () => {
    if ($("continuous").checked) playSegment(Number($("play-segment").value) + 1, true);
});
$("audio").addEventListener("error", () => {
    if (audioKey) error("Audio could not be loaded or failed checkpoint verification.");
});

function libraryFilename(book) {
    return ([book.title || "Audiobook", book.author].filter(Boolean).join(" - ")).replace(/[<>:"/\\|?*\x00-\x1f]/g, "_").slice(0, 120) + ".m4b";
}

function closeDelivery() {
    deliveryBook = null;
    $("delivery-approval").checked = false;
    $("delivery-panel").hidden = true;
    controls();
}

function chooseDelivery(book) {
    if (!canDeliverBook(book) || delivering || working || uploading || cleanupBusy || cleanupPending || cleanupReview) return;
    deliveryBook = book.saved_derived ? {...book, approved_picker: apiDestination()} : book;
    $("delivery-edition-note").hidden = !book.saved_derived;
    $("delivery-title").textContent = book.title + " · " +
        ($("abs-destination").selectedOptions?.[0]?.textContent || "Selected library");
    $("delivery-panel").hidden = false;
    $("delivery-approval").checked = false;
    $("delivery-status").textContent = "";
    controls();
    $("delivery-approval").focus();
}

$("delivery-approval").addEventListener("change", controls);
$("delivery-cancel").addEventListener("click", closeDelivery);
$("delivery-confirm").addEventListener("click", async () => {
    if (!canDeliverBook(deliveryBook) || delivering || working || uploading || !$("delivery-approval").checked) return;
    const book = deliveryBook;
    delivering = true;
    ++requestVersion;
    controls();
    $("delivery-status").textContent = book.saved_derived ? "Verifying saved edition and recording delivery approval…" :
        "Verifying and transferring audiobook…";
    try {
        if (book.saved_derived) {
            await api("local-edition-deliver", {method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({job_id:book.job_id, completion_id:book.completion_id,
                    output_sha256:book.output_sha256, project_id:book.project_id, intent_id:book.intent_id,
                    private_research:true, api_destination:book.approved_picker})});
            $("delivery-status").textContent = "Saved edition authorized · backend delivery queued.";
            closeDelivery();
            return;
        }
        const result = await api("deliver", {method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({job_id: book.job_id, book_id: book.book_id, private_research: true,
                ...(apiDestination() ? {api_destination: apiDestination()} : {})})});
        if (typeof result.bundle === "boolean") {
            recentDelivery = book.book_id;
            indexWatch.restart();
        }
        $("delivery-status").textContent = result.state === "indexed" ? "Audiobook and EPUB verified in Audiobookshelf." :
            ["transferred", "delivered", "already_delivered"].includes(result.state) ?
                "Audiobook transferred · checking Audiobookshelf index." :
                (indexLabels[result.state] || "Delivery not confirmed; recheck Audiobookshelf. Saved audio retained.");
        closeDelivery();
    } catch (failure) {
        $("delivery-status").textContent = failure.message;
        $("delivery-approval").checked = false;
    } finally {
        delivering = false;
        controls();
        await refresh();
        await refreshLibrary();
    }
});

const indexLabels = {
    indexed: "Audiobook and original EPUB verified in one item",
    indexed_audio_only: "Legacy audio-only item indexed (no EPUB delivered)",
    not_indexed: "Not found yet · wait for Audiobookshelf to scan",
    incomplete: "Item found · expected files not fully indexed",
    conflict: "Index identity conflict · inspect Audiobookshelf",
    configuration_mismatch: "Configured library folder does not match",
    not_configured: "Configure the Audiobookshelf library ID and container path",
    sign_in: "Connect Audiobookshelf above first",
    unavailable: "Audiobookshelf unavailable or library access denied",
    inconclusive: "Index check inconclusive · retry",
    busy: "Workbench busy · retry"
};

async function checkBookIndex(entry) {
    if (indexChecking || working || uploading || delivering || cleanupBusy || cleanupPending || cleanupReview) return "busy";
    if (indexAuthState !== "connected") {
        entry.note.textContent = indexLabels.sign_in;
        return "sign_in";
    }
    indexChecking = true;
    const epoch = indexAuthEpoch;
    const {book, note, link} = entry;
    const stillCurrent = () => epoch === indexAuthEpoch && indexRows.get(book.book_id) === entry;
    link.hidden = true;
    link.removeAttribute("href");
    note.textContent = "Checking library index…";
    controls();
    try {
        const result = await api("check-index", {method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({job_id: book.job_id, book_id: book.book_id})});
        if (!stillCurrent()) return "inconclusive";
        note.textContent = indexLabels[result.state] || "Index check unavailable";
        if (["indexed", "indexed_audio_only"].includes(result.state) && result.url) {
            link.href = result.url;
            link.hidden = false;
            if (typeof CustomEvent === "function" && typeof document.dispatchEvent === "function" && result.item_id)
                document.dispatchEvent(new CustomEvent("workbench:remote-indexed", {detail: result.item_id}));
        }
        if (book.api_delivery && ["indexed", "not_indexed", "incomplete", "conflict", "inconclusive"].includes(result.state))
            await refreshLibrary();
        return result.state;
    } catch (failure) {
        if (!stillCurrent()) return "inconclusive";
        note.textContent = failure.message;
        return failure.status === 401 ? "sign_in" : failure.status === 409 ? "busy" :
            failure.status === 400 || failure.status === 422 ? "invalid" : "unavailable";
    } finally {
        indexChecking = false;
        controls();
    }
}

let lastBackendDeliveryRefresh = 0;
let backendDeliveryPending = false;
async function maybeCheckRecentDelivery() {
    const entry = indexRows.get(recentDelivery);
    if (backendDeliveryPending && !document.hidden && !libraryLoading &&
            performance.now() - lastBackendDeliveryRefresh >= 15000) {
        lastBackendDeliveryRefresh = performance.now();
        refreshLibrary();
    }
    if (entry?.book.api_delivery) return;
    indexWatch.select(recentDelivery);
    const ready = Boolean(entry && indexAuthState === "connected" &&
        !indexChecking && !working && !uploading && !delivering && !cleanupBusy && !cleanupPending && !cleanupReview && !document.hidden);
    const ticket = indexWatch.take(performance.now(), ready);
    if (!ticket) return;
    const state = await checkBookIndex(entry);
    indexWatch.settle(ticket, state, performance.now());
}

document.addEventListener("workbench:abs-auth", () => {
    const state = document.documentElement.dataset.absAuth || "";
    if (state === indexAuthState) return;
    indexAuthState = state;
    indexAuthEpoch++;
    indexWatch.restart();
    for (const entry of indexRows.values()) {
        entry.link.hidden = true;
        entry.link.removeAttribute("href");
        entry.note.textContent = state === "connected" ? "" : indexLabels.sign_in;
    }
    refreshDestinations();
    maybeCheckRecentDelivery();
});

async function refreshLibrary() {
    if (libraryLoading) {
        collectionRefreshQueued = true;
        return;
    }
    libraryLoading = true;
    $("library-refresh").disabled = true;
    try {
        const result = await api("collection");
        backendDeliveryPending = result.groups.some(group => group.versions.some(version =>
            (version.derived_delivery && version.derived_delivery.phase !== "indexed" &&
                !["exhausted", "conflict"].includes(version.derived_delivery.state)) ||
            version.books.some(book => ["pending", "retry"].includes(book.source_publication?.state) || (book.api_delivery && ["pending", "uncertain", "transferred"].includes(book.api_delivery.state)) ||
                (!book.api_delivery && book.production_intent?.mode === "api" && book.delivery === "pending"))));
        cleanupPending = result.cleanup_pending === true;
        $("cleanup-recovery").hidden = !cleanupPending;
        legacyAvailable = result.delivery_available === true;
        selectDestination();
        $("delivery-config").hidden = deliveryAvailable;
        $("delivery-config").textContent = "Select an accessible private Audiobookshelf library above to continue delivery.";
        if (!deliveryAvailable && !delivering) closeDelivery();
        const key = JSON.stringify([result.groups, deliveryAvailable, $("abs-destination").value,
            indexAuthState, destinationDiscovery, readableDestinationKeys, apiDestinations]);
        if (key !== libraryKey) {
            const nextRows = new Map();
            function outputRow(book) {
                const row = document.createElement("div");
                row.className = "narrator-library-row";
                const info = document.createElement("div");
                const details = document.createElement("small");
                details.textContent = formatTime(book.seconds) + " · " + book.chapters + " chapters · M4B" +
                    (book.mastering?.output_lufs != null ? " · " + book.mastering.output_lufs.toFixed(1) + " LUFS" : "");
                info.append(details);
                const observation = book.api_delivery?.observation;
                const delivery = book.delivery === "local" ?
                    "Mastered · delivery not recorded" :
                    book.api_delivery?.state === "indexed" ?
                        (observation && observation.state !== "indexed" ?
                            "Previously published · last check: " + (indexLabels[observation.state] || "unconfirmed") :
                            "Audiobook and original EPUB previously verified") : deliveryLabel(book.delivery);
                if (delivery) {
                    const note = document.createElement("small");
                    note.textContent = delivery;
                    info.append(note);
                }
                const approvedKey = book.api_delivery?.key || book.production_intent?.destination_key;
                if (book.delivery_monitor || (book.delivery === "pending" && book.production_intent?.mode === "api")) {
                    const monitor = document.createElement("small");
                    monitor.textContent = deliveryStatus(book.delivery_monitor?.state || "pending",
                        approvedKey, book.api_delivery?.state || "pending");
                    info.append(monitor);
                }
                const play = document.createElement("button");
                play.className = "secondary";
                play.textContent = "Listen";
                play.addEventListener("click", () => {
                    $("library-player").hidden = false;
                    $("library-playing").textContent = book.title;
                    if (libraryPlaying !== book.book_id) {
                        libraryPlaying = book.book_id;
                        $("library-audio").src = "/api/narrator/audiobook/" + book.job_id;
                    }
                    $("library-download").href = "/api/narrator/audiobook/" + book.job_id;
                    $("library-download").download = libraryFilename(book);
                    $("library-audio").play().catch(() => error("Saved audiobook could not be played."));
                });
                const download = document.createElement("a");
                download.className = "review-link";
                download.textContent = "Download";
                download.href = "/api/narrator/audiobook/" + book.job_id;
                download.download = libraryFilename(book);
                row.append(info);
                const source = book.source_publication;
                if (source) {
                    const note = document.createElement("small");
                    note.textContent = ({
                        pending: "Read-along text · awaiting publication",
                        retry: "Read-along text · publication pending, automatic retry scheduled",
                        published: "Read-along text · published",
                        declined: "Read-along text · automatic publication declined",
                        blocked: "Read-along text · publication receipt needs attention"
                    })[source.state] || "Read-along text · status unavailable";
                    info.append(note);
                    if (["pending", "retry"].includes(source.state)) {
                        for (const action of ["retry", "decline"]) {
                            const button = document.createElement("button");
                            button.className = "secondary";
                            button.textContent = action === "retry" ? "Retry read-along" : "Skip read-along";
                            button.addEventListener("click", async () => {
                                if (working || uploading || delivering || cleanupBusy || cleanupPending || cleanupReview) return;
                                if (action === "decline" && !window.confirm("Stop automatic read-along publication for this audiobook? Local audio may then be released. This does not withdraw an already published timeline.")) return;
                                button.disabled = true;
                                try {
                                    await api("source-publication", {method: "POST", headers: {"Content-Type": "application/json"},
                                        body: JSON.stringify({job_id: book.job_id, book_id: book.book_id,
                                            expected: source.receipt_sha256, action, confirm: true})});
                                    await refreshLibrary();
                                } catch (failure) {
                                    error(failure.message);
                                    await refreshLibrary();
                                } finally {
                                    button.disabled = false;
                                }
                            });
                            row.append(button);
                        }
                    }
                }
                if (book.local_audio !== false) {
                    row.append(play, download);
                } else {
                    const released = document.createElement("small");
                    released.textContent = "Local audio released · use Audiobookshelf to listen";
                    info.append(released);
                }
                if (book.local_audio !== false && ["transferred", "indexed"].includes(book.api_delivery?.state) &&
                        (!source || ["published", "declined"].includes(source.state))) {
                    const release = document.createElement("button");
                    release.className = "secondary release-audio";
                    release.textContent = "Release local audio";
                    release.title = "Verify the remote audiobook and EPUB before removing local audio and its unshared checkpoints.";
                    release.addEventListener("click", () => reviewCleanup("release", book.job_id, book.title));
                    row.append(release);
                }
                if (canDeliverBook(book) && !["transferred", "audio_only", "uncertain"].includes(book.delivery)) {
                    const send = document.createElement("button");
                    send.className = "secondary deliver-book";
                    send.textContent = "Continue delivery";
                    send.addEventListener("click", () => chooseDelivery(book));
                    row.append(send);
                }
                if (["transferred", "audio_only", "uncertain"].includes(book.delivery)) {
                    const check = document.createElement("button");
                    check.className = "secondary check-index";
                    check.textContent = book.local_audio === false ? "Verify remote copy" : "Check Audiobookshelf";
                    const note = document.createElement("small");
                    note.setAttribute("role", "status");
                    info.append(note);
                    const link = document.createElement("a");
                    link.className = "review-link";
                    link.textContent = "Open in Audiobookshelf";
                    link.target = "_blank";
                    link.rel = "noopener noreferrer";
                    link.hidden = true;
                    const entry = {book, note, link};
                    nextRows.set(book.book_id, entry);
                    check.addEventListener("click", async () => {
                        const state = await checkBookIndex(entry);
                        if (book.book_id === recentDelivery && ["indexed", "indexed_audio_only"].includes(state)) {
                            indexWatch.finished = true;
                        }
                    });
                    const previous = indexRows.get(book.book_id);
                    if (indexAuthState !== "connected") note.textContent = indexLabels.sign_in;
                    else if (previous?.book.job_id === book.job_id &&
                             previous.note.textContent === indexLabels[observation?.state]) {
                        note.textContent = previous.note.textContent;
                        if (!previous.link.hidden && previous.link.href && observation?.state === "indexed") {
                            link.href = previous.link.href;
                            link.hidden = false;
                        }
                    }
                    row.append(check, link);
                }
                return row;
            }
            function deleteButton(kind, identity, label, protectedOutput) {
                const button = document.createElement("button");
                button.className = "secondary delete-project";
                button.textContent = kind === "source" ? "Delete local project" :
                    kind === "version" ? "Delete version" : "Delete local audiobook";
                if (protectedOutput) {
                    button.textContent = "Delivery protected";
                    button.disabled = true;
                    button.className = "secondary protected-project";
                    button.title = "Publication records are protected. Verified API-delivered audio can be released separately.";
                } else {
                    button.addEventListener("click", () => reviewCleanup(kind, identity, label));
                }
                return button;
            }
            function versionRow(version, group) {
                const row = document.createElement("div");
                row.className = "narrator-project-version";
                const project = version.project;
                const heading = document.createElement("div");
                heading.className = "narrator-version-heading";
                const title = document.createElement("strong");
                title.textContent = project ? project.sections.length +
                    (project.sections.length === 1 ? " selected chapter" : " selected chapters") : "Standalone audiobook";
                if (project) title.title = "Selected source sections: " +
                    project.sections.map(index => index + 1).join(", ");
                const description = document.createElement("small");
                const stage = version.lifecycle?.stage;
                const stages = {prepared: "Ready to narrate", narration_saved: "Narration saved · verify to resume",
                    mastering_ready: "All segment files saved · verify to master", recovery_ready: "Completed-chapter recovery saved",
                    mastered: "Mastered · local audio ready", delivery_pending: "Mastered · delivery pending",
                    index_pending: "Transferred · indexing not confirmed", indexed: "Previously verified in Audiobookshelf", remote_only: "Published · local audio released",
                    reconcile: "Upload result uncertain · check before retry", needs_attention: "Saved production needs attention",
                    checking: "Checking saved audio", running: "Narrating", pausing: "Pausing", paused: "Paused", cancelling: "Stopping",
                    assembling: "Mastering", delivering: "Delivering"};
                description.textContent = (stages[stage] || (version.books.length ?
                    "Mastered output available" : "Saved narration plan · open to check progress")) +
                    (version.lifecycle?.saved_segments != null && project ?
                        " · " + version.lifecycle.saved_segments + "/" + project.segment_count + " segment files" : "");
                heading.append(title, description);
                if (version.derived_delivery || version.derived_delivery_error) {
                    const derived = document.createElement("small");
                    const delivery = version.derived_delivery;
                    derived.textContent = version.derived_delivery_error ?
                        "Derived delivery inventory could not be verified · local projects protected" :
                        delivery.phase === "indexed" ?
                        "Derived edition · verified in Audiobookshelf (not production narration verification)" + derivedTagNote(delivery) :
                        "Derived edition · " + deliveryStatus(delivery.state, delivery.destination_key, delivery.phase);
                    heading.append(derived);
                }
                if (version.local_derived_edition) {
                    const saved = {...version.local_derived_edition, title:group.title, saved_derived:true};
                    const note = document.createElement("small");
                    note.textContent = "Derived edition · mastered locally, not production verified. " +
                        (canDeliverBook(saved) ? "Ready to authorize delivery." :
                            saved.can_deliver ? "Select the approved private Audiobookshelf library." : "Previously configured filesystem destination; API delivery unavailable.");
                    heading.append(note);
                    if (canDeliverBook(saved)) {
                        const send = document.createElement("button");
                        send.className = "secondary deliver-book";
                        send.textContent = "Deliver saved edition";
                        send.addEventListener("click", () => chooseDelivery(saved));
                        heading.append(send);
                    }
                }
                if (project) {
                    const open = document.createElement("button");
                    open.className = "secondary restore-project";
                    open.dataset.projectId = project.project_id;
                    open.textContent = ["checking", "running", "pausing", "paused", "cancelling", "assembling", "delivering"].includes(stage) ?
                        "View production" : version.books.length ? "Review chapter selection" :
                        ({narration_saved: "Resume narration", mastering_ready: "Master saved audio",
                            recovery_ready: "Continue recovery", prepared: "Prepare narration",
                            needs_attention: "Inspect project"})[stage] || "Open project";
                    open.addEventListener("click", () => {
                        if (activeProjectMatches(project.project_id)) viewProduction();
                        else restoreProject(project);
                    });
                    heading.append(open);
                    heading.append(deleteButton("version", project.project_id,
                        group.title + " · " + project.sections.length + " selected chapters",
                        Boolean(version.delivery_protected || version.derived_delivery) || version.books.some(book => book.delivery !== "local")));
                } else {
                    const book = version.books[0];
                    heading.append(deleteButton("output", book.job_id, group.title, book.delivery !== "local"));
                }
                row.append(heading);
                for (const book of version.books) row.append(outputRow(book));
                return row;
            }
            const children = result.groups.map(group => {
                const card = document.createElement("article");
                card.className = "narrator-project-card";
                card.dataset.searchText = (group.title + " " + group.author).toLowerCase();
                card.dataset.publications = JSON.stringify(group.versions.flatMap(version =>
                    version.books.filter(book => book.api_delivery?.state === "indexed" &&
                        book.api_delivery.observation?.state === "indexed" &&
                        book.api_delivery.observation.item_id).map(book => ({
                            key: book.api_delivery.key,
                            item: book.api_delivery.observation.item_id
                        }))));
                const title = document.createElement("h3");
                title.textContent = group.title || "Untitled";
                const author = document.createElement("p");
                author.className = "narrator-project-author";
                author.textContent = group.author || "";
                card.append(title, author);
                card.append(versionRow(group.versions[0], group));
                if (group.versions.length > 1) {
                    const more = document.createElement("details");
                    more.className = "narrator-project-versions";
                    more.open = expandedGroups.has(group.key);
                    const summary = document.createElement("summary");
                    summary.textContent = (group.versions.length - 1) + " other saved " +
                        (group.versions.length === 2 ? "version" : "versions");
                    more.append(summary);
                    for (const version of group.versions.slice(1)) more.append(versionRow(version, group));
                    more.addEventListener("toggle", () => {
                        if (more.open) expandedGroups.add(group.key);
                        else expandedGroups.delete(group.key);
                    });
                    card.append(more);
                }
                if (group.key.startsWith("source:") && group.versions.length > 1) {
                    card.append(deleteButton("source", group.key.slice(7), group.title + " · all saved versions",
                        group.versions.some(version => version.delivery_protected || version.derived_delivery ||
                            version.books.some(book => book.delivery !== "local"))));
                }
                return card;
            });
            signalProjects("workbench:before-projects");
            $("library-books").replaceChildren(...children);
            indexRows = nextRows;
            libraryKey = key;
            signalProjects("workbench:projects-rendered");
        }
        $("library-status").textContent = (result.groups.length ?
            result.groups.length + (result.groups.length === 1 ? " book" : " books") +
                " · " + result.project_count + (result.project_count === 1 ? " saved plan" : " saved plans") +
                " · " + result.book_count + (result.book_count === 1 ? " mastered audiobook" : " mastered audiobooks") :
            "No narration projects yet. Import an EPUB to begin.") +
            (result.skipped ? " · " + result.skipped + " unavailable records" : "") +
            (result.truncated ? " · Collection scan limit reached" : "");
    } catch (failure) {
        $("library-status").textContent = failure.message;
    } finally {
        libraryLoading = false;
        $("library-refresh").disabled = false;
        controls();
        maybeCheckRecentDelivery();
        if (collectionRefreshQueued) {
            collectionRefreshQueued = false;
            refreshLibrary();
        }
    }
}

$("library-refresh").addEventListener("click", refreshLibrary);
$("library-audio").addEventListener("error", () => {
    if (libraryPlaying) error("Saved audiobook is unavailable or failed verification.");
});

async function restoreProject(project) {
    if (working || uploading || delivering || cleanupBusy || cleanupPending || cleanupReview) return;
    uploading = true;
    ++requestVersion;
    error("");
    controls();
    try {
        const restored = await api("restore-project", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({project_id: project.project_id})});
        showSource(restored.source, true);
        bookSelection = restored.sections;
        showPreview(null);
        recovery = restored.recovery || null;
        restoredSelection = restored.sections;
        recoveryError = restored.recovery_error || null;
        restoredIntent = restored.intent || null;
        restoredMastered = restored.mastered === true;
        showBook(matchingRecovery());
        statusError(recoveryError);
        $("book-reviewed").checked = false;
        $("book-license").checked = false;
        $("book-deliver").checked = true;
        restoreDestination(restoredIntent);
        renderBookSections(true);
        $("book").textContent += " · Saved project restored";
        $("book-title").scrollIntoView({block: "start"});
    } catch (failure) {
        error(failure.message);
    } finally {
        uploading = false;
        await refresh();
        controls();
    }
}

async function refresh() {
    if (refreshing || uploading || delivering || cleanupBusy) return;
    refreshing = true;
    const version = requestVersion;
    try {
        const status = await api("status");
        if (version !== requestVersion) return;
        working = status.running;
        configured = !status.configuration_error;
        const legacy = status.automatic_delivery_configured === true;
        if (legacy !== legacyConfigured) {
            legacyConfigured = legacy;
            renderDestinations();
        }
        const activity = $("narrator-activity");
        if (activity) {
            const bookState = status.audiobook?.state;
            activity.textContent = ({checking: "Checking", running: "Narrating", pausing: "Pausing", paused: "Paused",
                cancelling: "Stopping", assembling: "Mastering", ready: "Ready", failed: "Failed",
                cancelled: "Stopped", needs_review: "Needs review"})[bookState] || (working ? "Working" : configured ? "Idle" : "Not configured");
        }
        $("configuration").textContent = status.configuration_error || "";
        $("configuration").hidden = configured;
        const sourceChanged = status.source?.manifest_sha256 !== current?.manifest_sha256;
        showSource(status.source);
        if (sourceChanged && status.restored_sections) {
            bookSelection = status.restored_sections;
        }
        $("state").textContent = {idle: "Idle", running: "Generating · GPU", ready: "Preview ready", failed: "Failed"}[status.state] || status.state;
        statusError(status.error || (!status.running && status.audiobook?.state !== "ready" ? status.recovery_error : "") || "");
        const preview = status.preview;
        if (preview || activePreview) showPreview(preview);
        recovery = status.recovery || null;
        recoveryError = status.recovery_error || null;
        restoredSelection = status.restored_sections || null;
        restoredIntent = status.restored_intent || null;
        restoredMastered = status.restored_mastered === true;
        if (sourceChanged && restoredSelection) restoreDestination(restoredIntent);
        const displayedBook = status.audiobook || matchingRecovery();
        if (displayedBook || activeBook) showBook(displayedBook);
        const ready = !status.running && status.audiobook?.book?.book_id || "";
        if (ready && ["transferred", "audio_only", "uncertain"].includes(status.audiobook.delivery)) {
            recentDelivery = ready;
        }
        const lifecycleKey = JSON.stringify([status.running, status.audiobook?.project_id, status.audiobook?.state, status.audiobook?.delivery]);
        if (lifecycleKey !== lastLifecycleKey || (ready && ready !== lastBookReady)) refreshLibrary();
        lastLifecycleKey = lifecycleKey;
        lastBookReady = ready;
        renderBookSections();
        $("generate").textContent = preview && $("sections").value === String(preview.section) && preview.completed_segments < preview.segment_count ? "Generate next segment" : "Generate preview";
    } catch (failure) {
        if (version !== requestVersion) return;
        configured = false;
        const activity = $("narrator-activity");
        if (activity) activity.textContent = "Unavailable";
        statusError(failure.message);
    } finally {
        refreshing = false;
        controls();
        maybeCheckRecentDelivery();
    }
}

$("ebook").addEventListener("change", () => { controls(); uploadEbook(); });
$("sections").addEventListener("change", loadSection);
$("reviewed").addEventListener("change", controls);
$("license").addEventListener("change", controls);
async function uploadEbook() {
    const file = $("ebook").files[0];
    if (!file || working || uploading) return;
    if (!file.name.toLowerCase().endsWith(".epub") || file.size > 64 * 1024 * 1024 || !file.size) {
        error("Select a nonempty EPUB no larger than 64 MiB.");
        return;
    }
    uploading = true;
    ++requestVersion;
    error("");
    controls();
    $("book").textContent = "Extracting ebook…";
    if ($("production-editor")) $("production-editor").open = true;
    $("book-title").scrollIntoView({block: "start"});
    $("state").textContent = "Extracting EPUB";
    try {
        showSource(await api("upload", {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file}));
        $("ebook").value = "";
        $("prepare").hidden = true;
    } catch (failure) {
        $("prepare").hidden = false;
        error(failure.message);
    } finally {
        uploading = false;
        await refresh();
    }
}
$("prepare").addEventListener("click", uploadEbook);
async function clearEbook() {
    if (working || uploading || delivering || indexChecking || cleanupBusy || cleanupPending || cleanupReview ||
            (!current && !$("ebook").files.length)) return;
    uploading = true;
    ++requestVersion;
    error("");
    controls();
    try {
        if (current) {
            const result = await api("clear-source", {method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({manifest_sha256: current.manifest_sha256})});
            if (result.cleared !== true) throw new Error("The loaded EPUB could not be removed.");
        }
        showSource(null, true);
        showPreview(null);
        showBook(null);
        $("ebook").value = "";
        $("prepare").hidden = true;
        $("book-local").checked = false;
        $("state").textContent = "Idle";
        statusError("");
    } catch (failure) {
        error(failure.message);
    } finally {
        uploading = false;
        await refresh();
        controls();
    }
}
$("clear-ebook").addEventListener("click", clearEbook);
$("book-all").addEventListener("click", () => {
    if (!current || working || uploading) return;
    bookSelection = current.sections.filter(r => r.eligible).map(r => r.index);
    $("book-reviewed").checked = false;
    renderBookSections();
    controls();
});
$("book-none").addEventListener("click", () => {
    bookSelection = [];
    $("book-reviewed").checked = false;
    renderBookSections();
    controls();
});
$("book-use-completed").addEventListener("click", () => {
    const candidate = completedChapterSource();
    if (!candidate || working || uploading || delivering) return;
    bookSelection = candidate.complete.slice().sort((a, b) => a - b);
    $("book-reviewed").checked = false;
    $("book-license").checked = false;
    renderBookSections(true);
    controls();
});
$("book-reviewed").addEventListener("change", controls);
$("book-license").addEventListener("change", controls);
for (const id of ["book-deliver", "book-local"]) {
    $(id).addEventListener("change", () => {
        $("book-license").checked = false;
        controls();
    });
}
async function submitBook(recoverOnly) {
    if (!current || working || uploading || delivering || cleanupBusy || cleanupPending || cleanupReview || !configured || !bookSelection.length ||
            !$("book-reviewed").checked || !$("book-license").checked) return;
    if ($("book-deliver").checked && !automaticDeliveryConfigured) {
        error(destinationNotice());
        return;
    }
    if (selectionAlreadyMastered()) {
        error("This selection already has a mastered audiobook. Continue from the Library.");
        return;
    }
    if (recoveryError && restoredSelectionMatches()) {
        error(recoveryError);
        return;
    }
    const finish = matchingChapterRecovery();
    if (recoverOnly && !finish) {
        error("No verified completed-chapter recovery matches this selection.");
        return;
    }
    if (!recoverOnly && finish) {
        error("Choose Create M4B from saved audio to assemble completed chapters without new narration.");
        return;
    }
    error("");
    working = true;
    uploading = true;
    ++requestVersion;
    controls();
    try {
        await api("create", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
            manifest_sha256: current.manifest_sha256, sections: bookSelection,
            reviewed: $("book-reviewed").checked, license: $("book-license").checked,
            deliver_to_abs: $("book-deliver").checked,
            ...($("book-deliver").checked && apiDestination() ? {api_destination: apiDestination()} : {}),
            ...(recoverOnly ? {recover_from_job: finish.book.job_id} : {})
        })});
        $("book-reviewed").checked = false;
        $("book-license").checked = false;
        refreshLibrary();
    } catch (failure) {
        error(failure.message);
    } finally {
        uploading = false;
        await refresh();
    }
}
$("book-review-saved").addEventListener("click", () => {
    const projectId = stoppedProject();
    if (projectId) restoreProject({project_id: projectId});
});
$("book-create").addEventListener("click", () => submitBook(false));
$("book-finish").addEventListener("click", () => submitBook(true));
$("book-pause").addEventListener("click", async () => {
    try {
        await api("pause", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
    } catch (failure) {
        error(failure.message);
    } finally {
        await refresh();
    }
});
$("book-resume").addEventListener("click", async () => {
    try {
        await api("resume", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
    } catch (failure) {
        error(failure.message);
    } finally {
        await refresh();
    }
});
$("book-cancel").addEventListener("click", async () => {
    try {
        await api("cancel", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
    } catch (failure) {
        error(failure.message);
    } finally {
        await refresh();
    }
});
$("book-audio").addEventListener("error", () => {
    if (bookAudioKey) error("Audiobook audio could not be loaded or failed verification.");
});
$("generate").addEventListener("click", async () => {
    if (!sectionReady || working || uploading || !configured) return;
    error("");
    working = true;
    uploading = true;
    ++requestVersion;
    controls();
    try {
        await api("start", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
            manifest_sha256: current.manifest_sha256, section: Number($("sections").value),
            reviewed: $("reviewed").checked, license: $("license").checked, max_new: Number($("budget").value)
        })});
        $("reviewed").checked = false;
        $("license").checked = false;
    } catch (failure) {
        error(failure.message);
    } finally {
        uploading = false;
        await refresh();
    }
});
refresh();
function loadCollections() {
    refreshDestinations();
    refreshLibrary();
}
loadCollections();
setInterval(refresh, 1500);
