(() => {
    const $ = id => document.getElementById(id);
    const local = $("library-books");
    const remote = $("books");
    if (!local || !remote || !$("unified-library")) return;

    function readableKeys() {
        if (document.documentElement.dataset.absAuth !== "connected") return new Set();
        try {
            return new Set(JSON.parse(document.documentElement.dataset.workbenchReadableKeys || "[]"));
        } catch {
            return new Set();
        }
    }

    function publication(card, keys) {
        try {
            const records = JSON.parse(card.dataset.publications || "[]");
            const all = new Set(records.map(record => record.item));
            const eligible = new Set(records.filter(record => keys.has(record.key)).map(record => record.item));
            return all.size === 1 && eligible.size === 1 ? [...eligible][0] : null;
        } catch {
            return null;
        }
    }

    function detachProjects() {
        for (const card of remote.querySelectorAll(".narrator-project-card")) {
            card.classList.remove("workbench-linked-project");
            local.append(card);
        }
    }

    function reconcile() {
        const query = $("search").value.trim().toLowerCase();
        const keys = readableKeys();
        const rows = new Map([...remote.querySelectorAll(".workbench-remote-book")]
            .map(row => [row.dataset.bookId, row]));
        const cards = [...local.children, ...remote.querySelectorAll(".narrator-project-card")];
        const counts = new Map();
        const identities = new Map();
        for (const card of cards) {
            const id = publication(card, keys);
            identities.set(card, id);
            if (id) counts.set(id, (counts.get(id) || 0) + 1);
        }
        for (const row of rows.values()) row.hidden = !row.dataset.searchText?.includes(query);
        for (const card of cards) {
            const id = identities.get(card);
            const match = id && counts.get(id) === 1 ? rows.get(id) : null;
            if (match) {
                card.hidden = false;
                if (card.dataset.searchText?.includes(query)) match.hidden = false;
                card.classList.add("workbench-linked-project");
                if (card.parentNode !== match) match.append(card);
            } else {
                card.classList.remove("workbench-linked-project");
                if (card.parentNode !== local) local.append(card);
                card.hidden = !card.dataset.searchText?.includes(query);
            }
        }
        $("unified-empty").hidden = [...rows.values()].some(row => !row.hidden) ||
            [...local.children].some(card => !card.hidden) || !query;
    }

    document.addEventListener("workbench:before-catalog", detachProjects);
    document.addEventListener("workbench:before-projects", detachProjects);
    for (const name of ["workbench:catalog-rendered", "workbench:projects-rendered", "workbench:scope-changed", "workbench:abs-auth"])
        document.addEventListener(name, reconcile);
    $("search").addEventListener("input", reconcile);
    $("new-ebook").addEventListener("click", () => {
        $("production-editor").open = true;
        $("ebook").click();
    });
    $("refresh").addEventListener("click", () => {
        $("library-refresh").click();
        $("abs-destination-refresh").click();
    });
    reconcile();
})();
