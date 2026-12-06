"""The dev DSL file (S60): comma-separated rows, a blank line between blocks, `#` comments.

A file is a list of blocks; a block is the rows between blank lines; a row is its cells (CSV quoting: a cell with a comma
or a quote goes in double quotes). The first row of a block is its head (the object, the rule target, the process), the
rows after it are its items. Cells are stripped; a row may stop early - callers pad with `cells(row, n)`. Positions carry
the meaning, so there are no keys: every kind (objects, rules, processes) owns its column order and documents it in its
README. One reader for the three kinds, so a quoting rule is never implemented twice."""

from __future__ import annotations

import csv
import io
from pathlib import Path


class ToonError(ValueError):
    pass


def read_blocks(text: str) -> list[list[list[str]]]:
    """Blocks of rows of cells; a `#` line is a comment, a blank line ends a block, cells are stripped."""
    blocks: list[list[list[str]]] = []
    current: list[list[str]] = []
    for number, line in enumerate(text.lstrip("﻿").splitlines(), 1):
        if not line.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        if line.lstrip().startswith("#"):
            continue
        try:
            row = next(csv.reader(io.StringIO(line), skipinitialspace=True))
        except csv.Error as e:
            raise ToonError(f"line {number}: {e}") from None
        current.append([cell.strip() for cell in row])
    if current:
        blocks.append(current)
    return blocks


def read_file(path: Path | str) -> list[list[list[str]]]:
    return read_blocks(Path(path).read_text(encoding="utf-8-sig"))


def cells(row: list[str], count: int) -> list[str]:
    """The row padded with empty cells to `count`; more cells than `count` is an error (a stray comma in a caption)."""
    if len(row) > count:
        raise ToonError(f"row {','.join(row)!r}: {len(row)} cells, at most {count}; quote a cell that holds a comma")
    return row + [""] * (count - len(row))


def flags(cell: str, letters: dict[str, str]) -> list[str]:
    """One letter per flag; an unknown letter is an error that names the known ones."""
    unknown = [c for c in cell if c not in letters]
    if unknown:
        raise ToonError(f"unknown flag {''.join(unknown)!r} in {cell!r}; known: " + " ".join(f"{k}={v}" for k, v in letters.items()))
    return [letters[c] for c in dict.fromkeys(cell)]
