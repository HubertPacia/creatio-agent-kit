#!/usr/bin/env python3
"""
Business rules of objects and Freedom UI pages stored in a package (library: ../creatio_schemas/rules).

    python rules.py inspect  <package> <Target>
    python rules.py new      <package> <Target> [--parent-uid U] [--target-uid U --kind entity|page] [--version 8.3.2.4199]
    python rules.py add      <package> <Target> --spec rule.json        (one rule or a list; see README for the spec)
    python rules.py apply    <package> <file> [--dry-run] [--no-resolve] [--project <project.json>] [-e <env>]  (one target from a dev DSL file)
    python rules.py replace  <package> <Target> <Rule> --spec rule.json (rebuild keeping UId, name and caption key)
    python rules.py remove   <package> <Target> <Rule>
    python rules.py enable   <package> <Target> <Rule> | disable <package> <Target> <Rule>
    python rules.py remove-base <package> <Target> <BaseRuleUId>        (replacing addon only)
    python rules.py caption  <package> <Target> <Rule> en-US=".." [ru-RU=".."]
    python rules.py validate <package> <Target>
    python rules.py probe    <package> <Target> Attr[:Type]=value .. (--env dev | --project <project.json>) [--trigger Attr ..] [--state Create]
                             entity: run the deployed rules in the platform engine; page: list the rules served to it
    python rules.py to-case  <package> <Target> [--env <env>] [--page-file <file>] [--out <folder>]
                             write a UI test .act case from the folded rules over every add-on layer

<Target> is the entity or page name (UsrOrder, UsrOrder_FormPage) or the addon name itself
(UsrOrderBusinessRule). <Rule> is the rule name (BusinessRule_1a2b3c4), its UId or its caption.
A base rule of a replacing addon is addressed by UId (enable/disable/remove-base).
Apply prints rule changes with or without --dry-run. Other editing commands with --dry-run print a unified diff.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creatio_schemas import Clio, RuleEngine, RuleSchema  # noqa: E402
from creatio_schemas.cli import CommandLine  # noqa: E402
from creatio_schemas.environment import open_environment  # noqa: E402
from creatio_schemas.files import write_text  # noqa: E402
from creatio_schemas.platform_version import stamp  # noqa: E402
from creatio_schemas.rules.apply import apply_file  # noqa: E402
from creatio_schemas.rules.cases import rules_case  # noqa: E402
from creatio_schemas.rules.engine import STATES  # noqa: E402
from creatio_schemas.rules.storage import DEFAULT_VERSION  # noqa: E402


def new(_, a):
    package = Path(a.package)
    project = a.project
    if not project and not a.version:
        workspace = package.resolve().parent.parent
        candidates = (workspace / "project.json", workspace.parent / "project.json")
        project = next((path for path in candidates if path.is_file()), None)
    version = stamp(a.version, project)
    if not version:
        print(f"warning: CreatedInVersion {DEFAULT_VERSION} - pass --project <project.json> for the site's version", file=sys.stderr)
    print(RuleSchema.create(package, a.target, a.parent_uid, a.target_uid, a.kind, caption=a.caption, **version).describe())


def inspect(rs, a):
    print(rs.describe())


def apply(_, a):
    package = Path(a.package)
    packages = package.resolve().parent
    workspace = packages.parent if packages.name.lower() == "packages" else packages
    try:
        lines = apply_file(package, Path(a.file), workspace=workspace,
                           dry_run=a.dry_run, env=a.env, project=a.project, no_resolve=a.no_resolve)
    except (ValueError, OSError, LookupError, RuntimeError) as exc:
        print(f"stop: {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


def validate(rs, a):
    problems = rs.validate()
    print("\n".join(problems) if problems else "ok")
    return 1 if rs.errors() else 0


def load_spec(path: str) -> list[dict]:
    spec = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return spec if isinstance(spec, list) else [spec]


def add(rs, a):
    for r in [r for s in load_spec(a.spec) for r in rs.add(s)]:
        print(f"add: {r['BR3']} ({r['UId']})")


def replace(rs, a):
    spec = load_spec(a.spec)
    if len(spec) != 1:
        raise ValueError("replace takes one rule spec")
    for r in rs.replace(a.rule, spec[0]):
        print(f"replace: {r['BR3']} ({r['UId']})")


def caption(rs, a):
    for item in a.values:
        culture, _, value = item.partition("=")
        rs.set_caption(a.rule, value, [culture])


def probe(rs, a):
    """Entity: run the deployed rules for a record state. Page: the rules the server hands to the page (they run in the browser)."""
    env = a.env
    if not env and a.project:
        env = (json.loads(Path(a.project).read_text(encoding="utf-8-sig")).get("environment") or {}).get("clioName")
    if not env:
        raise ValueError("probe needs --env <env>, or --project <project.json> with environment.clioName")
    engine = RuleEngine(Clio(env))
    scope = rs.target or rs.target_uid
    if rs.kind == "page":
        ok, delivered = engine.page_rules(scope)
        print(f"{len(delivered)} rule(s) delivered to the page {scope} (page rules execute in the browser):")
        for r in delivered:
            print(f"  {r.get('name')}  enabled={r.get('enabled', True)}")
        return 0 if ok else 1
    known = rs.context().attributes
    attrs = []
    for item in a.values:
        name, _, raw = item.partition("=")
        name, _, dvt = name.partition(":")  # Name:Type=value overrides the type
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        attrs.append(engine.attribute(name, value, dvt or known.get(name, (None, None))[0]))
    resp = engine.execute(scope, attrs, a.trigger, a.state)
    if not resp.get("success"):
        print(json.dumps(resp.get("errorInfo"), ensure_ascii=False))
        return 1
    for act in engine.actions(resp):
        value = act.get("value")
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        flags = ("  (reset)" if act.get("resetToDefault") else "") + ("  (skipped)" if act.get("skip") else "")
        print(f"{act.get('businessRuleName')}: {act.get('typeName')} {act.get('path')} = {json.dumps(value, ensure_ascii=False)}{flags}")
    for err in engine.errors(resp):
        print("error:", json.dumps(err, ensure_ascii=False))
    return 0


def to_case(_, a):
    """Fold every add-on layer of the target and emit an .act UI test case (stdout or --out)."""
    env = open_environment(a.env) if a.env else None
    text, stops, page_schema = rules_case(a.package, a.target, env=env, page_file=a.page_file)
    if a.out:
        dest = Path(a.out)
        if dest.suffix.lower() != ".act":
            dest = dest / f"{page_schema}-rules.act"
        write_text(dest, text, False)
        print(f"wrote {dest} ({len(stops)} stop(s))")
    else:
        sys.stdout.write(text)
    return 0


def build() -> CommandLine:
    cli = CommandLine(__doc__, "target")
    c = cli.command
    p = c("new", new, "create the addon <Target>BusinessRule (own, or replacing with --parent-uid)", target=False)
    p.add_argument("package")
    p.add_argument("target")
    p.add_argument("--parent-uid", help="UId of the base package's <Target>BusinessRule -> a replacing addon")
    p.add_argument("--target-uid", help="UId of a target that is not in the workspace")
    p.add_argument("--kind", choices=["entity", "page"], help="kind of a target that is not in the workspace")
    p.add_argument("--version", help="platform version written as CreatedInVersion (default: the project's, else 8.2.3.1351)")
    p.add_argument("--project", help="project.json: its environment.platformVersion is the version written")
    p.add_argument("--caption", help="addon caption (default '<Target caption> (Business rules)')")
    c("inspect", inspect, "the rules, decoded, and the changes to base rules")
    c("validate", validate, "problems; exit code 1 on errors (warnings do not count)")
    p = c("add", add, "add rules from a spec file", writes=True)
    p.add_argument("--spec", required=True, help="JSON file with one rule spec or a list of them")
    p = c("apply", apply, "apply one target's rules from a dev DSL file", target=False)
    p.add_argument("package")
    p.add_argument("file")
    p.add_argument("--dry-run", action="store_true", help="show rule changes without writing files")
    p.add_argument("--no-resolve", action="store_true", help="do not check the columns a rule names against the target; prints a note")
    p.add_argument("--project", help="project.json: its environment.platformVersion is the version written")
    p.add_argument("-e", "--env", help="clio environment for the add-on version when no project is found")
    p = c("replace", replace, "rebuild a rule from a spec keeping its UId, name and caption", writes=True)
    p.add_argument("rule")
    p.add_argument("--spec", required=True)
    p = c("remove", lambda rs, a: print("removed", ", ".join(rs.remove(a.rule))), "remove a rule with its generated rules", writes=True)
    p.add_argument("rule")
    for name, on in (("enable", True), ("disable", False)):
        p = c(name, lambda rs, a, on=on: rs.set_enabled(a.rule, on), f"{name} a rule (a base rule by UId)", writes=True)
        p.add_argument("rule")
    p = c("remove-base", lambda rs, a: rs.remove_base(a.rule), "replacing addon: delete a base rule by UId", writes=True)
    p.add_argument("rule")
    p = c("caption", caption, "set a rule caption", writes=True)
    p.add_argument("rule")
    p.add_argument("values", nargs="+", metavar="culture=value")
    p = c("probe", probe, "prove deployed rules on an environment")
    p.add_argument("values", nargs="*", metavar="Attr[:Type]=value")
    p.add_argument("--env", help="clio environment name (default: environment.clioName of --project)")
    p.add_argument("--project", help="project.json: its environment.clioName is the environment when --env is absent")
    p.add_argument("--trigger", nargs="*", help="attributes that just changed (default: the record was loaded)")
    p.add_argument("--state", default="Update", choices=STATES, help="record state; set-values are skipped when an existing record loads")
    p = c("to-case", to_case, "write an .act UI test case from the folded rules of the target")
    p.add_argument("--env", help="clio environment name: include site add-on layers and resolve lookups from the site")
    p.add_argument("--page-file", help="existing UI test page JSON file (default: folded from the page schema)")
    p.add_argument("--out", help="output folder (writes <Page>-rules.act) or .act file path (default: print)")
    return cli


def open_schema(a):
    if a.command in ("new", "to-case", "apply"):
        return None
    name = RuleSchema.name_for(a.package, a.target)
    try:
        return RuleSchema(Path(a.package), name)
    except FileNotFoundError:
        if a.command != "add":
            raise
        # The first rule of a target creates its addon, as the designer does; a dry run must not.
        if a.dry_run:
            raise FileNotFoundError(f"no {name} in {a.package} yet; run `rules.py new {a.package} {a.target}` first, or add without --dry-run")
        print(f"no {name} yet: creating an own addon for {a.target}")
        return RuleSchema.create(Path(a.package), a.target)


def main(argv: list[str]) -> int:
    try:
        return build().run(argv, open_schema)
    except LookupError as e:
        if isinstance(e, IndexError):
            raise
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    raise SystemExit(main(sys.argv[1:]))
