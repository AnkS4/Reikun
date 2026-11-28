"""Parity gate: app/static/lite.css's generated token block must match
web/src/app.css (single source). Regenerate with
``python scripts/sync_lite_tokens.py``."""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP_CSS = REPO / "web" / "src" / "app.css"
LITE_CSS = REPO / "app" / "static" / "lite.css"


def test_lite_tokens_in_sync() -> None:
    r = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "sync_lite_tokens.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stderr or r.stdout


def test_vertical_rhythm_uses_the_shared_tokens_in_both_variants() -> None:
    """Audited selectors must not drift back to bare lengths (see the spacing
    plan in local/research/sister-sites/spacing-consistency-plan.md)."""
    for path in (APP_CSS, LITE_CSS):
        css = path.read_text(encoding="utf-8")
        assert re.search(r"gap:\s*var\(--pill-gap\)", css), path
        assert re.search(r"gap:\s*var\(--card-gap\)", css), path
        assert re.search(r"margin:\s*var\(--section-gap\) 0 var\(--rule-gap\)", css), path
        assert re.search(r"padding:\s*var\(--space-5\);\s*margin:\s*var\(--section-gap\) 0", css), path
        assert re.search(r"\.about\s*>\s*:last-child\s*\{\s*margin-bottom:\s*0", css), path
