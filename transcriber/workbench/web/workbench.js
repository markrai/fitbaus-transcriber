(() => {
    const $ = id => document.getElementById(id);
    const local = $("library-books");
    const remote = $("books");
    if (!local || !remote || !$("unified-library")) return;

    function detachProjects() {
        for (const card of remote.querySelectorAll(".narrator-project-card")) {
            card.classList.remove("workbench-linked-project");
            local.append(card);
        }
    }

    function reconcile() {
        detachProjects();
        const query = $("search").value.trim().toLowerCase();
        const rows = new Map([...remote.querySelectorAll(".workbench-remote-book")]
            .map(row => [row.dataset.bookId, row]));
        const cards = [...local.children];
        const counts = new Map();
        for (const card of cards) {
            const id = card.dataset.remoteItem;
            if (id) counts.set(id, (counts.get(id) || 0) + 1);
        }
        for (const card of cards) {
            const id = card.dataset.remoteItem;
            const match = id && counts.get(id) === 1 ? rows.get(id) : null;
            card.hidden = !card.dataset.searchText?.includes(query);
            if (match) {
                card.hidden = false;
                card.classList.add("workbench-linked-project");
                match.append(card);
            }
        }
        $("unified-empty").hidden = rows.size > 0 || cards.some(card => !card.hidden);
    }

    document.addEventListener("workbench:before-catalog", detachProjects);
    document.addEventListener("workbench:before-projects", detachProjects);
    document.addEventListener("workbench:catalog-rendered", reconcile);
    document.addEventListener("workbench:projects-rendered", reconcile);
    $("search").addEventListener("input", reconcile);
    $("new-ebook").addEventListener("click", () => $("ebook").click());
    $("refresh").addEventListener("click", () => $("library-refresh").click());
})();
