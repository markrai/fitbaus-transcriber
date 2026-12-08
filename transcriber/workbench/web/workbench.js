(() => {
    const modes = [
        {path: "/", link: document.getElementById("transcriber-mode"), panel: document.getElementById("transcriber-panel")},
        {path: "/narrator", link: document.getElementById("narrator-mode"), panel: document.getElementById("narrator-panel")}
    ];
    if (modes.some(mode => !mode.link || !mode.panel)) return;

    function activate(path, navigate = false) {
        const selected = modes.find(mode => mode.path === path);
        if (!selected) return;
        if (navigate && location.pathname !== path) history.pushState(null, "", path);
        for (const mode of modes) {
            const active = mode === selected;
            const wasHidden = mode.panel.hidden;
            if (!active && mode.panel.contains(document.activeElement)) selected.link.focus();
            mode.panel.hidden = !active;
            if (active) mode.link.setAttribute("aria-current", "page");
            else mode.link.removeAttribute("aria-current");
            if (active && wasHidden) mode.panel.dispatchEvent(new Event("workbench:activate"));
        }
    }

    for (const mode of modes) {
        mode.link.addEventListener("click", event => {
            if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
                event.shiftKey || event.altKey) return;
            event.preventDefault();
            activate(mode.path, true);
        });
    }
    window.addEventListener("popstate", () => activate(location.pathname));
    activate(location.pathname);
})();
