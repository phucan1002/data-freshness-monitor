"""README screenshots of the note and the Teams card, from the synthetic demo client only.

Runs the demo (reset, a clean first run, then the bad-morning scenario), renders the
markdown note and the Adaptive Card as simple local HTML pages (no external site, no
network), and screenshots them with Playwright into docs/screenshots/.

Usage (venv active, dev requirements installed):
    $env:PLAYWRIGHT_BROWSERS_PATH = "<folder with Playwright's Chromium>"   # optional
    python scripts/take_screenshots.py
"""

from __future__ import annotations

import html
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from playwright.sync_api import sync_playwright  # noqa: E402

from freshness_monitor import demo  # noqa: E402
from freshness_monitor.config import load_config  # noqa: E402
from freshness_monitor.report import write_outputs  # noqa: E402

OUT = REPO / "docs" / "screenshots"
PREVIEWS = REPO / "demo" / "previews"

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
body {{ margin: 0; padding: 24px; background: {bg}; font: 14px/1.5 "Segoe UI", system-ui, sans-serif; color: #242424; }}
.box {{ max-width: {width}px; background: #fff; border: 1px solid #e0e0e0; border-radius: 6px; padding: 20px 24px; }}
h1 {{ font-size: 20px; margin: 0 0 12px; }} h2 {{ font-size: 16px; margin: 20px 0 8px; }}
blockquote {{ margin: 8px 0; padding: 6px 12px; border-left: 3px solid #c4c4c4; color: #555; }}
ul, ol {{ padding-left: 22px; margin: 6px 0; }} p {{ margin: 6px 0; }}
.bold {{ font-weight: 600; }} .medium {{ font-size: 16px; }} .small {{ font-size: 12px; }}
.subtle {{ color: #616161; }} .gap {{ margin-top: 14px; }}
table.facts {{ border-collapse: collapse; margin: 4px 0; }}
table.facts td {{ padding: 2px 16px 2px 0; vertical-align: top; }} table.facts td:first-child {{ font-weight: 600; }}
.label {{ font-size: 12px; color: #616161; margin-bottom: 6px; }}
.frame {{ display: inline-block; padding: 12px; background: {bg}; }}
</style></head><body><div class="frame"><div class="label">{label}</div><div class="box">{body}</div></div></body></html>"""


def inline(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    return re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<i>\1</i>", text)


def markdown_to_html(markdown: str) -> str:
    """Just enough markdown for the note: headings, lists, quotes, bold, italics."""
    out, open_list = [], None
    for line in markdown.splitlines():
        kind = ("ul" if line.startswith("- ") else "ol" if re.match(r"\d+\. ", line) else None)
        if kind != open_list:
            if open_list:
                out.append(f"</{open_list}>")
            if kind:
                out.append(f"<{kind}>")
            open_list = kind
        if kind == "ul":
            out.append(f"<li>{inline(line[2:])}</li>")
        elif kind == "ol":
            out.append(f"<li>{inline(line.split('. ', 1)[1])}</li>")
        elif line.startswith("# "):
            out.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("> "):
            out.append(f"<blockquote>{inline(line[2:])}</blockquote>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    if open_list:
        out.append(f"</{open_list}>")
    return "\n".join(out)


def card_to_html(card: dict) -> str:
    """Just enough Adaptive Card for this card: TextBlock and FactSet."""
    out = []
    for element in card["attachments"][0]["content"]["body"]:
        gap = " gap" if element.get("spacing") == "Medium" else ""
        if element["type"] == "TextBlock":
            classes = " ".join(c for c, on in (("bold", element.get("weight") == "Bolder"),
                                               ("medium", element.get("size") == "Medium"),
                                               ("small", element.get("size") == "Small"),
                                               ("subtle", element.get("isSubtle"))) if on)
            out.append(f'<p class="{classes}{gap}">{html.escape(element["text"])}</p>')
        elif element["type"] == "FactSet":
            rows = "".join(f"<tr><td>{html.escape(f['title'])}</td><td>{html.escape(f['value'])}</td></tr>"
                           for f in element["facts"])
            out.append(f'<table class="facts{gap}">{rows}</table>')
    return "\n".join(out)


def main() -> int:
    paths = demo.DemoPaths(demo.DEMO_DIR)
    now = datetime.now(UTC)
    demo.reset(paths)
    demo.run_scenario("fresh", paths, now - timedelta(days=1))      # yesterday: counts recorded
    _, results = demo.run_scenario("bad-morning", paths, now)
    note, card = write_outputs(paths.reports, results, load_config(paths.config), now)

    PREVIEWS.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    pages = {
        "note": PAGE.format(bg="#f5f5f5", width=860, label=f"Local note ({note.name}, synthetic demo client)",
                            body=markdown_to_html(note.read_text(encoding="utf-8"))),
        "card": PAGE.format(bg="#ebebeb", width=520, label="Teams card preview (local rendering, dry run)",
                            body=card_to_html(json.loads(card.read_text(encoding="utf-8")))),
    }
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 960, "height": 600})
        for name, content in pages.items():
            preview = PREVIEWS / f"{name}.html"
            preview.write_text(content, encoding="utf-8")
            page.goto(preview.as_uri())
            page.locator(".frame").screenshot(path=str(OUT / f"{name}.png"))
            print(f"Saved docs/screenshots/{name}.png (preview: demo/previews/{name}.html)")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
