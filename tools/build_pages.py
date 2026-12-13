"""Decorate a verified public example for GitHub Pages. Never edit the offline run."""

from pathlib import Path
import shutil
import sys

ASSETS = Path(__file__).resolve().parent / "pages"
REPO = "https://github.com/lucabugeag/PaperArena"
SITE = "https://lucabugeag.github.io/PaperArena/"
TITLE = "PaperArena | Paper trading and backtesting demo"
DESCRIPTION = (
    "Build a strategy without code and compare it with buy and hold after fees on Q1 2017 "
    "stock prices. Inspect simulated trades and daily profit and loss in your browser."
)

HEAD = f"""<title>{TITLE}</title>
<meta name="description" content="{DESCRIPTION}">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="connect-src https://lucabugeag.goatcounter.com">
<link rel="canonical" href="{SITE}">
<meta property="og:type" content="website">
<meta property="og:url" content="{SITE}">
<meta property="og:title" content="{TITLE}">
<meta property="og:description" content="{DESCRIPTION}">
<meta property="og:image" content="{SITE}social-preview.png">
<meta property="og:image:width" content="1280">
<meta property="og:image:height" content="640">
<meta property="og:image:alt" content="Q1 2017 simulated profit after fees. Buy and hold earned $1,247.06 and one-day momentum earned $810.39.">
<meta name="twitter:card" content="summary_large_image">
"""

LINK = f"""<a id="repoLink" href="{REPO}" target="_blank" rel="noopener noreferrer" aria-label="PaperArena on GitHub (opens in a new tab)">
  GitHub<svg aria-hidden="true" viewBox="0 0 16 16" width="14" height="14">
    <path d="M4 12 12 4M4.5 4H12v7.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>
  </svg></a>"""

FOOTER = f""" · <a href="{REPO}/blob/main/docs/testing.md#demo-privacy" rel="noreferrer">Demo privacy</a>
  <p>GoatCounter counts visits and selected actions without cookies. Enable Global Privacy Control or Do Not Track to opt out.</p>
</footer>"""


def stage(source: Path, destination: Path) -> None:
    html = source.read_text(encoding="utf-8")
    if "Q1 2017 was chosen as a profitable illustration" not in html or "goatcounter" in html.lower():
        raise ValueError("Expected the unmodified offline Q1 2017 example")
    changes = {
        "<title>PaperArena | Paper portfolio</title>": HEAD,
        "</style></head>": (ASSETS / "demo.css").read_text(encoding="utf-8") + "</style></head>",
        '    <a id="replayBack" href="?">Back to portfolio</a>':
            '    <a id="replayBack" href="?">Back to portfolio</a>\n    ' + LINK,
        "</footer>": FOOTER,
        "</body></html>": "<script>\n" + (ASSETS / "analytics.js").read_text(encoding="utf-8")
        + "</script></body></html>",
    }
    for marker, replacement in changes.items():
        if html.count(marker) != 1:
            raise ValueError(f"Unexpected dashboard markup at {marker!r}")
        html = html.replace(marker, replacement)
    destination.mkdir()
    (destination / "index.html").write_text(html, encoding="utf-8", newline="\n")
    shutil.copyfile(ASSETS.parents[1] / "docs" / "social-preview.png", destination / "social-preview.png")


if __name__ == "__main__":
    stage(Path(sys.argv[1]), Path(sys.argv[2]))
