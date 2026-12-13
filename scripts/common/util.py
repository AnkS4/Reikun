"""Small helpers shared by the data scripts (stdlib only, so every script can
import it without pulling in the ingest dependency group)."""

import argparse
import gzip
import json
import logging
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TextIO

log = logging.getLogger(__name__)


def retry[T](
    call: Callable[[], T],
    *,
    name: str,
    attempts: int = 3,
    delay_s: float = 5,
    backoff: bool = True,
    retry_on: type[BaseException] | tuple[type[BaseException], ...] = Exception,
) -> T:
    """Run `call()` up to `attempts` times. The wait before attempt n+1 is
    `delay_s * n` with `backoff`, else a flat `delay_s`. The last failure is
    re-raised unchanged."""
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except retry_on as exc:
            if attempt == attempts:
                raise
            wait = delay_s * attempt if backoff else delay_s
            log.warning("%s failed (attempt %d/%d: %s) — retrying in %.0fs",
                        name, attempt, attempts, exc, wait)
            time.sleep(wait)
    raise AssertionError("unreachable")  # attempts >= 1 always returns or raises


def read_json(path: Path) -> dict | list | None:
    """Parsed JSON, or None when the file is absent or unparseable (a
    pre-stamping build, or a truncated write)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


@contextmanager
def open_atomic(path: Path) -> Iterator[TextIO]:
    """Text stream to a temp file in the same directory, renamed over `path`
    on success: a crash mid-write leaves the previous file intact instead of
    a truncated one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o644)  # mkstemp creates 0600; keep the usual mode for data files
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            yield stream
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_text_atomic(path: Path, text: str) -> None:
    with open_atomic(path) as stream:
        stream.write(text)


def write_json_atomic(path: Path, obj, *, compact: bool = False, **dump_kwargs) -> None:
    """Atomic `json.dump`, streamed (no full in-memory string, which matters
    for the ~100 MB chunks file). `compact` drops whitespace and keeps
    non-ASCII as-is (the large data files); otherwise indent=2 plus a
    trailing newline (sidecars meant to be read by people)."""
    with open_atomic(path) as stream:
        if compact:
            json.dump(obj, stream, ensure_ascii=False, separators=(",", ":"), **dump_kwargs)
        else:
            json.dump(obj, stream, indent=2, **dump_kwargs)
            stream.write("\n")


def iter_jsonl(path: Path, *, lang_code: str | None = None, contains: bytes | None = None) -> Iterator[dict]:
    """Records of a JSONL file, plain or `.gz`.

    `lang_code` keeps only records with that `lang_code` (Wiktextract dumps
    mix languages). `contains` is a cheap byte prefilter applied before
    `json.loads`: lines without the substring are skipped unparsed, which
    matters on multi-GB dumps where only a few records are wanted."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as stream:
        for line in stream:
            if contains is not None and contains not in line:
                continue
            record = json.loads(line)
            if lang_code is None or record.get("lang_code") == lang_code:
                yield record


def no_args_cli(doc: str | None) -> None:
    """Command line for a script that takes no options: `--help` prints the
    module docstring instead of starting a long download or build."""
    argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
