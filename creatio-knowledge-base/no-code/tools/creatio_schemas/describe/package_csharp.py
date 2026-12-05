"""C# declarations and imports relevant to a package move."""

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
import re

from ..files import read_text
from ..text import mask

QUALIFIED = r"[A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*"
TOKENS = re.compile(
    rf"\bnamespace\s+(?P<namespace>{QUALIFIED})\s*(?P<scope>[;{{])"
    rf"|\busing\s+(?:\w+\s*=\s*)?(?P<using>{QUALIFIED})\s*;"
    r"|(?P<partial>\bpartial\s+)?\b(?P<kind>class|interface|struct|enum|record)\s+"
    r"(?:class\s+|struct\s+)?(?P<name>[A-Za-z_]\w*)"
    r"|(?P<brace>[{}])"
)
BINDING = re.compile(
    rf"\[\s*(?:{QUALIFIED}\.)?DefaultBinding(?:Attribute)?\s*\(\s*typeof\s*\(\s*(?P<target>{QUALIFIED})\s*\)"
)


@dataclass
class CSharpScan:
    types: dict[str, tuple[str, bool]] = field(default_factory=dict)
    bindings: Counter[str] = field(default_factory=Counter)
    namespaces: set[str] = field(default_factory=set)
    usings: set[str] = field(default_factory=set)


def scan_csharp(package: Path) -> CSharpScan:
    result = CSharpScan()
    paths = list((package / "Files" / "cs").rglob("*.cs"))
    paths += list((package / "Schemas").glob("*/*.cs"))
    for path in sorted(paths):
        source = mask(read_text(path)[0])
        relative = path.relative_to(package).as_posix()
        scopes, depth, previous = [], 0, 0
        for token in TOKENS.finditer(source):
            if token["namespace"]:
                depth += token["scope"] == "{"
                scopes.append((depth, re.sub(r"\s+", "", token["namespace"])))
                result.namespaces.add(".".join(ns for _, ns in scopes))
            elif token["using"]:
                result.usings.add(re.sub(r"\s+", "", token["using"]))
            elif token["brace"] == "{":
                depth += 1
            elif token["brace"] == "}":
                if scopes and scopes[-1][0] == depth:
                    scopes.pop()
                depth -= 1
            elif token["name"]:
                full = ".".join([ns for _, ns in scopes] + [token["name"]])
                partial = token["partial"] is not None and token["kind"] == "class"
                if full not in result.types or not partial:
                    result.types[full] = relative, partial
                if token["kind"] == "class":
                    result.bindings.update(re.sub(r"\s+", "", b["target"])
                                           for b in BINDING.finditer(source, previous, token.start()))
            previous = token.end()
    return result
