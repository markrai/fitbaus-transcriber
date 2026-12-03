const $ = id => document.getElementById(id);
const PAGE_SIZE = 24;
let current = null;
let rows = [];
let selected = -1;
let page = 0;
let busy = false;
let detailVersion = 0;
let detailReady = false;
let supportingPassage = "";

async function request(route, body) {
    const response = await fetch("/api/review/" + route, {
        method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    const value = await response.json();
    if (!response.ok) throw new Error(value.error || "Review request failed");
    return value;
}

function error(message) {
    $("error").textContent = message;
}

function timestamp(ms) {
    const seconds = Math.floor(ms / 1000);
    return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
        .map(n => String(n).padStart(2, "0")).join(":");
}

function imageURL(row) {
    return "/api/review/image/" + current + "/" + row.png_sha256;
}

function filtered() {
    const filter = $("filter").value;
    return rows.filter(row => filter === "all" || (filter === "recovered" ?
        row.method === "between_bounded_exact_cues" : row.rating === filter));
}

function navigationRows() {
    return $("filter").value === "recovered" ? filtered() : rows;
}

function navigate(delta) {
    const candidates = navigationRows();
    const position = candidates.indexOf(rows[selected]);
    if (position >= 0 && candidates[position + delta]) select(rows.indexOf(candidates[position + delta]));
}

function updateControls() {
    const row = rows[selected];
    $("open").disabled = busy || !$("artifact").value;
    $("stage").disabled = busy || !current || !rows.length;
    $("artifact").disabled = busy;
    const candidates = navigationRows();
    const position = candidates.indexOf(row);
    $("previous").disabled = busy || position <= 0;
    $("next").disabled = busy || position < 0 || position >= candidates.length - 1;
    $("filter").disabled = busy;
    $("copy-passage").disabled = busy || !detailReady || !supportingPassage;
    for (const state of ["correct", "incorrect", "unreviewed"]) {
        $(state).disabled = busy || !detailReady || !row;
        $(state).setAttribute("aria-pressed", String(row?.rating === state));
    }
    const correct = rows.filter(row => row.rating === "correct").length;
    const incorrect = rows.filter(row => row.rating === "incorrect").length;
    $("counts").textContent = correct + " correct · " + incorrect + " incorrect · " + (rows.length - correct - incorrect) + " unreviewed";
    $("review-progress").max = Math.max(1, rows.length);
    $("review-progress").value = correct + incorrect;
}

function renderGrid() {
    const visible = filtered();
    const pages = Math.max(1, Math.ceil(visible.length / PAGE_SIZE));
    page = Math.max(0, Math.min(page, pages - 1));
    const fragment = document.createDocumentFragment();
    for (const row of visible.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)) {
        const button = document.createElement("button");
        button.className = "review-thumb";
        button.disabled = busy;
        button.setAttribute("aria-current", String(rows[selected] === row));
        const image = document.createElement("img");
        image.src = imageURL(row);
        image.alt = "Illustration " + (row.occurrence_index + 1);
        image.loading = "lazy";
        const label = document.createElement("span");
        label.textContent = timestamp(row.earliest_ms) + " · " + row.rating;
        button.append(image, label);
        button.addEventListener("click", () => select(rows.indexOf(row)));
        fragment.append(button);
    }
    $("thumbnails").replaceChildren(fragment);
    $("page-label").textContent = visible.length + " illustrations · Page " + (page + 1) + " / " + pages;
    $("page-prev").disabled = busy || page === 0;
    $("page-next").disabled = busy || page + 1 >= pages;
}

async function select(index) {
    if (busy || index < 0 || index >= rows.length) return;
    const version = ++detailVersion;
    selected = index;
    detailReady = false;
    supportingPassage = "";
    $("copy-status").textContent = "";
    $("ebook-location").textContent = "";
    const row = rows[index];
    $("position").textContent = "Illustration " + (index + 1) + " of " + rows.length;
    $("visual").src = imageURL(row);
    $("interval").textContent = timestamp(row.earliest_ms) + " – " + timestamp(row.latest_ms);
    $("method").textContent = row.method.replaceAll("_", " ") + " · " + ((row.latest_ms - row.earliest_ms) / 1000).toFixed(1) + " s";
    $("narration").textContent = "Loading supporting narration…";
    const visibleIndex = filtered().indexOf(row);
    if (visibleIndex >= 0) page = Math.floor(visibleIndex / PAGE_SIZE);
    updateControls();
    renderGrid();
    try {
        const detail = await request("detail", {artifact_id: current, index: row.occurrence_index});
        if (version !== detailVersion) return;
        row.rating = detail.rating;
        const fragment = document.createDocumentFragment();
        for (const cue of detail.cues) {
            const paragraph = document.createElement("p");
            paragraph.className = cue.supporting ? "supporting-cue" : "context-cue";
            const time = document.createElement("small");
            time.textContent = timestamp(cue.start_ms);
            paragraph.append(time, document.createTextNode(cue.text));
            fragment.append(paragraph);
        }
        $("narration").replaceChildren(fragment);
        supportingPassage = detail.cues.filter(cue => cue.supporting).map(cue => cue.text).join(" ");
        $("ebook-location").textContent = "EPUB reading-order entry " + (detail.spine_index + 1) +
            " · Word offset " + detail.ebook_word_position + " (not a printed page number)";
        detailReady = true;
        updateControls();
    } catch (failure) {
        if (version === detailVersion) {
            $("narration").textContent = failure.message;
            updateControls();
        }
    }
}

async function openArtifact() {
    if (busy || !$("artifact").value) return;
    busy = true;
    detailVersion++;
    detailReady = false;
    error("");
    $("stage-panel").hidden = true;
    $("stage-status").textContent = "";
    $("source-book").hidden = true;
    $("book-link").removeAttribute("href");
    $("review-panel").hidden = true;
    $("review-grid").hidden = true;
    $("visual").removeAttribute("src");
    $("thumbnails").replaceChildren();
    $("summary").textContent = "Validating retained images and narration…";
    updateControls();
    try {
        const result = await request("open", {artifact_id: $("artifact").value});
        current = result.artifact_id;
        rows = result.occurrences;
        selected = -1;
        page = 0;
        $("filter").value = "all";
        $("summary").textContent = (result.title || "Item " + result.item_id) + " · " +
            rows.length + " timed occurrences · " + result.summary.unique_png_count +
            " PNGs · " + result.summary.withheld_count + " withheld · " +
            rows.filter(row => row.method === "between_bounded_exact_cues").length + " recovered across cue gaps";
        if (result.book_url) {
            $("book-link").href = result.book_url;
            $("source-file").textContent = "Reviewed companion file ID: " + result.file_id;
            $("source-book").hidden = false;
        }
        $("stage-panel").hidden = !rows.length || !result.book_url;
        $("review-panel").hidden = !rows.length;
        $("review-grid").hidden = !rows.length;
    } catch (failure) {
        current = null;
        rows = [];
        selected = -1;
        $("summary").textContent = "";
        error(failure.message);
    } finally {
        busy = false;
        updateControls();
        if (rows.length) select(0);
    }
}

async function stageArtifact() {
    if (busy || !current || !rows.length) return;
    if (!window.confirm("Stage this exact visual candidate on the configured server? This may replace the staged visuals for the same transcript.")) return;
    busy = true;
    error("");
    $("stage-status").textContent = "Validating and transferring candidate…";
    updateControls();
    renderGrid();
    try {
        const result = await request("stage", {artifact_id: current});
        $("stage-status").textContent = result.candidate_count + " occurrences staged on server" +
            (result.reused ? " · Already staged" : "") + " · Not playback-qualified";
    } catch (failure) {
        $("stage-status").textContent = "Staging not confirmed. Retry the same candidate.";
        error(failure.message);
    } finally {
        busy = false;
        updateControls();
        renderGrid();
    }
}

async function classify(state) {
    if (busy || !detailReady || selected < 0) return;
    const row = rows[selected];
    busy = true;
    error("");
    updateControls();
    renderGrid();
    try {
        const result = await request("rate", {artifact_id: current, index: row.occurrence_index, state});
        row.rating = result.rating;
    } catch (failure) {
        error(failure.message);
    } finally {
        busy = false;
        updateControls();
        renderGrid();
    }
}

async function init() {
    try {
        const result = await request("list", {});
        const options = result.artifacts.map(id => {
            const option = document.createElement("option");
            option.value = id;
            option.textContent = id;
            return option;
        });
        $("artifact").replaceChildren(...options);
        const linked = location.hash.slice(1);
        if (result.artifacts.includes(linked)) $("artifact").value = linked;
        if (!options.length) $("summary").textContent = "No local delivery artifacts. Prepare a delivery candidate first.";
        updateControls();
        if (result.artifacts.includes(linked)) await openArtifact();
    } catch (failure) {
        error(failure.message);
    }
}

$("copy-passage").addEventListener("click", async () => {
    if (!detailReady || !supportingPassage) return;
    const version = detailVersion;
    try {
        await navigator.clipboard.writeText(supportingPassage);
        if (version === detailVersion) $("copy-status").textContent = "Copied. Use the phrase to locate the passage in your reader.";
    } catch {
        if (version === detailVersion) $("copy-status").textContent = "Clipboard unavailable; select and copy the highlighted narration.";
    }
});
$("stage").addEventListener("click", stageArtifact);
$("open").addEventListener("click", openArtifact);
$("artifact").addEventListener("change", updateControls);
$("previous").addEventListener("click", () => navigate(-1));
$("next").addEventListener("click", () => navigate(1));
for (const state of ["correct", "incorrect", "unreviewed"]) $(state).addEventListener("click", () => classify(state));
$("filter").addEventListener("change", () => {
    page = 0;
    const candidates = navigationRows();
    if ($("filter").value === "recovered" && candidates.length && !candidates.includes(rows[selected])) {
        select(rows.indexOf(candidates[0]));
    } else {
        updateControls();
        renderGrid();
    }
});
$("page-prev").addEventListener("click", () => { page--; renderGrid(); });
$("page-next").addEventListener("click", () => { page++; renderGrid(); });
init();
