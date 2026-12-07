"""
MCP server exposing the Creatio knowledge base.

All the indexing and ranking lives in kb_index.py; this file is only the MCP
transport plus the tool descriptions the model reads.

Run directly for stdio:  python server.py
"""

from __future__ import annotations

import os
import json
import math
import re
import sys
import tempfile
from collections import Counter
from functools import wraps
from inspect import signature
from pathlib import Path
from time import perf_counter, strftime

from mcp.types import ToolAnnotations

# The SDK renamed FastMCP to MCPServer in mcp 2.0. Both expose the same .tool()
# decorator and .run(), so one shim covers either version.
try:
    from mcp.server.mcpserver import MCPServer as _Server  # mcp >= 2.0
except ImportError:  # pragma: no cover - older SDK
    from mcp.server.fastmcp import FastMCP as _Server  # mcp 1.x

# Role profiles (S41-T02): CREATIO_KB_ROLE=dev|tester registers only that role's tools, `all` (the default) every tool.
# The sets are the tools the creatio-kb, creatio-loop and role skills name (S41-T01 census, 2026-11-23), report_gap and
# tool_stats in both; the role contract takes out what the role never does: the tester never pushes (push_package), the
# author never fires a timer (fire_timer). A tool a session needs and its profile lacks is a gap to record, not a reason
# to switch to `all`.
PROFILES: dict[str, set[str]] = {
    "dev": {
    "describe_brief", "describe_item", "describe_package", "describe_schema", "describe_table", "env_call", "env_odata", "env_sql",
    "find_api", "find_schema", "find_text", "get_code_style", "get_recipe", "index_workspace", "kb_overview",
    "list_lookups", "lookup_values", "page_audit", "precommit_check", "process_error", "process_runs", "push_package",
    "report_gap", "resolve_caption", "resolve_uid", "run_process", "sample_records", "schema_deps",
    "schema_diff", "schema_impact", "schema_layers", "search_recipes", "shell_source", "sys_setting", "tool_stats",
    "verify_pushed", "who_reads_message", "who_sets", "search_facts", "fact_evidence",
    },
    "tester": {
    "cases_from_package", "column_transitions", "describe_brief", "describe_item", "describe_package", "describe_schema",
    "describe_table", "env_call", "env_odata", "env_sql", "find_api", "find_record", "find_schema", "find_text",
    "fire_timer", "get_code_style", "get_recipe", "kb_overview", "list_lookups", "lookup_values", "make_fixture",
    "process_error", "process_runs", "process_timers", "record_context", "record_history", "report_gap",
    "resolve_uid", "role_diff", "role_members", "run_process", "sample_records", "schema_deps",
    "schema_diff", "schema_layers", "search_recipes", "tool_stats", "user_roles", "verify_pushed", "who_sets",
    "search_facts", "fact_evidence",
    },
}

import tool_stats as stats_log
sys.path.insert(0, str(Path(__file__).resolve().parent))  # stopgap for a venv installed before `families` joined py-modules: goes when the venv is reinstalled
from families import CAPABILITIES, FAMILIES, FOLDED  # noqa: E402


def _tools() -> str:
    tools = os.environ.get("KB_TOOLS", "families").strip().lower() or "families"
    if tools not in ("flat", "families"):
        print(f"creatio-kb: unknown KB_TOOLS {tools!r}, publishing the families list (flat or families)", file=sys.stderr)
        return "families"
    return tools


TOOLS = _tools()  # S52-T03/T09: `families` (default) one tool per noun with an `action`, `flat` one tool per function


def _call(tool: str, args: str = "") -> str:
    """How an agent calls `tool` on the published list: `get_recipe(<id>)` on flat, `recipe("get", <id>)` on families."""
    if TOOLS == "families" and tool in FOLDED:
        family, action = next((f, a) for f, acts in FAMILIES.items() for a, t in acts.items() if t == tool)
        return f'{family}("{action}"' + (f", {args})" if args else ")")
    return f"{tool}({args})"


_SEARCH, _STYLE = _call("search_recipes"), _call("get_code_style")
_CLIO_SEARCH, _CLIO_GET = _call("search_recipes", "query, area='Clio'"), _call("get_recipe", "'execute-sql-script'")
_CLIO_BLOCK = _call("get_recipe", "'clio-sql-and-data'")
_FACTS = _call("search_facts", "query")
from kb_index import KnowledgeBase, Recipe, default_root, recipe_part, tokenize

mcp = _Server(
    "creatio-kb",
    # A router, not a manual: what the server is, which family to start with,
    # the one rule that must never be missed; the rest lives in the tools'
    # docstrings and answers (S56-T01).
    instructions=(
        "The Creatio knowledge base provides curated development recipes for Classic UI, "
        "Freedom UI, remote modules, mobile and C#. It also provides style guides and platform facts. "
        f"Start with {_SEARCH} for recipes, {_STYLE} for code style and {_FACTS} for facts. "
        f"The Clio area covers CLI workflows and command reference through {_CLIO_SEARCH}. "
        "Check every version-sensitive claim against the facts before writing it."
    ),
)

_register = mcp.tool


def _role() -> str:
    role = os.environ.get("CREATIO_KB_ROLE", "all").strip().lower() or "all"
    if role != "all" and role not in PROFILES:
        print(f"creatio-kb: unknown CREATIO_KB_ROLE {role!r}, registering every tool (author, tester or all)", file=sys.stderr)
        return "all"
    return role


ROLE = _role()


DEFINED: list[str] = []     # every tool this file defines
REGISTERED: list[str] = []  # the ones the profile let through
_FACT_COUNTS: Counter[str] = Counter()


def _annotations(tools) -> ToolAnnotations:
    risks = {CAPABILITIES[tool][key] for tool in tools for key in ("risk", "write_risk")} - {""}
    return ToolAnnotations(readOnlyHint=risks == {"read"}, destructiveHint="destructive" in risks)


def _site_prerequisites(tool: str, arguments: dict) -> str:
    capability = CAPABILITIES[tool]
    risk = capability["write_risk"] if arguments.get("write") else capability["risk"]
    if capability["scope"] != "site" or risk == "read":
        return ""
    env = arguments["env"].strip()
    project = arguments.get("project", "").strip()
    env_project = env.endswith(".json")
    if env_project and project and Path(env).resolve() != Path(project).resolve():
        return f"refused: {tool} needs env and project to name the same project"
    project = project or (env if env_project else "")
    if not project:
        return f"refused: {tool} needs the site's kind - pass env=<project.json> (or project=) instead of the alias"
    try:
        settings = json.loads(Path(project).read_text(encoding="utf-8-sig"))["environment"]
        if not isinstance(settings, dict):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return f"refused: {tool} needs a readable project.json environment"
    kind = settings.get("kind")
    for requirement in capability["requires"]:
        if requirement.startswith("kind:"):
            kinds = requirement.removeprefix("kind:").split("|")
            if kind not in kinds:
                declared = kind if isinstance(kind, str) and kind.isidentifier() else "unknown"
                return f"refused: {tool} needs kind {' or '.join(kinds)}, the project says {declared} (project.json environment.kind)"
        elif requirement == "mayBreak" and settings.get("mayBreak") is not True:
            return f"refused: {tool} needs project.json environment.mayBreak=true"
    clio_name = settings.get("clioName")
    if (capability["clio"] or not env_project) and (
        not isinstance(clio_name, str) or not clio_name.strip() or (env and not env_project and env != clio_name)
    ):
        return f"refused: {tool} needs the target to match project.json environment.clioName"
    arguments["env"] = clio_name if capability["clio"] else project
    if "project" in arguments:
        arguments["project"] = project
    return ""


def _guarded(tool, fn, layout=None):
    """Check the declared capability before dispatching a published tool."""
    layout = layout or signature(fn)

    @wraps(fn)
    def invoke(*args, **kwargs):
        start = perf_counter()
        call = layout.bind(*args, **kwargs)
        call.apply_defaults()
        supplied = call.arguments.copy()
        refusal = _site_prerequisites(tool, call.arguments)
        if not refusal:
            @wraps(fn)
            def answer(*args, **kwargs):
                text = fn(*args, **kwargs)
                return _with_facts(tool, text, supplied)

            logged = stats_log.instrument(answer)
            return logged(*call.args, **call.kwargs) if CAPABILITIES[tool]["requires"] else logged(*args, **kwargs)
        if stats_log.enabled():
            folder = stats_log.stats_folder()
            row = {"ts": stats_log.datetime.now().isoformat(timespec="seconds"), "tool": tool,
                   "args": stats_log.lengths(fn, args, kwargs), "chars": len(refusal),
                   "ms": int((perf_counter() - start) * 1000), "truncated": False, "refused": True}
            try:
                folder.mkdir(parents=True, exist_ok=True)
                with (folder / f"{stats_log.date.today().isoformat()}.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row) + "\n")
            except OSError:
                pass
        return refusal

    return invoke


def _with_facts(tool: str, text: str, arguments: dict) -> str:
    """Append matching ledger facts within the space left by the tool's answer."""
    if not isinstance(text, str) or text.startswith(("error:", "refused:")):
        return text
    terms = {word for value in arguments.values() if isinstance(value, str)
             for word in re.findall(r"[\w-]+", value.casefold())}
    if not terms:
        return text
    try:
        attached = [record for record in facts.load() if tool in record.get("attachTo", ())
                    and terms.intersection(name.casefold() for name in record["objects"] + record["kinds"])]
    except (OSError, ValueError):
        return text
    if not attached:
        return text
    project = arguments.get("project") or arguments.get("env", "")
    version = _platform_version(project)
    cap = 600
    if not arguments.get("detail") and arguments.get("part") != "all" and tool in CAPS:
        cap = min(cap, CAPS[tool] - len(text))
    elif tool == "env_sql":
        cap = min(cap, ENV_SQL_CAP - len(text))
    elif tool in ("process_runs", "process_error", "verify_pushed", "schema_layers"):
        cap = min(cap, DETAILS_CAP - len(text))
    lines = []
    for record in sorted(attached, key=lambda record: record.get("severity") != "hard"):
        scope = record["scope"]["platform"]
        if version and scope and not any(version == v or version.startswith(v + ".") for v in scope):
            continue
        fact_id = record["id"]
        statement = " ".join(record["statement"].split())
        line = f'fact {fact_id}: {statement} ({_call("get_recipe", json.dumps(fact_id))})'
        if len(line) + 1 <= cap:
            lines.append(line)
            cap -= len(line) + 1
        if len(lines) == 3:
            break
    if lines and stats_log.enabled():
        _FACT_COUNTS[tool] += len(lines)
    return "\n".join([text, *lines])


def _counted_tool(*args, **kwargs):
    """`mcp.tool()` with every tool's call logged (tool_stats.py: names and sizes, never values) and the role profile applied: a tool
    outside it is not registered, the function stays importable. The one place tools are registered."""
    def wrap(fn):
        DEFINED.append(fn.__name__)
        annotations = _annotations((fn.__name__,))
        if TOOLS == "families" and fn.__name__ in FOLDED:  # a dispatcher below calls it
            return fn
        if ROLE != "all" and fn.__name__ not in PROFILES[ROLE]:
            return fn
        REGISTERED.append(fn.__name__)
        _register(*args, **kwargs, annotations=annotations)(_guarded(fn.__name__, fn))
        return stats_log.instrument(fn)
    return wrap


mcp.tool = _counted_tool

_ROOT: Path = default_root()
_KB: KnowledgeBase | None = None
_FINGERPRINT: tuple[int, float] | None = None


def _fingerprint(root: Path) -> tuple[int, float]:
    """Cheap staleness check: file count plus the newest mtime."""
    count = 0
    newest = 0.0
    for sub in ("code", "no-code"):
        base = root / sub
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.is_file() and path.suffix in (".js", ".ts", ".cs", ".sql", ".md"):
                count += 1
                newest = max(newest, path.stat().st_mtime)
    return count, newest


def kb() -> KnowledgeBase:
    """Return the index, rebuilding it when the knowledge base changed on disk."""
    global _KB, _FINGERPRINT
    current = _fingerprint(_ROOT)
    if _KB is None or current != _FINGERPRINT:
        _KB = KnowledgeBase(_ROOT)
        _FINGERPRINT = current
    return _KB


# --------------------------------------------------------------------------- #
# Tools
# --------------------------------------------------------------------------- #


@mcp.tool()
def kb_overview() -> str:
    """Recipe index: overview - browse areas and recipe counts.
    Map of the Creatio knowledge base: areas, topics and how many recipes each holds.

    Call this first when you do not know what the knowledge base covers. For a
    concrete task, go straight to search_recipes instead.
    """
    base = kb()
    lines = [
        f"Creatio knowledge base at {base.root}", f"{len(base.recipes)} recipes.",
        f"Before writing Creatio code, search with {_SEARCH} and read the full example with {_call('get_recipe', '<id>')}.",
        f"Read {_STYLE} before writing or reviewing code. Use guide='csharp' for C# and guide='frontend' for client code.",
        f"For Clio, {_CLIO_SEARCH} finds block skills and command references. "
        f"{_CLIO_GET} shows syntax, options and examples. {_CLIO_BLOCK} shows workflows and verified traps.",
        "",
    ]
    for area, topics in base.areas().items():
        lines.append(f"{area} ({sum(topics.values())})")
        for topic, count in topics.items():
            lines.append(f"   {count:>3}  {topic}")
        lines.append("")
    lines.append(
        "Areas: ClassicUI (Creatio 7.x pages, details, sections), "
        "FreedomUI (8.x pages), RemoteModule (Angular custom view elements), "
        "Mobile (Mobile SDK handler modules), Backend (C# server code), SQL, "
        "Clio (the clio CLI: one skill per functional block at the root and one "
        "reference page per command under reference/), "
        "Tools (tools/<name> - the file toolkits that build processes, business "
        "rules, objects and SQL scripts as package files). "
        "RemoteModule and Mobile recipes each sit next to a copyable project "
        "folder named in the recipe header."
    )
    return "\n".join(lines)


@mcp.tool()
def search_recipes(query: str, area: str = "", limit: int = 8, offset: int = 0) -> str:
    """Recipe search: search - find implementation examples by task.
    Find knowledge base recipes for a Creatio task, by keyword, API name or symptom - ALWAYS before writing Creatio code
    (the recipes carry the idioms, naming rules and known traps of this codebase). `query` in plain words
    ("filter a lookup field", "crt.OpenLookupPageRequest"); `area` narrows to ClassicUI, FreedomUI, RemoteModule, Mobile,
    Backend, SQL, Clio or Tools (empty searches everything: Classic and Freedom often have one recipe each for the same
    task). One line per hit: id, area, the first sentence; `limit` (default 8, at most 25) hits a page, `offset` continues
    (the tail says `showing N of M; next: ...`). The recipe itself when exactly one matches; an empty `query` with an `area`
    lists the area; `get_recipe` reads one.
    """
    base = kb()
    limit, offset = max(1, min(limit, 25)), max(offset, 0)
    results = [(r, 0.0) for r in base.list(area=area)] if area and not query.strip() else base.search(query, area=area or None, limit=25)
    if not results:
        word = query.split()[0] if query.split() else "lookup"
        return (
            f'No recipe matched "{query}"'
            + (f" in area {area}" if area else "")
            + ".\nTry fewer or more general words, or call kb_overview to see what exists.\n"
            + f"try: {_call('search_recipes', repr(word))}"
        )
    if len(results) == 1:
        return f"1 recipe for \"{query}\": [{results[0][0].area}] {results[0][0].id}\n\n" + get_recipe(results[0][0].id)
    page = results[offset:offset + limit]
    lines = []
    for recipe, _ in page:
        sentence = recipe.summary(300).split(". ")[0][:160] if recipe.description.strip() else recipe.title
        lines.append(f"{recipe.id} [{recipe.area}] {sentence}")
    if offset + len(page) < len(results):
        lines.append(f"showing {len(page)} of {len(results)}; next: {_call('search_recipes', f'query, offset={offset + len(page)}')}")
    lines.append(f"Use {_call('get_recipe', '<id>')} to read the full recipe with its code.")
    return _with_details("\n".join(lines), CAPS["search_recipes"], "search_recipes")


@mcp.tool()
def get_recipe(recipe_id: str, part: str = "", detail: bool = False) -> str:
    """Recipe content: get - read a summary, code, or a specific part.
    The text of one recipe. By default the concise form: the summary and the traps (the Trap / Do not / Verified / Gap lines)
    plus one line naming the size of the code. `part`: `code` (the code or the fenced blocks), `traps`, `summary` (the
    header) or `all`; `detail=true` or `part="all"` answers the whole recipe. `recipe_id`: the id search_recipes gave
    (`Frontend/ClassicUI/Fields/HowToFilterLookupField`); a bare file name when unambiguous; for clio a command name
    (`execute-sql-script`), a block skill (`clio-sql-and-data`) or a file toolkit (`tools/objects` ... `tools/uitests`).
    The code is a template: schema and column names and the generated attribute suffixes are replaced with the project's.
    A platform fact id returns its ledger record and evidence card path. An answer is cut at 12000 characters
    (the tail names a `details:` file) unless `detail=true` or `part="all"`.
    """
    if facts.FACT_ID.fullmatch(recipe_id):
        record, path = _fact_record(recipe_id)
        if record is None:
            return f"No fact with id {recipe_id}.\ntry: {_call('search_facts', repr('ledger'))}"
        return json.dumps({**record, "evidencePath": path.relative_to(_ROOT.parent).as_posix() if path else None},
                          ensure_ascii=False)
    base = kb()
    recipe = base.get(recipe_id)
    if recipe is None:
        twins = base.same_name(recipe_id)
        if twins:
            lines = [f'"{recipe_id}" exists in more than one area. Pick one:', ""]
            lines += [f"[{r.area}] {r.id}" for r in twins]
            lines.append(f"try: {_call('get_recipe', repr(twins[0].id))}")
            return "\n".join(lines)
        return (
            f'No recipe with id "{recipe_id}". '
            "Use search_recipes to find the right id.\n"
            f"try: {_call('search_recipes', repr(recipe_id.rsplit('/', 1)[-1]))}"
        )
    whole = detail or part == "all"
    text = _recipe_text(recipe, part or "all") if part or whole else _concise_recipe(recipe)
    if text.startswith("error:"):
        return f"{text}\ntry: " + _call("get_recipe", repr(recipe.id) + ', part="code"')
    text = text.rstrip()
    if not whole:
        text = _with_details(text, CAPS["get_recipe"], "get_recipe")
    return text + (
        f"\n\nnext: {_call('get_code_style', 'guide=<guide>')} before writing code. "
        "Use 'csharp' for C# and 'frontend' for client code."
    )


def _concise_recipe(recipe: Recipe) -> str:
    """The summary, the traps it does not already hold, and one line that names the size of the code and the call that reads it."""
    text = _recipe_text(recipe, "summary")
    traps = recipe_part(recipe, "traps")
    new = [line for line in traps.splitlines() if line not in text]
    if not traps.startswith("(this recipe has no") and new:
        text += "\n\n" + "\n".join(new)
    code = recipe_part(recipe, "code")
    size = 0 if code.startswith("(this recipe has no") else len(code.splitlines())
    return text.rstrip() + f"\n\ncode: {size} lines - " + _call("get_recipe", repr(recipe.id) + ', part="code"')


def _recipe_text(recipe: Recipe, part: str = "all") -> str:
    header = (
        f"# {recipe.title}\n"
        f"area: {recipe.area}"
        + (f" / {recipe.topic}" if recipe.topic else "")
        + f"\nfile: {recipe.rel_path}\n"
        + "-" * 70
        + "\n"
    )
    try:
        return header + recipe_part(recipe, part)
    except ValueError as e:
        return f"error: {e}"


def _fact_record(id: str) -> tuple[dict | None, Path | None]:
    record = next((record for record in facts.load() if record["id"] == id.upper()), None)
    if record is None or not record["card"]:
        return record, None
    story, task = record["card"].split("-")
    tasks = _ROOT.parent / "dev" / "tasks"
    for folder in (tasks, tasks / "done"):
        path = next(iter(sorted(folder.glob(f"{story}-*/{task}-*.md"))), None)
        if path is not None:
            return record, path
    return record, None


@mcp.tool()
def search_facts(query: str, object: str = "", kind: str = "", version: str = "") -> str:
    """Fact search: search - find platform facts by claim or detail.
    Search platform facts by claim or detail. Filter by stock object, schema kind or exact version."""
    fact_id = query.strip().upper()
    terms = set() if facts.FACT_ID.fullmatch(fact_id) else set(tokenize(query))
    candidates = []
    for record in facts.load():
        if object and object.casefold() not in {name.casefold() for name in record["objects"]}:
            continue
        if kind and kind.casefold() not in {name.casefold() for name in record["kinds"]}:
            continue
        if version and version not in record["scope"]["platform"]:
            continue
        candidates.append(record)
    if facts.FACT_ID.fullmatch(fact_id):
        candidates = [record for record in candidates if record["id"] == fact_id]
    elif query.strip():
        candidates = _rank_facts(candidates, terms)
    lines = [f'{record["id"]} [{record["status"]}] {record["statement"]}' for record in candidates[:10]]
    return "\n".join(lines) or "No facts matched."


def _rank_facts(records: list[dict], terms: set[str]) -> list[dict]:
    """Rank matching statements and details by BM25."""
    if not records:
        return []
    documents = [Counter(tokenize(f'{record["statement"]} {record["detail"]}')) for record in records]
    lengths = [sum(document.values()) for document in documents]
    average = sum(lengths) / len(lengths) or 1
    frequencies = Counter(term for document in documents for term in terms & document.keys())
    weights = {term: math.log(1 + (len(records) - count + 0.5) / (count + 0.5))
               for term, count in sorted(frequencies.items())}
    scores = []
    for document, length in zip(documents, lengths):
        norm = 1.2 * (0.25 + 0.75 * length / average)
        scores.append(sum(weight * 2.2 * document[term] / (document[term] + norm)
                          for term, weight in weights.items()))
    order = sorted(range(len(records)), key=scores.__getitem__, reverse=True)
    return [records[index] for index in order if scores[index]]


@mcp.tool()
def fact_evidence(id: str) -> str:
    """Fact evidence: read - locate supporting card paragraphs.
    Read evidence card paragraphs that mention a platform fact."""
    record, path = _fact_record(id)
    if record is None:
        return f"No fact with id {id}."
    if path is None:
        return f'{record["id"]} has no local evidence card.'
    source = path.read_text(encoding="utf-8-sig")
    mention = re.compile(rf"(?<![\w-]){re.escape(record['id'])}(?!\w|\.\d)")
    paragraphs = [paragraph for paragraph in re.split(r"\n\s*\n", source) if mention.search(paragraph)]
    if not paragraphs:
        return f'{record["id"]} evidence card {record["card"]} contains no explicit reference to the fact.'
    card = Recipe(id=record["card"], title=record["card"], area="Evidence", topic="",
                  path=str(path), rel_path=path.relative_to(_ROOT.parent).as_posix(),
                  description="", source="\n\n".join(paragraphs))
    return _recipe_text(card)


@mcp.tool()
def find_api(symbol: str, limit: int = 10) -> str:
    """Recipe API references: find - locate recipes that use a symbol.
    Reverse lookup: which recipes use a given Creatio API symbol.

    Use this when you already have a symbol in hand and want to see it used
    correctly - from a code review, an error message, or existing project code.

    symbol: an API name such as "crt.OpenLookupPageRequest", "EntitySchemaQuery",
            "UseAdminRights", "LookupMultiAddMixin", "ProcessModuleUtilities".
            A bare name also matches a dotted one ("OpenLookupPageRequest" finds
            "crt.OpenLookupPageRequest").

    Returns the recipes that mention it, the most frequent user first.
    """
    base = kb()
    hits = base.find_api(symbol, limit=max(1, min(limit, 25)))
    if not hits:
        return (
            f'No recipe mentions "{symbol}". '
            "It may be spelled differently - try search_recipes with a description instead."
        )
    lines = [f'Recipes using "{symbol}":', ""]
    for recipe, count in hits:
        lines.append(f"[{recipe.area}] {recipe.id}   ({count} mention(s))")
        lines.append(f"    {recipe.title}")
    lines.append("")
    lines.append(f"Use {_call('get_recipe', '<id>')} to read one.")
    return "\n".join(lines)


@mcp.tool()
def get_code_style(section: str = "", guide: str = "csharp", detail: bool = False) -> str:
    """Code style: get - read a guide or section.
    The code style and architecture guides of Creatio code, derived from the platform's own sources.

    guide="csharp" (default): back-end C# - formatting (tabs, CRLF, #region layout), naming, DI via
    [DefaultBinding], error handling, logging, concurrency, XML docs, a review checklist.
    guide="frontend": client code - Classic UI schemas (define, attributes, messages, methods, diff,
    business rules, JSDoc tags), Freedom UI schemas (viewConfigDiff, handlers, requests, validators,
    converters), the Angular remote modules and the mobile handler modules, a review checklist.

    Read the right guide BEFORE writing or reviewing Creatio code: recipes show WHAT to call;
    the guide says how the code must look.

    section: optional - a section number ("4") or words from its heading ("logging", "review checklist").
             Empty answers the headings of the guide; a heading answers that one section.
    detail:  true answers the whole guide when no section is given and lifts the cap of 8000 characters.
    """
    text = kb().code_style(section, guide)
    if text is None:
        return (f"No {guide} guide next to the knowledge base (csharp = CREATIO_CODE_STYLE.md, frontend = CREATIO_FRONTEND_CODE_STYLE.md).\n"
                f"try: {_call('get_code_style', 'guide=' + repr('csharp'))}")
    if not text:
        return f'No section matches "{section}".\ntry: {_call("get_code_style", "guide=" + repr(guide))}'
    if not section.strip() and not detail:
        text = "\n".join(line for line in text.splitlines() if line.startswith("## "))
    elif not detail:
        text = _with_details(text.rstrip(), CAPS["get_code_style"], "get_code_style")
    return text.rstrip() + "\n\nnext: " + _call("get_code_style", f"guide={guide!r}, section=<heading>")


def _tools_path() -> None:
    import sys
    tools = str(_ROOT / "no-code" / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)


_tools_path()
from creatio_schemas import facts  # noqa: E402
from creatio_schemas.describe import DEFAULT_LIMIT  # noqa: E402


@mcp.tool()
def describe_package(package: str, kind: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Package contents: describe - list schemas and filter by kind.
    What a Creatio package holds, one line per schema and SQL script: kind, name,
    caption, counts (columns, elements, rules, page elements) and the parent or the
    replaced base. Call this BEFORE reading any file of a package.

    package: the package folder, e.g. C:/work/packages/UsrPkg (a clio workspace package).
    kind:    optional filter - object, process, rules, page, sql, client, addon, source, csharp, dcm, user-task,
             data (the Data/<Name> bindings with the table they seed and their row counts; listed only when asked).
             C# files under Files/cs are listed as `csharp` by signatures (roles, method count); source code schemas as `source`.
    offset:  skip this many lines first - the tail `... N more; next: offset=<k>` of a cut answer says what to pass.
    """
    _tools_path()
    from creatio_schemas.describe import describe_package as _dp
    try:
        return _dp(package, kind, limit, offset)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"


@mcp.tool()
def describe_brief(package: str, project: str = "", limit: int = DEFAULT_LIMIT, detail: bool = False) -> str:
    """Package briefing: describe - one read of a package before a plan.
    The first read of a package, instead of a chain of describe / find / uses / recipe calls: the package line (assembly or
    plain, its architecture level, what it depends on in the workspace), schema counts, the objects (parent, own columns,
    lookups, copies in other packages), the processes (start timer / signal / none, a script, a custom user task), the pages
    (Freedom or Classic, the object, the rules), up to ten platform facts for its kinds and the project's version, the next calls.

    package: the package folder of a clio workspace.
    project: project.json - `environment.platformVersion` filters the facts, `paths.architecture` gives the level.
    limit:   object, process and page items to show (default 40, 0 = all); a cut answer ends with `showing N of M` and `next:`.
    detail:  also each object's own columns, and no size cap.
    """
    _tools_path()
    from creatio_schemas.describe.brief import brief
    try:
        text = brief(package, project.strip() or None, limit, detail, _call)
    except (OSError, KeyError, ValueError) as e:
        return f"error: {e.args[0] if e.args else e}\ntry: {_call('describe_brief', json.dumps('<package folder>') + ', project=' + json.dumps('<project.json>'))}"
    return text if detail else _with_details(text, CAPS["describe_brief"], "describe_brief")


@mcp.tool()
def describe_schema(package: str, schema: str, limit: int = DEFAULT_LIMIT, offset: int = 0, env: str = "") -> str:
    """Schema structure: describe - summarize fields, elements, and properties.
    The summary of one schema - columns and flags of an object, elements, parameters
    and flows of a process, rules of a rule addon, elements and data sources of a
    Freedom UI page, engine and dependencies of a SQL script. 6x-40x fewer tokens than
    the schema's files. At most `limit` lines (0 = all); when cut, the last line says
    how many more there are - ask describe_item for the one part you need instead of
    raising the limit. `env=<clio name>` on a process names the lookup rows of its filters and set values that
    no data binding of the workspace holds (`UsrStatus = Done (0042909f-...)`), from the site: one read-only select
    per lookup table; `describe_item` takes the same `env=<name>` inside its query.
    """
    _tools_path()
    from creatio_schemas.describe import describe_schema as _ds
    try:
        return _ds(package, schema, limit, offset, env.strip() or None)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"


# the query grammar of describe_item, answered by describe_item(package, schema, "help") - moved out of the tool description
# (S41-T03): a description is read on every search, the grammar once per task
DESCRIBE_ITEM_HELP = """One part of a schema, chosen by a query "<topic> [<name>] [key=value ...]";
"topics" lists what the schema can answer. Examples:
  object : "columns type=Lookup", "column UsrAmount", "flags", "base", "map" (columns by type with captions)
  process: "elements kind=FormulaTask", "element ReadOrders", "params", "flows from=Start",
           "script Calc" (the C# body of a script task, decoded - not the escaped CH1 in metadata.json); filters print a lookup
           row as its name when the workspace's bindings hold it, and with `env=<clio name>` (e.g. "elements env=dev") also the
           rows of base packages and hand-made ones, read from the site
  rules  : "rules", "rule <name>"
  dcm    : "stages", "stage Stage1", "steps stage=Stage1", "step DcmElement1", "moves from=Stage1", "filter"
  user task: "params", "param RecordId", "methods", "method InternalExecute", "source"
  data   : (a Data/<Name> binding) "columns", "rows limit=20 culture=en-US", "row <key>"
  classic: (a 7.x client schema) "diff op=insert", "element UsrTotal", "methods", "method onSaved", "messages",
           "attributes", "details", "find UsrTotal", "where UsrTotal" (caption, control, column with its caption, the
           parentName chain, the layout cell, the layer; a detail with its filter column), "where" alone (opens from / shown on),
           "map tab=UsrInfoTab" (the inserts as a captioned tree), "method init" (in every layer of the workspace, first to
           last, callParent marked; "method init env=dev" over the site's layers), "callers onSaveClick" (file:line across the
           workspace's client schemas), "outline" (attributes, messages, methods with lines)
  C#     : (schema name, or "Files/cs/X.cs" / "X.cs" / "X") "classes", "members UsrService kind=method visibility=public",
           "member UsrService.GetLabel" (one body), "usings", "regions", "operations" (ESQ, raw SQL, SysSettings,
           process start, HTTP ... with line numbers), "find GetTypedColumnValue"
  page   : "sections", "elements parent=SideAreaProfileContainer", "element UsrName",
           "attributes bound=true", "data-sources", "handlers", "handler crt.SaveRecordRequest",
           "validators", "converters", "containers", "find <text>", "map tab=GeneralInfoTab" (the page as a captioned tree), "about UsrStatus" (where + lookup target, rules, handlers
           with line numbers, validators, converters, the framework's cases), "where UsrName" (caption, type, control ->
           attribute -> column with its caption, the parent chain, the layer; culture=uk-UA, format=json),
           "where" alone (opens from: the section, the object, the record type or the default page, from the SysModuleEdit
           bindings; "where env=<clio name>" from the site's tables)
  any    : "files", "resources culture=uk-UA", "resource Caption", "missing culture=ru-RU from=en-US"
Nothing is returned that was not asked for: a page is a database, this is the query.
A list is cut at `limit` lines; `offset` (or `offset=40` in the query) continues after the lines already read: the tail of a page after
the first says `... N more; next: offset=<k>`. A body (handler, member, method, script) takes `lines=10-40` or `around=<text> [n=8]`
for a window with the body's line numbers; a body over 120 lines starts with a line that names those keys.
"""

@mcp.tool()
def describe_item(package: str, schema: str, query: str = "topics", limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Schema item: describe - query topics, fields, elements, and properties.
    One part of a schema, chosen by a query "<topic> [<name>] [key=value ...]"; "topics" lists what the schema can answer.
    The forms a task uses most: object "columns type=Lookup" / "column UsrAmount" / "map"; process "elements" / "element X" /
    "params" / "script Calc" (the decoded C# body); page "elements" / "handler crt.SaveRecordRequest" / "about UsrStatus" /
    "where UsrName"; classic "diff op=insert" / "method onSaved" / "callers X"; C# "members X" / "member X.Y"; any "resources",
    "files". A list is cut at `limit`; `offset` continues it (the tail says `next: offset=<k>`); a body takes `lines=10-40` or
    `around=<text>`. **`describe_item(package, schema, "help")` lists every form** (dcm, user task, data bindings, rules,
    the page and classic "where" / "map" variants, cultures): read it once per task, not the file.
    """
    if query.strip().lower() == "help":
        return DESCRIBE_ITEM_HELP
    _tools_path()
    from creatio_schemas.describe import QueryError, describe_item as _di, parse_query
    try:
        if "limit" not in parse_query(query)[2]:
            query = f"{query} limit={limit}"
        if offset and "offset" not in parse_query(query)[2]:
            query = f"{query} offset={offset}"
        return _di(package, schema, query)
    except (FileNotFoundError, KeyError, ValueError, QueryError) as e:
        return f"error: {e.args[0] if e.args else e}"



@mcp.tool()
def index_workspace(path: str, rebuild: bool = False, stats: bool = False, env: str = "", project: str = "") -> str:
    """Workspace index: build - index schemas and dependencies; stats - report coverage.
    Build or refresh the package index (`<workspace>/.creatio-index/index.sqlite`, one store for every package): per schema
    its kind, caption, summary, files and references. `path`: a clio workspace root, a packages folder or one package.
    The index checks itself against the disk on every describe_* / find_schema call: run this after a `clio pull-pkg`,
    or with `rebuild=True`. `stats=True` adds the store's size and rows. `env=<clio environment>` (read-only SQL) adds the
    site's columns the workspace does not define and the site's schemas of the workspace's prefixes no package holds -
    run it first in a task that adds columns or objects. `project=<project.json>` picks the stock catalogue of its
    `environment.platformVersion` (stored in the index).
    """
    _tools_path()
    from creatio_schemas.describe import index_workspace as _iw
    try:
        return _site_line(project) + _iw(path, rebuild, stats, env or None, project or None)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"


@mcp.tool()
def list_lookups(path: str, limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Lookup columns: list - show lookup references in a workspace.
    Which lookup holds this status or type, with its values: every lookup object of a workspace or
    package - an object whose parent chain reaches
    BaseLookup, through the workspace's own objects or the stock ones - one line each:
    package, caption, parent chain, own columns, data bindings with the rows they bind,
    how many schemas refer to it. The starting list for de-duplication, binding-value
    checks and lookup clean-ups. `path` is a clio workspace root, a packages folder or one
    package. Objects whose parent is outside both the workspace and the stock list are
    reported separately as not decided. `offset` skips lines of each of the two lists.
    """
    _tools_path()
    from creatio_schemas.describe import lookups as _lk
    try:
        return _lk(path, limit, offset)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"


@mcp.tool()
def resolve_caption(path: str, text: str, kind: str = "", culture: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Schema caption: resolve - find names by localized caption.
    The workspace by what the users call things: a caption (or a `Usr` name) in, the objects, pages, columns, page elements,
    process parameters and lookup values that carry it out, one line each, best match first (the whole caption, then a whole
    word, then a part; at equal match: object, page, column, element, parameter, lookup value). Call this FIRST on a task text
    that names things in business words ('Cash flow request', 'Date of request', the status 'Rejected'), then `describe_item` /
    `where` on the hit. `kind` narrows (object, page, column, element, parameter, lookup, process, rule); `culture` is another
    culture or `all` (default: each package's primary culture); lookup values are searched in the primary culture only (the index
    keeps each binding's first 40). No hit: `no caption holds "<text>"; closest: ...`. `path` is a workspace root or a package.
    """
    _tools_path()
    from creatio_schemas.describe import QueryError
    from creatio_schemas.describe.caption_search import resolve_caption as _resolve
    try:
        return _resolve(path, text, kind, culture, limit, offset)
    except (FileNotFoundError, KeyError, ValueError, QueryError) as e:
        return f"error: {e}"


@mcp.tool()
def find_schema(path: str, schema: str, limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Schema location: find - list copies across workspace packages.
    Where a schema lives and what touches it, without searching: the package, kind,
    summary, every file with its absolute path, the schemas it refers to and the schemas
    and data bindings that refer to it (across the workspace). Call this before reading
    or changing a schema: it gives the files to open and the impact of the change.
    `path` is a clio workspace root, a packages folder or one package. `offset` skips lines of each list.
    """
    _tools_path()
    from creatio_schemas.describe import find_schema as _fs
    try:
        return _fs(path, schema, limit, offset)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"


@mcp.tool()
def find_text(path: str, pattern: str, kind: str = "", context: int = 0, limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Workspace source: search - find text in schema files.
    A regex over the lines of every file the package index knows - the answer to "where is this text" without a Grep
    over raw schema files: one line per hit, `<Package>/<Item> (<kind>) <line>: <text>`, `context` lines around each.
    `kind` keeps one kind (object, page, rules, sql, csharp, data, ...); `kind="resource"` searches the resource XML the
    others skip; **`kind="process"` searches the DECODED text of every process** (script task lines, flow conditions,
    formulas, filters with lookup captions, Add/Modify values; lines `Package / Process / Element [type] / where: text`,
    `offset` continues) - use it before a grep over metadata.json. `path`: a clio workspace root, a packages folder or
    one package. Then describe_item on the schema it names.
    """
    _tools_path()
    from creatio_schemas.describe import QueryError
    from creatio_schemas.describe.index import find_text as _ft
    from creatio_schemas.describe.writes import find_in_processes as _processes
    try:
        if kind.strip().lower() == "process":
            return _processes(path, pattern, limit, offset)
        return _ft(path, pattern, kind, context, limit)
    except (FileNotFoundError, KeyError, ValueError, QueryError) as e:
        return f"error: {e.args[0] if e.args else e}"


@mcp.tool()
def schema_deps(path: str, schema: str, direction: str = "both", kind: str = "", via: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Schema dependencies: trace - list incoming and outgoing references.
    The typed dependency graph around one schema, from the workspace index: `depends on` (its
    parent, lookup columns, data sources, signals, sub-processes, details, mixins, bindings) and
    `dependents` (every object, process, page, DCM, rule, binding or C# listener of the workspace
    that builds on it). One line per edge: `<kind> <name>  <via>: <columns>  [ref]` - no `[ref]`
    means the metadata stores the UId; `[name]` means a name resolved in a context that names the
    object (a page's data source), and a column ending with `?` could not be shown on that object.
    Call it before changing an object or page to see the impact, and instead of grepping for who
    uses a schema. `direction` both | out | in; `kind` and `via` filter the edges (kind: object,
    process, page, dcm, rules, data, csharp; via: lookup, signal, data-source, detail, ...).
    `path` is a clio workspace root, a packages folder or one package. `offset` skips lines of each of the two lists.
    """
    _tools_path()
    from creatio_schemas.describe.deps import dependencies
    try:
        return dependencies(path, schema, direction, kind, via, limit, offset)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"


@mcp.tool()
def schema_impact(path: str, schemas: str, tasks: str = "", current: str = "", md: bool = False, limit: int = DEFAULT_LIMIT, kind: str = "") -> str:
    """Schema change impact: trace - find dependents and active task locks.
    What a change to these schemas touches: every typed dependent (pages, processes, rules, DCM,
    bindings, listeners) of each schema, and - with `tasks` (the loop's tasks folder from
    project.json paths.tasks) - the other active task folders that change or depend on them, from
    their schemas.json. The author runs it while writing plan.md: `md=True` returns the `## Impact`
    table to paste and the `affects:` line for schemas.json; a `CONFLICT` means another active task
    changes a schema of this plan or one of its dependents - stop and ask the human. The tester
    reads `## Impact` to pick what to regression-test. `schemas` comma-separated; `current` this
    task's folder name (left out of the lock check). Ends with the counts.
    `kind` keeps only dependents of that kind (page, process, rules ...) when a lookup has too many.
    """
    _tools_path()
    from creatio_schemas.describe.deps import impact
    names = [s.strip() for s in schemas.split(",") if s.strip()]
    if not names:
        return "error: name at least one schema"
    try:
        text, conflicts = impact(path, names, tasks or None, current or None, md, limit, kind)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"
    return text + f"\nexit code {1 if conflicts else 0}"


@mcp.tool()
def merge_plan(path: str, schemas: str = "", env: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0, direction: str = "up") -> str:
    """Merge plan: preview - show the impact of collapsing schema layers.
    What collapsing the replacing layers of a schema into one would do, without writing anything: per schema
    `<Schema> <kind>: <N> layers, target <package>` (`direction` "up", the default: the top package, the one that depends on
    every other layer's package, `depends: unchanged`, and `conflict reference from below` when a package under the top names
    a column a removed layer adds; "down": the lowest package, which gains the removed packages' dependencies), `layer <pkg>: +n columns / elements / methods` in
    the order the platform applies them, `siblings: ... (order guessed)` when two layers have no dependency between them,
    `conflict ...` lines (the describe README "Merge plan" lists them: a column name with two UIds, two layers on one page
    element, one method in two layers, a lookup above the target ...), `depends: <target> gains ...`; then `<M> schemas,
    <L> layers to remove, <C> conflicts` and the exit code (1 on a conflict). `schemas` comma-separated (default: every
    schema replaced by more than one package); `env` takes the layer order from the site. Safe on a client workspace."""
    _tools_path()
    from creatio_schemas.describe.merge import merge_plan as _plan
    try:
        text, conflicts = _plan(path, [s.strip() for s in schemas.split(",") if s.strip()] or None, _site(env) if env else None, limit, offset,
                                direction)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    return text + f"\nexit code {1 if conflicts else 0}"


@mcp.tool()
def merge_layers(path: str, schema: str, target: str = "", env: str = "", direction: str = "up", decisions: str = "",
                 across_branches: bool = False, order: str = "strict", only: str = "") -> str:
    """Merge layers: preview - collapse replacing object or page layers into one.
    The replacing layers of one OBJECT or PAGE (Freedom or Classic) collapsed into one layer of the target package -
    printed, NEVER written: the merge plan lines, then `write <file>` / `delete <folder>` for each file, or `stopped: ...
    - nothing written` (a conflict, siblings whose order only the site knows, a site row that still points at a layer to
    remove, a Classic method that cannot fold, a reference from below). A page: its diff arrays concatenated in fold order, a
    Classic method in two layers folded into one (the upper body with the lower body in place of its callParent).
    `direction` "up" (default): into the top package, nothing changes its dependencies; push the top, then the packages that
    lost a layer (`allow_removed`), then the top again with its schema's descriptor date advanced (its generated source
    still overrides the lower layers' columns until then). "down": into the lowest package. `target`: the package to merge into (default the single top, or the lowest with "down"). `env` (a clio environment) gives the
    site's layer order and runs the references check. `across_branches` allows an explicit downward target on another
    branch and previews the added DependsOn entries. Offline, `order="hierarchy"` uses dependency depth then package name.
    `only` is a comma-separated list of packages whose layers to fold. The plan lists the layers left in place.
    `decisions` is the path to the JSON decision file. To apply, the author runs `describe.py merge <workspace> <Schema>
    -e <env> --apply` and pushes the packages; prove it with schema_snapshot before and after."""
    _tools_path()
    from creatio_schemas.describe.merge import merge_schema
    try:
        text, code = merge_schema(path, schema, target or None, _site(env) if env else None, apply=False, direction=direction, decisions=decisions or None,
                                  across_branches=across_branches, order=order,
                                  only={p.strip() for p in only.split(",") if p.strip()} if only else None)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    return text + f"\nexit code {code}"


@mcp.tool()
def merge_package(path: str, child: str, parent: str, env: str = "") -> str:
    """Merge package: preview - fold a child package into its parent.
    One CHILD package folded into its PARENT - printed, NEVER written: one line per item, `layer <kind> <Name> -> <parent>
    ... merge` for a schema both replace (merged through merge_layers' engines), `move <kind> <Name> -> <parent> uid kept` for
    what the child owns (processes, own objects and pages, bindings, SQL scripts, Files/cs), `depends <pkg>: DependsOn <child>
    -> <parent>` for the packages to redirect, `note` lines, and `stop` lines (a name clash, a Custom layer on the site, a rule
    layer in both) with `exit code 1`. `env` (a clio environment) adds the site's checks. To apply, the author runs
    `describe.py merge-package <workspace> <child> --into <parent> --apply`, pushes the PARENT FIRST (the moved schema rows keep
    their Id), then the redirected packages, and removes the child's application on the site."""
    _tools_path()
    from creatio_schemas.describe.package_merge import merge_package as _merge_package
    try:
        text, code = _merge_package(path, child, parent, _site(env) if env else None, apply=False)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    return text + f"\nexit code {code}"


@mcp.tool()
def merge_run(path: str, child: str, parent: str, env: str, evidence: str) -> str:
    """Merge rehearsal: capture - save the plan, baseline cases, and evidence.
    The rehearsal of the whole package-merge procedure, NEVER merging or pushing: the plan (plan.txt), the baseline cases
    generated from the child (cases/) unless the folder has some, every case run on the site `env` (before/report.*; a red case
    stops), a snapshot of every object and page of the plan (before/<Schema>.snapshot), then `rehearsal: nothing written`. Evidence
    goes to the `evidence` folder; the last line is the first stop or the rehearsal line, `exit code` 1 on a stop. To merge, the
    author runs `describe.py merge-run <workspace> <child> --into <parent> -e <env> --evidence <folder> --apply`, removes the
    child's application when it pauses (exit 3), and reruns with `--continue` (compare, tests after)."""
    _tools_path()
    from creatio_schemas.describe.merge_run import Engines, merge_run as _run
    try:
        text, code = _run(path, child, parent, evidence, env, False, False, Engines(Path(path), env))
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    return text + f"\nexit code {code}"


@mcp.tool()
def push_package(package: str, env: str, probe: bool = False, dry_run: bool = False,
                 project: str = "", tasks: str = "", task: str = "", force: bool = False,
                 baseline: str = "", skip_drift: bool = False, skip_foreign_files: bool = False,
                 skip_sql_dates: bool = False, skip_compile_package: bool = False, allow_removed: str = "", page: str = "",
                 skip_stale_bin: bool = False, build: bool = False) -> str:
    """Push package: install - load, compile, and optionally probe schemas on a site.
    Install a package with the push CLI's checks around it: drift (schemas modified on the site after the package's last
    commit), dropped dependencies, task ownership (`project` + `task`, or `tasks`), SQL dates, IsChanged cleared, push-pkg,
    the compilation (the log of push-pkg's own build, then compile-package for an assembly package; never
    compile-configuration). `probe` also checks objects and SQL scripts; `dry_run` prints the commands and sends nothing.
    `force`, `baseline` and the `skip_*` flags are the CLI's. The answer is one line per step and `details: <file>`; it
    stops when the install would delete a schema the site or git HEAD has, or would overwrite a force-update binding
    value the site holds otherwise. `allow_removed` ("UsrOrder,UsrShipment"): the schemas a merge took out of this package
    on purpose - pushed only when each is absent from the folder and no site row references it (the merge's check). A failed
    compile names whose errors: `compile FAILED: N error(s) in <Pkg>, ...`. An assembly package whose `Files/Bin/<Pkg>.dll` is older
    than `Files/cs` stops (push-pkg would install the old dll); build it, or `skip_stale_bin` on purpose. `build`: the CLI's `--build` - the dll compiled against the project's `paths.platformBin` before the install (needs `project`; its `environment.platformVersion` must match the bin). `page` ("UsrOrder_FormPage"): no install - that ONE
    Freedom UI page of the package saved with clio update-page (replace, into this package, against the checksum get-page
    reads) and then verified; the package's bindings and other schemas are not touched (a push cannot skip a binding,
    P-2.18). The site must let the designer edit the package (its Maintainer, not an archive install), else it says so.
    """
    package = _package_path(package, project)
    if not package.strip() or not (Path(package) / "descriptor.json").is_file():
        return "error: package must be a folder with descriptor.json, or a package name found under the project's workspace (project.json paths.workspace) or the current folder's packages/"
    if not env.strip():
        return "error: env must not be empty"
    _tools_path()
    from creatio_schemas import push as _push
    if page.strip():
        from creatio_schemas.environment import open_environment
        from creatio_schemas.push_page import push_page
        from creatio_schemas.verify import verify
        try:
            env_obj = None if dry_run else open_environment(env)
            out, code = push_page(Path(package), page.strip(), env, _push.Clio(env), lambda pkg, names: verify(pkg, env_obj, names),
                                  dry_run=dry_run, force=force)
        except (OSError, KeyError, ValueError, RuntimeError) as e:
            out, code = [f"error: {type(e).__name__}: {e.args[0] if e.args else e}"], 2
        return _site_line(project) + "\n".join(out + [f"exit code {code}"])
    lines: list[str] = []
    # the answer is the summary, the whole log a file (a dry run's answer is its commands)
    task_folder = _push.resolve_task(task or None, tasks or None, project or None)  # a relative task under the project's paths.tasks, not the server's cwd
    details = {} if dry_run else {"details": _push.details_path(Path(package), task_folder)}
    try:
        code = _push.push(Path(package), env, _push.Clio(env), probe, dry_run, log=lines.append,
                          project=Path(project) if project else None, tasks=Path(tasks) if tasks else None,
                          task=task_folder, force=force,
                          baseline=Path(baseline) if baseline else None, skip_drift=skip_drift,
                          skip_foreign_files=skip_foreign_files, skip_sql_dates=skip_sql_dates,
                          skip_compile_package=skip_compile_package, allow_removed=allow_removed.split(","),
                          skip_stale_bin=skip_stale_bin, build=build, **details)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        lines.append(f"error: {e.args[0] if e.args else e}")
        code = 2
    lines.append(f"exit code {code}")
    return _site_line(project) + "\n".join(lines)


def _site_fingerprint(project: str, cfg: dict) -> dict:
    """Read the project's local site fingerprint when present."""
    try:
        workspace = (cfg.get("paths") or {}).get("workspace") or cfg["package"]["workspace"]
        file = Path(project).resolve().parent / workspace / ".creatio-env" / f"{cfg['environment']['clioName']}.json"
        return json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _platform_version(project: str) -> str:
    """Prefer the cached platform version to the version declared in the project."""
    if not project.endswith(".json"):
        return ""
    try:
        cfg = json.loads(Path(project).read_text(encoding="utf-8-sig"))
        return _site_fingerprint(project, cfg).get("platformVersion") or cfg["environment"].get("platformVersion", "")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def _site_line(project: str) -> str:
    """Format the project's cached site fingerprint for a tool answer."""
    try:
        cfg = json.loads(Path(project).read_text(encoding="utf-8-sig"))
        return f"site {_site_fingerprint(project, cfg)['fingerprint'][:8]}\n"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def _package_path(package: str, project: str = "") -> str:
    """A package folder as given, or a package name looked up under the project's workspace (`paths.workspace` of
    project.json, relative to it) and then under the current folder (`packages/<name>`, `<name>`)."""
    if not package.strip() or (Path(package) / "descriptor.json").is_file():
        return package
    roots = [Path.cwd()]
    if project and Path(project).is_file():
        try:
            config = json.loads(Path(project).read_text(encoding="utf-8-sig"))
            ws = (config.get("package") or {}).get("workspace") or (config.get("paths") or {}).get("workspace")
        except ValueError:
            ws = None
        if ws:
            roots.insert(0, Path(project).resolve().parent / ws)
    for root in roots:
        for candidate in (root / "packages" / package, root / package):
            if (candidate / "descriptor.json").is_file():
                return str(candidate)
    return package


def _site(env: str):
    """The site of every `env` tool: a clio environment name, or a project.json path (its `environment`)."""
    from creatio_schemas.environment import open_environment
    env = env.strip()
    if not env:
        raise ValueError("env must be a clio environment name or a project.json path")
    project = env if env.endswith(".json") else None
    return open_environment(None if project else env, project)


@mcp.tool()
def env_sql(env: str, sql: str, limit: int = DEFAULT_LIMIT, out: str = "", write: bool = False, detail: bool = False) -> str:
    """SQL query: run - execute statements and return rows.
    Run SQL on a Creatio environment through clio and return the rows as JSON (one object per row). Several
    statements (`;` at a line end) run one by one and each answers under `-- statement k` with its own rows, or
    `affected: N` when it has none. A statement that is not select / with / show / explain is refused unless
    `write=true`; with it the answer ends with `affected: N`. `out=<file.csv>` writes every row of the last statement
    that returned rows (UTF-8 with BOM, `;`) and answers `N rows -> file` and the first five. Table and column names:
    `describe_table` first, not a guess. A GUID column `<X>Id` is answered as `<X>: <Name>` when table `<X>` can be read
    (`CreatedBy`, `ModifiedBy`, `Owner` read `Contact`), else it stays; `detail=true` keeps every GUID. An `[ERR]` from the database
    comes back as `error: ...` and a last line `try: ...`. `env`: a clio name or a project.json path."""
    import csv
    import json
    import re
    from creatio_schemas.describe import cut
    from creatio_schemas.environment import split_statements
    statements = split_statements(sql)
    bare = [re.sub(r"--[^\n]*|/\*.*?\*/", " ", st, flags=re.S).strip().lower() for st in statements]
    if not write and any(not re.match(r"(select|with|show|explain)\b", b) for b in bare):
        return "error: a writing statement needs write=true\n" + f"try: {_call('env_sql', 'env, sql, write=true')}"
    answers, last_rows, affected = [], [], 0
    try:
        db = _site(env)
        for k, st in enumerate(statements, 1):
            counts = []
            rows = db.sql(st, counts=counts)
            if rows:
                last_rows = rows
            elif counts and isinstance(counts[0], int):
                affected += counts[0]
            answers.append((k, rows, counts[0] if counts else None))
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}\n" + "try: " + _call("env_sql", 'env, "select ... limit 20"')
    lines = []
    all_rows = []
    for k, rows, n in answers:
        shown_rows = rows if detail or (out and rows is last_rows) else _name_ids(db, rows)  # the CSV keeps the GUIDs
        body = [json.dumps(r, ensure_ascii=False, default=str) for r in shown_rows]
        all_rows.extend(body)
        if out and rows is last_rows:
            columns = list(dict.fromkeys(c for r in rows for c in r))
            path = Path(out)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh, delimiter=";", lineterminator="\n")
                w.writerow(columns)
                w.writerows([("" if r.get(c) is None else r.get(c)) for c in columns] for r in rows)
            body = [f"{len(rows)} rows -> {path}"] + body[:5]
        shown = cut(body, limit, "rows") if not (out and rows is last_rows) else body
        if len(answers) > 1:
            lines.append(f"-- statement {k}")
        lines += shown or [f"affected: {n}" if isinstance(n, int) else "(no rows)"]
    if write and affected:
        lines.append(f"affected: {affected}")
    preview = "\n".join(lines) or "(no rows)"
    return _with_details("\n".join(all_rows), ENV_SQL_CAP, "env_sql", preview=preview)


@mcp.tool()
def describe_table(env: str, table: str) -> str:
    """Column metadata: describe - inspect a database table on a site.
    The real shape of a database table on a site, so no column name is guessed: one line per column
    (`name type[(length)] [null]`), then `primary key: ...` and `foreign key: <column> -> <table>.<column>`.
    Creatio table names are the object names (`UsrOrder`); a column of a lookup is `<Column>Id`. Read-only. `env`: a clio name or a project.json path."""
    import re
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table or ""):
        return "error: give a table name (letters, digits, underscore)"
    from creatio_schemas.integrity import table_lines
    try:
        db = _site(env)
        lines = table_lines(db, table)
        if not lines:
            return f"no table {table} on the site (information_schema.columns is empty)"
        keys = db.sql('select kcu.column_name::text as "column", tc.constraint_type::text as "kind", ccu.table_name::text as "target", '
                      'ccu.column_name::text as "target_column" from information_schema.table_constraints tc '
                      'join information_schema.key_column_usage kcu on kcu.constraint_name = tc.constraint_name and kcu.table_schema = tc.table_schema '
                      'left join information_schema.constraint_column_usage ccu on ccu.constraint_name = tc.constraint_name and ccu.table_schema = tc.table_schema '
                      f"where tc.table_schema = current_schema() and tc.table_name = '{table}' and tc.constraint_type in ('PRIMARY KEY', 'FOREIGN KEY') order by 1")
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    out = [l.split(" ", 3)[3] for l in lines]  # `table T column <name> <type>...` -> `<name> <type>...`
    pk = [k["column"] for k in keys if k["kind"] == "PRIMARY KEY"]
    if pk:
        out.append("primary key: " + ", ".join(pk))
    out += [f"foreign key: {k['column']} -> {k['target']}.{k['target_column']}" for k in keys if k["kind"] == "FOREIGN KEY"]
    return "\n".join(out)


@mcp.tool()
def env_call(env: str, method: str, path: str, body: str = "") -> str:
    """Site service: call - send an authenticated HTTP request to an endpoint.
    Call a site path with login and CSRF: `rest/<Svc>/<Method>`, `ServiceModel/<Svc>.svc/<Method>`,
    `odata/<Entity>`, `ServiceModel/ProcessEngineService.svc/RunProcess`. `method` GET/POST/PATCH/DELETE, `body` a JSON
    text. Returns `status: N` and the JSON answer (a JSON string inside an XML answer is unwrapped), or
    `error: <status>: <reason>` with the reason taken from the WCF fault page. Writes whatever the call writes. `env`: a clio name or a project.json path."""
    import http.client
    import json
    try:
        r = _site(env).request(method.upper(), path.lstrip("/"), json.loads(body) if body.strip() else None)
    except (OSError, KeyError, ValueError, RuntimeError, http.client.HTTPException) as e:
        return f"error: {e.args[0] if e.args else e}"
    if not r.ok:
        return f"error: {r.error}"
    answer = r.json()
    return f"status: {r.status}\n" + (json.dumps(answer, ensure_ascii=False, indent=2) if answer is not None else r.text.strip())


@mcp.tool()
def env_odata(env: str, entity: str, select: str = "", filter: str = "", top: int = 20) -> str:
    """OData records: read - select, filter, and limit rows.
    Read records of an object through OData 4: `select` comma-separated columns (a lookup is `<Column>Id`),
    `filter` an OData expression (`Name eq 'x'`; a lookup is compared as `UsrContact eq <guid>` and sent as the path
    `UsrContact/Id eq <guid>`, the form the platform wants in a filter), at most `top` rows, as JSON - one object per line. `env`: a clio name or a project.json path."""
    import json
    try:
        rows = _site(env).odata(entity, [c.strip() for c in select.split(",") if c.strip()] or None, filter or None, top)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) or "(no rows)"


ENV_SQL_CAP = 8000
DETAILS_CAP = 6000
CAPS = {"get_recipe": 12000, "search_recipes": 4000, "get_code_style": 8000, "env_sql": ENV_SQL_CAP, "describe_brief": 8000,  # characters (S54-T03, T10); a longer answer is cut with a `details:` file
        **dict.fromkeys(("process_runs", "process_error", "verify_pushed", "schema_layers", "cases_from_package", "sample_records", "lookup_values",
                         "find_record", "record_context", "record_history", "role_members", "user_roles", "role_diff"), DETAILS_CAP)}

_GUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_NAMED_ID = re.compile(rf"(?<=\S) \({_GUID}\)")  # `Name (guid)`
_RECORD_HEAD = re.compile(rf"^(\S+) ({_GUID})$")  # `UsrOrder <guid>`
_MORE = re.compile(r"^  \.\.\. (\d+) more(?:; next: offset=(\d+))?")
_NOT_NAMED = {"CreatedBy": "Contact", "ModifiedBy": "Contact", "Owner": "Contact"}  # `<X>Id` columns whose table is not `<X>`


def _name_ids(db, rows: list[dict]) -> list[dict]:
    """Contract rule 1 for `env_sql`: a `<X>Id` GUID reads as `<X>: <Name>` when table `<X>` has that row; any other stays as it is."""
    table = lambda column: _NOT_NAMED.get(column[:-2], column[:-2])
    wanted: dict[str, set[str]] = {}
    for row in rows:
        for column, value in row.items():
            if column.endswith("Id") and column != "Id" and isinstance(value, str) and re.fullmatch(_GUID, value) and re.fullmatch(r"[A-Za-z_]\w*", table(column)):
                wanted.setdefault(table(column), set()).add(value)
    names: dict[str, dict[str, str]] = {}
    for name, ids in wanted.items():
        listed = ", ".join(f"'{i}'" for i in sorted(ids)[:200])  # shortcut: 200 ids per table, the rest stay GUIDs; upgrade when a page needs more
        try:
            names[name] = {str(r["Id"]).lower(): r["Name"] for r in db.sql(f'select "Id", "Name" from "{name}" where "Id" in ({listed})') if r.get("Name")}
        except (OSError, KeyError, ValueError, RuntimeError):
            pass  # no such table, or no Name column: the GUIDs stay
    out = []
    for row in rows:
        new = {}
        for column, value in row.items():
            name = names.get(table(column), {}).get(str(value).lower()) if column.endswith("Id") and column != "Id" else None
            new[column[:-2] if name and column[:-2] not in row else column] = name or value
        out.append(new)
    return out


def _ids_last(text: str) -> str:
    """Contract rule 1 for record blocks: `Name (guid)` reads `Name`; a record's `Id` is printed once, as the last line of its block."""
    out, head, body = [], None, []

    def close():
        if head:
            out.extend([head[0], *[l for l in body if not l.startswith("  Id = ")], f"  Id = {head[1]}"])

    for line in _NAMED_ID.sub("", text).split("\n"):
        match = _RECORD_HEAD.match(line)
        if match or not (head and line.startswith("  ") and not line.startswith("  ...")):
            close()
            head, body = match.groups() if match else None, []
            if not match:
                out.append(line)
        else:
            body.append(line)
    close()
    return "\n".join(out)


def _tail(text: str, tool: str, args: str) -> str:
    """Contract rule 2: a `  ... N more` tail reads `showing K of M; next: <the call that continues>`."""
    head, _, last = text.rpartition("\n")
    match = _MORE.match(last)
    if not match:
        return text
    shown = int(match[2]) if match[2] else len(head.split("\n"))
    more = f"offset={shown}" if match[2] else "limit=0"
    return f"{head}\nshowing {shown} of {shown + int(match[1])}; next: {_call(tool, f'{args}, {more}')}"


def _with_details(text: str, cap: int, name: str, *, preview: str | None = None) -> str:
    """Return a line-bounded preview and save an oversize result as JSONL."""
    inline = text if preview is None else preview
    if len(inline) <= cap and (preview is None or len(text) <= cap):
        return inline

    folder = Path(tempfile.gettempdir()) / "creatio-kb"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = strftime("%Y%m%d-%H%M%S")
    sequence = 1
    sql = name == "env_sql"
    lines = text.split("\n") if text else []
    while True:
        path = folder / f"{name}-{stamp}-{sequence}.jsonl"
        try:
            file = path.open("x", encoding="utf-8", newline="\n")
        except FileExistsError:
            sequence += 1
            continue
        with file:
            for line in lines:
                file.write((line if sql else json.dumps(line, ensure_ascii=False)) + "\n")
        break

    details = f"details: {path}"
    if sql:
        details += " (jsonl, one row per line; Read it with limit=)"
    shown = []
    size = rows = 0
    tail = f"showing 0 of {len(lines)} rows; {details}" if sql else details
    for line in inline.split("\n"):
        if sql and line.startswith("  ... "):
            continue
        next_rows = rows + (sql and line.startswith("{"))
        next_tail = f"showing {next_rows} of {len(lines)} rows; {details}" if sql else details
        if size + len(line) + 1 + len(next_tail) > cap:
            break
        shown.append(line)
        size += len(line) + 1
        rows, tail = next_rows, next_tail
    return "\n".join([*shown, tail])


def _answer(env: str, work, limit: int = DEFAULT_LIMIT, *, details: str = "", detail: bool = False, args: str = "") -> str:
    """`work(Environment)` -> text, cut to the tool's `CAPS` size (`detail` lifts it) and to `limit` lines (the tail names the call `tool(args, ...)`
    that continues); a failure is `error: ...`."""
    from creatio_schemas.describe import cut
    _tools_path()
    try:
        text = work(_site(env))
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    if details and not detail:
        text_with_details = _with_details(text, CAPS.get(details, DETAILS_CAP), details)
        if text_with_details != text:
            return text_with_details
    shown = "\n".join(cut(text.splitlines(), limit, "lines")) or "(nothing)"
    return _tail(shown, details, args) if args else shown


@mcp.tool()
def run_process(env: str, process: str, params: str = "", results: str = "") -> str:
    """Process execution: run - start a business process and read its results.
    Start a business process on a clio environment (ProcessEngineService.svc/RunProcess) and read its run back in one
    answer: `ok` or `FAILED <reason>` with the process id, each result parameter, then the run's `SysProcessLog` row -
    status, start, end and the first line of the error (`process_error` gives the whole error and the element it stopped
    on). `params` is a JSON object (`{"OrderId": "<guid>", "Quantity": 3}`), `results` a comma list of result parameter
    names. Ends with `exit code 1` when the engine refused it or the run is not completed (failed, or still waiting).
    A process whose only start is a timer is refused (`only contains automatic start events`) with the line `the process starts
    by timer: process_timers / fire_timer move its next fire to now + N s`. The second line is the start's `mutation` line (succeeded, failed -
effect unknown, not_started, or unknown: a lost answer is decided by the run's `SysProcessLog` row, never by a second start). Runs the process: whatever it writes is written. `env`: a clio name or a project.json path."""
    import json
    from creatio_schemas.runs import render_log
    try:
        values = json.loads(params) if params.strip() else {}
        if not isinstance(values, dict):
            raise ValueError("params must be a JSON object")
    except ValueError as e:
        return f"error: params: {e.args[0] if e.args else e}"
    names = [r.strip() for r in results.split(",") if r.strip()]

    def work(e):
        from creatio_schemas.transport import open_transport
        run = open_transport(None, "direct", environment=e).run_process(process.strip(), values, names)
        lines = [f"{process}: ok  processId {run['processId'] or '-'}" if run["success"] else f"{process}: FAILED {run['error']}",
                 run["mutation"].line]
        lines += [f"  {n} = {json.dumps(run['results'].get(n), ensure_ascii=False)}" for n in names]
        log = None
        if run["processId"]:
            try:
                log = e.process_log(run["processId"])
                lines.append(render_log(log, run["processId"]))
            except (ValueError, RuntimeError) as err:
                lines.append(f"log: not read - {err.args[0] if err.args else err}")
        return "\n".join(lines + [f"exit code {0 if run['success'] and (log is None or log['state'] == 'completed') else 1}"])

    return _answer(env, work)


@mcp.tool()
def process_runs(env: str, process: str = "", record: str = "", since: str = "", until: str = "", limit: int = 20,
                 window: int = 30, time_zone: str = "", noise: str = "", steps: bool = False, element: str = "", status: str = "",
                 detail: bool = False) -> str:
    """Process runs: list - inspect execution status by process or record.
    What ran when this record changed (`record=UsrOrder:<id>`), or the runs of one process: the business-process runs of `SysProcessLog`, each with its start (UTC and `time_zone`), process, status,
    log id, owner and the first line of its error; the state in brackets is completed, running, failed or cancelled. `process` (name or UId - every copy of that schema) gives its newest
    `limit` runs; `record` (`<Entity>:<Id>`) gives every run that started within `window` seconds of a change of that
    record or of a row pointing at it (its details), oldest first - "what ran when the manager pressed the button".
    `since` / `until` (`YYYY-MM-DDTHH:MM`, UTC unless a zone is written) bound the start. `noise` (comma list of names or
    prefixes, as `project.json` `environment.noiseProcesses`) hides those processes with a line saying how many. `steps` prints
    under each run the elements it went through (`SysProcessElementLog`: caption, status, start .. end in UTC). A process with no run
    on a site whose `SysProcessLog` is empty answers `process logging is off`. `element` (its caption, or its element UId) with
    `status=running` instead counts the tasks of that element still open (`SysProcessElementLog`, no end date): the count, then one
    line per task - start, run id, the record the run waits on, the owner. A stuck one is cancelled by its run id with
    `env/proc-runs.py cancel` (dev sites only). The answer names the process and the user, the run id once; `detail=true` lifts the
    6000-character cap. Read-only. `env`: a clio name or a project.json path."""
    from creatio_schemas.runs import process_runs as _runs, render_runs
    return _answer(env, lambda e: render_runs(_runs(e, process.strip() or None, record.strip() or None, since.strip() or None,
                                                    until.strip() or None, max(1, min(limit, 200)), max(0, window),
                                                    [n.strip() for n in noise.split(",") if n.strip()], time_zone or None, steps,
                                                    element.strip() or None, status.strip() or None)), details="process_runs", detail=detail, limit=0)


@mcp.tool()
def process_timers(env: str, process: str, record: str = "", window: int = 30, time_zone: str = "", workspace: str = "") -> str:
    """Process timers: list - inspect pending fire times.
    The pending timers of a process (every copy of its schema), soonest first: the fire time in UTC and `time_zone`, the
    timer element's caption, its state, and the run and element ids. A timer is a Quartz trigger (`qrtz_triggers`) whose group is
    the id of the run's element in `SysProcessElementLog`; its time is .NET ticks, converted here. A timer-started process with no
    run is listed too: its CRON start trigger (group = the schema UId) as `(start timer)` with its CRON and trigger name, no run.
    `record` (`<Entity>:<Id>`) keeps the run timers of the runs that started within `window` seconds of a change of that record or
    of a row pointing at it. `workspace` (a packages folder or a package) names a start trigger's element instead of `(start timer)`. Read-only."""
    from creatio_schemas.runs import process_timers as _timers, render_timers
    return _answer(env, lambda e: render_timers(_timers(e, process.strip(), record.strip() or None, max(0, window), time_zone or None, workspace.strip() or None)))


@mcp.tool()
def fire_timer(env: str, process: str, record: str, project: str, timer: str = "", delay: int = 20, time_zone: str = "") -> str:
    """Timer execution: reschedule - bring a pending process timer forward.
    Moves one pending timer of the run around `record` (`<Entity>:<Id>`) to now + `delay` seconds, so the step after it can be
    checked without waiting a day, or, with `record` empty, the CRON start trigger of a timer-started process, so its first run starts
    now: `update qrtz_triggers set next_fire_time = <ticks> where trigger_name = ... and job_group = <element id>` (`trigger_group =
    <schema UId>` for a start trigger), then the row read back (`read back: due ... (<state>)`).
    WRITES to the site, and is refused unless `project` (a project.json path) marks the environment `"kind": "dev"` with a `clioName`
    equal to `env`: `refused: <env> is not a dev environment`. `timer` (a part of the element's caption, `start`, or its id) picks one when
    several timers wait. The only tool of this server that changes a site's scheduler."""
    from creatio_schemas.runs import fire_timer as _fire, render_fire

    def work(e):
        try:
            return render_fire(_fire(e, process.strip(), record.strip(), project.strip() or None, env, timer.strip(), max(0, delay), time_zone or None))
        except PermissionError as refusal:  # an OSError: _answer would print it as "error: ..."
            return str(refusal.args[0])

    return _answer(env, work)


@mcp.tool()
def process_error(env: str, log_id: str, time_zone: str = "", detail: bool = False) -> str:
    """Process error: read - retrieve a failed run's message chain.
    One run's error in full (`SysProcessLog.ErrorDescription` without the platform's stack frames, the message chain
    kept) and the element it stopped on (`SysProcessElementLog`: caption, status, start). `log_id` is the id
    `process_runs` or `run_process` printed. `detail=true` lifts the 6000-character cap. Read-only."""
    from creatio_schemas.runs import process_error as _error, render_error
    return _answer(env, lambda e: render_error(_error(e, log_id.strip(), time_zone or None)), details="process_error", detail=detail, limit=0)


@mcp.tool()
def find_record(env: str, id: str, objects: str = "", everywhere: bool = False, time_zone: str = "", detail: bool = False) -> str:
    """Record ID: find - identify the table holding a row.
    Which table holds this Id? Scans the base tables that have a uuid `Id` (`objects`, comma-separated names, first;
    the workspace's objects are the usual hint) in unions of 50 and stops at the first batch that holds it unless
    `everywhere`. Answers the table, the record's caption (Name, Caption, Title...), and the dates and authors of its
    creation and last change in UTC and `time_zone` (`+03:00` or an IANA name). `detail=true` lifts the 6000-character cap. Read-only."""
    from creatio_schemas.records import find_record as _find, render_hits
    return _answer(env, lambda e: render_hits(_find(e, id, [o.strip() for o in objects.split(",") if o.strip()], everywhere, time_zone or None)),
                   details="find_record", detail=detail, limit=0)


@mcp.tool()
def record_context(env: str, entity: str, id: str, columns: str = "", depth: int = 1, time_zone: str = "", limit: int = DEFAULT_LIMIT,
                   detail: bool = False) -> str:
    """Record context: read - show column values and lookup names.
    One record as the database holds it: its columns with every lookup named (`Name` of the referenced row, found
    through the foreign keys), then the tables that have a row pointing at it with the count and the first 20 rows.
    `columns` is a comma list with `*` wildcards (default: every column with a value); `depth` 0 the record only,
    1 + the rows pointing at it, 2 + their lookups named. A lookup reads as its Name and the record's `Id` is the last line of the
    record; `detail=true` prints every GUID where the library puts it. Read-only."""
    from creatio_schemas.records import record_context as _context, render_context
    shape = (lambda text: text) if detail else _ids_last
    return _answer(env, lambda e: shape(render_context(_context(e, entity, id, columns, max(0, min(depth, 2)), time_zone or None))), limit,
                   details="record_context", detail=detail, args="env, entity, id")


@mcp.tool()
def record_history(env: str, record: str, column: str = "", clusters: int = 0, time_zone: str = "", limit: int = DEFAULT_LIMIT,
                   detail: bool = False) -> str:
    """Record history: read - show changes, timestamps, and users.
    The change log of one record (`record=UsrOrder:<id>`) from the object's `Sys<Entity>Log`: per change when, who and per
    column `was -> became` (an insert lists the columns that have a value; a lookup is logged by its text). `column` keeps the
    changes of one column. `clusters` (milliseconds) adds, for each change, the other records of the entity the same user changed
    within that many milliseconds - "closing one order closed the user's other orders in the same millisecond". An object with no
    log table answers `change tracking is off for <Entity>`. `detail=true` prints every GUID and lifts the 6000-character cap. Read-only."""
    from creatio_schemas.records import record_history as _history, render_history

    def work(e):
        answer = _history(e, record.strip(), column.strip(), max(0, clusters), time_zone or None)
        answer["column"] = column.strip()
        text = render_history(answer)
        return text if detail else _NAMED_ID.sub("", text)

    return _answer(env, work, limit, details="record_history", detail=detail, args="env, record")


@mcp.tool()
def column_transitions(env: str, column: str, from_: str = "", to: str = "", since: str = "", out: str = "", time_zone: str = "",
                       limit: int = DEFAULT_LIMIT) -> str:
    """Column transitions: trace - list value changes across records.
    Every change of one column over all records of an object, from its change log: `column=UsrOrder.UsrStatus`, each line the time,
    the record, `from -> to` and who. `from_` / `to` (case-blind) keep matching transitions, `since` (`YYYY-MM-DD` or `YYYY-MM-DDTHH:MM`, UTC)
    the later ones. `out` writes every transition to a CSV (UTF-8 with a BOM, `;`) and the answer names the file. An insert is a transition
    from empty; a lookup reads as the log has it (its text). Reads at most 50000 log rows. Read-only."""
    from creatio_schemas.records import column_transitions as _transitions, render_transitions, transitions_csv

    def work(e):
        answer = _transitions(e, column.strip(), from_ if from_ != "" else None, to if to != "" else None, since.strip() or None, time_zone or None)
        text = render_transitions(answer, limit or len(answer["rows"]) or 1)
        return text + (f"\n{len(answer['rows'])} rows -> {transitions_csv(answer, out)}" if out.strip() else "")

    return _answer(env, work, 0)


@mcp.tool()
def lookup_values(env: str, lookup: str, limit: int = DEFAULT_LIMIT, offset: int = 0, detail: bool = False) -> str:
    """Lookup values: list - read rows and captions from a site.
    What a lookup holds on the site, instead of a `select` on a guessed table: `<lookup>: N rows`, then one line per row
    `Name  [Code]  [Description cut to 60]  Id <guid>` ordered by Name (`detail=true`: the Id first, as the library prints it), a page of `limit`
    (0 = all) from `offset` with a `showing N of M; next: ...` tail. A missing table says so (and names `Usr<lookup>` when that one exists). Read-only. `env`: a clio name or a project.json path."""
    from creatio_schemas.testdata import lookup_values as _values
    def work(e):
        text = _values(e, lookup.strip(), max(limit, 0), max(offset, 0))
        return text if detail else re.sub(rf"^({_GUID})  (.+)$", r"\2  Id \1", text, flags=re.M)

    return _answer(env, work, 0, details="lookup_values", detail=detail, args="env, lookup")


@mcp.tool()
def sample_records(env: str, entity: str, filter: str = "", n: int = 3, columns: str = "", limit: int = DEFAULT_LIMIT, detail: bool = False) -> str:
    """Record samples: read - show a filtered sample of object rows.
    `n` records of an object (at most 50; the newest by CreatedOn when `filter` is empty), one block each:
    `Column (type) = value`, every lookup as the referenced row's Name (`<id> (no row)` when the row is gone) and the record's `Id` once, as the
    last line of the block; `detail=true` prints every GUID where the library puts it.
    `filter` is a SQL `where` fragment (`"UsrAmount" > 10`) - one fragment, no `;`, no writing word. The system columns
    (CreatedOn, ModifiedBy, ProcessListeners...) show only when `columns` names them. Read the values; never copy them
    into a case - `make_fixture` makes the case's record. Read-only. `env`: a clio name or a project.json path."""
    from creatio_schemas.testdata import sample_records as _sample
    shape = (lambda text: text) if detail else _ids_last
    return _answer(env, lambda e: shape(_sample(e, entity.strip(), filter, n, columns)), limit, details="sample_records", detail=detail, args="env, entity")


@mcp.tool()
def make_fixture(env: str, entity: str, alias: str = "A", columns: str = "", workspace: str = "", from_record: bool = False) -> str:
    """Record fixture: generate - produce a synthetic insert block for a backend case.
    A synthetic record of the object's shape as a DSL block for a backend case (`insert <Entity> as <alias> set ...`):
    the required columns (NOT NULL without a default, and with `workspace` - the clio workspace or package path, `package.workspace` of project.json - the ones the object's metadata marks required; name the others in `columns`), text `<Column> <alias>`, numbers 1,
    dates today, booleans false; a lookup takes its first row by Name (the Id, its Name in a `#` line above); a reference
    to another object gets its own `insert` above, bound as `$<Column>`, one level deep (deeper: a `# set by hand` line);
    then the `delete` lines for the case's end, newest first. Ends with `columns: K required (workspace|database), L lookups resolved, M references
    inserted`; a lookup with no rows is a `no rows - insert one first` line. A column the site requires beyond that (an insert failing with
    "<column> field must be filled in") goes into `columns`. Writes nothing: paste the inserts at the top of the case, the deletes at its end. With `from_record=True`, mask the latest OData record for the insert. Read-only. `env`: a clio name or a project.json path."""
    if from_record:
        from env.live_record import record_fixture
        return _answer(env, lambda e: record_fixture(e, entity.strip(), alias.strip() or "A"), 0)
    from creatio_schemas.testdata import make_fixture as _fixture
    return _answer(env, lambda e: _fixture(e, entity.strip(), alias.strip() or "A", columns, workspace.strip() or None), 0)


@mcp.tool()
def shell_source(env: str, pattern: str, context: int = 2, limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Site client source: search - find platform symbols and surrounding code.
    How the platform's CLIENT side does something on this exact site version - a stock component's preprocessor, a request
    handler, how a crt.* control loads its list: a regex over the Freedom UI shell's code (its bundles and webpack chunks).
    The first call for a site version downloads them once into ~/.creatio-kit/shell/<host>/<hash>/ (says `downloaded N files
    (M MB)`); then `<file>:<line>: <text>` per hit, the minified line cut to 200 characters around the match, `context` lines
    around. Read-only GETs; the code is never executed. What it shows is an observation of the platform's code, not a
    proven behaviour: a probe or a case proves it. C# is `find_api`."""
    _tools_path()
    from creatio_schemas.environment import Environment  # noqa: F401  (the server's own login through _site)
    from creatio_schemas.shell import shell_source as _shell
    try:
        return _shell(_site(env), pattern, context, limit, offset)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {type(e).__name__}: {e.args[0] if e.args else e}"


@mcp.tool()
def env_diff(env: str = "", save: str = "", before: str = "", after: str = "", other: str = "", limit: int = DEFAULT_LIMIT) -> str:
    """Site state: save - capture a manifest; compare - show changes between manifests.
    What changed on a site between two moments, from clio's manifest. `save=<file.yaml>` with `env` runs `clio save-state`
    (features, settings, web services, packages with their schemas' hashes) and answers the file and the item count per
    section - save one before a push and one after. `before` + `after` (two such files) answers the differences grouped by
    section, one line per change (`+ item`, `- item`, `~ item key: was -> now`), or `no differences`. `other` with `env`
    runs `clio show-diff --source <env> --target <other>` (two environments now; clio compares environments, not files).
    Read-only: `apply-manifest` is not wrapped."""
    from creatio_schemas.describe import cut
    _tools_path()
    from creatio_schemas import manifest
    try:
        if save.strip():
            if not env.strip():
                return "error: save needs env"
            return manifest.save_state(env.strip(), save.strip())
        if before.strip() and after.strip():
            lines = manifest.manifest_diff(before.strip(), after.strip())
        elif other.strip() and env.strip():
            lines = manifest.show_diff(env.strip(), other.strip())
        else:
            return "error: give env and save, or before and after, or env and other"
    except (OSError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    return "\n".join(cut(lines, limit, "lines")) or "no differences"


@mcp.tool()
def set_feature(env: str, feature: str, state: str, project: str) -> str:
    """Feature toggle: set - switch a feature on or off for all users.
    Switch a feature for all users on a dev site: `clio set-feature <feature> 1|0` (`state` on / off). WRITES, and is refused
    (`refused: <env> is not a dev environment`) unless `project` (a project.json path) marks the environment `"kind": "dev"`
    with a `clioName` equal to `env` - the guard of `fire_timer`. A platform refusal comes back as `error: ...`."""
    _tools_path()
    from creatio_schemas import manifest
    try:
        return manifest.set_feature(env.strip(), feature.strip(), state, project.strip() or None)
    except PermissionError as refusal:
        return str(refusal.args[0])
    except (OSError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"


@mcp.tool()
def role_members(env: str, role: str, units: bool = False, detail: bool = False) -> str:
    """Role membership: list - show direct and inherited users.
    The users a role reaches through `SysAdminUnitInRole` - the closure, nested roles and the org structure included,
    not only the direct members `SysUserInRole` lists - each with the unit the membership came through. `units` adds
    organization units and roles. Names only; `detail=true` adds the line `ids: <role>=<Id>`. Read-only."""
    from creatio_schemas.access import _unit, render_members, role_members as _members
    return _answer(env, lambda e: render_members(_members(e, role, units)) + (f"\nids: {role}={_unit(e, role)['Id']}" if detail else ""),
                   details="role_members", detail=detail, limit=0)


@mcp.tool()
def user_roles(env: str, user: str, detail: bool = False) -> str:
    """User roles: list - show direct and inherited memberships.
    The roles of a user (login or contact name) through `SysAdminUnitInRole`, each direct or through another unit. Names only; `detail=true` adds the line `ids: <user>=<Id>`. Read-only."""
    from creatio_schemas.access import find_user, render_roles, user_roles as _roles
    return _answer(env, lambda e: render_roles(_roles(e, user)) + (f"\nids: {user}={find_user(e, user)['Id']}" if detail else ""),
                   details="user_roles", detail=detail, limit=0)


@mcp.tool()
def role_diff(env: str, role: str, users: str, detail: bool = False) -> str:
    """Role membership: compare - show which users are in or out.
    Which of these users (comma-separated logins or contact names) are not in the role: `in <role>: ...` and
    `not in <role>: ...`, then `exit code 1` when anyone is missing. Names only; `detail=true` adds the line `ids: <name>=<Id>, ...` of the role and the users. Read-only."""
    from creatio_schemas.access import _unit, find_user, role_diff as _diff
    missing = []

    def work(e):
        result = _diff(e, [u.strip() for u in users.split(",") if u.strip()], role)
        missing.extend(result["missing"])
        text = f"in {role}: {', '.join(result['present']) or '-'}\nnot in {role}: {', '.join(result['missing']) or '-'}"
        if detail:
            names = [(role, _unit(e, role))] + [(u, find_user(e, u)) for u in (u.strip() for u in users.split(",")) if u]
            text += "\nids: " + ", ".join(n + "=" + str(r["Id"]) for n, r in names)
        return text

    text = _answer(env, work, details="role_diff", detail=detail, limit=0)
    return text if text.startswith("error:") else text + f"\nexit code {1 if missing else 0}"


@mcp.tool()
def sys_setting(code: str, envs: str, workspace: str = "", time_zone: str = "") -> str:
    """Site setting: compare - read a setting's values across environments.
    A system setting's value on each clio environment of the comma list `envs` - per value row who it is for, the value
    (a lookup by name), the date and the author - and, with `workspace` (a folder with `packages/`), every data binding of
    the workspace that sets it and the value a push would write. Read-only."""
    from creatio_schemas.access import render_setting, sys_setting as _setting
    from creatio_schemas.environment import Environment
    _tools_path()
    try:
        answer = _setting(code, {n.strip(): Environment.from_clio(n.strip()) for n in envs.split(",") if n.strip()}, workspace or None, time_zone or None)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    return render_setting(answer)


@mcp.tool()
def schema_diff(package: str, schemas: str = "", against: str = "", limit: int = DEFAULT_LIMIT) -> str:
    """Schema diff: compare - show changes against a package or revision.
    What did my edit change, in schema terms, before a push or a commit: the working copy against git HEAD
    (default), another revision, or a folder holding the package (a pulled copy of the
    environment). Per item the lines the describe layer prints: `+` added (a column, an
    element, a rule), `-` removed, `~ key old -> new` changed; `+ Name kind (new)` /
    `- Name kind (removed)` for whole items. `schemas` limits it to a space-separated
    list of items. against="env:<clio env>": the site's copy of the named `schemas` (what a designer edit changed; read-only). The tester's reading of what the author changed; never a JSON hunk. `limit` cuts the lines (0 = all).
    """
    _tools_path()
    from creatio_schemas.describe import cut
    from creatio_schemas.describe.diff import schema_diff as _sd
    try:
        lines = _sd(package, schemas.split() or None, against or None).splitlines()
        return "\n".join(cut(lines[:-1], limit, "lines") + lines[-1:])  # the last line is the count
    except (OSError, KeyError, ValueError, RuntimeError) as e:  # RuntimeError / OSError: the site path (clio, SQL, the temp copy)
        return f"error: {e.args[0] if e.args else e}"


@mcp.tool()
def review_download(package: str, keep: str = "", limit: int = DEFAULT_LIMIT) -> str:
    """Package download: review - compare pulled files with the committed state.
    A pulled package (a folder that holds it, or its path) sorted against git HEAD before anything is committed:
    files that differ only in line endings or a BOM (nothing changed), the items changed in content (`schema_diff`'s
    lines, renames by UId), dependencies dropped or added (descriptor.json, csproj), resource folders with no schema,
    files git does not track. `keep` (space-separated items) adds the `git checkout HEAD -- <path>` lines that would
    restore every other changed file; this tool only prints them - `describe.py review --keep ... --apply` runs them.
    `limit` cuts the content lines (0 = all)."""
    _tools_path()
    from creatio_schemas.describe.review import render, review
    try:
        return render(review(package, keep.split() if keep.strip() else None), limit)
    except (FileNotFoundError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e}"


@mcp.tool()
def verify_pushed(package: str, env: str, schemas: str = "", bin: str = "", project: str = "", detail: bool = False) -> str:
    """Push verification: compare - check package schemas against the site.
    Is the site running the pushed code (after push_package, before trusting a test): per schema of the package (or
    `schemas`, comma-separated) the site's SysSchema metadata and body (md5) against the working copy - `same`, `same (line
    endings)`, `differs (metadata|body: site <md5> repo <md5>)`, `not on the site`; a script process: `not published: ...` when
    its generated source is missing or older than its schema, `compile error: CS....` when it does not compile (with `bin`, the
    Creatio assemblies, else the `project` json's `paths.platformBin`); a client schema: `not served: ...` when conf/content/<Schema>.js does not hold the new body (the site's
    client cache). Then one line per schema with its layer order on the site (`<Schema>: pkg1 < pkg2 < Custom`, the last wins;
    `layers: not read (<reason>)` when the site does not answer). Names only (no UId); `detail=true` lifts the 6000-character cap. Read-only. Ends with `N same, M not`. `env`: a clio name or a project.json path (a package name then resolves through it)."""
    _tools_path()
    from creatio_schemas.cli import resolve_package
    from creatio_schemas.describe.layers import order_line, schema_layers as _layers
    from creatio_schemas.verify import render, verify
    project = project.strip() or (env.strip() if env.strip().endswith(".json") else "")
    try:
        site = _site(env)
        results = verify(resolve_package(package, Path(project) if project else None), site, [s.strip() for s in schemas.split(",") if s.strip()] or None,
                         Path(bin) if bin else None, project=Path(project) if project else None)
    except (FileNotFoundError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    lines = render(results).splitlines()
    try:
        layers = [order_line(_layers(site, n)) for n, _ in results]
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        layers = [f"layers: not read ({str(e.args[0] if e.args else e).splitlines()[-1]})"]
    text = "\n".join(lines[:-1] + layers + lines[-1:])
    return text if detail else _with_details(text, DETAILS_CAP, "verify_pushed")


@mcp.tool()
def precommit_check(workspace: str, project: str = "") -> str:
    """Workspace precommit: check - flag staged files that should stay out.
    The staged files of a workspace that must not be committed - over 5 MB, an archive (.rar .zip .7z .gz .bak),
    a binary (.dll .exe .pdb) outside Files/Bin of an assembly package, a file outside packages/ and the known roots -
    one line each, then `exit code 1`; `ok` when there is none; outside a git work tree `not a git work tree: nothing checked ...` and `exit code 1`, never `ok`. Also a staged object whose new columns or new schema the last
    `index_workspace(env=)` pass found on the site in another package (reuse it). Lines that do not stop (`no site pass yet`, a
    physical column, a new object with no `SysEntitySchemaOperationRight` binding in its package and no `inherits` in the newest task's plan.md) follow as `note:` lines. Enterprise lint flags esq-in-loop as a problem and esq-without-limit,
    lookup-without-cache and script-task-too-long as notes. mssql-only-sql and sql-backward-compatible are problems
    for PostgreSQL in the optional project.json and notes when the database is unspecified. The layer gate uses
    paths.architecture from project.json or architecture.json in the workspace. Read-only."""
    _tools_path()
    from creatio_schemas.describe.review import NotGitTree, precommit
    try:
        notes: list[str] = []
        problems = precommit(workspace, notes, project)
    except NotGitTree:
        return "not a git work tree: nothing checked (the staged-files rules need git)\nexit code 1"
    except (FileNotFoundError, RuntimeError) as e:
        return f"error: {e}"
    return "\n".join(problems + [f"note: {n}" for n in notes] + ["exit code 1"]) if problems else "\n".join([f"note: {n}" for n in notes] + ["ok"])


def _ci(script: str, argv: list[str]) -> str:
    """Run a ci-cd command line (pipeline.py or clio-ext/clio-ext.py) in-process, its output captured; ends with `exit code N`."""
    import importlib.util
    import io
    from contextlib import redirect_stderr, redirect_stdout
    path = _ROOT.parent / "ci-cd" / script
    if not path.is_file():
        return f"error: {path} not found (the kit's ci-cd folder is not next to the knowledge base)"
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    out = io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(out):
            spec.loader.exec_module(module)
            code = module.main(argv)
    except SystemExit as e:  # sys.exit("message") inside a stage, or argparse
        code = e.code if isinstance(e.code, int) else 1
        if e.code and not isinstance(e.code, int):
            out.write(f"{e.code}\n")
    return out.getvalue().rstrip() + f"\nexit code {code}"


def _names(package: str) -> list[str]:
    return ["--package", package.strip()] if package.strip() else []


@mcp.tool()
def ci_check(packages: str, package: str = "", cyrillic: bool = False, base: str = "", architecture: str = "", json: bool = False) -> str:
    """CI package rules: check - validate package and schema metadata.
    The package rules of the CI pipeline (`ci-cd/pipeline.py check`), the stage that runs before a merge: every schema folder has
    `metadata.json`, `descriptor.json`, `properties.json`; no duplicate schema UId across the packages; no `alert(` or `debugger`
    in a `.js` schema; one `.sql` per `SqlScripts/<Name>/` named after its folder; one `.dll` per `Assemblies/<Name>/`; with
    `cyrillic` also no Cyrillic outside comments; with `base` (a git ref, `origin/main`) also no data binding or SQL script
    changed since that ref whose `descriptor.json` `ModifiedOnUtc` stayed (the site installs them only on a new date). `packages`
    is the folder that holds the package folders, `package` a comma-separated subset. With `architecture` (a config file path),
    also check placement of objects and columns across the packages folder; `json` with `architecture` answers only the architecture
    report as JSON (`{status, configHash, violations, grandfathered, counts, kept}`). One line per problem, `package rules: ok` when
    there is none; ends with `exit code` 0/1. Read-only."""
    if json and architecture.strip():
        _tools_path()
        from creatio_schemas.describe.architecture import arch_check
        return arch_check(packages, architecture.strip(), as_json=True)[0]
    args = ["check", packages] + _names(package)
    if cyrillic:
        args.append("--cyrillic")
    if base.strip():
        args.extend(["--base", base.strip()])
    if architecture.strip():
        args.extend(["--architecture", architecture.strip()])
    return _ci("pipeline.py", args)


@mcp.tool()
def ci_hierarchy(packages: str) -> str:
    """Package dependencies: order - report dependency levels and install order.
    The install order of the packages of a folder and their dependency report (`clio-ext.py hierarchy`): levels from
    `descriptor.json` DependsOn (level 0 depends on nothing inside the folder), per package what it depends on, what lies outside
    the folder and who uses it, then PROBLEMS (a descriptor `Name` that differs from its folder, a `ProjectPath` that does not
    exist). Read it before a deploy of several packages or a dependency change. Read-only (the files go to a temp folder)."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.txt"
        text = _ci("clio-ext/clio-ext.py", ["hierarchy", "-p", packages, "--out", str(Path(tmp) / "order.txt"), "--report", str(report)])
        if report.is_file():
            return report.read_text(encoding="utf-8").rstrip() + "\n" + text.splitlines()[-1]
    return text


@mcp.tool()
def ci_lint(packages: str, locale: str = "uk-UA", package: str = "") -> str:
    """CI content: lint - check resources and package content.
    The two content checks of clio-ext on a packages folder: schemas without `resource.<locale>.xml` (`find-missing-loc`) and
    Read Data elements of business processes that read every column of their object (`validate-processes`, `package` limits it
    to one package). Each part ends with its own `exit code`; both 0 when the folder is clean. Read-only."""
    loc = _ci("clio-ext/clio-ext.py", ["find-missing-loc", "-p", packages, "-l", locale])
    processes = _ci("clio-ext/clio-ext.py", ["validate-processes", "-p", packages] + (["-k", package.strip()] if package.strip() else []))
    return f"--- missing localization ({locale}) ---\n{loc}\n--- process Read Data elements ---\n{processes}"


@mcp.tool()
def ci_build(packages: str, out: str, package: str = "") -> str:
    """CI artifacts: build - compress packages for deployment.
    The build stage of the CI pipeline (`pipeline.py build`): `clio compress` per package into `out`/<Package>.gz and one
    `out`/Pkg.zip, the artifact the deploy takes; the packages in dependency order (or `package`, comma-separated, in that order).
    Needs clio on the PATH. Writes into `out` only; ends with `exit code` 0/1."""
    return _ci("pipeline.py", ["build", packages, "--out", out] + _names(package))


@mcp.tool()
def ci_deploy(packages: str, env: str, package: str = "", restart: bool = True, redis: bool = True, compile_all: bool = False, artifact: str = "") -> str:
    """Deploy packages: install - apply CI artifacts to a site.
    The deploy stage of the CI pipeline (`pipeline.py deploy`) on the clio environment `env`: `IsChanged` cleared in
    `SysSchema`, `SysPackageSchemaData` and `SysPackageSqlScript`, `clio push-pkg` per package in dependency order (or `package`,
    comma-separated, in that order; or, with `artifact`, the `.gz` files of a build or backup artifact - a `Pkg.zip` or its
    folder - in its `order.txt` order, which is also the rollback), `compile-configuration` (`compile_all` for a full rebuild),
    `restart-web-app --wait-ready` unless `restart` is false, `clear-redis-db` unless `redis` is false, `healthcheck`. For ONE package with probes of the changed
    items use `push_package`. WRITES to the site; stops at the first failed command; ends with `exit code` 0/1."""
    flags = (["--no-restart"] if not restart else []) + (["--no-redis"] if not redis else []) + (["--all"] if compile_all else [])
    target = ["--artifact", artifact.strip()] if artifact.strip() else [packages]
    return _ci("pipeline.py", ["deploy", *target, "-e", env] + _names(package) + flags)


@mcp.tool()
def ci_backup(packages: str, env: str, package: str = "", out: str = "Backup") -> str:
    """CI backup: save - pull installed packages before deployment.
    What the site runs now, saved before a deploy (`pipeline.py backup`): `clio pull-pkg` per package of the folder (or
    `package`, comma-separated) into `out/<stamp>/` and `out/Pkg-<stamp>.zip`, the same shape as a build artifact, so the
    rollback is `ci_deploy(artifact=<that zip>)`. A package not on the site is noted and skipped. Writes into `out` only;
    ends with `exit code` 0/1."""
    return _ci("pipeline.py", ["backup", packages, "-e", env, "--out", out] + _names(package))


@mcp.tool()
def ci_verify(packages: str, env: str, package: str = "") -> str:
    """CI verification: compare - check deployed packages against source.
    After a deploy: is the site running the pushed code (`pipeline.py verify`, the kit's `push.py verify` per package of
    the folder): per schema `same` / `differs` / `not on the site`, a script process `not published` / `compile error`, a client
    schema `not served`; exit 1 on any difference. Read-only. For one package with the details use `verify_pushed`."""
    return _ci("pipeline.py", ["verify", packages, "-e", env] + _names(package))


@mcp.tool()
def ci_push_all(packages: str, env: str, package: str = "", retry: bool = False, continue_on_error: bool = False) -> str:
    """CI package push: install - push packages in dependency order.
    Only the push of several packages (`clio-ext.py push-all`), one `clio push-pkg` at a time in dependency order (or `package`,
    comma-separated, in that order) after `IsChanged` is cleared; stops at the first failure, or with `continue_on_error` pushes
    the rest. The failed ones go to `error-pkg.txt` next to the packages folder and `retry` pushes exactly that list again.
    One log line per step in `logs/<date>.log` next to the packages folder. No compile, restart or Redis: `ci_deploy` does the
    whole stage. WRITES to the site; ends with `exit code` 0/1."""
    argv = ["push-all", "-p", packages, "-e", env] + _names(package) + (["--continue-on-error"] if continue_on_error else [])
    if retry:
        argv += ["--list", str(Path(packages).resolve().parent / "error-pkg.txt")]
    return _ci("clio-ext/clio-ext.py", argv)


@mcp.tool()
def who_sets(path: str, target: str, limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Column writers: find - locate assignments to a field or attribute.
    Every place that WRITES a column: `<Entity>.<Column>` or `<Entity>.<Column> = <value>`. Process
    Add/Modify data steps and script tasks, C# (Files/cs and source schemas: SetColumnValue, Update().Set),
    client pages (this.set, $context.<Column> =), SQL scripts. One line per place with kind and
    file:line. Ask it before changing a column's meaning. Read-only.
    """
    _tools_path()
    from creatio_schemas.describe.writes import who_sets as _who
    from creatio_schemas.describe import QueryError
    try:
        return _who(path, target, limit, offset)
    except (FileNotFoundError, KeyError, QueryError) as e:
        return f"error: {e.args[0] if e.args else e}"


@mcp.tool()
def who_reads_message(path: str, sender: str, limit: int = DEFAULT_LIMIT, offset: int = 0) -> str:
    """Page messages: find - locate subscribers to a published message.
    The publishers (`MsgChannelUtilities.PostMessage*` naming the sender) and the subscribers
    (`ServerChannel` handlers with a `Header.Sender` check naming it) of a websocket message sender,
    over C# and client code of a workspace or package. Read-only.
    """
    _tools_path()
    from creatio_schemas.describe.writes import who_reads_message as _who
    from creatio_schemas.describe import QueryError
    try:
        return _who(path, sender, limit, offset)
    except (FileNotFoundError, KeyError, QueryError) as e:
        return f"error: {e.args[0] if e.args else e}"


@mcp.tool()
def page_audit(path: str, page: str, all: bool = False) -> str:
    """Page audit: inspect - report page issues.
    What makes a Freedom UI page slow, one line per finding over a threshold: elements per tab (over
    80), grids with no master filter, attributes through 3+ joins, comboboxes (over 25), page and
    object business rules (over 20, any disabled, duplicated), object columns (over 100), handler
    timers. Last line `<Page>: <n> finding(s)`. `all=true` prints every count. Read-only.
    A workspace root audits the folded page across packages when the layers can be folded.
    """
    _tools_path()
    from creatio_schemas.cli import resolve_package
    from creatio_schemas.describe.page_audit import audit_page
    try:
        return audit_page(resolve_package(path), page, all)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e.args[0] if e.args else e}"


@mcp.tool()
def resolve_uid(path: str, text: str) -> str:
    """Schema UID: resolve - map IDs to names and names to IDs.
    Which lookup value, schema, column or process element is this GUID, and what is the GUID of a
    dotted name: what a UId names in the workspace - a schema, a column (`column UsrOrder.UsrAmount`), a process
    element or parameter - or the UId of a dotted name (`UsrOrder.UsrAmount`,
    `UsrOrder_Process.ReadData.ResultEntity`). Given a text with UIds in it (a meta path from
    SysSchema metadata, a filter, a stack of them), every UId is named and the text comes back with
    the names in place: the reverse of what the designer stores. A UId that is not in the
    workspace (a lookup row, a system record) says so - env_sql finds those.
    """
    _tools_path()
    from creatio_schemas.describe.uids import resolve
    try:
        return resolve(path, text)
    except (FileNotFoundError, KeyError, ValueError) as e:
        return f"error: {e}"


@mcp.tool()
def schema_layers(path_or_env: str, schema: str, rule: str = "", workspace: str = "", detail: bool = False) -> str:
    """Schema layers: list - show replacement chains across packages or on a site.
    `schema` may be a comma list (one block per schema, in that order). Is this page, object or method overridden in another package or in Custom on the site, and why are my changes not
    visible after a push: the copies of a schema on the environment in the order the platform applies them (the last wins):
    package, replacing or not, modified on / by, IsChanged, body size and md5. Run it BEFORE planning a change to a page
    or object that the platform or another package already has, and as the tester's first preflight step: a copy in the
    customisation package is applied after every package you push and silently overrides it - the answer then ends with
    `Custom layer present: <package>`. `path_or_env`: a clio environment name or a project.json path (its
    `environment.customLayer`). `rule`: a business rule UId, its state per layer. `workspace`: finds a schema the site renamed
    by its UId. Packages by name, no UId; `detail=true` lifts the 6000-character cap. Reads the environment (SELECTs), writes nothing."""
    import json
    from creatio_schemas.describe.layers import CUSTOM_LAYER, render, schema_layers as _layers
    project = path_or_env.strip() if path_or_env.strip().endswith(".json") else None
    try:
        env = _site(path_or_env)
        custom = json.loads(Path(project).read_text(encoding="utf-8-sig")).get("environment", {}).get("customLayer") if project else None
        text = "\n".join(render(_layers(env, s, rule or None, custom or CUSTOM_LAYER, workspace or None), env.clio_name or env.url)
                         for s in (x.strip() for x in schema.split(",")) if s) or "error: give a schema"
        return text if detail else _with_details(text, DETAILS_CAP, "schema_layers")
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"


@mcp.tool()
def schema_snapshot(schema: str, env: str = "", workspace: str = "", columns: str = "", out: str = "", limit: int = 0,
                    page_file: str = "") -> str:
    """Schema snapshot: capture - export an effective object or page for comparison.
    An OBJECT (or a PAGE) as text lines, to prove a layer merge changed nothing. `workspace`: the effective schema over
    every layer on disk (`layers: a > b`, `column <Name> <uid> <type> ...`, `index ...`); `env`: what the site holds
    (`table T column <col> <type>`, `rows <n>`, `checksum <col> <md5>` per column ordered by Id, `copy <package>` per
    layer). Take it BEFORE and AFTER, then `snapshot_compare`. `columns`: the columns to checksum (name them on a big
    table). `out`: the file to write (the evidence). A page: its folded elements, handlers, methods and keys, plus one
    `page <code> <type> <label>` line per element with `page_file` (the file creatio-tests `analyse` wrote). Reads with
    SELECTs and files, writes nothing."""
    from creatio_schemas.describe import cut
    from creatio_schemas.integrity import snapshot
    _tools_path()
    try:
        if not workspace and not env and not page_file:
            return "error: give a workspace (disk lines), an env (site lines), or both"
        lines = snapshot(workspace or None, schema, _site(env) if env else None, [c.strip() for c in columns.split(",") if c.strip()] or None,
                         page_file=page_file or None)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    if out:
        Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "\n".join(cut(lines, limit, "lines")) or "(nothing)"


@mcp.tool()
def snapshot_compare(before: str, after: str, ignore_layers: bool = False) -> str:
    """Schema snapshots: compare - report added, removed, and changed lines.
    Two snapshot files (`schema_snapshot` out=...) compared: `+ - ~` lines, or `same` when nothing differs.
    A difference ends with `exit code 1` - after a layer merge it is the bug report. `ignore_layers` leaves out the lines a
    merge changes by design (`layers:`, `siblings`, `copy`, `layer ...`)."""
    from creatio_schemas.integrity import compare
    try:
        diff = compare(Path(before).read_text(encoding="utf-8").splitlines(), Path(after).read_text(encoding="utf-8").splitlines(), ignore_layers)
    except OSError as e:
        return f"error: {e}"
    return "\n".join(diff + ["exit code 1"]) if diff else "same"


@mcp.tool()
def cases_from_package(package: str, out: str = "", env: str = "", user: str = "Supervisor", report: bool = False, project: str = "",
                       detail: bool = False, from_site: bool = False) -> str:
    """Test cases: generate - write baseline cases; report - show schema coverage.
    The baseline test cases of a package, written from its schemas into the project's layout `<out>/<Package>/` (`out` = the tests folder,
    default `<package.workspace>/tests` of `project`): integration/<Object>.act for an own object (insert the required columns, read back,
    update, read back, delete - over OData), integration/<Process>.act + <Process>.json for a process without a user task,
    pages/<Page>.json + e2e/<Page>.act for a Freedom UI form page. One line per file (`wrote`, `same`, `kept` = an edited case is never
    overwritten), `stop <Schema>: ...` for a value or a field the generator will not guess (a lookup without `env`, a required column the
    page does not show) and `not generated: ...`. `report=True` writes nothing and answers the coverage: per schema and `Files/cs` class
    `unit n | integration n | e2e n` (cases counted by their `# schema:` line or file name), `not covered: <Schema> (<kind>)` for every one
    with 0, `covered N of M` - the line the success report must answer for every schema. `env` lets a lookup take the first row of its
    object. With `from_site=True`, use the masked latest record and update each writable workspace-layer column.
    A long answer is cut at 6000 characters with `showing N of M lines; details: <file>`; `detail=true` lifts the cap. Writes files into `out` only."""
    _tools_path()
    from creatio_schemas.cases import cases_from_package as generate, coverage_report, tests_root
    try:
        if not package.strip() or not Path(package).is_dir():
            resolved = _package_path(package, project)
            if not resolved.strip() or not Path(resolved).is_dir():
                return (f"package {package} not found: pass its folder, or project=<project.json> "
                        f"whose workspace holds packages/{package}")
            package = resolved
        root = out or (str(tests_root(project)) if project else "")
        if not root:
            return "error: give out or project"
        lines = coverage_report(package, root) if report else generate(
            package, root, _site(env or project) if env or (from_site and project) else None, user, from_site=from_site)
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        return f"error: {e.args[0] if e.args else e}"
    text = "\n".join(lines) if report else "\n".join(lines) + f"\nexit code {1 if any(l.startswith('stop') for l in lines) else 0}" if lines else "(no schema to write cases for)"
    cut = text if detail else _with_details(text, DETAILS_CAP - 40, "cases_from_package")  # 40: room for the `showing N of M lines; ` the tail gains
    if cut == text:
        return text
    shown, _, tail = cut.rpartition("\n")
    return f"{shown}\nshowing {len(shown.split(chr(10)))} of {text.count(chr(10)) + 1} lines; {tail}"


@mcp.tool()
def tool_stats(days: int = 1) -> str:
    """Test and tool usage: summarize - show call sizes, errors, and gaps.
    What this server returned to the agents over the last `days` days (today included): calls, characters, the average and the
    largest answer per tool, the ten largest answers (tool and argument names, never values) and the share of answers that were cut
    with a `... N more` tail, and ends with the count of gaps recorded by `report_gap` (all of them, not per day). Read it to see
    which tool costs the most context and whether the gaps were recorded at all (zero gaps next to twenty `env_sql` calls is the
    signal), and with `errors: N` - the calls that raised (a parser that choked, a tool bug): each is one line of
    `.stats/errors.jsonl` with the tool, the argument names and the last frames, and the call itself answered
    `error: ...` instead of failing. The first line names the role profile the server runs with (`profile: <role> (<n> of <m> tools)`). The same table is
    `python mcp-server/tool_stats.py [days]`. Off when the server runs with CREATIO_KB_STATS=0. Reads
    `mcp-server/.stats/<date>.jsonl` and `dev/gaps/gaps.jsonl`, writes nothing."""
    profile = f"profile: all ({len(DEFINED)} tools)" if ROLE == "all" else f"profile: {ROLE} ({len(REGISTERED)} of {len(DEFINED)} tools)"
    rows = stats_log.read(days)
    summary = stats_log.summarise(rows, stats_log.read_gaps(), stats_log.read_errors(days))
    counts = ", ".join(f"{tool} {count}" for tool, count in sorted(_FACT_COUNTS.items()))
    facts_line = f"\nfacts appended (session): {counts}" if counts else ""
    return f"{profile}\nrefused: {sum(row.get('refused') is True for row in rows)}{facts_line}\n{summary}"


@mcp.tool()
def report_gap(kind: str, need: str, instead: str, script: str = "", task: str = "", text: str = "") -> str:
    """Recipe and tool gaps: report - record missing or unusable behavior and workarounds.
    You are about to write your own script, type a query no tool covers, look a value up by hand in the designer, or you just worked
    around a tool that answered wrong, cut or in a shape you could not use: record it here first, at that moment, not at the end.
    `kind`: `missing` (no tool does it), `misbehaved` (a tool did, wrongly or unusably: say what it answered and what you expected),
    `by-hand` (you did it outside the tools), `framework` (the test framework's DSL cannot express a step of a case - name the step in
    `need`, and what you did instead, a probe or nothing, in `instead`). `need`: what you needed, as a question. `instead`: what you did. `script`: the path of the
    script or SQL you wrote - the kit keeps a copy under `dev/gaps/scripts/`, so write it anywhere and never delete it. `task`: the task
    folder when there is one. `text`: a one-line query or command typed with no file - with `text` and no `script` the server writes it to
    `dev/gaps/scripts/<date>-<n>.txt` and records that path; a `missing` gap with neither is recorded with a warning. One line per gap; these lines and `tool_stats` are what the retrospective and the feedback round read,
    and a gap that is not recorded does not become a tool. No password in the text. Answer: the log file, the line number, the kept copy."""
    folder = stats_log.gaps_folder()
    typed = None
    try:
        if text.strip() and not script:
            if stats_log._SECRET_RE.search(text):
                raise ValueError("the log is read by other agents: no password, token or key in the text")
            scripts = folder / "scripts"
            scripts.mkdir(parents=True, exist_ok=True)
            today, n = stats_log.date.today().isoformat(), 1
            while (scripts / f"{today}-{n}.txt").exists():
                n += 1
            typed = script = str(scripts / f"{today}-{n}.txt")
            Path(script).write_text(text.strip() + "\n", encoding="utf-8")
        line = stats_log.record_gap(folder, kind, need, instead, script, task)
    except ValueError as exc:
        if typed:
            Path(typed).unlink(missing_ok=True)
        return f"refused: {exc}"
    n = len(stats_log.read_gaps(folder))
    answer = f"recorded: {folder / 'gaps.jsonl'} line {n}" + (f"; script kept as {line['script']}" if line["script"] else "")
    if kind == "missing" and not line["script"]:
        answer += "; no script, no text: the workaround is lost"
    return answer


_TYPE_DEFAULT = {str: "", int: 0, bool: False}


_FAMILY_SEARCH_KEYS = {
    "recipe": "Recipe and fact: search - find recipes; get - read code; api - find symbols; overview - browse; facts - search claims; evidence - read proof.",
    "code_style": "Code style: get - read a guide or section.",
    "describe": "Package and schema: package - list contents; brief - one read before a plan; schema - show structure; item - query details.",
    "find": "Schema and lookup search: schema - find copies; text - search files; caption - resolve labels; uid - resolve IDs; lookups - list; shell - search source.",
    "uses": "Schema and column uses: deps - trace references; sets - find writers; reads - find message subscribers.",
    "diff": "Schema and package diff: schema - show changes; download - review files; snapshot - capture; compare - compare snapshots; env - compare manifests.",
    "merge": "Merge packages and layers: plan - preview impact; layers - collapse layers; package - fold packages; run - rehearse.",
    "records": "Record and lookup collections: sample - inspect rows; lookup - list values; odata - query rows; fixture - generate a test record.",
    "record": "Record and column changes: find - locate ID; context - read values; history - show edits; transitions - trace changes.",
    "process": "Process and timer: run - start; runs - list executions; timers - list pending timers; error - read failure.",
    "roles": "Role and user membership: members - list users; user - list roles; diff - compare users.",
    "ci": "CI packages: check - validate; hierarchy - order; lint - inspect; build - compress; backup - pull; verify - compare; push_all - install.",
}


def _family_tool(name: str, actions: dict[str, str], enforce: bool = False):
    """The dispatcher of one family: `action` first, then the folded tools' parameters (the shared first one under its own name),
    each call forwarded to the member with the parameters it declares; a value left at the dispatcher's default is not forwarded,
    so the member's own default stays in force."""
    import inspect
    import typing
    from typing import Literal
    members = {action: globals()[tool] for action, tool in actions.items()}
    sigs = {action: inspect.signature(fn) for action, fn in members.items()}
    hints = {action: typing.get_type_hints(fn) for action, fn in members.items()}
    firsts = {next(iter(sig.parameters), None) for sig in sigs.values()}
    shared = firsts.pop() if len(firsts) == 1 else None
    order: list[str] = [shared] if shared else []
    for sig in sigs.values():
        order += [p for p in sig.parameters if p not in order]
    params = [inspect.Parameter("action", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Literal[tuple(actions)])]
    defaults: dict[str, object] = {}
    for p in order:
        have = [(a, sigs[a].parameters[p]) for a in actions if p in sigs[a].parameters]
        kind = hints[have[0][0]].get(p, str)
        member_defaults = [q.default for _, q in have if q.default is not inspect.Parameter.empty]
        required = p == shared and len(member_defaults) == 0
        # one default when every member agrees on it, else the type's empty value
        agreed = member_defaults[0] if len(member_defaults) == len(have) and all(d == member_defaults[0] for d in member_defaults) else _TYPE_DEFAULT.get(kind, None)
        defaults[p] = agreed
        params.append(inspect.Parameter(p, inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=kind,
                                        default=inspect.Parameter.empty if required else agreed))

    def dispatcher(action, *args, **kwargs):
        if action not in actions:
            return f"error: unknown action {action}; actions: {', '.join(actions)}"
        kwargs.update(zip(sigs[action].parameters, args))  # recipe("get", "x"): the extras are the member's own parameters, in its order
        fn = globals()[actions[action]]  # looked up per call: the module's function, as the flat tool is
        send = {}
        for p, q in sigs[action].parameters.items():
            if p in kwargs and not (q.default is not inspect.Parameter.empty and kwargs[p] == defaults[p]):
                send[p] = kwargs[p]
        return _guarded(actions[action], fn, sigs[action])(**send) if enforce else fn(**send)

    dispatcher.__name__ = dispatcher.__qualname__ = name
    dispatcher.__signature__ = inspect.Signature(params, return_annotation=str)
    dispatcher.__annotations__ = {p.name: p.annotation for p in params} | {"return": str}
    clauses = []
    for action, fn in members.items():
        text = " ".join((fn.__doc__ or "").split())
        text = text.split(". ", 1)[1].split(". ")[0]
        if len(text) > 160:  # whole words only
            text = text[:160] if text[160] == " " else text[:160].rsplit(" ", 1)[0]
        clauses.append(f"{action}: {text}")
    dispatcher.__doc__ = f"{_FAMILY_SEARCH_KEYS[name]} {name}: " + "; ".join(clauses)
    return dispatcher


if TOOLS == "families":
    for _name, _actions in FAMILIES.items():
        _fn = _family_tool(_name, _actions, enforce=True)
        _in_profile = ROLE == "all" or any(t in PROFILES[ROLE] for t in _actions.values())
        DEFINED.append(_name)
        if _in_profile:
            REGISTERED.append(_name)
            _register(annotations=_annotations(_actions.values()))(_fn)
    DEFINED[:] = [n for n in DEFINED if n not in FOLDED]


def main() -> None:
    """Console entry point: serve over stdio."""
    global _ROOT
    _ROOT = default_root()
    if not (_ROOT / "code").is_dir():
        raise SystemExit(
            f"No knowledge base found at {_ROOT}. "
            "Set CREATIO_KB_ROOT to the folder that contains code/ and no-code/."
        )
    mcp.run()


if __name__ == "__main__":
    main()
