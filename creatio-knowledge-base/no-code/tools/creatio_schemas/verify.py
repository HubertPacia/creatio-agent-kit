"""Is the site running the pushed code (S33-T05): every schema of a package against its row on the site, read-only.

    same                                  the site's bytes are the working copy's
    same (line endings)                   equal once CRLF / LF are swapped (a git checkout converted them)
    differs locally (not pushed)          the differing part also has working copy edits against HEAD
    differs (<part>: site <md5> repo <md5>)   metadata (SysSchema.MetaData) or body (the largest SysSchemaContent: the .js / .cs)
    not on the site                       no SysSchema row of that name in the package
    not published: <why>                  a script process whose generated source is missing or older than its schema
    compile error: CS0103: ...            that generated source does not compile (push.compile_script, when the binaries are here)
    not served: <why>                     a client schema whose body the site does not serve at conf/content/<Schema>.js

Measured on the test site (2026-11-21): `md5(MetaData)` is the md5 of `metadata.json` as the repository holds it, and the largest
`SysSchemaContent` the md5 of the `.js` / `.cs` file, for every schema of a 30-schema package; the served `conf/content` file wraps
the body and holds it unchanged.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from pathlib import Path

from .push import SOURCES_SQL, _git, _source_text, compile_script, creatio_bin, script_processes
from .records import quote
from .text import mask

_DEFINE_RE = re.compile(r"define\(\s*'([^']*)'")

SITE_SQL = """select s."Name"::text "name", s."ManagerName"::text "manager", coalesce(md5(s."MetaData"), '')::text "meta",
  coalesce((select md5(sc."Content") from "SysSchemaContent" sc where sc."SysSchemaId" = s."Id"
    order by octet_length(sc."Content") desc limit 1), '')::text "content"
from "SysSchema" s join "SysPackage" p on p."Id" = s."SysPackageId" where p."Name" = {package}"""


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _compare(site: str, data: bytes) -> str | None:
    """None when equal, 'line endings' when equal after a CRLF/LF swap, else the repo md5."""
    if site == _md5(data):
        return None
    lf = data.replace(b"\r\n", b"\n")
    if site in (_md5(lf), _md5(lf.replace(b"\n", b"\r\n"))):
        return "line endings"
    return _md5(data)


def _normal(text: str) -> str:
    """LF, and the module name in double quotes: the site serves `define('X'` as `define("X"`."""
    return _DEFINE_RE.sub(r'define("\1"', text.replace("\r\n", "\n"))


def _body_file(folder: Path, name: str) -> Path | None:
    return next((p for p in (folder / f"{name}.js", folder / f"{name}.cs") if p.is_file()), None)


def _edited_locally(package: Path, path: Path, data: bytes) -> bool:
    """Whether the working copy differs from the committed schema part."""
    try:
        previous = _git(package, ["show", f"HEAD:./{path.relative_to(package).as_posix()}"], allow_not_repo=True)
    except (RuntimeError, UnicodeError):
        return False
    return previous is not None and _compare(_md5(previous.encode("utf-8")), data) not in (None, "line endings")


def _served_response(env, name: str):
    """Fetch a client schema from conf/content."""
    env.login()  # a refused login raises, it is not "not served"
    try:
        r = env.fetch(f"conf/content/{name}.js")  # fetch puts `0/` before it on .NET Framework
    except RuntimeError:  # the site cannot be reached
        return None
    return r if r.ok else None


def served(env, name: str) -> str | None:
    """The text the site serves for a client schema, or None when it does not serve it."""
    response = _served_response(env, name)
    return response.text if response is not None else None


def _client_structure(body: str, name: str, classic: bool) -> tuple[list[dict], list[str]]:
    """The layout operations and handler or method names of one client body."""
    from .classicui.methods import view
    from .page.schema import PageSchema

    if classic:
        # the site serves the layers' modules one after another: read every define(...), not the first
        starts = [m.start() for m in re.finditer(r"\bdefine\s*\(", mask(body))] or [0]
        operations, names = [], []
        for begin, end in zip(starts, starts[1:] + [len(body)]):
            schema = view(body[begin:end], name)
            operations += schema.diff_operations()
            names += [m["name"] for m in schema.methods()]
        return operations, names
    page = PageSchema.__new__(PageSchema)
    page.body = body
    # Served modules can expose the sections directly on the returned object.
    if "/**SCHEMA_VIEW_CONFIG_DIFF*/" not in body or "/**SCHEMA_HANDLERS*/" not in body:
        sections = view(body, name).sections
        for key, marker in (("viewConfigDiff", "SCHEMA_VIEW_CONFIG_DIFF"), ("handlers", "SCHEMA_HANDLERS")):
            if f"/**{marker}*/" not in body and key in sections:
                start, end = sections[key]
                page.body += f"\n/**{marker}*/{body[start:end]}/**{marker}*/"
    return PageSchema._ops_of(page.body), [request for request, _ in page.handlers()]


def _element_location(element: dict) -> str:
    if not element:
        return "<missing>"
    if element.get("removed"):
        return "remove at <removed>"
    operation = "merge" if element["base"] else "insert"
    path = ".".join(str(part) for part in (element["parent"], element["property"]) if part)
    index = element["index"]
    return f"{operation} at {path or '<root>'}" + (f"[{index}]" if index is not None else "")


def _compare_client(composed, actual, classic: bool) -> None:
    """Print the first structural difference, or the matching counts."""
    from .page.fold import fold

    expected_ops, expected_names = composed
    actual_ops, actual_names = actual
    expected, got = fold(expected_ops), fold(actual_ops)
    for name in dict.fromkeys((*expected, *got)):
        left = _element_location(expected.get(name, {}))
        right = _element_location(got.get(name, {}))
        if left != right:
            print(f"{name}: composed {left}, served {right}")
            return
    expected_counts = Counter(list(dict.fromkeys(expected_names)) if classic else expected_names)
    actual_counts = Counter(list(dict.fromkeys(actual_names)) if classic else actual_names)
    for name in dict.fromkeys((*expected_counts, *actual_counts)):
        if expected_counts[name] != actual_counts[name]:
            print(f"{name}: composed {expected_counts[name]} handlers, served {actual_counts[name]} handlers")
            return
    print(f"composed == served ({len(got)} elements, {actual_counts.total()} handlers)")


def served_command(cli, target: str, open_environment, *, classic: bool = False) -> None:
    """Register the served inspection shared by both client toolkits."""
    from .page.fold import layers_on_site

    def run(_, args):
        name = getattr(args, target)
        env = open_environment(args.env)
        response = _served_response(env, name)
        if response is None:
            print(f"served {name}: no body")
            return 1
        body = response.content
        actual = _client_structure(response.text, name, classic)
        print(f"served {name}: {len(body)} bytes, md5 {_md5(body)}, {len(actual[1])} handlers / {len(actual[0])} diff ops")
        out = args.out or (args.task / "evidence" / f"{name}.js" if args.task else None)
        layers = layers_on_site(env, name) if args.layers else []
        if out:
            if any(out.name == f"{name}.{layer['package']}.js" for layer in layers):
                raise ValueError("--out must differ from the layer filenames")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(body)
        lines = response.text.splitlines()
        result = 0
        for needle in args.find:
            line = next((i for i, text in enumerate(lines, 1) if needle in text), None)
            if line is None:
                print(f"not found {needle!r}")
                result = 1
            else:
                print(f"found {needle!r} at line {line}")
        if args.layers:
            operations, handlers = [], []
            for layer in layers:
                package, text = layer["package"], layer["body"]
                data = text.encode("utf-8")
                print(f"{package} level {layer['level']} modified {layer['modifiedOn']} {len(data)} bytes")
                if out:
                    out.with_name(f"{name}.{package}.js").write_bytes(data)
                ops, names = _client_structure(text, name, classic)
                if classic:
                    for op in ops:
                        print(f"  {op['name']}: {op['operation']}")
                operations.extend(ops)
                handlers.extend(names)
            _compare_client((operations, handlers), actual, classic)
        return result

    parser = cli.command("served", run, "inspect the served JavaScript and compare its structure with the site's layers")
    parser.add_argument("-e", "--env", required=True, help="clio environment name")
    parser.add_argument("--out", type=Path, help="save the served JavaScript and place layer files beside it")
    parser.add_argument("--task", type=Path, help="task folder whose evidence directory receives the JavaScript by default")
    parser.add_argument("--find", action="append", default=[], metavar="TEXT", help="find a literal string and print its line number (repeatable)")
    parser.add_argument("--layers", action="store_true", help="read and compare the layers on the site")


def members(body: str, name: str) -> list[str]:
    """The names a client layer adds, read by the layout readers: a Freedom page's `viewConfigDiff` operations (not the removes) and
    handler requests; a Classic schema's diff inserts, methods and rule UIds."""
    # shortcut: a member is a substring of its name in the composed text, so a name present elsewhere hides a missing
    # member; upgrade to a per-kind `"name": "<n>"` match when a false `served` verdict shows up (S48-T05)
    if "/**SCHEMA_VIEW_CONFIG_DIFF*/" in body:
        from .page.schema import PageSchema

        page = PageSchema.__new__(PageSchema)  # the reader over a text, as `classicui.methods.view` is for Classic
        page.body = body
        names = [op["name"] for op in PageSchema._ops_of(body) if op.get("name") and op.get("operation") != "remove"]
        return list(dict.fromkeys(names + [req for req, _ in page.handlers()]))
    from .classicui.layout import _tree
    from .classicui.methods import view

    c = view(body, name)
    names = [op["name"] for op in c.diff_operations() if op["name"] and op["operation"] != "remove"] + [m["name"] for m in c.methods()]
    for section in ("businessRules", "rules"):
        span = c.sections.get(section)
        for by_key in (_tree(c, *span) if span else {}).values():
            names += [str(p.get("uId") or k) for k, p in by_key.items() if isinstance(p, dict)] if isinstance(by_key, dict) else []
    return list(dict.fromkeys(names))


def _served_status(status: str, body: str, name: str, text: str | None) -> str:
    """`status` plus the served verdict: a composed body never holds a middle layer's whole text, so its own members are looked for."""
    if text is None:
        return "not served: conf/content has no such file"
    names = members(body, name)
    if not names:  # nothing to name (a bare module): the whole text, as before the composed bodies
        return status if _normal(body) in _normal(text) else "not served: conf/content holds another body (the site's client cache is older)"
    missing = [n for n in names if n not in text]
    if missing:
        return f"not served: {len(missing)} of {len(names)} members missing ({', '.join(missing[:3])})"
    return f"{status}, served ({len(names)} of {len(names)} members)"


def verify(package: Path, env, names: list[str] | None = None, bin_dir: Path | None = None, fetch=None, project: Path | None = None) -> list[tuple[str, str]]:
    """(schema, status) per schema folder of the package (or of `names`), in name order."""
    package = Path(package)
    folders = sorted(d for d in (package / "Schemas").iterdir() if (d / "descriptor.json").is_file()) if (package / "Schemas").is_dir() else []
    if names:
        wanted = {n.lower() for n in names}
        unknown = sorted(wanted - {d.name.lower() for d in folders})
        if unknown:
            raise KeyError(f"no schema {', '.join(unknown)} in {package.name}")
        folders = [d for d in folders if d.name.lower() in wanted]
    from .workspace import Package

    sql, retried = SITE_SQL.format(package=quote(Package(package).name)), ""
    try:
        rows = env.sql(sql)
    except (RuntimeError, OSError) as e:  # right after a long push the site's SQL answers a timeout once
        if "timeout" not in str(e).lower() and "timed out" not in str(e).lower():
            raise
        rows, retried = env.sql(sql), " (sql retried once)"
    site = {r["name"]: r for r in rows}
    scripts = set(script_processes(package))
    out = []
    for d in folders:
        name, row = d.name, site.get(d.name)
        if row is None:
            out.append((name, "not on the site"))
            continue
        status = "same"
        parts = [("metadata", row["meta"], d / "metadata.json")]
        body = _body_file(d, name)
        if body is not None and body.stat().st_size:  # an entity keeps an empty .cs stub: it has no body to compare
            parts.append(("body", row["content"], body))
        for part, site_md5, path in parts:
            data = path.read_bytes() if path.is_file() else b""
            got = _compare(site_md5, data)
            if got == "line endings":
                status = "same (line endings)"
            elif got is not None:
                status = f"differs ({part}: site {site_md5[:8]} repo {got[:8]})"
                if _edited_locally(package, path, data):
                    status = f"differs locally (not pushed) ({part}: site {site_md5[:8]} repo {got[:8]})"
                break
        if status.startswith("same") and name in scripts:
            status = _process(package, env, name, bin_dir, project) or status
        if status.startswith("same") and row["manager"] == "ClientUnitSchemaManager" and body is not None:
            text = (fetch or served)(env, name)
            status = _served_status(status, body.read_text(encoding="utf-8-sig", errors="replace"), name, text)
        out.append((name, status + retried if status.startswith("same") else status))
    return out


def _process(package: Path, env, name: str, bin_dir: Path | None, project: Path | None = None) -> str | None:
    """`not published: ...` / `compile error: ...` of a script process; None when its generated source is fresh and compiles."""
    import json
    import uuid

    from .files import read_text

    uid = str(uuid.UUID(json.loads(read_text(package / "descriptor.json")[0])["Descriptor"]["UId"]))
    rows = env.sql(SOURCES_SQL.format(uid=uid, names=quote(f"{name}.cs")))
    if not rows:
        return "not published: no generated source"
    if str(rows[0].get("fresh")).lower() not in ("true", "1"):
        return "not published: generated source older than its schema"
    extra = sorted((package / "Files" / "cs").rglob("*.cs")) if (package / "Files" / "cs").is_dir() else []
    result, errors = compile_script(_source_text(rows[0].get("Source")), name, creatio_bin(package, bin_dir, project), extra)
    return f"compile error: {errors[0]}" + (f" (+{len(errors) - 1} more)" if len(errors) > 1 else "") if result == "failed" else None


def render(results: list[tuple[str, str]]) -> str:
    width = max((len(n) for n, _ in results), default=0)
    bad = sum(1 for _, s in results if not s.startswith("same"))
    return "\n".join([f"{n:<{width}}  {s}" for n, s in results] + [f"{len(results) - bad} same, {bad} not"])
