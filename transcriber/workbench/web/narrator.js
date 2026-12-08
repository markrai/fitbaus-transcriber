const $ = id => document.getElementById(id);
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

async function api(path, options) {
    const response = await fetch("/api/narrator/" + path, {cache: "no-store", ...options});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Narrator request failed");
    return data;
}

function error(message) {
    $("error").textContent = message || "";
    $("error").hidden = !message;
}

function controls() {
    const busy = working || uploading;
    $("ebook").disabled = busy;
    $("prepare").disabled = busy || !$("ebook").files.length;
    $("sections").disabled = busy;
    $("budget").disabled = busy;
    $("reviewed").disabled = busy || !sectionReady;
    $("license").disabled = busy || !sectionReady;
    $("generate").disabled = busy || !configured || !sectionReady || !$("reviewed").checked || !$("license").checked;
}

function showSource(source) {
    if (source?.manifest_sha256 === current?.manifest_sha256) return;
    current = source;
    ++sectionVersion;
    sectionReady = false;
    $("review").hidden = !source;
    $("book").textContent = source ? [source.title || "Untitled ebook", source.author, source.word_count + " words", source.sections.length + " sections"].filter(Boolean).join(" · ") : "";
    $("sections").replaceChildren();
    $("reviewed").checked = false;
    $("license").checked = false;
    if (!source) return;
    const placeholder = new Option("Select a section", "");
    placeholder.disabled = true;
    placeholder.selected = true;
    $("sections").append(placeholder);
    for (const row of source.sections) {
        const option = new Option("Section " + (row.index + 1) + " · " + row.word_count + " words" + (row.eligible ? "" : " · unavailable"), row.index);
        option.disabled = !row.eligible;
        $("sections").append(option);
    }
    $("text").textContent = "";
    $("findings").textContent = "";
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
    $("progress").textContent = "Section " + (preview.section + 1) + " · " + preview.completed_segments + " of " + preview.segment_count + " segments generated";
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

async function refresh() {
    if (refreshing || uploading) return;
    refreshing = true;
    const version = requestVersion;
    try {
        const status = await api("status");
        if (version !== requestVersion) return;
        working = status.running;
        configured = !status.configuration_error;
        $("configuration").textContent = status.configuration_error || "";
        $("configuration").hidden = configured;
        showSource(status.source);
        $("state").textContent = {idle: "Idle", running: "Generating · GPU", ready: "Preview ready", failed: "Failed"}[status.state] || status.state;
        if (status.error) error(status.error);
        const preview = status.preview;
        if (preview || activePreview) showPreview(preview);
        $("generate").textContent = preview && $("sections").value === String(preview.section) && preview.completed_segments < preview.segment_count ? "Generate next segment" : "Generate preview";
    } catch (failure) {
        if (version !== requestVersion) return;
        configured = false;
        error(failure.message);
    } finally {
        refreshing = false;
        controls();
    }
}

$("ebook").addEventListener("change", controls);
$("sections").addEventListener("change", loadSection);
$("reviewed").addEventListener("change", controls);
$("license").addEventListener("change", controls);
$("prepare").addEventListener("click", async () => {
    const file = $("ebook").files[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".epub") || file.size > 64 * 1024 * 1024 || !file.size) {
        error("Select a nonempty EPUB no larger than 64 MiB.");
        return;
    }
    uploading = true;
    ++requestVersion;
    error("");
    controls();
    $("state").textContent = "Extracting EPUB";
    try {
        showSource(await api("upload", {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file}));
        $("ebook").value = "";
    } catch (failure) {
        error(failure.message);
    } finally {
        uploading = false;
        await refresh();
    }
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
setInterval(refresh, 1500);
