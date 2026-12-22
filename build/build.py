"""Builds picker.html from its three sources: head_body.html (styles + layout), app.js (player, timeline,
grabs, settings) and search.js (the Search and Film panels). Icons are %%name%% in the HTML and ic('name') in JS.

    python3 build/build.py
"""
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# one icon set: 24px grid, 1.6 stroke, round caps (Lucide-style shapes, drawn here)
ICONS = {
    "play": ('f', '<path d="M7 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 7 4.5Z"/>'),
    "pause": ('f', '<rect x="6" y="4.5" width="4" height="15" rx="1"/><rect x="14" y="4.5" width="4" height="15" rx="1"/>'),
    "stop": ('f', '<rect x="6" y="6" width="12" height="12" rx="1.5"/>'),
    "skipBack": ('', '<path d="M19 19 9 12l10-7v14Z"/><path d="M5 5v14"/>'),
    "skipFwd": ('', '<path d="m5 5 10 7-10 7V5Z"/><path d="M19 5v14"/>'),
    "stepBack": ('', '<path d="m15 18-6-6 6-6"/>'),
    "stepFwd": ('', '<path d="m9 18 6-6-6-6"/>'),
    "camera": ('', '<path d="M14.5 4h-5L7.5 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3.5l-2-3Z"/><circle cx="12" cy="13" r="3.5"/>'),
    "film": ('', '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7.5 3v18M16.5 3v18M3 8h4.5M3 16h4.5M16.5 8H21M16.5 16H21M3 12h18"/>'),
    "wave": ('', '<path d="M2 12h1.5M6 8.5v7M10 5v14M14 8v8M18 6.5v11M22 12h-1.5"/>'),
    "pads": ('', '<rect x="4" y="4" width="6.5" height="6.5" rx="1.2"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.2"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.2"/><rect x="13.5" y="13.5" width="6.5" height="6.5" rx="1.2"/>'),
    "folder": ('', '<path d="M3 7.5A2.5 2.5 0 0 1 5.5 5H9l2 2.5h7.5A2.5 2.5 0 0 1 21 10v6.5a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5v-9Z"/>'),
    "x": ('', '<path d="M18 6 6 18M6 6l12 12"/>'),
    "plus": ('', '<path d="M12 5v14M5 12h14"/>'),
    "minus": ('', '<path d="M5 12h14"/>'),
    "help": ('', '<circle cx="12" cy="12" r="9"/><path d="M9.6 9.3a2.5 2.5 0 1 1 3.3 2.4c-.6.3-.9.8-.9 1.4v.4"/><path d="M12 16.8h.01"/>'),
    "sliders": ('', '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>'),
    "power": ('', '<path d="M12 3v8"/><path d="M6.4 6.6a8 8 0 1 0 11.2 0"/>'),
    "search": ('', '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>'),
    "sidebar": ('', '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>'),
    "similar": ('', '<rect x="3" y="5" width="11" height="9" rx="1.5"/><rect x="10" y="10" width="11" height="9" rx="1.5"/>'),
}


def svg(name: str) -> str:
    kind, body = ICONS[name]
    return f'<svg class="i{" f" if kind == "f" else ""}" viewBox="0 0 24 24" aria-hidden="true">{body}</svg>'


html = (HERE / "head_body.html").read_text()
html = re.sub(r"%%(\w+)%%", lambda m: svg(m.group(1)), html)

script = (HERE / "app.js").read_text()
for mark, text in (("/*%%ICONS%%*/", "const ICON = " + json.dumps({k: svg(k) for k in ICONS}) + ";"),
                   ("/*%%PANELS%%*/", (HERE / "search.js").read_text().strip("\n"))):
    assert script.count(mark) == 1, mark
    script = script.replace(mark, text)
used = set(re.findall(r"\bic\('(\w+)'\)", script))
assert used <= set(ICONS), f"unknown icons: {used - set(ICONS)}"
assert "%%" not in html + script

out = html.rstrip("\n") + "\n<script>\n" + script + "</script>\n</body>\n</html>\n"
(ROOT / "picker.html").write_text(out)
print("built", len(out), "bytes")
