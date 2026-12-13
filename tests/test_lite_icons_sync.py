"""Lite's icon font and the SPA's icons.ts copy the same Lucide paths.

The SPA regenerates web/src/lib/icons.ts from lucide-static
(web/tools/sync-icons.mjs); Lite keeps its own copy of the paths in
scripts/dev/build_lite_icons.py because that build runs without Node. This test
fails when a Lucide bump changes an icon one side uses and the other does
not follow. It reads both files as text: the font builder's dependencies
(skia-pathops, fontTools) are not installed in the test environment.
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LITE = ROOT / "scripts" / "dev" / "build_lite_icons.py"
SPA = ROOT / "web" / "src" / "lib" / "icons.ts"
SYNC = ROOT / "web" / "tools" / "sync-icons.mjs"

_ARGS = {"m": 2, "l": 2, "h": 1, "v": 1, "c": 6, "s": 4, "q": 4, "t": 2, "a": 7, "z": 0}
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _path(d: str) -> list[tuple[str, tuple[float, ...]]]:
    """SVG path data → (command, args) segments. Handles implicit repeats and
    the compact arc-flag form ("0 0022 17" = flags 0, 0 then 22 17)."""
    segments, i, cmd = [], 0, None
    while i < len(d):
        ch = d[i]
        if ch.isspace() or ch == ",":
            i += 1
            continue
        if ch.isalpha():
            cmd, i = ch, i + 1
            if cmd in "zZ":
                segments.append((cmd, ()))
            continue
        assert cmd is not None, f"path data must start with a command: {d!r}"
        args: list[float] = []
        for k in range(_ARGS[cmd.lower()]):
            while i < len(d) and (d[i].isspace() or d[i] == ","):
                i += 1
            if cmd in "aA" and k in (3, 4):  # flags are a single 0/1 digit
                args.append(float(d[i]))
                i += 1
                continue
            m = _NUM.match(d, i)
            assert m, f"bad path data at {i}: {d!r}"
            args.append(float(m.group()))
            i = m.end()
        segments.append((cmd, tuple(args)))
    return segments


def _ellipse(cx: float, cy: float, rx: float, ry: float) -> list[tuple[str, tuple[float, ...]]]:
    """The path form scripts/dev/build_lite_icons.py uses for circle/ellipse primitives."""
    return _path(f"M{cx - rx},{cy}a{rx},{ry} 0 1 0 {2 * rx},0a{rx},{ry} 0 1 0 {-2 * rx},0z")


def _spa_element(tag: str, attrs: str) -> list[tuple[str, tuple[float, ...]]]:
    a = dict(re.findall(r'([\w-]+)="([^"]*)"', attrs))
    if tag == "path":
        return _path(a["d"])
    if tag == "circle":
        return _ellipse(float(a["cx"]), float(a["cy"]), float(a["r"]), float(a["r"]))
    if tag == "ellipse":
        return _ellipse(float(a["cx"]), float(a["cy"]), float(a["rx"]), float(a["ry"]))
    raise AssertionError(f"<{tag}> has no Lite path equivalent yet; extend this test and the Lite font builder")


def _lite_icons() -> dict[str, tuple[str, tuple[str, ...]]]:
    """F-code → (lucide name, path strings)."""
    source = LITE.read_text(encoding="utf-8")
    table = next(ast.literal_eval(node.value) for node in ast.parse(source).body
                 if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_ICONS")
    names = {code: name for name, code in re.findall(
        r'\(lucide:([\w-]+), ISC\)[^\n]*\n\s*"(F[0-9A-F]{3})"', source)}
    missing = sorted(set(table) - set(names))
    assert not missing, f"glyphs without a (lucide:<name>, ISC) source comment: {missing}"
    return {code: (names[code], paths) for code, paths in table.items()}


def _spa_icons() -> dict[str, str]:
    """Upstream Lucide name → icons.ts body."""
    mapping = dict(re.findall(r"^\t'?([\w-]+)'?: '([\w-]+)',$", SYNC.read_text(encoding="utf-8"), re.M))
    bodies = dict(re.findall(r"^\t'?([\w-]+)'?: '(.*)',$", SPA.read_text(encoding="utf-8"), re.M))
    assert mapping and set(mapping) == set(bodies), "sync-icons.mjs MAP and icons.ts disagree; run npm run sync:icons"
    return {upstream: bodies[ours] for ours, upstream in mapping.items()}


def _close(a, b) -> bool:
    return len(a) == len(b) and all(
        x[0] == y[0] and len(x[1]) == len(y[1]) and all(abs(p - q) < 1e-6 for p, q in zip(x[1], y[1], strict=True))
        for x, y in zip(a, b, strict=True))


def test_shared_icons_match_between_lite_and_spa():
    spa = _spa_icons()
    shared = 0
    for code, (name, paths) in _lite_icons().items():
        if name not in spa:
            continue  # Lite-only glyph (sun, moon, layers-3)
        shared += 1
        spa_elements = [_spa_element(tag, attrs) for tag, attrs in re.findall(r"<(\w+)([^>]*)/>", spa[name])]
        lite_elements = [_path(d) for d in paths]
        assert len(lite_elements) == len(spa_elements), f"{code} {name}: element count differs"
        for k, (lite, web) in enumerate(zip(lite_elements, spa_elements, strict=True)):
            assert _close(lite, web), f"{code} {name}: element {k} differs from icons.ts"
    assert shared >= 10  # guards against the parsers silently matching nothing
