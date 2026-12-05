#!/usr/bin/env python3
"""
The clio contract: the options of every clio command the kit wraps, as golden snapshots.

    python no-code/tools/clio_contract.py snapshot    # clio <command> --help -> no-code/reference/clio-contract/<command>.txt + VERSION
    python no-code/tools/clio_contract.py check       # one line per command whose options changed; exit 1 on any

Needs only the installed clio, no environment. Pure standard library.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from creatio_schemas.clio import Clio  # noqa: E402

FOLDER = Path(__file__).resolve().parent.parent / "reference" / "clio-contract"
# The commands the toolkits call (a test greps the sources for a hyphenated command that is missing here).
WRAPPED = (
    "get-info",  # S55-T01: env/fingerprint.py reads the site version through it
    "manage-user", "pull-pkg",  # S57-T03: the transport adapters wrap them
    "add-package", "call-service", "compile-package", "create-workspace", "execute-sql-script", "get-page",
    "last-compilation-log", "new-test-project", "push-pkg", "restart-web-app", "save-state", "set-feature",
    "show-diff", "uninstall-app-remote",  # S59-T09: describe/merge_run.py removes the child app
    "unlock-package", "delete-pkg-remote",
    "update-page",
)
_HEADING = re.compile(r"^[A-Z][A-Z ]+$")
_OPTION = re.compile(r"^\s+(--[\w-]+)\s+(?:(-\w)\s+)?(.*)$")
_OPTION_ALONE = re.compile(r"^\s+(?:(-\w),\s+)?(--[\w-]+)(?:\s+<[^>]*>)?\s*$")
_POSITIONAL = re.compile(r"^\s+(.+?) \(pos\. (\d+)\)\s*(.*)$")


def help_of(command: str) -> str:
    """The text of `clio <command> --help`."""
    r = subprocess.run(["clio", command, "--help"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    return r.stdout + r.stderr


def options(text: str) -> dict[str, str]:
    """option name (or `pos N`) -> `<short alias> <first help line>` from the OPTIONS section of a --help text (both layouts)."""
    found, inside, lines = {}, False, text.splitlines()
    for i, line in enumerate(lines):
        if _HEADING.match(line):
            inside = line.strip() == "OPTIONS"
        elif inside and (m := _OPTION_ALONE.match(line)):  # `-s, --name <X>` and the help on the next line
            found[m[2].lower()] = f"{m[1] or '-'} {next((l.strip() for l in lines[i + 1:] if l.strip()), '')}"
        elif inside and (m := _OPTION.match(line)):  # `--name  -s  help` on one line
            found[m[1].lower()] = f"{m[2] or '-'} {m[3].strip()}".strip()
        elif inside and (m := _POSITIONAL.match(line)):
            found[f"pos {m[2]}"] = f"{m[1]} {m[3].strip()}".strip()
    return found


def render(found: dict[str, str]) -> str:
    return "".join(f"{name}\t{found[name]}\n" for name in sorted(found))


def parse(text: str) -> dict[str, str]:
    return dict(line.split("\t", 1) for line in text.splitlines() if "\t" in line)


def differences(command: str, old: dict[str, str], new: dict[str, str]) -> list[str]:
    """The `option --x removed; option --y added` line of one command, empty when nothing changed."""
    parts = [f"option {n} removed" for n in sorted(old.keys() - new.keys())]
    parts += [f"option {n} added" for n in sorted(new.keys() - old.keys())]
    parts += [f"option {n} changed" for n in sorted(old.keys() & new.keys()) if old[n] != new[n]]
    return [f"{command}: " + "; ".join(parts)] if parts else []


def snapshot(folder: Path | None = None, help_fn=None, version: str | None = None) -> None:
    folder, help_fn = folder or FOLDER, help_fn or help_of
    folder.mkdir(parents=True, exist_ok=True)
    for command in WRAPPED:
        (folder / f"{command}.txt").write_text(render(options(help_fn(command))), encoding="utf-8", newline="\n")
    (folder / "VERSION").write_text((version or Clio("-").version()) + "\n", encoding="utf-8", newline="\n")


def check(folder: Path | None = None, help_fn=None, version: str | None = None) -> tuple[list[str], str]:
    """(one line per changed command, the closing line)."""
    folder, help_fn = folder or FOLDER, help_fn or help_of
    pinned = (folder / "VERSION").read_text(encoding="utf-8").strip() if (folder / "VERSION").is_file() else "none"
    lines = []
    for command in WRAPPED:
        path = folder / f"{command}.txt"
        old = parse(path.read_text(encoding="utf-8")) if path.is_file() else {}
        lines += differences(command, old, options(help_fn(command))) if path.is_file() else [f"{command}: no snapshot"]
    return lines, f"clio {version or Clio('-').version()} against snapshots of {pinned}: {len(lines)} differences"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["snapshot"]:
        snapshot()
        print(f"{len(WRAPPED)} snapshots in {FOLDER}")
        return 0
    if argv[:1] == ["check"]:
        lines, closing = check()
        print("\n".join(lines + [closing]))
        return 1 if lines else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
