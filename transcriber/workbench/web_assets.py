from pathlib import Path


WEB = Path(__file__).resolve().parent / "web"


def read_html(name):
    return (WEB / name).read_text(encoding="utf-8")


def render_hosted_index():
    return read_html("index.html").replace(
        "{{transcriber_panel}}", read_html("transcriber-panel.html"), 1
    ).replace("<body>", '<body class="hosted">', 1).encode("utf-8")


def render_local_workbench(narrator=False):
    html = read_html("workbench.html")
    transcriber = read_html("transcriber-panel.html")
    production, library = transcriber.split('<section>\n<div class="section-header"><h2>Audiobook library</h2>', 1)
    actions = library.split('<div id="hosted-execution"', 1)[1]
    actions, footer = actions.rsplit("</section>", 1)
    actions = '<div id="hosted-execution"' + actions
    editor, management = read_html("narrator.html").split('<section id="library">', 1)
    management = management.split('<div id="library-books"></div>', 1)[1]
    management, tail = management.rsplit("</section>", 1)
    for key, value in {
        "transcriber_actions": actions,
        "transcriber_activity": production + footer,
        "narrator_editor": editor + tail,
        "narrator_actions": management + '<button id="library-refresh" class="secondary" hidden>Refresh projects</button>',
    }.items():
        html = html.replace("{{" + key + "}}", value, 1)
    return html.encode("utf-8")
