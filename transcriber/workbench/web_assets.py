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
    for mode, active in (("transcriber", not narrator), ("narrator", narrator)):
        html = html.replace("{{" + mode + "_current}}", ' aria-current="page"' if active else "")
        html = html.replace("{{" + mode + "_hidden}}", "" if active else " hidden")
    return html.replace(
        "{{transcriber_panel}}", read_html("transcriber-panel.html"), 1
    ).replace("{{narrator_panel}}", read_html("narrator.html"), 1).encode("utf-8")
