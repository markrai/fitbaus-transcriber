import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
import {IndexWatch} from "../transcriber/workbench/web/narrator-index.mjs";

function narratorHarness() {
    const nodes = new Map();
    const makeNode = () => {
        const classes = new Set();
        const attributes = new Map();
        return {
            children: [], dataset: {}, files: [], checked: false, hidden: false,
            classList: {
                toggle(name, force) {
                    const enabled = force === undefined ? !classes.has(name) : Boolean(force);
                    if (enabled) classes.add(name);
                    else classes.delete(name);
                    return enabled;
                },
                contains(name) { return classes.has(name); }
            },
            addEventListener() {}, querySelectorAll() { return []; },
            append(...items) { this.children.push(...items); },
            replaceChildren(...items) { this.children = items; },
            setAttribute(name, value) { attributes.set(name, String(value)); },
            getAttribute(name) { return attributes.get(name) ?? null; },
            removeAttribute(name) {
                attributes.delete(name);
                if (name === "value") delete this.value;
            },
            pause() {}, load() {}, scrollIntoView() {}
        };
    };
    const document = {
        documentElement: {dataset: {}}, hidden: false,
        addEventListener() {}, createElement: makeNode,
        getElementById(id) {
            if (!nodes.has(id)) nodes.set(id, makeNode());
            return nodes.get(id);
        }
    };
    const requests = [];
    const books = [{title: "Alice", author: "Carroll", seconds: 42, chapters: 1,
        job_id: "a".repeat(64), book_id: "b".repeat(64), delivery: "transferred"}];
    const projects = [{project_id: "c".repeat(64), sections: [1]},
        {project_id: "d".repeat(64), sections: [1, 2]}];
    const groups = [{key: "source:" + "e".repeat(64), title: "Alice", author: "Carroll",
        versions: [{project: projects[0], books}, {project: projects[1], books: []}]}];
    const context = vm.createContext({document, IndexWatch, performance,
        fetch: async (url, options) => {
            requests.push({url, options});
            return {ok: true, json: async () => ({groups, project_count: 2, book_count: 1, delivery_available: false})};
        }});
    const source = readFileSync(new URL("../transcriber/workbench/web/narrator.js", import.meta.url), "utf8");
    const start = source.indexOf("\nrefresh();\nfunction loadCollections");
    assert.ok(start > 0);
    vm.runInContext(source.slice(0, start).replace(/^import[^\n]+\n/, ""), context);
    return {context, document, requests, books, node: id => document.getElementById(id)};
}

function unifiedHarness() {
    const nodes = new Map();
    const events = new Map();
    class Node {
        constructor(className = "", data = {}) {
            this.className = className;
            this.dataset = data;
            this.children = [];
            this.value = "";
            this.hidden = false;
            this.parentNode = null;
            const classes = new Set(className.split(" "));
            this.classList = {add: value => classes.add(value), remove: value => classes.delete(value),
                contains: value => classes.has(value)};
        }
        append(node) {
            if (node.parentNode) node.parentNode.children.splice(node.parentNode.children.indexOf(node), 1);
            node.parentNode = this;
            this.children.push(node);
        }
        querySelectorAll(selector) {
            const name = selector.slice(1);
            return this.children.flatMap(child => [
                ...(child.classList.contains(name) ? [child] : []), ...child.querySelectorAll(selector)]);
        }
        addEventListener() {}
        click() {}
    }
    const node = id => {
        if (!nodes.has(id)) nodes.set(id, new Node());
        return nodes.get(id);
    };
    const document = {documentElement: {dataset: {absAuth: "connected", workbenchReadableKeys: '["scope"]'}},
        getElementById: node, addEventListener: (name, fn) => {
            if (!events.has(name)) events.set(name, []);
            events.get(name).push(fn);
        }};
    const emit = name => { for (const fn of events.get(name) || []) fn(); };
    const remote = (id, title) => {
        const card = new Node("workbench-remote-book", {bookId: id, searchText: title});
        node("books").append(card);
        return card;
    };
    const project = (title, publications) => {
        const card = new Node("narrator-project-card", {searchText: title, publications: JSON.stringify(publications)});
        node("library-books").append(card);
        return card;
    };
    vm.runInNewContext(readFileSync(new URL("../transcriber/workbench/web/workbench.js", import.meta.url), "utf8"), {document});
    return {document, node, emit, remote, project};
}

test("unified library joins only unambiguous scoped publication identities and preserves local projects", () => {
    const {document, node, emit, remote, project} = unifiedHarness();
    const alice = remote("item-a", "alice remote");
    const sameTitle = remote("item-b", "alice remote");
    const linked = project("alice local", [{key: "scope", item: "item-a"}]);
    const unrelated = project("alice remote", [{key: "wrong-account", item: "item-b"}]);
    const testBook = project("harbour fixture", []);
    emit("workbench:projects-rendered");
    assert.equal(linked.parentNode, alice);
    assert.equal(unrelated.parentNode, node("library-books"));
    assert.equal(testBook.parentNode, node("library-books"));
    assert.equal(sameTitle.children.length, 0);
    node("search").value = "alice local";
    emit("workbench:catalog-rendered");
    assert.equal(alice.hidden, false);
    assert.equal(sameTitle.hidden, true);
    assert.equal(testBook.hidden, true);
    emit("workbench:before-catalog");
    assert.equal(linked.parentNode, node("library-books"));
    emit("workbench:catalog-rendered");
    assert.equal(linked.parentNode, alice);
    document.documentElement.dataset.absAuth = "signed_out";
    emit("workbench:abs-auth");
    assert.equal(linked.parentNode, node("library-books"));
    document.documentElement.dataset.absAuth = "connected";
    const duplicate = project("another local source", [{key: "scope", item: "item-a"}]);
    emit("workbench:projects-rendered");
    assert.equal(linked.parentNode, node("library-books"));
    assert.equal(duplicate.parentNode, node("library-books"));
    const multi = project("two publications", [{key: "scope", item: "item-a"}, {key: "scope", item: "item-b"}]);
    emit("workbench:projects-rendered");
    assert.equal(multi.parentNode, node("library-books"));
});

test("library renders on startup and a failed render can be retried", async () => {
    const {context, node} = narratorHarness();
    const list = node("library-books");
    const replace = list.replaceChildren;
    list.replaceChildren = () => { throw new Error("render failed"); };
    await vm.runInContext("refreshLibrary()", context);
    assert.equal(node("library-status").textContent, "render failed");
    assert.equal(vm.runInContext("libraryKey", context), "");
    list.replaceChildren = replace;
    await vm.runInContext("refreshLibrary()", context);
    assert.equal(node("library-status").textContent, "1 book · 2 saved plans · 1 mastered audiobook");
    assert.equal(list.children.length, 1);
    const card = list.children[0];
    assert.equal(card.children[0].textContent, "Alice");
    assert.equal(card.children[2].children[0].children[0].textContent, "1 selected chapter");
    assert.equal(card.children[3].children[0].textContent, "1 other saved version");
    assert.equal(card.children[3].children[1].children[0].children[0].textContent, "2 selected chapters");
    assert.equal(vm.runInContext("indexRows.size", context), 1);
});

test("released outputs retain remote reconciliation but hide local playback and delivery", async () => {
    const {context, node, books} = narratorHarness();
    books[0].local_audio = false;
    books[0].api_delivery = {state: "indexed", key: "a"};
    await vm.runInContext("refreshLibrary()", context);
    const row = node("library-books").children[0].children[2].children[1];
    const labels = row.children.slice(1).map(child => child.textContent);
    assert.ok(labels.includes("Verify remote copy"));
    assert.ok(!labels.includes("Listen"));
    assert.ok(!labels.includes("Download"));
    assert.ok(!labels.includes("Release local audio"));
    assert.equal(vm.runInContext('canDeliverBook({local_audio: false, delivery: "transferred"})', context), false);
});

test("saved destination survives discovery and cannot silently switch to another library", () => {
    const {context, node} = narratorHarness();
    vm.runInContext(`
        apiDestinations = [{key: "other", label: "Other library"}];
        restoreDestination({mode: "api", destination_key: "original"});
    `, context);
    assert.equal(node("abs-destination").value, "");
    assert.equal(vm.runInContext("automaticDeliveryConfigured", context), false);
    vm.runInContext('apiDestinations.push({key: "original", label: "Original library"}); renderDestinations()', context);
    assert.equal(node("abs-destination").value, "original");
    assert.equal(vm.runInContext("automaticDeliveryConfigured", context), true);
    assert.equal(vm.runInContext('canDeliverBook({delivery: "pending", production_intent: {mode: "api", destination_key: "original"}})', context), true);
    assert.equal(vm.runInContext('canDeliverBook({delivery: "pending", production_intent: {mode: "api", destination_key: "other"}})', context), false);
});

test("mastered selection disables redundant production while fully saved narration offers mastering", () => {
    const {context, node} = narratorHarness();
    vm.runInContext(`
        current = {sections: [{index: 1, eligible: true}]};
        configured = true;
        bookSelection = restoredSelection = [1];
        restoredMastered = true;
        controls();
    `, context);
    assert.equal(node("book-create").hidden, true);
    assert.equal(node("book-mastered-note").hidden, false);
    vm.runInContext(`
        restoredMastered = false;
        recovery = {job_id: "a", state: "interrupted", selection: [1], completed_segments: 2,
            segment_count: 2, sections: [{index: 1, completed_segments: 2, segment_count: 2}]};
        activeBook = recovery;
        controls();
    `, context);
    assert.equal(node("book-create").hidden, false);
    assert.equal(node("book-create").textContent, "Master saved audio");
    assert.equal(node("book-finish").hidden, true);
});

test("production controls follow exact active project and terminal state", () => {
    const {context, node} = narratorHarness();
    vm.runInContext(`
        working = true;
        activeBook = {project_id: "project-a", state: "running"};
        controls();
    `, context);
    assert.equal(vm.runInContext('activeProjectMatches("project-a")', context), true);
    assert.equal(vm.runInContext('activeProjectMatches("project-b")', context), false);
    assert.equal(node("book-pause").hidden, false);
    assert.equal(node("book-resume").hidden, true);
    assert.equal(node("book-cancel").hidden, false);
    vm.runInContext('activeBook.state = "paused"; controls()', context);
    assert.equal(node("book-pause").hidden, true);
    assert.equal(node("book-resume").hidden, false);
    assert.equal(node("book-cancel").hidden, false);
    vm.runInContext('activeBook.state = "assembling"; controls()', context);
    assert.equal(node("book-job-actions").hidden, true);
    vm.runInContext('working = false; activeBook.state = "failed"; controls()', context);
    assert.equal(node("book-job-actions").hidden, true);
    assert.equal(node("book-review-saved").hidden, false);
    assert.equal(vm.runInContext("stoppedProject()", context), "project-a");
    assert.equal(vm.runInContext('activeProjectMatches("project-a")', context), false);
    vm.runInContext('activeBook.state = "ready"; controls()', context);
    assert.equal(node("book-review-saved").hidden, true);
});

test("remove EPUB clears the exact server selection and editor without deleting saved projects", async () => {
    const {context, node, requests} = narratorHarness();
    vm.runInContext(`
        current = {manifest_sha256: "a".repeat(64), title: "Alice", sections: [{index: 1, eligible: true}]};
        bookSelection = [1];
        restoredSelection = [1];
        restoredMastered = true;
        destinationPreference = "saved-library";
        $("book-reviewed").checked = true;
        $("book-license").checked = true;
        $("text").textContent = "Old chapter";
        $("findings").textContent = "Old findings";
        $("book-sections").children = [{}];
        controls();
        api = async (path, options) => {
            if (path !== "clear-source") throw new Error("Unexpected request");
            if (JSON.parse(options.body).manifest_sha256 !== "a".repeat(64)) throw new Error("Wrong EPUB");
            return {cleared: true};
        };
        refresh = async () => {};
    `, context);
    assert.equal(node("clear-ebook").hidden, false);
    assert.equal(node("clear-ebook").disabled, false);
    await vm.runInContext("clearEbook()", context);
    assert.equal(vm.runInContext("current", context), null);
    assert.equal(vm.runInContext("restoredSelection", context), null);
    assert.equal(vm.runInContext("bookSelection.length", context), 0);
    assert.equal(vm.runInContext("destinationPreference", context), "saved-library");
    assert.equal(node("book-title").textContent, "Choose an ebook");
    assert.equal(node("text").textContent, "");
    assert.equal(node("findings").textContent, "");
    assert.equal(node("book-sections").children.length, 0);
    assert.equal(node("book-reviewed").checked, false);
    assert.equal(node("book-license").checked, false);
    assert.equal(node("audiobook").hidden, true);
    assert.equal(node("book-output").hidden, true);
    assert.equal(node("output").hidden, true);
    assert.equal(node("clear-ebook").hidden, true);
    assert.equal(requests.length, 0);
});

test("remove EPUB preserves selection on server refusal and cannot run during production", async () => {
    const {context, node} = narratorHarness();
    vm.runInContext(`
        current = {manifest_sha256: "a".repeat(64), sections: []};
        let clearCalls = 0;
        api = async () => { clearCalls++; throw new Error("The loaded EPUB changed."); };
        refresh = async () => {};
        working = true;
        controls();
    `, context);
    assert.equal(node("clear-ebook").disabled, true);
    await vm.runInContext("clearEbook()", context);
    assert.equal(vm.runInContext("clearCalls", context), 0);
    vm.runInContext("working = false; controls()", context);
    await vm.runInContext("clearEbook()", context);
    assert.equal(vm.runInContext("clearCalls", context), 1);
    assert.equal(vm.runInContext("current.manifest_sha256", context), "a".repeat(64));
    assert.equal(node("narrator-error").textContent, "The loaded EPUB changed.");
    assert.equal(node("clear-ebook").disabled, false);
});

test("storage review cannot delete until explicitly confirmed", async () => {
    const {context, node, requests} = narratorHarness();
    vm.runInContext(`
        storageRequest = async body => {
            if (body.action === "review") return {kind: body.kind, identity: body.identity,
                bytes: 1048576, project_count: 1, job_count: 1, output_count: 1, token: "c".repeat(64)};
            throw new Error("Unexpected storage mutation");
        };
    `, context);
    await vm.runInContext('reviewCleanup("version", "a".repeat(64), "Alice")', context);
    assert.equal(node("cleanup-panel").hidden, false);
    assert.equal(node("cleanup-confirm").disabled, false);
    assert.match(node("cleanup-detail").textContent, /1\.0 MiB/);
    assert.match(node("cleanup-detail").textContent, /Audiobookshelf is not modified/);
    vm.runInContext("closeCleanup()", context);
    assert.equal(node("cleanup-panel").hidden, true);
    await vm.runInContext("commitCleanup()", context);
    assert.equal(requests.length, 0);
});

test("completed-chapter action requires a recovery identity and never falls back to create", async () => {
    const {context, node, requests} = narratorHarness();
    vm.runInContext(`
        current = {manifest_sha256: "c".repeat(64), sections: [{index: 1, eligible: true}, {index: 2, eligible: true}]};
        bookSelection = [1];
        configured = true;
        recovery = {job_id: "a".repeat(64), state: "interrupted", selection: [1, 2],
            sections: [{index: 1, completed_segments: 2, segment_count: 2}, {index: 2, completed_segments: 1, segment_count: 2}]};
        refresh = async () => {};
        refreshLibrary = async () => {};
    `, context);
    node("book-deliver").checked = false;
    node("book-local").checked = true;
    node("book-reviewed").checked = true;
    node("book-license").checked = true;
    vm.runInContext("controls()", context);
    assert.equal(node("book-create").hidden, true);
    assert.equal(node("book-finish").hidden, false);
    await vm.runInContext("submitBook(false)", context);
    assert.equal(requests.length, 0);
    await vm.runInContext("submitBook(true)", context);
    assert.equal(requests.length, 1);
    assert.equal(JSON.parse(requests[0].options.body).recover_from_job, "a".repeat(64));
    assert.equal(JSON.parse(requests[0].options.body).deliver_to_abs, false);
    vm.runInContext("working = false; uploading = false; recovery = null;", context);
    node("book-reviewed").checked = true;
    node("book-license").checked = true;
    await vm.runInContext("submitBook(true)", context);
    assert.equal(requests.length, 1);
});

test("default Audiobookshelf workflow blocks missing destination and submits explicit approval when configured", async () => {
    const {context, node, requests} = narratorHarness();
    vm.runInContext(`
        current = {manifest_sha256: "c".repeat(64), sections: [{index: 1, eligible: true}]};
        bookSelection = [1];
        configured = true;
        refresh = async () => {};
        refreshLibrary = async () => {};
    `, context);
    node("book-deliver").checked = true;
    node("book-reviewed").checked = true;
    node("book-license").checked = true;
    vm.runInContext("controls()", context);
    assert.equal(node("book-create").disabled, true);
    assert.equal(node("book-deliver-note").classList.contains("destination-blocked"), true);
    await vm.runInContext("submitBook(false)", context);
    assert.equal(requests.length, 0);
    vm.runInContext("automaticDeliveryConfigured = true; controls()", context);
    assert.equal(node("book-create").disabled, false);
    assert.equal(node("book-deliver-note").classList.contains("destination-blocked"), false);
    await vm.runInContext("submitBook(false)", context);
    assert.equal(requests.length, 1);
    assert.equal(JSON.parse(requests[0].options.body).deliver_to_abs, true);
});

test("sole discovered library replaces the empty placeholder, but multiple libraries require selection", () => {
    const {context, node} = narratorHarness();
    const picker = node("abs-destination");
    picker.value = "";
    vm.runInContext('indexAuthState = "connected"; apiDestinations = [{key: "a", label: "Private books"}]; renderDestinations()', context);
    assert.equal(picker.value, "a");
    assert.equal(vm.runInContext("automaticDeliveryConfigured", context), true);
    node("book-license").checked = true;
    vm.runInContext('apiDestinations.push({key: "b", label: "Other books"}); renderDestinations()', context);
    assert.equal(picker.value, "a");
    assert.equal(node("book-license").checked, true);
    picker.value = "";
    vm.runInContext("renderDestinations()", context);
    assert.equal(picker.value, "");
    assert.equal(vm.runInContext("automaticDeliveryConfigured", context), false);
    picker.value = "a";
    node("book-license").checked = true;
    vm.runInContext('apiDestinations = [{key: "b", label: "Other books"}]; renderDestinations()', context);
    assert.equal(picker.value, "");
    assert.equal(node("book-license").checked, false);
    assert.equal(vm.runInContext("automaticDeliveryConfigured", context), false);
});

test("destination messages distinguish sign-in, selection, permission and discovery failures", () => {
    const {context, node} = narratorHarness();
    node("book-deliver").checked = true;
    vm.runInContext('indexAuthState = "signed_out"; destinationDiscovery = "signed_out"; controls()', context);
    assert.equal(node("book-deliver-note").textContent, "Connect Audiobookshelf above.");
    vm.runInContext('indexAuthState = "connected"; destinationDiscovery = "ready"; controls()', context);
    assert.match(node("book-deliver-note").textContent, /^Select a private audiobook library/);
    vm.runInContext('destinationDiscovery = "empty"; controls()', context);
    assert.match(node("book-deliver-note").textContent, /upload permission/);
    vm.runInContext('destinationDiscovery = "error"; destinationFailure = "Server unavailable"; controls()', context);
    assert.match(node("book-deliver-note").textContent, /Server unavailable/);
    vm.runInContext('destinationDiscovery = "loading"; controls()', context);
    assert.match(node("book-deliver-note").textContent, /^Checking/);
});

test("authenticated destination submits its bound identity, not the filesystem fallback", async () => {
    const {context, node, requests} = narratorHarness();
    vm.runInContext(`
        current = {manifest_sha256: "c".repeat(64), sections: [{index: 1, eligible: true}]};
        bookSelection = [1];
        configured = true;
        apiDestinations = [{key: "d".repeat(64), label: "Private books"}];
        refresh = async () => {};
        refreshLibrary = async () => {};
    `, context);
    node("abs-destination").value = "d".repeat(64);
    node("book-deliver").checked = true;
    node("book-reviewed").checked = true;
    node("book-license").checked = true;
    vm.runInContext("selectDestination(); controls()", context);
    assert.equal(node("book-create").disabled, false);
    await vm.runInContext("submitBook(false)", context);
    const request = JSON.parse(requests[0].options.body);
    assert.equal(request.deliver_to_abs, true);
    assert.equal(request.api_destination, "d".repeat(64));
    vm.runInContext("working = false; uploading = false; apiDestinations = []; selectDestination(); controls()", context);
    assert.equal(node("book-create").disabled, true);
});

test("narration progress distinguishes measuring, estimated and stale throughput", () => {
    const {context, node} = narratorHarness();
    vm.runInContext(`showBookProgress({state: "running", completed_segments: 3,
        segment_count: 10, eta_state: "measuring"})`, context);
    assert.match(node("book-progress-note").textContent, /3 \/ 10 verified segments.*ETA not yet available/);
    vm.runInContext(`showBookProgress({state: "running", completed_segments: 4,
        segment_count: 10, eta_state: "estimated", segments_per_minute: 6, audio_realtime_factor: 1.5})`, context);
    assert.match(node("book-progress-note").textContent, /6.0 segments\/min.*1.50× real time.*ETA covers narration only/);
    vm.runInContext(`showBookProgress({state: "running", completed_segments: 4,
        segment_count: 10, eta_state: "stale"})`, context);
    assert.match(node("book-progress-note").textContent, /ETA temporarily unavailable/);
    vm.runInContext(`showBookProgress({state: "paused", completed_segments: 4,
        segment_count: 10, eta_state: "inactive"})`, context);
    assert.equal(node("book-progress-note").hidden, true);
});

test("mastering displays stage progress and delivery stays indeterminate", () => {
    const {context, document, node} = narratorHarness();
    node("book-mastering-stages").replaceChildren(...Array.from({length: 5}, () => document.createElement("li")));
    vm.runInContext(`
        showBookProgress({state: "assembling", completed_segments: 10, segment_count: 10,
            mastering_progress: {stage: "analyze_loudness", completed: 64, total: 100, attempt: 1}});
    `, context);
    assert.equal(node("book-percent").textContent, "Stage 3 of 5");
    assert.equal(node("book-progress").value, 64);
    assert.equal(node("book-mastering-stages").children[2].dataset.status, "active");
    assert.match(node("book-progress-note").textContent, /Narration complete.*64% of this stage/);
    vm.runInContext(`
        showBookProgress({state: "assembling", delivery: "transferring",
            completed_segments: 10, segment_count: 10});
    `, context);
    assert.equal(node("book-percent").textContent, "Delivery");
    assert.equal(node("book-progress").value, undefined);
    assert.equal(node("book-mastering-stages").hidden, true);
});

test("one immediate check and three bounded retries", () => {
    const watch = new IndexWatch();
    watch.select("book");
    assert.equal(watch.take(0, false), null);
    const first = watch.take(0, true);
    assert.equal(watch.take(1, true), null);
    watch.settle(first, "not_indexed", 10);
    assert.equal(watch.take(5009, true), null);
    const second = watch.take(5010, true);
    watch.settle(second, "incomplete", 5020);
    assert.equal(watch.take(20019, true), null);
    const third = watch.take(20020, true);
    watch.settle(third, "unavailable", 20030);
    const fourth = watch.take(50030, true);
    assert.ok(fourth);
    watch.settle(fourth, "not_indexed", 50040);
    assert.equal(watch.take(1000000, true), null);
    assert.equal(watch.attempts, 4);
});

test("confirmed or terminal responses stop polling", () => {
    for (const state of ["indexed", "indexed_audio_only", "conflict", "configuration_mismatch", "not_configured", "sign_in", "invalid"]) {
        const watch = new IndexWatch();
        watch.select("book");
        watch.settle(watch.take(0, true), state, 1);
        assert.equal(watch.take(1000000, true), null, state);
    }
});

test("authentication changes invalidate outstanding observations", () => {
    const watch = new IndexWatch();
    watch.select("book");
    const old = watch.take(0, true);
    watch.restart();
    const current = watch.take(1, true);
    watch.settle(old, "indexed", 2);
    assert.equal(watch.pending, true);
    watch.settle(current, "indexed", 3);
    assert.equal(watch.take(1000000, true), null);
});

test("a new delivery has its own retry budget", () => {
    const watch = new IndexWatch();
    watch.select("first");
    const old = watch.take(0, true);
    watch.select("second");
    const current = watch.take(1, true);
    watch.settle(old, "indexed", 2);
    assert.equal(watch.pending, true);
    assert.equal(current.key, "second");
    watch.select("second");
    assert.equal(watch.take(3, true), null);
    watch.settle(current, "indexed", 4);
    assert.equal(watch.attempts, 1);
});


test("review progress distinguishes processed from verified", () => {
    const {context, node} = narratorHarness();
    vm.runInContext('showBookProgress({state: "needs_review", segment_count: 596, completed_segments: 537, needs_review_segments: 59})', context);
    assert.equal(node("book-percent").textContent, "100% processed");
    assert.equal(node("book-progress").value, 596);
    assert.match(node("book-progress-note").textContent, /537 \/ 596 verified/);
    assert.match(node("book-progress-note").textContent, /59 require review/);
    assert.match(node("book-progress-note").textContent, /0 unprocessed/);
    vm.runInContext('showBookProgress({state: "needs_review", segment_count: 10, completed_segments: 4, needs_review_segments: 2})', context);
    assert.equal(node("book-percent").textContent, "60% processed");
    assert.match(node("book-progress-note").textContent, /4 unprocessed/);
});

test("local edition requires fresh approval for an exact unblocked proposal", () => {
    const {context, node} = narratorHarness();
    const proposal = {state: "needs_review", job_id: "a".repeat(64), local_edition_available: true,
        local_edition: {state: "proposal", proposal_sha256: "b".repeat(64), can_complete: true,
            counts: {"verifier-rejected": 1, uncertain: 1}, findings: [
                {segment_index: 1, piece: 0, status: "verifier-rejected", attempt: 1,
                 reasons: ["words-missing"], text: "Original words", transcript: "Original"}]}};
    const show = value => vm.runInContext("showLocalEdition(" + JSON.stringify(value) + ")", context);
    show(proposal);
    assert.equal(node("book-local-edition-proposal").hidden, false);
    assert.equal(node("book-local-edition-approval").checked, false);
    assert.match(node("book-local-edition-status").textContent, /1 verifier-rejected/);
    assert.match(node("book-local-edition-findings").children[0].textContent, /words-missing/);
    node("book-local-edition-approval").checked = true;
    show(proposal);
    assert.equal(node("book-local-edition-approval").checked, true);
    proposal.local_edition.proposal_sha256 = "c".repeat(64);
    proposal.local_edition.can_complete = false;
    proposal.local_edition.counts.blocked = 1;
    show(proposal);
    assert.equal(node("book-local-edition-approval").checked, false);
    assert.equal(node("book-local-edition-approval").disabled, true);
    assert.match(node("book-local-edition-status").textContent, /Repair blocked pieces/);
    show(null);
    assert.equal(node("book-local-edition").hidden, true);
});


test("temporary destination loss does not revoke consent or silently change library", () => {
    const {context, node} = narratorHarness();
    const picker = node("abs-destination");
    vm.runInContext('indexAuthState = "connected"; destinationDiscovery = "ready"; apiDestinations = [{key:"a",label:"Original"}]; renderDestinations()', context);
    assert.equal(picker.value,"a");
    node("book-license").checked = true;
    vm.runInContext('destinationDiscovery = "error"; apiDestinations = []; renderDestinations()', context);
    assert.equal(picker.value,"");
    assert.equal(node("book-license").checked,true);
    assert.equal(vm.runInContext("automaticDeliveryConfigured",context),false);
    vm.runInContext('destinationDiscovery = "ready"; apiDestinations = [{key:"a",label:"Original"}]; renderDestinations()', context);
    assert.equal(picker.value,"a");
    assert.equal(node("book-license").checked,true);
    vm.runInContext('apiDestinations = [{key:"b",label:"Other"}]; renderDestinations()',context);
    assert.equal(picker.value,"");
    assert.equal(node("book-license").checked,false);
});

test("derived approval identifies the bound library, not the current picker", () => {
    const {context,node} = narratorHarness();
    const proposal = {state:"needs_review",job_id:"a",local_edition_available:true,
        local_edition:{state:"proposal",proposal_sha256:"b",can_complete:true,findings:[],
            automatic_delivery:true,destination_key:"original"}};
    const show = () => vm.runInContext("showLocalEdition("+JSON.stringify(proposal)+")",context);
    vm.runInContext('apiDestinations = [{key:"other",label:"Other"}]',context);
    show();
    assert.equal(node("book-local-edition-approval").disabled,true);
    assert.match(node("book-local-edition-status").textContent,/destination unavailable/);
    vm.runInContext('apiDestinations.push({key:"original",label:"Private books"})',context);
    node("abs-destination").value="other";
    show();
    assert.equal(node("book-local-edition-approval").disabled,false);
    assert.match(node("book-local-edition-status").textContent,/automatic delivery to Private books/);
});

test("delivery holds distinguish authentication, account, permission and remote conflict", () => {
    const {context} = narratorHarness();
    const status = (state,key="a",phase="pending") =>
        vm.runInContext("deliveryStatus("+JSON.stringify(state)+","+JSON.stringify(key)+","+JSON.stringify(phase)+")",context);
    assert.match(status("pending"),/Sign in/);
    vm.runInContext('indexAuthState="connected"; destinationDiscovery="ready"; readableDestinationKeys=["b"]; apiDestinations=[]',context);
    assert.match(status("pending"),/account or library unavailable/);
    vm.runInContext('readableDestinationKeys=["a"]',context);
    assert.match(status("pending"),/Upload permission/);
    vm.runInContext('apiDestinations=[{key:"a",label:"Private"}]',context);
    assert.match(status("occupied","a","uncertain"),/nothing overwritten/);
    assert.match(status("upgrade_required","a","uncertain"),/2.39/);
    assert.match(status("retry_exhausted","a","uncertain"),/exhausted/);
});


test("derived metadata observation stays distinct from verified remote audio", () => {
    const {context} = narratorHarness();
    const note = state => vm.runInContext("derivedTagNote("+JSON.stringify(state)+")",context);
    assert.equal(note({phase:"pending"}),"");
    assert.match(note({phase:"indexed",derived_tag:"confirmed"}),/tag confirmed/);
    assert.match(note({phase:"indexed",derived_tag:"missing"}),/tag missing/);
    assert.match(note({phase:"indexed"}),/not confirmed/);
});


test("saved derived delivery requires the bound API destination", () => {
    const {context,node}=narratorHarness();
    vm.runInContext('indexAuthState="connected"; apiDestinations=[{key:"a",label:"Private"},{key:"b",label:"Other"}]',context);
    node("abs-destination").value="a";
    vm.runInContext("selectDestination()",context);
    assert.equal(vm.runInContext('canDeliverBook({saved_derived:true,can_deliver:true,destination_key:"a"})',context),true);
    assert.equal(vm.runInContext('canDeliverBook({saved_derived:true,can_deliver:true,destination_key:"b"})',context),false);
    assert.equal(vm.runInContext('canDeliverBook({saved_derived:true,can_deliver:true,approved_picker:"b"})',context),false);
    assert.equal(vm.runInContext('canDeliverBook({saved_derived:true,can_deliver:false})',context),false);
});


function localAuthHarness() {
    const nodes = new Map();
    const requests = [];
    const node = id => {
        if (!nodes.has(id)) {
            const listeners = new Map();
            nodes.set(id, {
                hidden: false, disabled: false, checked: false, open: false,
                value: id === "local-method" ? "password" : "",
                textContent: "",
                addEventListener(name, callback) { listeners.set(name, callback); },
                async emit(name) { return listeners.get(name)?.({preventDefault() {}}); },
                showModal() { this.open = true; },
                close() { this.open = false; return this.emit("close"); },
                querySelectorAll() { return []; },
                replaceChildren() {}
            });
        }
        return nodes.get(id);
    };
    const document = {getElementById: node, documentElement: {dataset: {}},
        addEventListener() {}, dispatchEvent() {}};
    const context = vm.createContext({
        document, location: {pathname: "/"}, Event: class {},
        fetch: async (url, options) => {
            requests.push({url, options});
            return {ok: true, json: async () => ({ok: true, notice: "Logout could not be confirmed remotely."})};
        }
    });
    const source = readFileSync(new URL("../transcriber/workbench/web/app.js", import.meta.url), "utf8");
    const start = source.indexOf('\nif (hosted) {\n    document.title');
    assert.ok(start > 0);
    vm.runInContext(source.slice(0, start), context);
    vm.runInContext('initLocalAuth(); localAuth = {state: "signed_out", can_change: true, remember_available: true, insecure_http: true, abs_url: "http://example.test"}; authControls()', context);
    return {node, context, requests};
}

test("local account dialog retains explicit HTTP consent, clears credentials and confirms logout", async () => {
    const {node, context, requests} = localAuthHarness();
    assert.equal(node("local-auth").open, false);
    await node("local-auth-open").emit("click");
    assert.equal(node("local-auth").open, true);
    assert.equal(node("local-login").hidden, false);
    assert.equal(node("local-connect").disabled, true);
    node("local-http-confirm").checked = true;
    await node("local-http-confirm").emit("change");
    assert.equal(node("local-connect").disabled, false);
    node("local-password").value = "fixture";
    await node("local-auth-close").emit("click");
    assert.equal(node("local-password").value, "");
    assert.equal(node("local-http-confirm").checked, false);
    assert.equal(requests.length, 0);
    vm.runInContext('localAuth = {state: "connected", can_change: true, remembered: true, transcription_ready: true}; authControls()', context);
    await node("local-signout-open").emit("click");
    assert.equal(node("local-login").hidden, true);
    assert.equal(node("local-signout").hidden, false);
    assert.equal(requests.length, 0);
    await node("local-signout").emit("click");
    assert.equal(requests.length, 1);
    assert.equal(requests[0].url, "/api/auth/logout");
    assert.equal(node("local-auth-title").textContent, "Signed out");
    assert.equal(node("local-login").hidden, true);
    assert.equal(node("local-remember-status").textContent, "Logout could not be confirmed remotely.");
});

test("local transcription batch selection retains the bounded existing admission controls", () => {
    const {node, context} = localAuthHarness();
    vm.runInContext('localAuth = {state: "connected", transcription_ready: true}; selected = new Set(["a", "b"]); updateActions()', context);
    assert.equal(node("count").textContent, "2 selected");
    assert.equal(node("start").disabled, false);
    vm.runInContext('selected = new Set(Array.from({length: 33}, (_, i) => String(i))); updateActions()', context);
    assert.equal(node("start").disabled, true);
    vm.runInContext('selected = new Set(["a"]); running = true; updateActions()', context);
    assert.equal(node("start").disabled, true);
});

test("unconfigured account opens a URL and credential form with fresh HTTP consent", async () => {
    const {node, context, requests} = localAuthHarness();
    vm.runInContext('localAuth = {state: "unconfigured", can_change: true, remember_available: true, abs_url: ""}; authControls()', context);
    await node("local-auth-open").emit("click");
    assert.equal(node("local-login").hidden, false);
    assert.equal(node("local-connect").disabled, true);
    node("local-url").value = "http://example.test:13378";
    await node("local-url").emit("input");
    assert.equal(node("local-http-warning").hidden, false);
    assert.equal(node("local-connect").disabled, true);
    node("local-http-confirm").checked = true;
    await node("local-http-confirm").emit("change");
    node("local-username").value = "reader";
    node("local-password").value = "fixture";
    node("local-remember").checked = true;
    await node("local-login").emit("submit");
    assert.equal(requests.length, 1);
    assert.deepEqual(JSON.parse(requests[0].options.body), {method: "password", abs_url: "http://example.test:13378", allow_insecure: true, remember: true, username: "reader", password: "fixture"});
    assert.equal(node("local-password").value, "");
});
