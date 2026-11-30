"""Static lint rules for staged Creatio package files."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from ..entity.catalog import stock
from ..files import load_json
from ..process.catalog import short_type
from ..text import mask

Finding = tuple[str, int, str, str]
ESQ = r"(?:\b\w+\s*\.\s*)*\bEntitySchemaQuery"
NEW_ESQ = rf"\bnew\s+{ESQ}\s*\("
COLLECTION = r"\.\s*GetEntityCollection\s*\("


def _end(code: str, start: int, opening: str, closing: str) -> int:
    depth = 0
    for i in range(start, len(code)):
        depth += (code[i] == opening) - (code[i] == closing)
        if depth == 0:
            return i
    return len(code)


def esq_in_loop(path: str, code: str) -> Iterator[Finding]:
    """Flag queries in loop bodies using brace matching (platform facts P-L1).

    A Roslyn-backed check may replace the pattern check later.
    """
    hits = set()
    for loop in re.finditer(r"\b(?:for|foreach|while)\s*\(", code):
        header_end = _end(code, loop.end() - 1, "(", ")")
        body = re.match(r"\s*([{;]?)", code[header_end + 1:])
        start = header_end + 1 + body.end()
        if body[1] == ";":
            continue
        if body[1] == "{":
            end = _end(code, start - 1, "{", "}")
        else:
            statement = re.search(r";|}", code[start:])
            end = start + statement.start() if statement else len(code)
        hits.update(m.start() for m in re.compile(f"{NEW_ESQ}|{COLLECTION}").finditer(code, start, end))
    for offset in sorted(hits):
        yield path, code.count("\n", 0, offset) + 1, "esq-in-loop", "move the query out of the loop (pattern match)"


def esq_without_limit(path: str, text: str, code: str) -> Iterator[Finding]:
    """Check for an explicit query limit (platform facts P-L2)."""
    for query in re.finditer(rf"\b(\w+)\s*=\s*{NEW_ESQ}", code):
        name = query[1]
        root = rf"\b{re.escape(name)}\s*"
        braces = []
        for brace in re.finditer(r"[{}]", code[:query.start()]):
            if brace[0] == "{":
                braces.append(brace.start())
            elif braces:
                braces.pop()
        end = _end(code, braces[-1], "{", "}") if braces else len(code)
        reassigned = re.compile(root + r"=(?!=)").search(code, query.end(), end)
        if reassigned:
            end = reassigned.start()
        args_end = _end(code, query.end() - 1, "(", ")") + 1
        initializer = re.match(r"\s*\{", code[args_end:])
        initialized_limit = False
        if initializer:
            opening = args_end + initializer.end() - 1
            initialized_limit = bool(re.search(r"\bRowCount\s*=(?!=)", code[opening:_end(code, opening, "{", "}")]))
        for call in re.compile(root + COLLECTION).finditer(code, query.end(), end):
            before = code[query.end():call.start()]
            if initialized_limit or re.search(root + r"\.\s*(?:RowCount\s*=(?!=)|Top\s*\()", before):
                continue
            # Match the comparison and column at code-token offsets, then read the literal in the original text.
            filter_calls = re.finditer(root + r"\.\s*Filters\s*\.\s*Add\s*\(\s*" + root
                                       + r"\.\s*CreateFilterWithParameters\s*\(\s*(?:\w+\s*\.\s*)*Equal\s*,\s*", before)
            if any(text.startswith('"Id"', query.end() + match.end()) for match in filter_calls):
                continue
            yield path, code.count("\n", 0, call.start()) + 1, "esq-without-limit", "set RowCount, Top, or an Id filter"


def indexed_lookups(workspace: Path) -> set[str]:
    """Read stock lookups and parent chains from the existing workspace index."""
    from .index import index_path

    names = {"SysSettings", "BaseLookup", *stock("").lookups}
    db = index_path(workspace / "packages" / "_")
    if not db.is_file():
        return names
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        parents = list(con.execute("select name, parent from nodes where kind = 'object'"))
    while children := {name for name, parent in parents if parent in names and name not in names}:
        names.update(children)
    return names


def lookup_without_cache(path: str, text: str, code: str, lookups: set[str]) -> Iterator[Finding]:
    """Check lookup reads for cache usage (platform facts P-L3)."""
    reads = re.compile(NEW_ESQ + r'\s*[^,()]+,\s*"[^"]*"'
                       r'|\.\s*(?:From|GetInstanceByName|GetEntityByName)\s*\(\s*"[^"]*"'
                       r'|\b(?P<settings>SysSettings)\s*\.\s*(?:GetValue|GetDefValue|TryGetValue)\s*\(')
    for cls in re.finditer(r"\bclass\s+\w+[^;{}]*\{", code):
        end = _end(code, cls.end() - 1, "{", "}")
        body = code[cls.end():end]
        if re.search(r"\b(?:ICacheStore|Cache|CacheItemName)\b", body):
            continue
        for method in re.finditer(r"\b\w+\s+\w+\s*\([^;{}]*\)\s*(?:\{|=>)", body):
            start = cls.end() + method.end()
            if method[0].endswith("{"):
                stop = _end(code, start - 1, "{", "}")
            else:
                stop = code.find(";", start, end)
                if stop < 0:
                    stop = end
            for read in reads.finditer(code, start, stop):
                name = read["settings"] or text[read.start():read.end()].split('"')[1]
                if name in lookups or name.endswith("Lookup"):
                    yield path, code.count("\n", 0, read.start()) + 1, "lookup-without-cache", f"cache the {name} read"


def script_task_too_long(path: str, text: str) -> Iterator[Finding]:
    """Count the lines of the decoded script body (platform facts P-L4)."""
    try:
        schema = load_json(text)["MetaData"]["Schema"]
    except (ValueError, KeyError, TypeError):
        return
    if schema.get("ManagerName") != "ProcessSchemaManager":
        return
    for task in schema.get("BK4", []):
        if short_type(task) != "ProcessSchemaScriptTask":
            continue
        lines = len((task.get("CH1") or "").splitlines())
        if lines > 60:
            name = task["A2"]
            key = re.search(r'"A2"\s*:\s*"' + re.escape(name) + '"', text)
            line = text.count("\n", 0, key.start()) + 1 if key else 1
            yield path, line, "script-task-too-long", f"{name} has {lines} lines. Put the code in a service in Files/cs, the task calls it."


def mssql_only_sql(path: str, text: str) -> Iterator[Finding]:
    """Microsoft Learn documents SQL Server's GETDATE and the Transact-SQL syntax used here.

    https://learn.microsoft.com/en-us/sql/t-sql/language-reference
    """
    tokens = re.compile(r"--[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\""
                        r"|\bWITH\s*\(\s*NOLOCK\s*\)|\bGETDATE\s*\(\s*\)|\bTOP\s+(?=\d|\()"
                        r"|\[dbo\]\s*\.|\bISNULL\s*\(", re.IGNORECASE)
    for match in tokens.finditer(text):
        if not match[0].startswith(("--", "/*", "'", '"')):
            yield path, text.count("\n", 0, match.start()) + 1, "mssql-only-sql", f"SQL Server syntax {match[0].strip()!r}"


def sql_backward_compatible(path: str, descriptor: dict) -> Iterator[Finding]:
    """Creatio Academy, Customize delivery process, documents the Backward compatible script setting.

    https://academy.creatio.com/guides/dev/development-on-creatio-platform/development-tools/delivery/customize-delivery-process/overview
    """
    if descriptor.get("SqlScript", {}).get("BackwardCompatibilityConfirmed") is not True:
        yield path, 1, "sql-backward-compatible", "mark the script Backward compatible"

