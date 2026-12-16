#!/usr/bin/env python3
"""Regenerate the design-token block of ``app/static/lite.css`` from
``web/src/app.css`` (the SPA's :root), so the two surfaces can never drift.

Lite uses the SPA's effective root scale and light/dark palettes. System mode
uses the dark palette only when the OS prefers it. Motion stays SPA-only.

Usage:
    python -m scripts.dev.sync_lite_tokens          # rewrite the block in place
    python -m scripts.dev.sync_lite_tokens --check  # exit 1 if out of sync

The generated block is delimited by marker comments; everything else in
lite.css is hand-maintained. ``tests/test_lite_tokens.py`` runs --check.
"""

import argparse
import re
import sys
from pathlib import Path

from scripts.common.util import write_text_atomic

REPO = Path(__file__).resolve().parents[2]
APP_CSS = REPO / "web" / "src" / "app.css"
LITE_CSS = REPO / "app" / "static" / "lite.css"

# The shared scale/font tokens, in the order lite declares them.
TOKENS = [
    "--font",
    "--font-display",
    "--font-japanese",
    "--font-devanagari",
    "--font-mono",
    "--radius-xs",
    "--radius-sm",
    "--radius-md",
    "--radius-lg",
    "--radius-xl",
    "--radius-pill",
    "--shadow-sm",
    "--fs-2xs",
    "--fs-xs",
    "--fs-sm",
    "--fs-md",
    "--fs-base",
    "--fs-body",
    "--fs-lg",
    "--fs-xl",
    "--fs-2xl",
    "--space-1",
    "--space-2",
    "--space-3",
    "--space-4",
    "--space-5",
    "--space-6",
    "--space-7",
    "--space-8",
    "--section-gap",
    "--rule-gap",
    "--pill-gap",
    "--card-gap",
    "--topbar-h",
    "--header-inset",
    "--header-top",
    "--header-mark-size",
    "--header-control-size",
    "--header-control-width",
    "--header-control-gap",
    "--hero-space",
    "--z-search",
    "--z-floating",
    "--z-header",
    "--z-skip",
    "--r-container", "--r-control", "--h-md", "--h-lg", "--hit-min", "--lip",
    "--content-width", "--content-gutter", "--pad-card", "--hairline",
    "--header-panel-inset", "--header-cluster-h",
]

PALETTE = """--bg --text --text-muted --text-faint --border --border-soft --border-hover
--primary --primary-light --warn --warn-soft --warn-border --ok --ok-soft --err
--surface --surface-soft --hover-bg --btn-primary-bg --btn-primary-text --key-bg
--key-border --key-lip --key-primary-lip --key-on-bg --key-on-text --key-on-lip
--glass-fill --shadow-sm --tint-blue-bg --tint-blue-fg --tint-coral-bg --tint-coral-fg
--tint-green-bg --tint-green-fg --tint-indigo-bg --tint-indigo-fg""".split()
START = "/* >>> generated from web/src/app.css (scripts/dev/sync_lite_tokens.py) — do not edit */"
END = "/* <<< generated from web/src/app.css */"

_DECLARATION = re.compile(r"(--[a-zA-Z0-9-]+)\s*:\s*([^;]+);")


def _normalize(value: str) -> str:
    # Collapse the SPA's tab/newline formatting into lite's single spaces.
    return re.sub(r"\s+", " ", value).strip()


def _properties(css: str, selector: str, tokens: list[str]) -> str:
    # Match the top-level theme rules, in cascade order (the base scale and
    # its P5 overrides live in successive :root blocks).
    blocks = re.findall(rf"^{re.escape(selector)}\s*\{{([^{{}}]*)\}}", css, re.M)
    values = dict(_DECLARATION.findall("\n".join(blocks)))
    return "".join(f"{name}:{_normalize(values[name])};" for name in tokens)


def render_block(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    light = _properties(css, ":root", list(dict.fromkeys(TOKENS + PALETTE)))
    dark = _properties(css, "[data-theme='dark']", PALETTE)
    return (
        f"{START}\n:root{{color-scheme:light;{light}}}\n"
        f':root[data-theme="dark"]{{color-scheme:dark;{dark}}}\n'
        f'@media (prefers-color-scheme:dark){{:root:not([data-theme="light"]){{color-scheme:dark;{dark}}}}}\n{END}'
    )


def _current_region(css: str) -> tuple[int, int]:
    start = css.index(START)
    end = css.index(END, start) + len(END)
    return start, end


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="exit 1 if lite.css is stale instead of rewriting it")
    check = parser.parse_args().check
    block = render_block(APP_CSS.read_text(encoding="utf-8"))

    css = LITE_CSS.read_text(encoding="utf-8")
    if START not in css:
        print("lite.css has no generated-token markers — run the sync once to install them", file=sys.stderr)
        return 2
    start, end = _current_region(css)
    new_css = css[:start] + block + css[end:]

    if check:
        if new_css == css:
            print("lite.css token block is in sync with app.css")
            return 0
        print("lite.css token block is STALE — run scripts/dev/sync_lite_tokens.py", file=sys.stderr)
        return 1
    write_text_atomic(LITE_CSS, new_css)
    print("lite.css token block regenerated from app.css")
    return 0


if __name__ == "__main__":
    sys.exit(main())
