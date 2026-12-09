"""S65-T04: the stop for a column no object has, with the nearest known names (difflib, three at most)."""

from __future__ import annotations

from difflib import get_close_matches


class ColumnStop(KeyError):
    """A column reference no known object resolves; `apply --no-resolve` turns it into a note."""

    def __str__(self) -> str:
        return str(self.args[0])


def unknown_column(where: str, name: str, names, *, hint: str | None = None) -> ColumnStop:
    """`UsrOrder has no column UsrClinet: did you mean UsrClient, UsrClientType`; no near name: the whole list. `where` is `<Object>`
    or a longer prefix ending in the object (`UsrOrder.UsrClinet: UsrOrder (hop 2)`); `hint` replaces the tail."""
    names = sorted(names)
    near = get_close_matches(name, names, n=3, cutoff=0.6) or get_close_matches(name.lower(), [n.lower() for n in names], n=3, cutoff=0.6)
    near = [next(n for n in names if n.lower() == m.lower()) for m in near]
    tail = hint or (f": did you mean {', '.join(near)}" if near else f"; columns: {', '.join(names)}")
    return ColumnStop(f"{where} has no column {name}{tail}")
