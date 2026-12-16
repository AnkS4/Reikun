"""Parity gate: app/static/lite.css's generated token block must match
web/src/app.css (single source). Regenerate with
``python -m scripts.dev.sync_lite_tokens``."""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP_CSS = REPO / "web" / "src" / "app.css"
LITE_CSS = REPO / "app" / "static" / "lite.css"


def test_lite_tokens_in_sync() -> None:
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "dev" / "sync_lite_tokens.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr or r.stdout


def test_vertical_rhythm_uses_the_shared_tokens_in_both_variants() -> None:
    """Audited selectors must not drift back to bare lengths (see the shared
    spacing plan)."""
    for path, card_padding in ((APP_CSS, "--pad-card"), (LITE_CSS, "--space-5")):
        css = path.read_text(encoding="utf-8")
        assert re.search(r"gap:\s*var\(--pill-gap\)", css), path
        assert re.search(r"gap:\s*var\(--card-gap\)", css), path
        assert re.search(r"margin:\s*var\(--section-gap\) 0 var\(--rule-gap\)", css), path
        assert re.search(
            rf"padding:\s*var\({card_padding}\);\s*margin:\s*var\(--section-gap\) 0",
            css,
        ), path
        assert re.search(r"\.about\s+:last-child\s*\{\s*margin-bottom:\s*0", css), path
