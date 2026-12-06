"""Static lint rules for staged Creatio package files."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Callable

from ..diff import SchemaDiff
from ..entity.catalog import stock
from ..entity.schema import COLUMNS
from ..files import load_json, newline_of
from ..process.catalog import short_type
from ..text import mask

Finding = tuple[str, int, str, str]
ESQ = r"(?:\b\w+\s*\.\s*)*\bEntitySchemaQuery"
NEW_ESQ = rf"\bnew\s+{ESQ}\s*\("
COLLECTION = r"\.\s*GetEntityCollection\s*\("
PROCESS_SUFFIXES = ("_IntProcess", "_SignalProcess", "_ManualProcess", "_TimerProcess", "_SubProcess")
TASK_KEY = re.compile(r"^\[[A-Z][A-Z0-9]*-[A-Z]*\d+(, [A-Z][A-Z0-9]*-[A-Z]*\d+)*\]")
TASK_KEY_FORMS = "[PROJ-1] or [S62-T07]"


def schema_descriptor(text: str) -> dict:
    """Read the descriptor of a staged or workspace schema."""
    return load_json(text or "{}").get("Descriptor", {})


def schema_is(descriptor: dict, kind: str) -> bool:
    """Recognize the toolkit manager or the explicit descriptor schema type."""
    return (descriptor.get("ManagerName") == f"{kind}SchemaManager"
            or any(descriptor.get(key) in (f"{kind}Schema", f"{kind}SchemaManager")
                   for key in ("Type", "SchemaType")))


def object_columns(text: str) -> list[dict]:
    """Read own columns from full or diff-form object metadata."""
    if text.lstrip().startswith("{"):
        return load_json(text).get("MetaData", {}).get("Schema", {}).get("D2", [])
    return SchemaDiff(text, newline_of(text)).added_items(COLUMNS)


def default_name(path: str, name: str, columns: list[dict], prefix: str) -> Iterator[Finding]:
    """Flag designer-generated schema and column codes."""
    pattern = re.compile(rf"{re.escape(prefix)}(?:NewColumn\d*|Column\d+|Schema[0-9a-f]{{4,}}"
                         r"|Process_?[0-9a-f]{4,}|Lookup\d+|Detail\d+|Page\d+)|Process_[0-9a-f]{4,}")
    for code in [name, *(c.get("A2") or c.get("Name", "") for c in columns)]:
        if pattern.fullmatch(code):
            yield path, 1, "default-name", f"{code}: a designer default name - the standard asks for a code that says what it is for"


def process_suffix(path: str, name: str, descriptor: dict) -> Iterator[Finding]:
    """Check a process code for a start-kind suffix."""
    if schema_is(descriptor, "Process") and not name.endswith(PROCESS_SUFFIXES):
        yield path, 1, "process-suffix", f"{name}: no start-kind suffix ({', '.join(PROCESS_SUFFIXES)})"


def lookup_references(workspace: Path, staged_schemas: set[str],
                      read: Callable[[str], str]) -> dict[str, list[tuple[str, str]]]:
    """Collect lookup references by target name or UId in one pass over workspace objects."""
    paths = {p.relative_to(workspace).as_posix()
             for p in (workspace / "packages").glob("*/Schemas/*/descriptor.json")}
    references: dict[str, list[tuple[str, str]]] = {}
    for path in sorted(paths | staged_schemas):
        try:
            descriptor = schema_descriptor(read(path))
        except ValueError:
            continue
        if not schema_is(descriptor, "Entity"):
            continue
        source = path.split("/")[-2]
        for column in object_columns(read(path.removesuffix("descriptor.json") + "metadata.json")):
            name = column.get("A2") or column.get("Name")
            for target in (column.get("ReferenceSchemaName"), column.get("ReferenceSchemaUId") or column.get("S4")):
                if target and name:
                    references.setdefault(target.lower(), []).append((source, name))
    return references


def lookup_suffix(path: str, name: str, descriptor: dict,
                  references: dict[str, list[tuple[str, str]]]) -> Iterator[Finding]:
    """Check the name of an object referenced by another object."""
    uid = (descriptor.get("UId") or "").lower()
    for other, column in references.get(name.lower(), []) + references.get(uid, []):
        if other != name:
            yield path, 1, "lookup-suffix", f"{name}: used as a lookup by {other}.{column} - the standard names it {name}Lookup"
            break


def task_key(path: str, name: str, description: str) -> Iterator[Finding]:
    """Check for task keys at the start of a schema description."""
    if not TASK_KEY.match(description):
        yield path, 1, "task-key", f"{name}: no task key in the description ([PROJ-1234] ...)"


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

