"""The package architecture (S53): `architecture.json` names the level-1 package (the data model: objects and their columns,
nothing else) and the domain packages. `arch_check` lists every object defined in a domain package and every replacing layer
there that adds columns; `arch_split` moves them into level 1 - the definition with its UId, a new column with its UId - and
leaves the column's required flag and default behind as the domain layer's lines, so the effective object does not change.
The rules (S55-T04, S56-T03): `arch_report` adds `levels` and `cycle` over DependsOn and the declared kinds of the config's
`rules` (RULE_KINDS); `arch-baseline.json` beside the config grandfathers the violations it lists.

Config:
    {"levels": [{"level": 1, "package": "UsrModel", "dependsOn": ["CrtBase"]},
                {"level": 4, "packages": ["UsrSales", "UsrService"]}],
     "exceptions": [{"schema": "UsrLegacy", "package": "UsrSales", "why": "retired next release"}]}

`dependsOn` of level 1: the packages it starts from (their UIds come from the workspace, or from another package's DependsOn
entry naming them); a lookup column moved to level 1 adds the package that defines the lookup, unless that package is a domain
(it will depend on level 1 itself): a cycle, a stop - move the lookup object first.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from fnmatch import fnmatchcase
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

from ..diff import SchemaDiff
from ..entity.schema import COLUMNS, EntitySchema, ordered_column
from ..files import new_uid, read_text, write_text
from ..resources import Resources
from ..schema import Descriptor
from ..workspace import Package, Workspace

OBJECT = "EntitySchemaManager"
PACKAGE_UID = "MetaData.Schema.B6"
REQUIRED, DEFAULT = "E2", "E12"  # the column keys level 1 does not carry (catalog: required; the designer's default value)
IDENTITY = {"MetaData.Schema.UId", "MetaData.Schema.A2", "MetaData.Schema.A5", PACKAGE_UID, "MetaData.Schema.B7", "MetaData.Schema.B8",
            "MetaData.Schema.D8", "MetaData.Schema.D36.A3", "MetaData.Schema.D36.BS1", "MetaData.Schema.D20.A2"}


class Config:
    def __init__(self, data: dict, path: Path | None = None):
        levels = {int(x["level"]): x for x in data.get("levels") or []}
        if 1 not in levels or not levels[1].get("package"):
            raise ValueError(f"{path or 'the config'}: levels needs an entry {{\"level\": 1, \"package\": \"<name>\"}}")
        self.level1: str = levels[1]["package"]
        self.depends: list[str] = list(levels[1].get("dependsOn") or [])
        self.levels = levels
        self.domains: list[str] = []
        self.level_of: dict[str, int] = {self.level1: 1}
        for n, level in sorted(levels.items()):
            if n == 1:
                continue
            packages = level.get("packages") or ([level["package"]] if level.get("package") else [])
            if isinstance(packages, dict):
                packages = [p for p in packages if p != "*"] + ([packages["*"]] if "*" in packages else [])
            self.domains.extend(packages)
            self.level_of.update({p: n for p in packages})
        self.data, self.path = data, path
        self.rules: list[dict] = list(data.get("rules") or [])
        for rule in self.rules:
            if not rule.get("id") or rule.get("kind") not in RULE_KINDS:
                raise ValueError(f"rule {rule.get('id') or '?'}: needs an id and a kind of {', '.join(RULE_KINDS)}")
        self.exceptions: dict[tuple[str, str], str] = {(e["schema"], e["package"]): e.get("why", "") for e in data.get("exceptions") or []}
        if self.level1 in self.domains:
            raise ValueError(f"{self.level1} is level 1 and a domain at once")

    @classmethod
    def load(cls, path: Path | str) -> "Config":
        path = Path(path)
        return cls(json.loads(read_text(path)[0]), path)

    @property
    def hash(self) -> str:
        """sha256 of the config file's bytes (of the sorted JSON for a config given as a dict)."""
        raw = self.path.read_bytes() if self.path and self.path.is_file() else json.dumps(self.data, sort_keys=True).encode()
        return hashlib.sha256(raw).hexdigest()


PLACEMENT_LEVELS = {
    "object": 1, "column": 1, "page": 4, "process": 4, "process-script": 3,
    "rule": 4, "binding": 2, "page-binding": 4, "sql": 2, "source": 3,
}


def place(config: Path | str | Config, kind: str, name: str) -> str:
    """Return the configured package for a new artifact."""
    if kind not in PLACEMENT_LEVELS:
        raise ValueError(f"unknown kind {kind!r}; choose from {', '.join(PLACEMENT_LEVELS)}")
    cfg = config if isinstance(config, Config) else Config.load(config)
    number = PLACEMENT_LEVELS[kind]
    level = cfg.levels.get(number, {})
    if level.get("package"):
        return level["package"]
    packages = level.get("packages") or []
    if isinstance(packages, dict):
        for package, patterns in packages.items():
            if package != "*" and any(fnmatchcase(name, pattern) for pattern in patterns):
                return package
        if "*" in packages:
            return packages["*"]
    elif len(packages) == 1:
        return packages[0]
    raise ValueError(f"level {number}: no package configured for {name}")


def _descriptor(pkg: Path) -> dict:
    return Descriptor(pkg / "descriptor.json").data


def _folders(workspace: Path) -> dict[str, Path]:
    return {p.name: p for p in sorted(workspace.iterdir()) if (p / "descriptor.json").is_file()}


def _reach(folders: dict[str, Path]) -> dict[str, set[str]]:
    direct = {n: {d["Name"] for d in _descriptor(p).get("DependsOn") or []} for n, p in folders.items()}
    out = {}
    for name in direct:
        seen, todo = set(), list(direct[name])
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo += direct.get(x, ())
        out[name] = seen
    return out


def _objects(pkg: Path):
    for d in sorted((pkg / "Schemas").iterdir()) if (pkg / "Schemas").is_dir() else []:
        if (d / "descriptor.json").is_file() and _descriptor(d).get("ManagerName") == OBJECT and (d / "metadata.json").is_file():
            yield d.name


def _findings(workspace: Path, cfg: Config, folders: dict[str, Path]) -> tuple[list[tuple], list[str]]:
    """[(kind, schema, package, columns)] - kind `object` (a definition) or `columns` (a layer adding them) - and the keep lines."""
    found, keeps = [], []
    for pkg in cfg.domains:
        if pkg not in folders:
            keeps.append(f"missing {pkg}: not in the workspace")
            continue
        for name in _objects(folders[pkg]):
            why = cfg.exceptions.get((name, pkg))
            if why is not None:
                keeps.append(f"keep    {name} in {pkg} (exception: {why})")
                continue
            s = EntitySchema(folders[pkg], name)
            if s.full:
                keeps.append(f"keep    {name} in {pkg}: the layer stores the whole schema, not a diff - by hand")
            elif not s.replacing:
                found.append(("object", name, pkg, s.own_columns()))
            elif s.own_columns():
                found.append(("columns", name, pkg, s.own_columns()))
    return found, keeps


def _lines(found: list[tuple], cfg: Config) -> list[str]:
    out = []
    for kind, name, pkg, cols in found:
        if kind == "object":
            out.append(f"object  {name} defined in {pkg}: move to {cfg.level1} ({len(cols)} own columns)")
        else:
            rest = [c["A2"] + ("*" if c.get(REQUIRED) else "") + ("=" if DEFAULT in c else "") for c in cols]
            out.append(f"columns {name} in {pkg}: {len(cols)} new ({', '.join(rest)}): split to {cfg.level1}"
                       + ("   (* required, = default: stay in the domain layer)" if any(c.get(REQUIRED) or DEFAULT in c for c in cols) else ""))
    return out


# --------------------------------------------------------------------------- #
# rules (S55-T04): the built-in `level-1` (the findings above), `levels` and `cycle`, and the declared kinds of `rules`
# --------------------------------------------------------------------------- #

CONFIDENCE = {"uid": "declared", "name": "declared", "text": "inferred"}  # the index's `ref` of an edge; a `?` target: unknown
BUDGETS = ("max-depends-on", "max-cross-domain-refs", "max-layers-per-object")


class Violation(NamedTuple):
    rule: str
    source: str
    target: str
    via: str
    confidence: str
    fix: str
    path: str

    def line(self) -> str:
        return f"rule {self.rule}: {self.source} -> {self.target} via {self.via} [{self.confidence}] fix: {self.fix}"

    def as_dict(self) -> dict:
        return {"rule": self.rule, "source": self.source, "target": self.target, "via": self.via, "path": self.path,
                "confidence": self.confidence, "fix": self.fix}


class _Facts:
    """What the rules read: the packages and their DependsOn (disk), every schema descriptor, the index's edges (lazy)."""

    def __init__(self, workspace: Path, folders: dict[str, Path]):
        self.workspace, self.folders = workspace, folders
        self.direct = {n: [d["Name"] for d in _descriptor(p).get("DependsOn") or []] for n, p in folders.items()}
        self.reach = _reach(folders)

    @cached_property
    def schemas(self) -> list[dict]:
        """Workspace.schemas with `pkg`, the package folder."""
        if not self.folders:
            return []
        return [dict(s, pkg=s["dir"].parent.parent.name) for s in Workspace(next(iter(self.folders.values()))).schemas]

    @cached_property
    def owner(self) -> dict[str, str]:
        """{schema name (lower): the package that defines it} - replacing layers and platform schemas are not owners."""
        out: dict[str, str] = {}
        for s in self.schemas:
            if s["base"] == s["uid"]:
                out.setdefault(s["name"].lower(), s["pkg"])
        return out

    @cached_property
    def refs(self) -> list[tuple[str, str, str, str, str]]:
        """(package, item, target, via, confidence) of every reference to a schema another package defines: the typed edges
        of the index, then the textual `refs` no typed edge covers (via `text`); one per item and target, the surest first."""
        from .index import Indexed
        idx = Indexed(self.workspace)
        best: dict[tuple[str, str, str], tuple[str, str]] = {}
        rank = {"uid": 0, "name": 1, "text": 2}
        for pkg, node, target, via, ref in idx.query("select package, node, to_name, via, ref from edges where {pkgs}"):
            key = (pkg, node, target)
            if key not in best or rank.get(ref or "uid", 2) < rank.get(best[key][1], 2):
                best[key] = (via, ref or "uid")
        for pkg, node, target in idx.query("select package, node, to_name from refs where {pkgs}"):
            best.setdefault((pkg, node, target), ("text", "text"))
        out = []
        for (pkg, node, target), (via, ref) in sorted(best.items()):
            owner = self.owner.get(target.lower())
            if target.lower() == node.lower() or owner is None or owner == pkg:
                continue
            out.append((pkg, node, target, via, CONFIDENCE.get(ref, "unknown")))
        return out

    def item_path(self, pkg: str, node: str) -> str:
        if node.startswith(("Data/", "Files/")):
            return f"{pkg}/{node}"
        return f"{pkg}/{'SqlScripts' if (self.folders[pkg] / 'SqlScripts' / node).is_dir() else 'Schemas'}/{node}"


def _selects(selector, pkg: str, cfg: Config) -> bool:
    """A rule's `from` / `to`: a level number, or a glob on the package name."""
    return cfg.level_of.get(pkg) == selector if isinstance(selector, int) else fnmatchcase(pkg, str(selector))


def _levels(cfg: Config, facts: _Facts) -> tuple[list[Violation], list[str]]:
    """S53: dependencies point downward. A configured package that depends on a higher level is a violation; two packages
    of one level (the domains of level 4) that already depend on each other are kept and listed (the human's answer)."""
    out, kept = [], []
    for pkg in sorted(facts.folders):
        level = cfg.level_of.get(pkg)
        for dep in facts.direct[pkg] if level else ():
            other = cfg.level_of.get(dep)
            if other is not None and other > level:
                out.append(Violation("levels", pkg, dep, "depends-on", "declared",
                                     f"drop the DependsOn; move what {pkg} uses from {dep} down to level {level} or lower", f"{pkg}/descriptor.json"))
            elif other == level and dep != pkg:
                kept.append(f"kept    {pkg} -> {dep} (cross-domain)")
    return out, kept


def _cycles(facts: _Facts) -> list[Violation]:
    """The platform saves a package whose DependsOn closes a cycle and drops dependencies silently (the vendor's
    documentation on package dependencies): every strongly connected set of the workspace's DependsOn graph, once."""
    out, seen = [], set()
    for pkg in sorted(facts.folders):
        if pkg in seen or pkg not in facts.reach[pkg]:
            continue
        ring = sorted({pkg} | {p for p in facts.reach[pkg] if p in facts.folders and pkg in facts.reach.get(p, ())})
        seen.update(ring)
        out.append(Violation("cycle", ring[0], ", ".join(ring[1:]) or ring[0], "depends-on", "declared",
                             "drop one DependsOn of the cycle (a lower level never depends on a higher one)", f"{ring[0]}/descriptor.json"))
    return out


def _deny_edge(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """`from` / `to`: a level number or a package glob; every reference from an item of a `from` package to a schema a `to`
    package defines."""
    return [Violation(rule["id"], f"{pkg}/{node}", f"{facts.owner[target.lower()]}/{target}", via, conf,
                      f"drop the reference, or move {node} out of {pkg}", facts.item_path(pkg, node))
            for pkg, node, target, via, conf in facts.refs
            if _selects(rule["from"], pkg, cfg) and _selects(rule["to"], facts.owner[target.lower()], cfg)]


def _contract(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """`domain` (a package glob) and `exposes` (schema globs): another level-4 package may reference only the exposed
    schemas the domain defines."""
    out = []
    for pkg, node, target, via, conf in facts.refs:
        owner = facts.owner[target.lower()]
        if (fnmatchcase(owner, rule["domain"]) and not fnmatchcase(pkg, rule["domain"]) and cfg.level_of.get(pkg) == 4
                and not any(fnmatchcase(target, g) for g in rule.get("exposes") or [])):
            out.append(Violation(rule["id"], f"{pkg}/{node}", f"{owner}/{target}", via, conf,
                                 f"reference an exposed schema of {owner}, or add {target} to the exposes of rule {rule['id']}",
                                 facts.item_path(pkg, node)))
    return out


def _observed(cfg: Config, facts: _Facts, params=BUDGETS) -> dict[str, dict[str, int]]:
    """{budget: {package or object: the observed value}} - DependsOn per configured package, references to schemas of
    another level-4 package per level-4 package, packages holding a copy of an object per object."""
    out: dict[str, dict[str, int]] = {}
    if "max-depends-on" in params:
        out["max-depends-on"] = {p: len(facts.direct[p]) for p in sorted(facts.folders) if p in cfg.level_of}
    if "max-cross-domain-refs" in params:
        refs = out["max-cross-domain-refs"] = {p: 0 for p in sorted(facts.folders) if cfg.level_of.get(p) == 4}
        for pkg, _, target, _, _ in facts.refs:
            if pkg in refs and cfg.level_of.get(facts.owner[target.lower()]) == 4:
                refs[pkg] += 1
    if "max-layers-per-object" in params:
        holders: dict[str, set[str]] = {}
        for s in facts.schemas:
            if s["manager"] == OBJECT:
                holders.setdefault(s["name"], set()).add(s["pkg"])
        out["max-layers-per-object"] = {n: len(p) for n, p in sorted(holders.items())}
    return out


def _budget(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """`max-depends-on`, `max-cross-domain-refs`, `max-layers-per-object`: observed values above the limit. The limits are
    the workspace's own (`arch-check --baseline` writes the observed maxima), never kit constants."""
    out = []
    for param, values in _observed(cfg, facts, [b for b in BUDGETS if b in rule]).items():
        what = {"max-depends-on": "drop a DependsOn", "max-cross-domain-refs": "reference fewer schemas of other domains",
                "max-layers-per-object": "merge the layers (describe.py merge-plan)"}[param]
        for name, value in values.items():
            if value > rule[param]:
                out.append(Violation(rule["id"], name, param, param.removeprefix("max-"), "declared",
                                     f"{value} > {rule[param]}: {what}, or raise {param} in rule {rule['id']}",
                                     name if param == "max-layers-per-object" else f"{name}/descriptor.json"))
    return out


def _scope(rule: dict, cfg: Config, facts: _Facts) -> set[str]:
    """The packages a rule reads: its `packages` globs, else the configured ones."""
    if "packages" in rule:
        return {p for p in facts.folders if any(fnmatchcase(p, g) for g in rule["packages"])}
    return {p for p in facts.folders if p in cfg.level_of}


def _excused(cfg: Config, pkg: str, *names: str) -> bool:
    return any((n, pkg) in cfg.exceptions for n in names)


def _sibling_replacement(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """Two packages hold a copy of one schema and neither depends on the other. Replacing layers apply in package-dependency
    order (fact P-2.1); siblings have none, so the order falls to the name (P-2.25) and `merge-plan` finds "no single top
    package". Every such pair of the workspace, once."""
    holders: dict[str, list[dict]] = {}
    for s in facts.schemas:
        holders.setdefault(s["name"].lower(), []).append(s)
    out = []
    for copies in holders.values():
        if len(copies) < 2 or all(s["base"] == s["uid"] for s in copies):
            continue
        pkgs = sorted({s["pkg"] for s in copies})
        name = copies[0]["name"]
        for i, a in enumerate(pkgs):
            for b in pkgs[i + 1:]:
                if b not in facts.reach.get(a, ()) and a not in facts.reach.get(b, ()):
                    out.append(Violation(rule["id"], f"{a}/{name}", f"{b}/{name}", "replaces", "declared",
                                         f"add DependsOn {a} to {b} (or {b} to {a}), or merge the layers (describe.py merge-plan)",
                                         f"{a}/Schemas/{name}"))
    return out


def _binds(folder: Path, prefix: str) -> bool:
    """A data binding is the project's only when the object it binds carries the prefix; a platform or unresolved one is not."""
    try:
        return str(Descriptor(folder / "descriptor.json").data["Schema"]["Name"]).startswith(prefix)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _prefix(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """`prefix` (the rule's, else the config's): every schema the scope defines, every column its object copies add, every
    SQL script and data binding of a prefixed object starts with it (a binding of a platform or unresolved object is exempt) - the platform's `SchemaNamePrefix` system setting, which an enterprise
    workspace sets to its own and enforces in the designer. An exception (`schema` = the name or `Object.Column`) excuses."""
    prefix = rule.get("prefix") or cfg.data.get("prefix")
    if not prefix:
        raise KeyError("prefix")
    scope = _scope(rule, cfg, facts)
    names: list[tuple[str, str, str, str]] = []  # (package, name, what, path)
    for s in facts.schemas:
        if s["pkg"] in scope:
            if s["base"] == s["uid"]:
                names.append((s["pkg"], s["name"], "schema", f"{s['pkg']}/Schemas/{s['name']}"))
            if s["manager"] == OBJECT:
                try:
                    cols = EntitySchema(facts.folders[s["pkg"]], s["name"]).own_columns()
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                names += [(s["pkg"], f"{s['name']}.{c['A2']}", "column", f"{s['pkg']}/Schemas/{s['name']}") for c in cols]
    for pkg in sorted(scope):
        for folder, what in (("SqlScripts", "sql"), ("Data", "binding")):
            if (facts.folders[pkg] / folder).is_dir():
                names += [(pkg, d.name, what, f"{pkg}/{folder}/{d.name}") for d in sorted((facts.folders[pkg] / folder).iterdir())
                          if (d / "descriptor.json").is_file() and (folder == "SqlScripts" or _binds(d, prefix))]
    return [Violation(rule["id"], f"{pkg}/{name}", prefix, what, "declared",
                      f"rename to {prefix}{name.rsplit('.', 1)[-1]}, or add an exception with its why", path)
            for pkg, name, what, path in names
            if not name.rsplit(".", 1)[-1].startswith(prefix) and not _excused(cfg, pkg, name, name.rsplit(".", 1)[-1])]


def _database(rule: dict, cfg: Config) -> str:
    """The rule's `database`, else project.json beside the config (`environment.database`), else the fingerprint of a
    site (`.creatio-env/*.json`, S55-T01)."""
    if rule.get("database"):
        return str(rule["database"])
    root = cfg.path.parent if cfg.path else None
    if root is None:
        return ""
    try:
        if (root / "project.json").is_file():
            database = (json.loads(read_text(root / "project.json")[0]).get("environment") or {}).get("database")
            if database:
                return str(database)
        for env in sorted((root / ".creatio-env").glob("*.json")):
            database = json.loads(read_text(env)[0]).get("database")
            if database:
                return str(database.get("name", "") if isinstance(database, dict) else database)
    except (OSError, ValueError, AttributeError):
        return ""
    return ""


def _sql_backward_compatible(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """On a PostgreSQL project every SQL script of the scope that runs there (DBEngineType PostgreSql or none) is marked
    Backward compatible (Creatio Academy, Customize delivery process: the Backward compatible script setting) and holds no
    SQL Server-only syntax (WITH (NOLOCK), GETDATE(), TOP n, [dbo], ISNULL - Microsoft Learn, Transact-SQL reference).
    The checks are lint.py's, the precommit ones."""
    from . import lint
    if _database(rule, cfg).lower() not in ("postgresql", "postgres"):
        return []
    out, scope = [], _scope(rule, cfg, facts)
    for pkg in sorted(scope):
        for d in sorted((facts.folders[pkg] / "SqlScripts").iterdir()) if (facts.folders[pkg] / "SqlScripts").is_dir() else []:
            if not (d / "descriptor.json").is_file():
                continue
            desc = json.loads(read_text(d / "descriptor.json")[0])
            if (desc.get("SqlScript") or {}).get("DBEngineType", 2) != 2:
                continue  # an MSSQL or Oracle variant never runs here
            path = f"{pkg}/SqlScripts/{d.name}"
            found = list(lint.sql_backward_compatible(path, desc))
            for sql in sorted(d.glob("*.sql")):
                found += lint.mssql_only_sql(path, read_text(sql)[0])
            for _, line, kind, message in found:
                target = "BackwardCompatibilityConfirmed" if kind == "sql-backward-compatible" else message.split(" ", 3)[-1]
                fix = "mark the script Backward compatible" if kind == "sql-backward-compatible" else f"line {line}: rewrite {target} for PostgreSQL"
                out.append(Violation(rule["id"], f"{pkg}/{d.name}", target, kind, "declared", fix, path))
    return out


INITIAL_INSTALLATION = 1  # Terrasoft.Common.SysPackageSchemaDataInstallType: Install 0, FirstInstall 1, Update 2, InstallIfNotExists 3 (8.3.2)


def _initial_installation_binding(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """A data binding of the scope whose InstallType is `Initial installation` (FirstInstall, 1 - the platform enum
    SysPackageSchemaDataInstallType, read from the 8.3.2 assemblies): installed once, never updated, so the package and the
    site drift apart silently; the S56 report lists it as discouraged."""
    out, scope = [], _scope(rule, cfg, facts)
    for pkg in sorted(scope):
        for d in sorted((facts.folders[pkg] / "Data").iterdir()) if (facts.folders[pkg] / "Data").is_dir() else []:
            if (d / "descriptor.json").is_file() and Descriptor(d / "descriptor.json").data.get("InstallType") == INITIAL_INSTALLATION:
                out.append(Violation(rule["id"], f"{pkg}/{d.name}", "InstallType 1", "binding", "declared",
                                     "install it with the package (InstallType 0), or Update / InstallIfNotExists by intent", f"{pkg}/Data/{d.name}"))
    return out


PAGE_BINDINGS = {"SysModule", "SysModuleEdit", "SysModuleEntity", "SysModuleInWorkplace", "SysWorkplace", "SysDetail",
                 "SysDcmSettings", "SysDcmSchemaInSettings"}  # S53: a page's (section's, case's) bindings go with it, level 4
KIND_LEVELS = {"object": {1, 4}, "sql": {2}, "data": {2}, "page-binding": {4}, "process": {4, 5}, "process-script": {3, 5},
               "source": {3}, "csharp": {3}, "user-task": {3}, "client": {3}, "classic": {3, 4}, "page": {4}, "related-page": {4},
               "rules": {4}, "dcm": {4}, "service": {4}}  # S53's classifier; an `addon:*` is 4, a kind not listed is not judged


def _kinds_per_level(rule: dict, cfg: Config, facts: _Facts) -> list[Violation]:
    """S53's classifier on every item of every configured package: an object outside levels 1 and 4, a process with a
    script task (push.py's test) outside 3, one without outside 4, C# outside 3, a page, rule, case or add-on outside 4, a
    SQL script or a lookup binding outside 2 (a page's bindings: 4). An exception excuses."""
    from .index import Indexed
    rows = Indexed(facts.workspace).query("select package, kind, name, parent from nodes where {pkgs}")
    out, scope = [], _scope(rule, cfg, facts)
    for pkg, kind, name, parent in sorted(rows, key=lambda r: (r[0], r[2])):
        level = cfg.level_of.get(pkg)
        bare = name.removeprefix("Data/")
        if level is None or pkg not in scope or _excused(cfg, pkg, bare):
            continue
        if kind == "data" and parent in PAGE_BINDINGS:
            kind = "page-binding"
        elif kind == "process" and (meta := facts.folders[pkg] / "Schemas" / name / "metadata.json").is_file() and "ProcessSchemaScriptTask" in read_text(meta)[0]:
            kind = "process-script"
        allowed = {4} if kind.startswith("addon:") else KIND_LEVELS.get(kind)
        if allowed and level not in allowed:
            out.append(Violation(rule["id"], f"{pkg}/{bare}", f"level {level}", kind, "declared",
                                 f"a {kind} belongs to level {' or '.join(map(str, sorted(allowed)))}: move it there",
                                 facts.item_path(pkg, name)))
    return out


RULE_KINDS = {"deny-edge": _deny_edge, "contract": _contract, "budget": _budget, "sibling-replacement": _sibling_replacement,
              "prefix": _prefix, "sql-backward-compatible": _sql_backward_compatible,
              "initial-installation-binding": _initial_installation_binding, "kinds-per-level": _kinds_per_level}


def _write_budgets(cfg: Config, facts: _Facts) -> list[str]:
    """`--baseline`: the observed maxima into every budget rule of the config file (a rule `budget` added when there is
    none); a limit already set only goes down."""
    if cfg.path is None:
        raise ValueError("--baseline writes the config: give it as a file")
    observed = {k: max(v.values(), default=0) for k, v in _observed(cfg, facts).items()}
    budgets = [r for r in cfg.rules if r["kind"] == "budget"]
    if not budgets:
        budgets = [{"id": "budget", "kind": "budget", "source": f"arch-check --baseline {time.strftime('%Y-%m-%d')}"}]
        cfg.data.setdefault("rules", []).extend(budgets)
        cfg.rules.extend(budgets)
    for rule in budgets:
        for param in BUDGETS:
            rule[param] = min(rule.get(param, observed[param]), observed[param])
    write_text(cfg.path, json.dumps(cfg.data, indent=2, ensure_ascii=False) + "\n", read_text(cfg.path)[1])
    return [f"baseline {r['id']}: " + ", ".join(f"{p} {r[p]}" for p in BUDGETS) for r in budgets]


BASELINE = "arch-baseline.json"


def _write_baseline(path: Path, violations: list[Violation]) -> str:
    """`--baseline write`: every current violation as {rule, source, target} into `path`; when the file exists, only those
    it already lists stay (the ratchet: a violation that disappeared is dropped, a new one is never adopted)."""
    keys = {(v.rule, v.source, v.target) for v in violations}
    if path.is_file() and "hash" in json.loads(read_text(path)[0]) and not _baseline_intact(path):  # a file without a hash is migrated
        raise ValueError(f"{path.name} was edited by hand: restore it from version control, then write it again")
    old = _read_baseline(path) if path.is_file() else None
    if old is not None:
        keys &= old
    rows = [{"rule": r, "source": s, "target": t} for r, s, t in sorted(keys)]
    write_text(path, json.dumps({"version": 1, "hash": _rows_hash(rows), "violations": rows}, indent=2) + "\n", False)
    return f"baseline {path.name}: {len(rows)} violation(s)" + (f", {len(old - keys)} gone" if old is not None else "")


def _rows_hash(rows: list[dict]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def _baseline_intact(path: Path) -> bool:
    """False when the rows no longer match the hash `--baseline write` stored: a hand edit cannot widen the baseline."""
    data = json.loads(read_text(path)[0])
    return data.get("hash") == _rows_hash(data.get("violations") or [])


def _read_baseline(path: Path | None) -> set[tuple[str, str, str]]:
    if path is None or not path.is_file():
        return set()
    return {(v["rule"], v["source"], v["target"]) for v in json.loads(read_text(path)[0]).get("violations") or []}


def arch_report(workspace: Path | str, config: Path | str | Config, baseline: bool = False) -> dict:
    """{"status", "configHash", "violations", "grandfathered", "counts", "kept", "lines"}: the level-1 findings, `levels`,
    `cycle`, the config's rules; a violation `arch-baseline.json` (beside the config) lists is grandfathered - counted, not
    listed, not blocking. `baseline`: the budgets and the baseline file written first."""
    workspace = Path(workspace)
    cfg = config if isinstance(config, Config) else Config.load(config)
    folders = _folders(workspace)
    facts = _Facts(workspace, folders)
    written = _write_budgets(cfg, facts) if baseline else []
    found, keeps = _findings(workspace, cfg, folders)
    level1 = [(Violation("level-1", f"{pkg}/{name}", cfg.level1, "definition" if kind == "object" else "columns", "declared",
                         line.split(": ", 1)[-1], f"{pkg}/Schemas/{name}"), line)
              for (kind, name, pkg, _), line in zip(found, _lines(found, cfg))]
    levels, kept = _levels(cfg, facts)
    ruled = levels + _cycles(facts)
    for rule in cfg.rules:
        try:
            ruled += RULE_KINDS[rule["kind"]](rule, cfg, facts)
        except KeyError as e:
            raise ValueError(f"rule {rule['id']}: {rule['kind']} needs {e}") from e
    every = [v for v, _ in level1] + ruled
    path = cfg.path.parent / BASELINE if cfg.path else None
    if baseline:
        written.append(_write_baseline(path, every))
    old = _read_baseline(path)
    new = [v for v in every if (v.rule, v.source, v.target) not in old]
    if path and path.is_file() and not _baseline_intact(path):
        edited = Violation("baseline", BASELINE, "edited", "baseline", "declared",
                           "restore it from version control, or write it with --baseline write", BASELINE)
        every.append(edited)
        new.append(edited)
        ruled.append(edited)
    fresh = set(new)
    counts: dict[str, int] = {}
    for v in every:
        counts[v.rule] = counts.get(v.rule, 0) + 1
    objects, columns = sum(k == "object" for k, *_ in found), sum(k == "columns" for k, *_ in found)
    lines = [line for v, line in level1 if v in fresh] + keeps + kept + [v.line() for v in ruled if v in fresh] + written
    lines.append(f"{objects} object(s) defined outside {cfg.level1}, {columns} layer(s) adding columns; domains: {', '.join(cfg.domains) or '-'}"
                 + ("" if cfg.level1 in folders else f"; {cfg.level1} does not exist yet (arch-split --apply creates it)")
                 + f"; {sum(v in fresh for v in ruled)} rule violation(s)"
                 + (f"; {len(every) - len(new)} grandfathered ({BASELINE})" if len(every) > len(new) else ""))
    return {"status": "blocked" if new else "ok", "configHash": cfg.hash, "violations": [v.as_dict() for v in new],
            "grandfathered": len(every) - len(new), "counts": counts, "kept": [k.split(None, 1)[1] for k in kept], "lines": lines}


def arch_check(workspace: Path | str, config: Path | str | Config, as_json: bool = False, baseline: bool = False) -> tuple[str, int]:
    """(text, exit code): the level-1 findings and one `rule <id>: ...` line per rule violation; 1 when there is one.
    `as_json`: the report without its lines, for CI; `baseline`: the observed budgets written into the config first."""
    report = arch_report(workspace, config, baseline)
    code = 1 if report["status"] == "blocked" else 0
    if as_json:
        return json.dumps({k: v for k, v in report.items() if k != "lines"}, indent=2), code
    return "\n".join(report["lines"]), code


def arch_problems(packages: Path, config: Path | str) -> list[str]:
    """Return architecture violations in the format used by the gates."""
    try:
        text, code = arch_check(packages, config)
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [f"arch: {e}"]
    if not code:
        return []
    return [f"arch: {line}" for line in text.splitlines() if line.startswith(("object ", "columns ", "rule "))]


# --------------------------------------------------------------------------- #
# split
# --------------------------------------------------------------------------- #

def _definitions(folders: dict[str, Path]) -> dict[str, tuple[str, str]]:
    """{schema UId: (package, name)} of every object the workspace defines (a platform object is absent)."""
    out = {}
    for pkg_name, pkg in folders.items():
        for obj in _objects(pkg):
            d = _descriptor(pkg / "Schemas" / obj)
            if not d.get("ExtendParent"):
                out[d.get("UId", "").lower()] = (pkg_name, obj)
    return out


def _entry(folders: dict[str, Path], name: str) -> dict | None:
    """A DependsOn entry for `name`: from its descriptor in the workspace, else from another package's DependsOn naming it."""
    if name in folders:
        return {"UId": _descriptor(folders[name])["UId"], "Name": name}
    for pkg in folders.values():
        for e in _descriptor(pkg).get("DependsOn") or []:
            if e["Name"] == name:
                return {k: v for k, v in e.items() if k in ("UId", "PackageVersion", "Name")}
    return None


def _clone_layer(src: EntitySchema, dst_pkg: Path) -> EntitySchema:
    """A replacing layer of the same base in `dst_pkg`, empty: the identity lines of a designer layer with new UIds."""
    pkg = Package(dst_pkg)
    uid, events_uid, created_in = new_uid(), new_uid(), pkg.created_in_uid()
    prefix = re.match(r"[a-z]*", pkg.name).group(0)
    d = SchemaDiff("")
    for path, value in (("UId", uid), ("A5", created_in), ("B6", pkg.uid), ("B8", src.version), ("EG1.UId", events_uid),
                        ("EG1.A2", f"{prefix}Entity_{events_uid.replace('-', '')[:7]}EventsProcess"), ("EG1.A5", created_in), ("EG1.B8", src.version),
                        ("EG1.BK8", src.delta.value("MetaData.Schema.EG1.BK8")), ("D36.A3", uid), ("D36.BS1", False)):
        if value is not None:
            d.put("=", "MetaData.Schema." + path, value)
    d.put("+", "MetaData.Schema.EG1.BK15", [])
    d.put("+", "MetaData.Schema.B7", True)
    d.put("=", "MetaData.Schema.D8", src.parent_uid)
    sdir = dst_pkg / "Schemas" / src.name
    sdir.mkdir(parents=True)
    write_text(sdir / "metadata.json", d.render(), False)
    desc = Descriptor.new(sdir / "descriptor.json", {"UId": uid, "Name": src.name, "ModifiedOnUtc": "", "Parent": src.descriptor.data.get("Parent"),
                                                      "ExtendParent": True, "ManagerName": OBJECT, "Caption": src.descriptor.data.get("Caption", src.name),
                                                      "DependsOn": []})
    write_text(desc.path, desc.text, True)
    for extra in ("properties.json", f"{src.name}.cs"):
        if (src.dir / extra).is_file():
            shutil.copy2(src.dir / extra, sdir / extra)
    ent = EntitySchema(dst_pkg, src.name)
    ent.resources = Resources.empty(ent.resources.folder, list(src.resources.cultures) or ["en-US"])
    ent.resources.set("EventsProcessSchema.Caption", "Business process", ["en-US"])
    return ent


def _move_definition(folders: dict[str, Path], name: str, src_pkg: str, dst_pkg: str) -> None:
    src, dst = folders[src_pkg], folders[dst_pkg]
    shutil.move(str(src / "Schemas" / name), str(dst / "Schemas" / name))
    res = src / "Resources" / f"{name}.Entity"
    if res.is_dir():
        (dst / "Resources").mkdir(exist_ok=True)
        shutil.move(str(res), str(dst / "Resources" / f"{name}.Entity"))
    old, new = _descriptor(src)["UId"], _descriptor(dst)["UId"]
    text, bom = read_text(dst / "Schemas" / name / "metadata.json")
    write_text(dst / "Schemas" / name / "metadata.json", re.sub(re.escape(old), new, text, flags=re.I), bom)


def _noise(op: str, path: str) -> bool:
    """A layer line that carries no customisation of its own: identity, the designer's E16 on inherited columns, an order, the
    inherited events process. Any other line on a column (`+`, `=` or `-` of a flag, a default, a type) is the layer's own."""
    if path.startswith(COLUMNS + '.["'):
        return path.endswith(".E16")
    if path == COLUMNS:
        return op == "~"
    if path.startswith("MetaData.Schema.EG1"):
        return op != "+" or "BK15" in path  # a new element of the events process is logic of its own
    return op in ("=", "~", "-") or path in IDENTITY or path == "MetaData.Schema.B7"


def _add_depends(folders: dict[str, Path], pkg: str, entry: dict) -> bool:
    d = Descriptor(folders[pkg] / "descriptor.json")
    have = d.data.get("DependsOn") or []
    if any(x["Name"] == entry["Name"] for x in have):
        return False
    d.set("DependsOn", have + [entry])
    d.touch()
    write_text(d.path, d.text, read_text(d.path)[1])
    return True


def arch_split(workspace: Path | str, config: Path | str | Config, schemas: list[str] | None = None, apply: bool = False) -> tuple[str, int]:
    """(text, exit code): the findings of `arch_check` moved into level 1 - definitions first (UId kept, package UId rewritten),
    then the columns of each layer (UId kept; required flag and default left in the domain layer as lines on the now
    inherited column; captions moved; a layer left with nothing of its own deleted). Prints the plan; writes with `apply`.
    Exit 1 (nothing written) on a stop: a cycle through a lookup, a config package missing, a definition that is in another
    domain while its layers are processed first."""
    workspace = Path(workspace)
    cfg = config if isinstance(config, Config) else Config.load(config)
    folders = _folders(workspace)
    found, keeps = _findings(workspace, cfg, folders)
    if schemas:
        found = [f for f in found if f[1] in schemas]
    found.sort(key=lambda f: (f[0] != "object", f[1], f[2]))  # definitions move before their layers' columns
    lines, stops = _lines(found, cfg), []
    if not found:
        return "\n".join(lines + keeps + ["nothing to split"]), 0
    level1 = folders.get(cfg.level1)
    gains: dict[str, set[str]] = {cfg.level1: set(), **{pkg: set() for _, _, pkg, _ in found}}
    if level1 is None:
        for name in cfg.depends:
            if _entry(folders, name) is None:
                stops.append(f"dependency {name} of {cfg.level1}: no UId in the workspace (not a package here, named by no DependsOn)")
        gains[cfg.level1] |= set(cfg.depends)
    reach = _reach(folders)
    losing = {pkg for _, _, pkg, _ in found}
    moved = {name for kind, name, _, _ in found if kind == "object"}
    for pkg in sorted(losing & reach.get(cfg.level1, set())):
        stops.append(f"cycle: {cfg.level1} depends on {pkg}, which loses schemas to it and must depend on it: level 1 depends on platform packages only")
    definitions = _definitions(folders)
    names: dict[str, dict[str, str]] = {}  # object -> column name (lower) -> the package that adds it, over the whole run
    for kind, name, pkg, cols in found:
        have = names.get(name)
        if have is None:  # what the target copy holds already: level 1's copy, a definition that stays where it is
            have = names[name] = {}
            seeds = [cfg.level1] if level1 is not None and (level1 / "Schemas" / name).is_dir() else []
            seeds += [p for p, n in definitions.values() if n == name and p not in losing and p != cfg.level1]
            for p in seeds:
                have.update({c["A2"].lower(): p for c in EntitySchema(folders[p], name).own_columns()})
        for c in cols:
            other = have.get(c["A2"].lower())
            if other and other != pkg:
                stops.append(f"conflict: {name}.{c['A2']} added by {other} and {pkg} (two UIds): one of them goes by hand first")
            have[c["A2"].lower()] = pkg
            ref = c.get("S4")
            if not ref:
                continue
            ref_pkg, ref_name = definitions.get(ref.lower(), (None, ref))
            if ref_pkg is None or ref_pkg == cfg.level1 or ref_name in moved or ref_pkg in reach.get(cfg.level1, set()):
                continue
            if ref_pkg in losing or ref_pkg in cfg.domains or cfg.level1 in reach.get(ref_pkg, set()):
                stops.append(f"cycle: {name}.{c['A2']} -> {ref_name} defined in {ref_pkg}, which must depend on {cfg.level1}: move {ref_name} first")
            else:
                gains[cfg.level1].add(ref_pkg)
    for pkg in losing:
        if cfg.level1 not in reach.get(pkg, set()):
            gains[pkg].add(cfg.level1)
    for pkg, names in gains.items():
        if names:
            lines.append(f"depends {pkg}: gains {', '.join(sorted(names))}")
    if level1 is None:
        lines.append(f"create  {cfg.level1} (a plain package)")
    lines += keeps
    if stops:
        return "\n".join(lines + [f"stop    {s}" for s in stops] + [f"stopped: {len(stops)} - nothing written"]), 1
    if not apply:
        return "\n".join(lines + [f"would split {len(found)} finding(s) into {cfg.level1} (dry run; --apply writes)"]), 0

    written = []
    if level1 is None:
        level1 = workspace / cfg.level1
        for sub in ("Schemas", "Resources", "Data", "SqlScripts"):
            (level1 / sub).mkdir(parents=True)
        maintainer = _descriptor(folders[found[0][2]]).get("Maintainer", "")
        desc = Descriptor.new(level1 / "descriptor.json", {"UId": new_uid(), "Name": cfg.level1, "Maintainer": maintainer, "DependsOn": []})
        write_text(desc.path, desc.text, True)
        folders = _folders(workspace)
        written.append(f"created {cfg.level1}")
    for pkg, names in gains.items():
        for n in sorted(names):
            entry = _entry(folders, n)
            if entry and _add_depends(folders, pkg, entry):
                written.append(f"{pkg}: DependsOn + {n}")
    for kind, name, pkg, cols in found:
        if kind == "object":
            _move_definition(folders, name, pkg, cfg.level1)
            written.append(f"moved {name}: {pkg} -> {cfg.level1} (uid kept)")
            continue
        layer = EntitySchema(folders[pkg], name)
        if (level1 / "Schemas" / name).is_dir():
            target = EntitySchema(level1, name)
        else:
            target = _clone_layer(layer, level1)
            written.append(f"{cfg.level1}: replacing layer of {name} created")
        for col in list(layer.own_columns()):
            c = dict(col)
            rest = {k: c.pop(k) for k in (REQUIRED, DEFAULT) if k in c}
            for key in ("A3", "A4"):
                if str(c.get(key, "")).lower() == layer.uid.lower():
                    c[key] = target.uid
            target.delta.add_item(COLUMNS, ordered_column(c))
            layer.delta.remove_item(COLUMNS, col["UId"])
            for key, value in rest.items():
                layer.delta.put("+", f'{COLUMNS}.["{col["UId"]}"].{key}', value)
            prefix = f"Columns.{col['A2']}."
            for culture, items in layer.resources.cultures.items():
                for key, value in list(items.items()):
                    if key.startswith(prefix):
                        target.resources.set(key, value, [culture])
            layer.resources.remove(lambda k, p=prefix: k.startswith(p))
            written.append(f"{name}.{col['A2']}: {pkg} -> {cfg.level1}" + (f" ({', '.join('required' if k == REQUIRED else 'default' for k in rest)} stay)" if rest else ""))
        target.save()
        if all(_noise(op, path) for op, path, _, _ in layer.delta.lines):
            shutil.rmtree(layer.dir)
            if layer.resources.folder.is_dir():
                shutil.rmtree(layer.resources.folder)
            written.append(f"{name} layer of {pkg}: nothing of its own left, deleted")
        else:
            layer.save()
            written.append(f"{name} layer of {pkg}: kept ({sum(not _noise(op, path) for op, path, _, _ in layer.delta.lines)} line(s) of its own)")
    return "\n".join(lines + written + [f"split {len(found)} finding(s) into {cfg.level1}"]), 0
